from dataclasses import dataclass

from ..profiles.definitions import (
    PROFILE_TYPES,
    parse_profile_record,
)
from ..validation import (
    CAMERA_OUTPUT_FUNCTIONS,
    CAMERA_SLOTS,
    CATALOGS,
    SIGNAL_FIELDS,
    ProjectError,
    camera_identity,
    validate_cameras,
    validate_synchronizer,
)


__all__ = [
    'CameraAssignment',
    'DEVICE_TYPES',
    'ROUTING_FUNCTIONS',
    'SynchronizerAssignment',
    'SynchronizerRegistration',
    'catalog_index',
    'device_identity',
    'device_ids',
    'profile_ids',
    'project_catalog',
    'project_record',
    'read_camera_assignments',
    'read_synchronizer_assignment',
    'remember_assignment',
    'workspace_catalog',
]

DEVICE_TYPES = ('cameraDevices', 'devices')
ROUTING_FUNCTIONS = {
    'outputFunctions': (
        ('unassigned', 'Unassigned'),
        ('flashlamp-1', 'Flashlamp 1'),
        ('q-switch-1', 'Q-switch 1'),
        ('flashlamp-2', 'Flashlamp 2'),
        ('q-switch-2', 'Q-switch 2'),
        ('diode-1', 'Diode pulse'),
        *zip(CAMERA_OUTPUT_FUNCTIONS, CAMERA_SLOTS),
    ),
    'triggerFunctions': (
        ('disabled', 'Disabled'),
        ('rising', 'Rising edge'),
        ('falling', 'Falling edge'),
    ),
    'gateFunctions': (
        ('disabled', 'Disabled'),
        ('active-high', 'Active high'),
        ('active-low', 'Active low'),
    ),
}


@dataclass(frozen=True, slots=True)
class CameraAssignment:
    device_id: str
    profile_id: str
    slot: str

    @classmethod
    def from_record(cls, row: dict) -> 'CameraAssignment':
        return cls(row['deviceId'], row['profileId'], row['slot'])

    def as_record(self) -> dict:
        return {
            'deviceId': self.device_id,
            'profileId': self.profile_id,
            'slot': self.slot,
        }


@dataclass(frozen=True, slots=True)
class SynchronizerRegistration:
    device_id: str
    profile_id: str

    def as_record(self) -> dict:
        return {'deviceId': self.device_id, 'profileId': self.profile_id}


@dataclass(frozen=True, slots=True)
class SynchronizerAssignment:
    device_id: str | None = None
    profile_id: str | None = None
    laser_profile_id: str | None = None
    outputs: tuple[str, ...] = ()
    trigger: str = 'disabled'
    gate: str = 'disabled'
    registrations: tuple[SynchronizerRegistration, ...] = ()
    output_levels: tuple[str, ...] | None = None
    gated: tuple[bool | None, ...] | None = None
    trigger_voltages: tuple[float, ...] | None = None
    gate_voltages: tuple[float, ...] | None = None

    def signal_settings(self) -> dict[str, list]:
        settings = {}
        for name in SIGNAL_FIELDS.values():
            values = getattr(self, name)
            if values is not None:
                settings[name] = list(values)

        return settings

    def as_record(self) -> dict:
        signals = self.signal_settings()
        record = {
            'deviceId': self.device_id,
            'profileId': self.profile_id,
            'laserProfileId': self.laser_profile_id,
            'outputs': list(self.outputs),
            'trigger': self.trigger,
            'gate': self.gate,
            'registrations': [item.as_record() for item in self.registrations],
        }
        for key, name in SIGNAL_FIELDS.items():
            if name in signals:
                record[key] = signals[name]

        return record


def read_camera_assignments(rows, ids) -> tuple[CameraAssignment, ...]:
    validate_cameras(rows, ids)
    return tuple(CameraAssignment.from_record(row) for row in rows)


def read_synchronizer_assignment(row, ids) -> SynchronizerAssignment:
    validate_synchronizer(row, ids)
    registrations = tuple(
        SynchronizerRegistration(item['deviceId'], item['profileId'])
        for item in row['registrations']
    )
    signals = {
        field: tuple(row[key])
        for key, field in SIGNAL_FIELDS.items()
        if key in row
    }

    return SynchronizerAssignment(
        device_id=row['deviceId'],
        profile_id=row['profileId'],
        laser_profile_id=row['laserProfileId'],
        outputs=tuple(row['outputs']),
        trigger=row['trigger'],
        gate=row['gate'],
        registrations=registrations,
        **signals,
    )


def project_record(project: dict) -> dict:
    return {
        **project,
        'cameras': [camera.as_record() for camera in project['cameras']],
        'synchronizer': project['synchronizer'].as_record(),
    }


def profile_ids(project: dict) -> dict[str, set]:
    sync = project['synchronizer']
    sync_profiles = {entry.profile_id for entry in sync.registrations}
    sync_profiles.add(sync.profile_id)

    return {
        'cameraProfiles': {camera.profile_id for camera in project['cameras']},
        'profiles': sync_profiles,
        'laserProfiles': {sync.laser_profile_id},
    }


def device_ids(project: dict) -> dict[str, set]:
    registrations = project['synchronizer'].registrations
    return {
        'cameraDevices': {camera.device_id for camera in project['cameras']},
        'devices': {entry.device_id for entry in registrations},
    }


def project_catalog(project: dict) -> dict:
    saved = project['setupRecords']
    categories = PROFILE_TYPES + DEVICE_TYPES

    if not isinstance(saved, dict) or saved.keys() - set(categories):
        raise ProjectError('Invalid project setup records.', 409)

    catalog = {'schemaVersion': 1}
    for key, rows in ROUTING_FUNCTIONS.items():
        catalog[key] = [
            {'id': identifier, 'name': name}
            for identifier, name in rows
        ]
    for key in categories:
        catalog[key] = saved.get(key, [])

    return catalog


def _index_category(definitions, category):
    records = definitions.get(category)
    if not isinstance(records, list):
        msg = f'Missing {category} in the device catalog.'
        raise ProjectError(msg, 409)

    values = {}
    for record in records:
        if (
            not isinstance(record, dict)
            or not isinstance(record.get('name'), str)
        ):
            msg = f'Invalid {category} record in the device catalog.'
            raise ProjectError(msg, 409)

        identifier = record.get('id')
        if (
            not isinstance(identifier, str)
            or not identifier
            or identifier in values
        ):
            msg = f'Invalid or duplicate {category} ID in the device catalog.'
            raise ProjectError(msg, 409)
        values[identifier] = record

    return values


def _validate_camera_devices(cameras, camera_profiles):
    for camera in cameras:
        for key in ('vendor', 'model'):
            value = camera.get(key)
            if value is not None and not isinstance(value, str):
                msg = f'The camera {key} must be text in the device catalog.'
                raise ProjectError(msg, 409)

        default = camera.get('defaultProfileId')
        if default is not None and (
            not isinstance(default, str) or default not in camera_profiles
        ):
            msg = 'Unknown default camera profile in the device catalog.'
            raise ProjectError(msg, 409)


def catalog_index(definitions: dict) -> dict[str, dict[str, dict]]:
    schema = (
        definitions.get('schemaVersion')
        if isinstance(definitions, dict)
        else None
    )
    if type(schema) is not int or schema != 1:
        raise ProjectError('Unsupported device catalog schema.', 409)

    ids = {
        category: _index_category(definitions, category)
        for category in CATALOGS
    }

    for category in PROFILE_TYPES:
        for record in definitions[category]:
            fields = {
                key: value
                for key, value in record.items()
                if key != 'archived'
            }
            parse_profile_record(category, fields)

    _validate_camera_devices(
        definitions['cameraDevices'],
        ids['cameraProfiles'],
    )

    return ids


def device_identity(category: str, device: dict) -> tuple:
    identity = (device['id'], device.get('adapter'))
    if category == 'cameraDevices':
        return (*identity, *camera_identity(device))

    return (*identity, device.get('serial'))


def _merge_catalog_devices(category, saved_rows, found_rows, assigned_ids):
    devices = {row['id']: {**row, 'connected': True} for row in found_rows}
    issues = []
    kind = 'camera' if category == 'cameraDevices' else 'synchronizer'

    for row in saved_rows:
        identifier = row['id']
        if identifier not in assigned_ids:
            continue

        connected = devices.get(identifier)
        if connected is not None:
            same_device = (
                device_identity(category, row)
                == device_identity(category, connected)
            )
            if same_device:
                continue

            issues.append(
                f'Discovered {kind} ID {identifier!r} conflicts with '
                f'the saved {kind} identity. The assignment is offline.'
            )

        devices[identifier] = {**row, 'connected': False}

    return list(devices.values()), issues


def workspace_catalog(
    saved: dict,
    project: dict,
    library: dict,
    inventory: dict,
) -> tuple[dict, list[str]]:
    result = dict(saved)
    used = profile_ids(project)

    for key in PROFILE_TYPES:
        records = {row['id']: row for row in library[key]}
        for row in saved[key]:
            if row['id'] in used[key] and row['id'] not in records:
                records[row['id']] = {**row, 'archived': True}

        result[key] = list(records.values())

    issues = list(inventory['issues'])
    assigned = device_ids(project)
    for key in DEVICE_TYPES:
        merged, device_issues = _merge_catalog_devices(
            key,
            saved[key],
            inventory[key],
            assigned[key],
        )
        result[key] = merged
        issues.extend(device_issues)

    matches = {
        profile['name'].casefold(): profile['id']
        for profile in result['cameraProfiles']
        if not profile.get('archived')
    }
    known = set(matches.values())
    for camera in result['cameraDevices']:
        default = camera.get('defaultProfileId')
        if default is None or default not in known:
            model = (camera.get('model') or '').casefold()
            camera['defaultProfileId'] = matches.get(model)

    return result, issues


def remember_assignment(project: dict, section: str, ids: dict) -> None:
    saved = project['setupRecords']
    used = {**profile_ids(project), **device_ids(project)}
    kinds = (
        ('cameraDevices', 'cameraProfiles')
        if section == 'cameras'
        else ('devices', 'profiles', 'laserProfiles')
    )

    for key in kinds:
        records = []
        for row in ids[key].values():
            if row['id'] not in used[key]:
                continue

            record = {
                field: value
                for field, value in row.items()
                if field not in ('connected', 'archived')
            }
            if key == 'cameraDevices':
                record['defaultProfileId'] = None
            records.append(record)

        saved[key] = records
