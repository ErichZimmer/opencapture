import errno
import json
import math
import os
import re
import tempfile
from contextlib import ExitStack
from pathlib import Path

from ..validation import (
    OUTPUT_FIELDS,
    SETTINGS,
    ProjectError,
    camera_exposure,
    camera_roi,
    check_camera_output,
    exposure_profile,
    object_fields,
    settings_changes,
)
from .assignments import (
    DEVICE_TYPES,
    device_identity,
    project_record,
)


__all__ = [
    'MAX_RECORD_BYTES',
    'STATE_TEMP_PREFIX',
    'camera_files',
    'check_project_manifest',
    'contained_path',
    'decode_record',
    'encode_record',
    'finite_number',
    'new_camera_file',
    'read_record',
    'valid_folder_id',
    'workspace_record',
    'write_bytes',
    'write_camera_files',
    'write_record',
]

MAX_RECORD_BYTES = 1024 * 1024
STATE_TEMP_PREFIX = '.opencapture-temporary-'

_FOLDER_ID_PATTERN = re.compile(r'[a-z0-9][a-z0-9-]{0,79}')
_RESERVED_DOS_NAME = re.compile(r'(?:aux|con|nul|prn|com[1-9]|lpt[1-9])')


def valid_folder_id(value: str) -> bool:
    if not _FOLDER_ID_PATTERN.fullmatch(value):
        return False

    return _RESERVED_DOS_NAME.fullmatch(value) is None


def contained_path(parent: Path, name: str) -> Path:
    path = parent / name
    if path.parent != parent or path.is_symlink() or path.resolve() != path:
        msg = 'The selected entry is outside the managed project folder.'
        raise ProjectError(msg, 403)

    return path


def check_project_manifest(
    project: dict,
    identifier: str | None = None,
) -> None:
    msg = 'Unsupported or inconsistent project.json.'
    if not isinstance(project, dict):
        raise ProjectError(msg, 409)

    project_id = project.get('id')
    schema = project.get('schemaVersion')
    setup_version = project.get('setupVersion')
    revision = project.get('revision')
    if (
        type(schema) is not int
        or schema != 1
        or type(setup_version) is not int
        or setup_version != 2
        or not isinstance(project_id, str)
        or not valid_folder_id(project_id)
        or (identifier is not None and project_id != identifier)
        or type(revision) is not int
        or revision < 1
    ):
        raise ProjectError(msg, 409)

    values = {key: project.get(key) for key in SETTINGS}
    settings = settings_changes(values)
    if values['imageLayout'] != settings['imageLayout']:
        raise ProjectError('Choose a supported image layout.', 409)


def finite_number(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError('Project numbers must be finite.')

    return value


def decode_record(
    contents: bytes,
    name: str,
    *,
    limit: int = MAX_RECORD_BYTES,
):
    if len(contents) > limit:
        msg = f'{name} exceeds the project file size limit.'
        raise ProjectError(msg, 409)

    try:
        text = contents.decode('utf-8-sig')
        return json.loads(
            text,
            parse_float=finite_number,
            parse_constant=finite_number,
        )
    except (UnicodeError, ValueError, RecursionError) as error:
        msg = f'Cannot read {name} as JSON.'
        raise ProjectError(msg, 409) from error


def read_record(path: Path):
    try:
        with path.open('rb') as source:
            contents = source.read(MAX_RECORD_BYTES + 1)
    except FileNotFoundError as error:
        msg = f'The project is missing {path.name}.'
        raise ProjectError(msg, 409) from error

    return decode_record(contents, path.name)


def encode_record(
    value,
    name: str,
    *,
    limit: int = MAX_RECORD_BYTES,
) -> bytes:
    text = (
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
        + '\n'
    )

    try:
        encoded = text.encode('utf-8')
    except UnicodeError as error:
        msg = f'{name} contains text that cannot be stored as UTF-8.'
        raise ProjectError(msg) from error

    if len(encoded) > limit:
        limit_mib = limit / MAX_RECORD_BYTES
        msg = (
            f'Saving these changes would exceed the {limit_mib:g} MiB '
            f'limit for {name}.'
        )
        raise ProjectError(msg)

    return encoded


def _write_bytes(path, encoded, staging_dir, prefix):
    staged = None
    try:
        with tempfile.NamedTemporaryFile(
            'wb',
            dir=staging_dir,
            prefix=prefix,
            delete=False,
        ) as target:
            staged = Path(target.name)
            target.write(encoded)
            target.flush()
            os.fsync(target.fileno())

        os.replace(staged, path)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def write_bytes(
    path: Path,
    encoded: bytes,
    *,
    staging_dir: Path | None = None,
) -> None:
    prefix = STATE_TEMP_PREFIX if staging_dir is not None else '.write-'

    if staging_dir is not None and staging_dir != path.parent:
        try:
            _write_bytes(path, encoded, staging_dir, prefix)
            return
        except OSError as error:
            if error.errno not in (errno.EXDEV, errno.EACCES, errno.EPERM):
                raise

    _write_bytes(path, encoded, path.parent, prefix)


def write_record(
    path: Path,
    value,
    *,
    limit: int = MAX_RECORD_BYTES,
    staging_dir: Path | None = None,
) -> None:
    encoded = encode_record(value, path.name, limit=limit)
    write_bytes(path, encoded, staging_dir=staging_dir)


def camera_files(folder: Path, cameras) -> dict[str, dict]:
    directory = contained_path(folder, 'devices')
    if directory.exists() and not directory.is_dir():
        raise ProjectError('Project devices must be a directory.', 409)

    records = {}
    for camera in cameras:
        slot = camera.slot
        path = contained_path(directory, f'{slot}.json')

        if not path.is_file():
            msg = f'{slot}.json is missing or is not a regular file.'
            raise ProjectError(msg, 409)

        record = read_record(path)
        identity = camera.as_record()
        if not isinstance(record, dict) or any(
            record.get(key) != value for key, value in identity.items()
        ):
            msg = f'{slot}.json does not match the assigned camera.'
            raise ProjectError(msg, 409)

        fields = (*identity, 'roi', 'exposureUs', *OUTPUT_FIELDS)
        object_fields(record, fields, fields)
        camera_exposure(record['exposureUs'], f'{slot} exposure')
        camera_roi(record['roi'], slot)
        check_camera_output(slot, record)
        records[slot] = record

    return records


def write_camera_files(
    folder: Path,
    before: dict[str, dict],
    after: dict[str, dict],
    rollback: ExitStack,
) -> None:
    directory = contained_path(folder, 'devices')
    if after:
        directory.mkdir(exist_ok=True)

    for slot in sorted(before.keys() | after.keys()):
        if before.get(slot) == after.get(slot):
            continue

        path = contained_path(directory, f'{slot}.json')
        if slot not in before and path.exists():
            msg = f'Refusing to replace unassigned {slot}.json.'
            raise ProjectError(msg, 409)

        if slot in after:
            write_record(path, after[slot])
        else:
            path.unlink()

        if slot in before:
            rollback.callback(write_record, path, before[slot])
        else:
            rollback.callback(path.unlink)


def new_camera_file(camera: dict, profile: dict, mode: str) -> dict:
    limits = exposure_profile(profile, mode)
    default = limits.get('defaultExposureUs', profile['defaultExposureUs'])
    return {
        **camera,
        'roi': None,
        'bitDepth': 'Mono8',
        'gainDb': 0,
        'sensorBinning': False,
        'exposureUs': camera_exposure(default, 'Default exposure', limits),
    }


def workspace_record(workspace: dict) -> dict:
    catalog = dict(workspace['opensync'])
    for category in DEVICE_TYPES:
        catalog[category] = [
            {**row, 'selectionIdentity': list(device_identity(category, row))}
            for row in catalog[category]
        ]

    return {
        **workspace,
        'opensync': catalog,
        'project': project_record(workspace['project']),
    }
