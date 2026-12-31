import csv
import os
import uuid
from collections.abc import Callable
from pathlib import Path

from filelock import Timeout
from flask import (
    Flask,
    current_app,
    jsonify,
    render_template,
    request,
    send_file,
    url_for,
)
from PIL import Image
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from .acquisition.api import acquisition_routes, frame_index, indexed_frame
from .adapters.discovery import DeviceInventory
from .adapters.registry import AdapterRegistry
from .calibration.api import calibration_routes
from .calibration.hardware import hardware_rig_factory
from .calibration.service import CalibrationService
from .host import capture_host_lock, capture_lock_path
from .preview import (
    autoscale_flag,
    encode_preview_png,
    resolve_preview_bits,
)
from .profiles.library import ProfileLibrary
from .projects.folder_picker import DesktopPicker
from .projects.folders import (
    app_data_root,
    default_project_root,
    outside_state,
)
from .projects.store import MAX_RECORD_BYTES, ProjectStore
from .user_state import UserState
from .validation import ACQUISITION_DEFAULTS, ProjectError, object_fields


__all__ = [
    'BROWSER_TYPES',
    'create_app',
    'has_frame_index',
    'project_payload',
]

BROWSER_TYPES = {
    '.js': 'text/javascript',
    '.mjs': 'text/javascript',
    '.css': 'text/css',
    '.html': 'text/html',
    '.svg': 'image/svg+xml',
}


def project_payload() -> object:
    limit = request.max_content_length
    is_streamed_json = (
        request.is_json
        and request.content_length is None
        and limit is not None
    )
    if is_streamed_json:
        # Werkzeug stops reading at its limit. Probe one extra byte to tell an
        # exact fit from a truncated stream, then parse the cached body.
        request.max_content_length = limit + 1
        if len(request.get_data()) > limit:
            raise RequestEntityTooLarge()

    return request.get_json()


def has_frame_index(directory: Path) -> bool:
    if not (directory / 'frames.csv').is_file():
        return False

    try:
        with frame_index(directory) as rows:
            fields = rows.fieldnames or ()
    except (csv.Error, UnicodeDecodeError):
        return False

    return {'path', 'camera_slot', 'acquisition_order'}.issubset(fields)


def _send_tiff_stream(stream, filename):
    try:
        info = os.fstat(stream.fileno())
        response = send_file(
            stream,
            download_name=filename,
            as_attachment=True,
            last_modified=info.st_mtime,
            etag=f'{info.st_ino}-{info.st_mtime_ns}-{info.st_size}',
            conditional=False,
        )
        response.content_length = info.st_size

        return response.make_conditional(
            request,
            accept_ranges=True,
            complete_length=info.st_size,
        )
    except BaseException:
        stream.close()
        raise


def _set_response_headers(response):
    if request.path.startswith('/api/'):
        response.cache_control.no_store = True
    elif request.endpoint == 'static' and response.status_code in (200, 206):
        # Windows file associations can otherwise serve ES modules as
        # text/plain.
        media_type = BROWSER_TYPES.get(Path(request.path).suffix.lower())
        if media_type:
            response.mimetype = media_type

    return response


def _handle_project_error(error):
    return jsonify(error=str(error)), error.status


def _handle_busy_project(_error):
    return jsonify(error='Project storage is busy. Try again.'), 503


def _handle_storage_error(error):
    current_app.logger.error(
        'Capture-host project storage error',
        exc_info=error,
    )
    msg = (
        'The capture host could not access project storage. '
        'Check folder permissions and disk space.'
    )

    return jsonify(error=msg), 500


def _handle_http_error(error):
    if not request.path.startswith('/api/'):
        return error

    response = error.get_response()
    response.data = current_app.json.dumps({'error': error.description})
    response.content_type = 'application/json'

    return response


class _WorkspaceAPI:
    def __init__(
        self,
        *,
        projects,
        profiles,
        picker,
        inventory,
        registry,
        capture_lock,
        busy_projects,
    ):
        self.projects = projects
        self.profiles = profiles
        self.picker = picker
        self.inventory = inventory
        self.registry = registry
        self.capture_lock = capture_lock
        self.busy_projects = busy_projects

    def workspace(self):
        return render_template(
            'index.html',
            acquisition_defaults=ACQUISITION_DEFAULTS,
        )

    def list_projects(self):
        return jsonify(self.projects.list_projects())

    def registered_projects(self):
        return jsonify(projects=self.projects.registered_projects())

    def remove_projects(self):
        body = project_payload()
        reservation = capture_host_lock(self.capture_lock)
        try:
            reservation.acquire()
        except Timeout as error:
            msg = 'Finish the active capture or camera utility first.'
            raise ProjectError(msg, 409) from error

        try:
            return jsonify(self.projects.remove(body, self.busy_projects()))
        finally:
            reservation.release()

    def create_project(self):
        body = project_payload()
        workspace, created = self.projects.create(body)
        status = 201 if created else 200

        return jsonify(workspace), status

    def open_project_directory(self):
        body = project_payload()
        object_fields(body, ('path',), ('path',))

        return jsonify(self.projects.open_directory(body['path']))

    def load_project(self, identifier):
        return jsonify(self.projects.load(identifier))

    def project_devices(self, identifier):
        if self.inventory is not None:
            self.inventory.snapshot(refresh=True)

        return jsonify(self.projects.load(identifier))

    def update_project(self, identifier, section):
        body = project_payload()
        workspace = self.projects.update(identifier, section, body)

        return jsonify(workspace)

    def open_folder_picker(self):
        body = project_payload()
        object_fields(body, ('id', 'purpose'))

        purpose = body.get('purpose', 'parent')
        if purpose not in ('parent', 'load', 'adapter'):
            raise ProjectError('Unknown desktop picker action.')

        token = body.get('id', str(uuid.uuid4()))
        try:
            if not isinstance(token, str) or str(uuid.UUID(token)) != token:
                raise ValueError
        except ValueError as error:
            raise ProjectError('Invalid desktop picker ID.') from error

        try:
            home = Path.home()
            if not home.is_absolute() or not home.is_dir():
                msg = "The capture host user's home directory is unavailable."
                raise OSError(msg)
            
            picker_id = self.picker.start(home, token, purpose)
        except (OSError, RuntimeError) as error:
            current_app.logger.warning(
                'Cannot open the capture-host picker: %s',
                error,
            )
            msg = 'The desktop picker is unavailable on the capture host.'
            raise ProjectError(msg, 503) from error

        return jsonify(id=picker_id)

    def desktop_folder_result(self, token):
        if request.method == 'DELETE':
            self.picker.cancel(token)
            return '', 204

        try:
            result = self.picker.result(token)
        except ProjectError:
            raise
        except (OSError, ValueError) as error:
            msg = 'The desktop picker is unavailable on the capture host.'
            raise ProjectError(msg, 503) from error

        purpose = result.pop('purpose', None)
        if purpose == 'parent' and result.get('path'):
            result['path'] = str(self.projects.parent(result['path']))

        return jsonify(result)

    def list_profiles(self):
        return jsonify(self.profiles.read())

    def change_profile(self, category, identifier):
        body = project_payload()
        delete = request.method == 'DELETE'
        library = self.profiles.change(category, identifier, body, delete)
        
        return jsonify(library)

    def adapters(self):
        if self.inventory is None:
            return jsonify(
                devices=[],
                cameraDevices=[],
                issues=[],
                producers=[],
            )

        refresh = request.args.get('refresh') == '1'
        return jsonify(self.inventory.snapshot(refresh=refresh))

    def list_managed_adapters(self):
        return jsonify(self.registry.catalog())

    def save_managed_adapter(self, identifier):
        body = project_payload()
        required = ('name', 'revision')
        object_fields(body, (*required, 'fileSelection'), required)

        token = body.get('fileSelection')
        source = (
            self.picker.selected_file(token) if token is not None else None
        )
        result = self.registry.save(
            identifier,
            body['name'],
            body['revision'],
            source,
        )

        if token is not None:
            self.picker.cancel(token)

        return jsonify(result)

    def list_files(self, identifier):
        path = request.args.get('path', '')
        entries = self.projects.files(identifier, path)
        run, separator, subfolder = (path + '/').partition('/images/')

        if not separator or not run.startswith('images/'):
            return jsonify(entries=entries)

        directory = self.projects.data_path(identifier, run)
        if not has_frame_index(directory):
            return jsonify(entries=entries)

        folders = [entry for entry in entries if entry['directory']]
        images = []
        parent = 'images/' + subfolder

        with frame_index(directory) as rows:
            for row in rows:
                relative = row.get('path') or ''
                prefix, _, name = relative.rpartition('/')
                if prefix + '/' != parent or not row.get('acquisition_order'):
                    continue

                view = url_for(
                    'download_file',
                    identifier=identifier,
                    folder=run,
                    camera=row['camera_slot'],
                    order=row['acquisition_order'],
                    view=1,
                )
                images.append({'name': name, 'directory': False, 'view': view})

        images.sort(key=lambda entry: entry['name'].casefold())

        return jsonify(entries=folders + images)

    def _resolve_image_request(self, identifier, relative, folder):
        if folder is not None:
            directory = self.projects.data_path(identifier, folder)
            slot = request.args.get('camera')
            order = request.args.get('order')
            path, row = indexed_frame(directory, slot=slot, order=order)
            slot = row['camera_slot']
            order = row['acquisition_order']
            selection = {'folder': folder, 'camera': slot, 'order': order}
            return path, slot, selection, directory

        path = self.projects.data_path(identifier, relative)
        if not path.is_file() or path.suffix.lower() not in ('.tif', '.tiff'):
            raise ProjectError('Unknown project image.', 404)

        slot = None
        selection = {'path': relative}
        if relative.startswith('images/'):
            root = self.projects.data_path(identifier, 'images')
            canonical = path.resolve().relative_to(root).as_posix()
            run, separator, name = canonical.rpartition('/images/')
            run_directory = root / run
            if separator and has_frame_index(run_directory):
                # The index publishes a TIFF once its write has closed.
                _, row = indexed_frame(
                    run_directory,
                    relative='images/' + name,
                )
                slot = row['camera_slot']
                selection = {
                    'folder': 'images/' + run,
                    'camera': slot,
                    'order': row['acquisition_order'],
                }

        return path, slot, selection, None

    def _open_image_stream(self, path, directory, slot, order):
        if directory is None:
            return path, path.open('rb')

        try:
            return path, path.open('rb')
        except FileNotFoundError:
            # Confirmation may have replaced the provisional name between
            # reading its index row and opening the file.
            path, _ = indexed_frame(directory, slot=slot, order=order)
            
            return path, path.open('rb')

    def download_file(self, identifier):
        relative = request.args.get('path', '')
        folder = request.args.get('folder')
        view = request.args.get('view') == '1'
        autoscale = autoscale_flag(request.args)

        path, slot, selection, directory = self._resolve_image_request(
            identifier,
            relative,
            folder,
        )
        if view:
            return render_template(
                'image.html',
                filename=path.name,
                selection=selection,
                autoscale=autoscale,
            )

        path, stream = self._open_image_stream(
            path,
            directory,
            slot,
            selection.get('order'),
        )
        if request.args.get('preview') == '1':
            with stream, Image.open(stream) as image:
                bits = resolve_preview_bits(
                    image,
                    self.projects,
                    identifier,
                    slot=slot,
                    relative_path=relative or path.name,
                )
                encoded = encode_preview_png(
                    image,
                    sensor_bits=bits,
                    autoscale=autoscale,
                    max_size=(1280, 960),
                )

            return send_file(encoded, mimetype='image/png')

        return _send_tiff_stream(stream, path.name)


def _register_workspace_routes(app, handlers):
    routes = (
        ('/', handlers.workspace, ['GET']),
        ('/api/projects', handlers.list_projects, ['GET']),
        ('/api/projects', handlers.create_project, ['POST']),
        (
            '/api/projects/registry/entries',
            handlers.registered_projects,
            ['GET'],
        ),
        ('/api/projects/remove', handlers.remove_projects, ['POST']),
        ('/api/projects/open', handlers.open_project_directory, ['POST']),
        ('/api/projects/<identifier>', handlers.load_project, ['GET']),
        (
            '/api/projects/<identifier>/devices',
            handlers.project_devices,
            ['GET'],
        ),
        (
            '/api/projects/<identifier>/<section>',
            handlers.update_project,
            ['PUT'],
        ),
        (
            '/api/projects/<identifier>/files',
            handlers.list_files,
            ['GET'],
        ),
        (
            '/api/projects/<identifier>/file',
            handlers.download_file,
            ['GET'],
        ),
        ('/api/folders/pick', handlers.open_folder_picker, ['POST']),
        (
            '/api/folders/pick/<token>',
            handlers.desktop_folder_result,
            ['GET', 'DELETE'],
        ),
        ('/api/profiles', handlers.list_profiles, ['GET']),
        (
            '/api/profiles/<category>/<identifier>',
            handlers.change_profile,
            ['PUT', 'DELETE'],
        ),
        ('/api/adapters', handlers.adapters, ['GET']),
        ('/api/adapters/library', handlers.list_managed_adapters, ['GET']),
        (
            '/api/adapters/library/<identifier>',
            handlers.save_managed_adapter,
            ['PUT'],
        ),
    )
    for rule, view_func, methods in routes:
        app.add_url_rule(rule, view_func=view_func, methods=methods)


def create_app(
    root: str | Path | None = None,
    *,
    capture_rig: Callable | None = None,
    capture_devices: Callable | None = None,
    inventory: DeviceInventory | None = None,
    user_state: UserState | None = None,
) -> Flask:
    """
    Create and configure the local Flask workspace application.

    Wires project storage, equipment profile management, hardware adapter
    discovery, calibration endpoints, finite acquisition routes, and local
    error and header handling into one Flask instance suitable for
    ``opencapture serve``.

    Environment overrides ``OPENCAPTURE_PROJECT_ROOT``,
    ``OPENCAPTURE_PROFILE_ROOT``, and ``OPENCAPTURE_HOST_LOCK`` are applied
    when present.

    Parameters
    ----------
    root : str or Path or None, optional
        Default directory for new project folders. Falls back to
        ``OPENCAPTURE_PROJECT_ROOT`` and then ``~/PIV Experiments``.
    capture_rig : callable or None, optional
        Calibration capture rig factory. Defaults to host hardware
        calibration.
    capture_devices : callable or None, optional
        Acquisition ``CaptureDevices`` factory. Defaults to
        ``HardwareDevices``.
    inventory : DeviceInventory or None, optional
        Hardware discovery inventory. Created for ``user_state`` when omitted.
    user_state : UserState or None, optional
        Verified local app-data state manager. Created under
        ``~/.opencapture`` when omitted.

    Returns
    -------
    flask.Flask
        Configured local Flask application restricted to loopback hosts.

    Raises
    ------
    ProjectError
        If ``root`` or ``OPENCAPTURE_PROFILE_ROOT`` overlaps the managed
        app-data directory, or if ``user_state.verify()`` reports integrity
        errors.
    """
    app = Flask(__name__)
    app.config.update(
        MAX_CONTENT_LENGTH=MAX_RECORD_BYTES,
        TRUSTED_HOSTS=['localhost', '127.0.0.1', '[::1]'],
    )

    if user_state is not None:
        home_state = user_state.root
    else:
        home_state = app_data_root()

    default_root = default_project_root(home_state)
    requested_root = (
        root
        or os.environ.get('OPENCAPTURE_PROJECT_ROOT')
        or default_root
    )
    project_root = outside_state(requested_root, home_state)
    lock_path = capture_lock_path(None, home_state)

    profile_env = os.environ.get('OPENCAPTURE_PROFILE_ROOT')
    resolved_profiles = (
        Path(profile_env).expanduser().resolve() if profile_env else None
    )
    home_profiles = (
        resolved_profiles is None
        or resolved_profiles == home_state / 'profiles'
    )

    if not home_profiles and resolved_profiles.is_relative_to(home_state):
        msg = (
            'Choose a separate profile library outside '
            'the OpenCapture app-data folder.'
        )
        raise ProjectError(msg, 409)

    if user_state is None:
        user_state = UserState(home_state)
    user_state.verify()

    registry = AdapterRegistry(user_state)
    if inventory is None:
        inventory = DeviceInventory(lock_path, registry)

    profiles = ProfileLibrary(
        resolved_profiles,
        state=user_state if home_profiles else None,
        adapters=registry,
    )
    projects = ProjectStore(
        project_root,
        profiles,
        inventory,
        user_state=user_state,
    )
    picker = DesktopPicker()

    if capture_rig is None:
        capture_rig = hardware_rig_factory(registry=registry)

    calibration = CalibrationService(projects, capture_rig, lock_path)
    app.register_blueprint(calibration_routes(calibration, project_payload))

    capture, busy_projects = acquisition_routes(
        projects,
        lock_path,
        project_payload,
        registry,
        device_factory=capture_devices,
    )
    app.register_blueprint(capture)

    handlers = _WorkspaceAPI(
        projects=projects,
        profiles=profiles,
        picker=picker,
        inventory=inventory,
        registry=registry,
        capture_lock=lock_path,
        busy_projects=busy_projects,
    )
    _register_workspace_routes(app, handlers)
    app.after_request(_set_response_headers)
    app.register_error_handler(ProjectError, _handle_project_error)
    app.register_error_handler(Timeout, _handle_busy_project)
    app.register_error_handler(OSError, _handle_storage_error)
    app.register_error_handler(HTTPException, _handle_http_error)

    return app
