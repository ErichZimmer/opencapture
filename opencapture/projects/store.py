import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from ..validation import (
    ACQUISITION_DEFAULTS,
    CALIBRATION_DEFAULTS,
    OUTPUT_FIELDS,
    PREFERENCES_DEFAULTS,
    SETTINGS,
    ProjectError,
    acquisition_settings,
    calibration_settings,
    camera_exposure,
    camera_roi,
    check_camera_output,
    exposure_profile,
    object_fields,
    preferences_settings,
    saved_camera_output,
    settings_changes,
)
from ._records import (
    MAX_RECORD_BYTES,
    camera_files,
    check_project_manifest,
    contained_path,
    decode_record,
    new_camera_file,
    read_record,
    valid_folder_id,
    workspace_record,
    write_camera_files,
    write_record,
)
from .assignments import (
    SynchronizerAssignment,
    catalog_index,
    device_identity,
    device_ids,
    project_catalog,
    project_record,
    read_camera_assignments,
    read_synchronizer_assignment,
    remember_assignment,
    workspace_catalog,
)
from .folders import (
    host_directory,
    outside_state,
    project_capture_lock,
    project_parent,
    reserve_capture_project,
    safe_child,
)


__all__ = [
    'CREATION_UUID',
    'DATA_FOLDERS',
    'MAX_RECORD_BYTES',
    'ProjectStore',
    'ROOT',
    'contained_path',
    'write_record',
]

ROOT = {'id': 'projects', 'name': 'Capture projects'}
DATA_FOLDERS = ('images', 'calibration', 'calibration_history')
CREATION_UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')

_UPDATE_SECTIONS = (
    'settings',
    'acquisition',
    'preferences',
    'calibration',
    'synchronizer',
    'cameras',
    'roi',
)
_CACHED_INVENTORY_SECTIONS = (
    'acquisition',
    'preferences',
    'calibration',
    'roi',
)
_PROFILE_SECTIONS = ('roi', 'cameras', 'synchronizer')


def _validate_remove_request(body):
    object_fields(body, ('ids', 'removeData', 'paths'), ('ids',))
    ids = body['ids']
    remove_data = body.get('removeData', False)

    if (
        not isinstance(ids, list)
        or not ids
        or any(
            not isinstance(key, str) or not valid_folder_id(key)
            for key in ids
        )
    ):
        raise ProjectError('Select one or more registered projects.')

    if type(remove_data) is not bool:
        raise ProjectError('Choose whether to remove the project data.')

    paths = body.get('paths')
    if remove_data and (
        not isinstance(paths, dict)
        or set(paths) != set(ids)
        or any(not isinstance(path, str) for path in paths.values())
    ):
        msg = 'Confirm the listed directory for each project.'
        raise ProjectError(msg)

    return ids, remove_data, paths


def _apply_roi_update(project, before, after, changes, ids):
    required = ('slot', 'deviceId', 'bounds', 'exposureUs')
    object_fields(changes, (*required, *OUTPUT_FIELDS), required)

    target = None
    for camera in project['cameras']:
        if (
            camera.slot == changes['slot']
            and camera.device_id == changes['deviceId']
        ):
            target = camera
            break
    if target is None:
        raise ProjectError('The camera assignment changed.', 409)

    profile = ids['cameraProfiles'][target.profile_id]
    mode = project['acquisition']['mode']
    exposure = camera_exposure(
        changes['exposureUs'],
        f'{target.slot} exposure',
        exposure_profile(profile, mode),
    )
    output = saved_camera_output({**before[target.slot], **changes})
    check_camera_output(target.slot, output, profile)

    # Keep the profile used to validate this choice available when
    # exporting or reopening without the shared library.
    saved = project['setupRecords']
    profiles = saved.setdefault('cameraProfiles', [])
    snapshot = dict(profile)
    snapshot.pop('archived', None)
    profiles[:] = [
        row for row in profiles if row['id'] != target.profile_id
    ]
    profiles.append(snapshot)

    after[target.slot] = {
        **target.as_record(),
        **output,
        'roi': camera_roi(changes['bounds'], target.slot),
        'exposureUs': exposure,
    }


def _sync_camera_files(project, previous, ids):
    after = {}
    mode = project['acquisition']['mode']
    for camera in project['cameras']:
        if camera.device_id in previous:
            after[camera.slot] = {
                **previous[camera.device_id],
                **camera.as_record(),
            }
        else:
            profile = ids['cameraProfiles'][camera.profile_id]
            after[camera.slot] = new_camera_file(
                camera.as_record(),
                profile,
                mode,
            )

    return after


class ProjectStore:
    def __init__(
        self,
        root,
        library,
        inventory=None,
        *,
        user_state,
        demo: bool = False,
    ) -> None:
        self.state = user_state
        self.state_root = self.state.root
        self.library = library
        self.inventory = inventory
        self.demo = demo

        self.root = outside_state(root, self.state_root)
        self.lock = self.state.project_registry_lock()

    def _registered_folder(self, identifier, entry):
        folder = outside_state(entry['path'], self.state_root)
        record = read_record(contained_path(folder, 'project.json'))

        if not isinstance(record, dict) or record.get('id') != identifier:
            raise ProjectError('The registered project is unavailable.', 404)

        return folder

    def _folder(self, identifier):
        if valid_folder_id(identifier):
            entry = self._saved_locations().get(identifier)
            if entry:
                return self._registered_folder(identifier, entry)

        msg = 'Unknown project or unavailable project folder.'
        raise ProjectError(msg, 404)

    def _saved_locations(self):
        locations = self.state.project_locations()
        if not isinstance(locations, dict):
            raise ProjectError('Invalid saved project locations.', 409)

        for identifier, entry in locations.items():
            if (
                not valid_folder_id(identifier)
                or not isinstance(entry, dict)
                or not isinstance(entry.get('name'), str)
                or not isinstance(entry.get('path'), str)
                or not Path(entry['path']).is_absolute()
            ):
                raise ProjectError('Invalid saved project locations.', 409)

        return locations

    @staticmethod
    def _check_name(locations, identifier, name):
        folded = name.casefold()
        for key, entry in locations.items():
            if key != identifier and entry['name'].casefold() == folded:
                msg = f'A project named "{name}" is already registered.'
                raise ProjectError(msg, 409)

    def registered_projects(self) -> list[dict]:
        with self.lock:
            rows = [
                {
                    'id': identifier,
                    'name': entry['name'],
                    'path': entry['path'],
                }
                for identifier, entry in self._saved_locations().items()
            ]

        return sorted(rows, key=lambda row: row['name'].casefold())

    def _delete_directory(self, identifier, entry, locations):
        path = Path(entry['path'])
        folder = outside_state(path, self.state_root)
        if folder.parts != path.parts or os.path.ismount(folder):
            msg = 'Cannot delete a redirected or mounted project.'
            raise ProjectError(msg)

        protected = [
            self.root,
            self.state_root,
            self.library.state.root,
            Path.home().resolve(),
        ]
        protected.extend(
            Path(other['path'])
            for key, other in locations.items()
            if key != identifier
        )
        if any(other.is_relative_to(folder) for other in protected):
            msg = (
                'The directory contains a protected location '
                'or another project.'
            )
            raise ProjectError(msg)

        manifest = contained_path(folder, 'project.json')
        with manifest.open('rb') as source:
            original = source.read(MAX_RECORD_BYTES + 1)
        project = decode_record(original, manifest.name)
        check_project_manifest(project, identifier)

        # Keep the identity record available for a retry after a locked file.
        for child in folder.iterdir():
            if child == manifest:
                continue
            if child.is_symlink() or not child.is_dir():
                child.unlink()
            elif child.resolve() != child:
                # Remove a Windows junction without entering its target.
                child.rmdir()
            else:
                shutil.rmtree(child)

        manifest.unlink()
        try:
            folder.rmdir()
        except OSError:
            with manifest.open('xb') as target:
                target.write(original)
            raise

    def remove(self, body: dict, busy_projects) -> dict:
        ids, remove_data, paths = _validate_remove_request(body)
        removed = []
        errors = []

        with self.lock:
            locations = self._saved_locations()
            selected = list(dict.fromkeys(ids))
            if remove_data:
                # Delete selected children first, preserving any that fail.
                selected.sort(key=lambda key: len(paths[key]), reverse=True)

            for identifier in selected:
                entry = locations.get(identifier)
                folder_deleted = False
                try:
                    if entry is None:
                        msg = 'This project is no longer registered.'
                        raise ProjectError(msg)
                    if identifier in busy_projects:
                        msg = (
                            'Finish the capture, frame review '
                            'or cleanup first.'
                        )
                        raise ProjectError(msg)
                    if remove_data and entry['path'] != paths[identifier]:
                        msg = (
                            'The registered directory changed. '
                            'Reopen Remove Projects.'
                        )
                        raise ProjectError(msg)

                    capture_lock = project_capture_lock(entry['path'])
                    with reserve_capture_project(capture_lock):
                        if remove_data:
                            self._delete_directory(
                                identifier,
                                entry,
                                locations,
                            )
                            folder_deleted = True

                        remaining = locations.copy()
                        del remaining[identifier]
                        self.state.save_project_locations(remaining)
                except (OSError, ProjectError) as error:
                    message = str(error)
                    if folder_deleted:
                        message = (
                            'The folder was deleted, but the project is still '
                            'registered. To retry, select this project alone '
                            f'and uncheck Remove data.\n{error}'
                        )
                    errors.append({
                        'id': identifier,
                        'path': entry['path'] if entry else '',
                        'message': message,
                    })
                else:
                    locations = remaining
                    removed.append(identifier)

        return {'removed': removed, 'errors': errors}

    def list_projects(self) -> dict:
        projects = []
        with self.lock:
            for identifier, entry in self._saved_locations().items():
                try:
                    folder = self._registered_folder(identifier, entry)
                except (OSError, ProjectError):
                    continue
                projects.append({
                    'id': identifier,
                    'name': entry['name'],
                    'projectPath': str(folder),
                })

        projects.sort(key=lambda entry: entry['name'].casefold())
        initial = projects[0]['id'] if projects else None

        return {
            'projects': projects,
            'defaultId': initial,
            'root': {**ROOT, 'path': str(self.root)},
            'demo': self.demo,
        }

    def _project_data(self, identifier, folder):
        manifest = contained_path(folder, 'project.json')
        if not manifest.is_file():
            msg = 'The project directory must contain a project.json file.'
            raise ProjectError(msg, 409)

        project = read_record(manifest)
        try:
            check_project_manifest(project, identifier)
            stored = project_catalog(project)
            ids = catalog_index(stored)

            acquisition_settings(project['acquisition'])
            if 'preferences' in project:
                project['preferences'] = preferences_settings(
                    project['preferences'],
                )
            if 'calibration' in project:
                project['calibration'] = calibration_settings(
                    project['calibration'],
                )
            project['synchronizer'] = read_synchronizer_assignment(
                project['synchronizer'],
                ids,
            )
            project['cameras'] = read_camera_assignments(
                project['cameras'],
                ids,
            )
        except (
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            IndexError,
        ) as error:
            msg = f'Invalid project.json: {error}'
            raise ProjectError(msg, 409) from error

        return project, stored

    def _records(self, identifier, folder, *, inventory=None):
        try:
            project, stored = self._project_data(identifier, folder)
        except ProjectError as error:
            if identifier is not None:
                raise
            msg = (
                'The selected directory does not appear to be an '
                f'OpenCapture project.\n{folder}\n{error}'
            )
            raise ProjectError(msg, error.status) from error

        library = self.library.read()
        if inventory is None:
            inventory = self._discover_inventory()

        catalog, issues = workspace_catalog(
            stored,
            project,
            library,
            inventory,
        )
        laser_id = project['synchronizer'].laser_profile_id
        assigned_laser = next(
            (row for row in catalog['laserProfiles'] if row['id'] == laser_id),
            None,
        )
        workspace = {
            'project': project,
            'assignedLaser': assigned_laser,
            'cameraFiles': camera_files(folder, project['cameras']),
            'opensync': catalog,
            'profileRevision': library['revision'],
            'projectPath': str(folder),
            'demo': self.demo,
            'inventoryIssues': issues,
        }

        return workspace, catalog_index(catalog)

    def _discover_inventory(self, *, refresh=False):
        if self.inventory is None:
            return self._cached_inventory()

        return self.inventory.snapshot(refresh=refresh)

    def _cached_inventory(self):
        # snapshot() starts discovery when the cache is empty.
        if self.inventory is not None and self.inventory.latest is not None:
            return self.inventory.latest

        return {'devices': [], 'cameraDevices': [], 'issues': []}

    @contextmanager
    def read_acquisition_context(
        self,
        project_id: str,
    ) -> Iterator[tuple[Path, dict, dict]]:
        with self.lock:
            folder = self._folder(project_id)
            project, _ = self._project_data(project_id, folder)
            library = self.library.read()
            yield folder, project, library

    def load(self, identifier: str, *, discover: bool = False) -> dict:
        with self.lock:
            folder = self._folder(identifier)
            inventory = None if discover else self._cached_inventory()
            workspace, _ = self._records(
                identifier,
                folder,
                inventory=inventory,
            )

        return workspace_record(workspace)

    def parent(self, value: str) -> Path:
        suggested = isinstance(value, str) and (
            not value or Path(value) == self.root
        )
        if suggested and not self.root.exists():
            return outside_state(self.root, self.state_root)

        folder = project_parent(self.root, value)
        return outside_state(folder, self.state_root)

    def open_directory(self, value: str) -> dict:
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise ProjectError('Select an OpenCapture project directory.')

        requested = host_directory(self.root, value)
        folder = outside_state(requested, self.state_root)

        with self.lock:
            workspace, _ = self._records(None, folder)
            identifier = workspace['project']['id']
            name = workspace['project']['name']
            locations = self._saved_locations()
            self._check_name(locations, identifier, name)

            entry = {'name': name, 'path': str(folder)}
            if entry != locations.get(identifier):
                locations[identifier] = entry
                self.state.save_project_locations(locations)

        return workspace_record(workspace)

    def data_path(self, identifier: str, relative: str) -> Path:
        parts = relative.split('/')
        if parts[0] not in DATA_FOLDERS:
            raise ProjectError('Choose a project image or calibration folder.')

        with self.lock:
            path = self._folder(identifier)
            for part in parts:
                path = safe_child(path, part)

            return path

    def files(self, identifier: str, relative: str) -> list[dict]:
        folder = self.data_path(identifier, relative)
        if not folder.exists() and relative in DATA_FOLDERS:
            return []

        if not folder.is_dir():
            raise ProjectError('Unknown project folder.', 404)

        entries = []
        for child in folder.iterdir():
            try:
                path = safe_child(folder, child.name)
            except ProjectError:
                continue

            is_tiff = path.is_file() and path.suffix.lower() in (
                '.tiff',
                '.tif',
            )
            if path.is_dir() or is_tiff:
                entries.append({
                    'name': child.name,
                    'directory': path.is_dir(),
                })

        return sorted(
            entries,
            key=lambda item: (not item['directory'], item['name'].casefold()),
        )

    @contextmanager
    def capture_project(self, identifier: str, revision: int):
        with self.lock:
            folder = self._folder(identifier)
            project, _ = self._project_data(identifier, folder)

            if type(revision) is not int or revision != project['revision']:
                msg = 'Project changed. Reload before starting capture.'
                raise ProjectError(msg, 409)

            safe_child(folder, 'images').mkdir(exist_ok=True)
            yield folder

    def _publish(self, stage, destination, identifier):
        locations = self._saved_locations()
        entry = {'name': destination.name, 'path': str(destination)}
        self.state.save_project_locations({**locations, identifier: entry})

        try:
            stage.rename(destination)
        except OSError:
            self.state.save_project_locations(locations)
            raise

    def _create(self, identifier, settings, destination):
        project = {
            'schemaVersion': 1,
            'setupVersion': 2,
            'id': identifier,
            'revision': 1,
            'projectType': 'Planar',
            'imageLayout': 'Single folder',
            'timeZone': 'America/Chicago',
            'experimentId': '',
            'operator': '',
            'notes': '',
            'acquisition': ACQUISITION_DEFAULTS.copy(),
            'preferences': PREFERENCES_DEFAULTS.copy(),
            'calibration': CALIBRATION_DEFAULTS.copy(),
            'setupRecords': {},
            'cameras': [],
            'synchronizer': SynchronizerAssignment().as_record(),
            **settings,
        }
        self.library.read()

        with tempfile.TemporaryDirectory(
            dir=destination.parent,
            prefix='.create-',
        ) as staging:
            stage = Path(staging)
            (stage / 'images').mkdir()
            (stage / 'calibration').mkdir()
            write_record(stage / 'project.json', project)
            self._publish(stage, destination, identifier)

        return self.load(identifier, discover=True)

    def _creation_fingerprint(self, changes, parent):
        parent_key = (
            parent.relative_to(self.root).as_posix()
            if parent.is_relative_to(self.root)
            else os.path.normcase(str(parent))
        )
        intent = (
            changes
            if parent == self.root
            else {**changes, 'parent': parent_key}
        )
        encoded = json.dumps(
            intent,
            sort_keys=True,
            separators=(',', ':'),
        ).encode('utf-8')
        return hashlib.sha256(encoded).hexdigest()

    def create(self, body: dict) -> tuple[dict, bool]:
        allowed = (*SETTINGS, 'rootId', 'creationId', 'parent')
        object_fields(body, allowed, ('name',))
        if body.get('rootId', ROOT['id']) != ROOT['id']:
            raise ProjectError("Choose the capture host's project root.")

        changes = settings_changes(
            {key: body[key] for key in SETTINGS if key in body},
        )
        token = (
            body['creationId'] if 'creationId' in body else str(uuid.uuid4())
        )
        if not isinstance(token, str) or not CREATION_UUID.fullmatch(token):
            msg = 'The project creation ID must be a canonical UUID.'
            raise ProjectError(msg)

        identifier = 'p-' + token.replace('-', '')
        parent = self.parent(body.get('parent', ''))
        fingerprint = self._creation_fingerprint(changes, parent)

        with self.lock:
            locations = self._saved_locations()
            self._check_name(locations, identifier, changes['name'])
            if identifier in locations:
                try:
                    workspace = self.load(identifier, discover=True)
                except ProjectError as error:
                    if error.status != 404:
                        raise
                    msg = (
                        'This draft already created a project '
                        'that is unavailable.'
                    )
                    raise ProjectError(msg, 409) from error

                saved_print = workspace['project'].get('creationFingerprint')
                if saved_print != fingerprint:
                    name = workspace['project']['name']
                    msg = (
                        f'This draft already created the project {name!r} '
                        'with different settings. Restore the original values '
                        'and retry, or cancel and open it from '
                        'Projects → Load Project.'
                    )
                    raise ProjectError(msg, 409)

                return workspace, False

            # Store the request fingerprint so a retry can recognize its draft.
            destination = safe_child(parent, changes['name'])
            if destination.exists():
                msg = (
                    'A folder with this project name already exists '
                    'in the selected parent.'
                )
                raise ProjectError(msg, 409)

            if parent == self.root:
                parent.mkdir(parents=True, exist_ok=True)

            settings = {**changes, 'creationFingerprint': fingerprint}
            workspace = self._create(
                identifier,
                settings,
                destination=destination,
            )

            return workspace, True

    def _apply_settings_update(self, identifier, project, changes):
        settings = settings_changes(changes)
        if 'imageLayout' in settings:
            msg = 'Image layout can only be set when creating a project.'
            raise ProjectError(msg)

        rename = None
        if 'name' in settings:
            locations = self._saved_locations()
            self._check_name(locations, identifier, settings['name'])
            rename = (locations, settings['name'])

        project.update(settings)
        return rename

    def update(self, identifier: str, section: str, body: dict) -> dict:
        if section not in _UPDATE_SECTIONS:
            raise ProjectError('Unknown project operation.', 404)

        fields = ('revision', section, 'profileRevision')
        if section in ('cameras', 'synchronizer'):
            fields += ('selectedIdentities',)

        required = (
            ('revision', section, 'profileRevision')
            if section in _PROFILE_SECTIONS
            else ('revision', section)
        )
        object_fields(body, fields, required)
        if type(body['revision']) is not int or body['revision'] < 1:
            raise ProjectError('A valid project revision is required.')

        # The selected directory can also be opened by an instance with a
        # different capture root.
        with self.lock:
            folder = self._folder(identifier)
            inventory = (
                self._cached_inventory()
                if section in _CACHED_INVENTORY_SECTIONS
                else None
            )

            workspace, ids = self._records(
                identifier,
                folder,
                inventory=inventory,
            )
            project = workspace['project']
            if body['revision'] != project['revision']:
                msg = (
                    'Another save changed this project. '
                    'Reopen it to load the latest revision.'
                )
                raise ProjectError(msg, 409)

            if section in _PROFILE_SECTIONS:
                current = workspace['profileRevision']
                revision = body['profileRevision']
                if type(revision) is not int or revision != current:
                    msg = (
                        'The profile library changed. '
                        'Reopen the window to load the latest profiles.'
                    )
                    raise ProjectError(msg, 409)

            before = workspace['cameraFiles']
            after = before.copy()
            changes = body[section]
            rename = None

            if section == 'settings':
                rename = self._apply_settings_update(
                    identifier,
                    project,
                    changes,
                )
            elif section == 'acquisition':
                profile_id = project['synchronizer'].profile_id
                profile = ids['profiles'].get(profile_id)
                acquisition = acquisition_settings(changes, profile)
                project['acquisition'] = {**acquisition, 'sendLive': False}
            elif section == 'preferences':
                object_fields(changes, PREFERENCES_DEFAULTS)
                merged = {
                    **project.get('preferences', PREFERENCES_DEFAULTS),
                    **changes,
                }
                project['preferences'] = preferences_settings(merged)
            elif section == 'calibration':
                object_fields(changes, CALIBRATION_DEFAULTS)
                merged = {
                    **project.get('calibration', CALIBRATION_DEFAULTS),
                    **changes,
                }
                project['calibration'] = calibration_settings(merged)
            elif section == 'roi':
                _apply_roi_update(project, before, after, changes, ids)
            else:
                previous = {}
                if section == 'cameras':
                    previous = {
                        camera.device_id: before[camera.slot]
                        for camera in project['cameras']
                    }

                self._update_assignment(
                    identifier,
                    folder,
                    section,
                    workspace,
                    ids,
                    body,
                )
                if section == 'cameras':
                    after = _sync_camera_files(project, previous, ids)

            project['revision'] += 1
            path = contained_path(folder, 'project.json')
            with ExitStack() as rollback:
                if after != before:
                    write_camera_files(folder, before, after, rollback)

                if rename is not None:
                    locations, new_name = rename
                    entry = {'name': new_name, 'path': str(folder)}
                    if locations[identifier] != entry:
                        updated = {**locations, identifier: entry}
                        self.state.save_project_locations(updated)
                        rollback.callback(
                            self.state.save_project_locations,
                            locations,
                        )

                write_record(path, project_record(project))
                rollback.pop_all()

            saved, _ = self._records(identifier, folder, inventory=inventory)

            return workspace_record(saved)

    def _verify_new_selections(
        self,
        identifier,
        folder,
        category,
        workspace,
        ids,
        selected,
        new_selections,
    ):
        inventory = self._discover_inventory(refresh=True)
        fresh, fresh_ids = self._records(
            identifier,
            folder,
            inventory=inventory,
        )

        if fresh['profileRevision'] != workspace['profileRevision']:
            msg = (
                'The profile library changed during discovery. '
                'Reopen the assignment.'
            )
            raise ProjectError(msg, 409)

        ids[category] = fresh_ids[category]
        for key in new_selections:
            device = ids[category].get(key)
            if device is None or not device['connected']:
                msg = (
                    'Refresh and select a connected device '
                    'before making a new assignment.'
                )
                raise ProjectError(msg, 409)

            if selected[key] != list(device_identity(category, device)):
                msg = (
                    f'Device {key!r} changed during discovery. '
                    'Reopen the assignment and select the device again.'
                )
                raise ProjectError(msg, 409)

    def _update_assignment(
        self,
        identifier,
        folder,
        section,
        workspace,
        ids,
        body,
    ):
        project = workspace['project']
        changes = body[section]

        category = 'devices' if section == 'synchronizer' else 'cameraDevices'
        current_devices = device_ids(project)[category]
        selected = body.get('selectedIdentities', {})

        if not isinstance(selected, dict):
            raise ProjectError('Selected device identities must be an object.')

        new_selections = selected.keys() - current_devices
        if new_selections:
            self._verify_new_selections(
                identifier,
                folder,
                category,
                workspace,
                ids,
                selected,
                new_selections,
            )

        if section == 'synchronizer':
            changes = self._synchronizer_changes(project, changes, ids)
            profile_kind = 'profiles'
            assigned = changes.registrations
            previous = project['synchronizer'].registrations
        else:
            changes = read_camera_assignments(changes, ids)
            profile_kind = 'cameraProfiles'
            assigned = changes
            previous = project['cameras']

        requested = {row.device_id for row in assigned}
        if requested - current_devices - new_selections:
            msg = 'Refresh and select each newly assigned device.'
            raise ProjectError(msg, 409)

        retained = {(row.device_id, row.profile_id) for row in previous}
        archived = {
            profile['id']
            for profile in workspace['opensync'][profile_kind]
            if profile.get('archived')
        }
        for row in assigned:
            assignment = (row.device_id, row.profile_id)
            if row.profile_id in archived and assignment not in retained:
                msg = 'Choose a current shared profile for a new assignment.'
                raise ProjectError(msg)

        if (
            section == 'cameras'
            and not self.demo
            and self.inventory is not None
        ):
            for row in assigned:
                if (row.device_id, row.profile_id) in retained:
                    continue

                device = ids['cameraDevices'][row.device_id]
                profile = ids['cameraProfiles'][row.profile_id]
                self.inventory.verify_camera_profile(
                    row.slot,
                    device,
                    profile,
                )

        project[section] = changes
        remember_assignment(project, section, ids)

    def _synchronizer_changes(self, project, changes, ids):
        registration_only = isinstance(changes, dict) and changes.keys() == {
            'deviceId',
            'registrations',
        }

        if registration_only:
            current = project['synchronizer']
            requested = changes['deviceId']
            if requested is not None and requested != current.device_id:
                msg = 'Select a synchronizer with a complete assignment.'
                raise ProjectError(msg)

            changes = {**current.as_record(), **changes}

            # Membership edits keep the profiles saved with the channel plan.
            for category in ('profiles', 'laserProfiles'):
                for profile in project['setupRecords'].get(category, []):
                    ids[category][profile['id']] = profile

        return read_synchronizer_assignment(changes, ids)
