import hashlib
import json
import os
import re
import tempfile
from pathlib import Path, PureWindowsPath

from filelock import FileLock, Timeout

from ..validation import ProjectError


__all__ = [
    'app_data_root',
    'capture_destination',
    'choose_parent',
    'default_project_root',
    'folder_part',
    'host_directory',
    'outside_state',
    'project_capture_lock',
    'project_parent',
    'reserve_capture_project',
    'resolve_selection',
    'safe_child',
    'storage_lock',
]

_INVALID_FOLDER_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_MANIFEST_PROBE_BYTES = 1024 * 1024 + 1


def app_data_root() -> Path:
    try:
        return (Path.home() / '.opencapture').resolve()
    except RuntimeError as error:
        msg = 'Cannot resolve the OpenCapture app-data directory.'
        raise ProjectError(msg, 403) from error


def default_project_root(state_root: Path) -> Path:
    return state_root.parent / 'PIV Experiments'


def outside_state(path, state_root: Path | None) -> Path:
    try:
        folder = Path(path).expanduser().resolve()
    except RuntimeError as error:
        msg = 'Cannot resolve the selected path.'
        raise ProjectError(msg, 403) from error

    if state_root is not None:
        state = Path(state_root).expanduser().resolve()
        if folder.is_relative_to(state):
            msg = (
                'Choose a project directory outside '
                'the OpenCapture app-data folder.'
            )
            raise ProjectError(msg, 403)

    return folder


def folder_part(name: str) -> str:
    if (
        not isinstance(name, str)
        or not name.strip()
        or name.startswith('.')
        or name.endswith((' ', '.'))
        or _INVALID_FOLDER_CHARS.search(name)
        or PureWindowsPath(name).is_reserved()
        or len(name) > 120
    ):
        raise ProjectError('Choose a valid folder name.')

    return name


def safe_child(parent: Path, name: str) -> Path:
    folder_part(name)
    candidate = parent / name
    if candidate.is_symlink() or candidate.resolve() != candidate:
        msg = 'The selected folder is outside the capture root.'
        raise ProjectError(msg, 403)

    return candidate


def resolve_selection(root: Path, path: Path) -> Path:
    try:
        resolved = path.resolve(strict=True)
    except RuntimeError as error:
        msg = 'Cannot resolve a linked path.'
        raise ProjectError(msg, 403) from error

    # Windows can enable case sensitivity per directory. Compare the
    # canonical root components exactly, including on those volumes.
    inside = resolved.parts[: len(root.parts)] == root.parts
    if not inside or resolved != path:
        msg = 'The selected path is outside its authorized location.'
        raise ProjectError(msg, 403)

    return resolved


def choose_parent(root: Path, relative: str) -> Path:
    if not isinstance(relative, str):
        raise ProjectError('Choose a capture-host parent folder.')

    path = root
    parts = relative.split('/') if relative else ()
    for part in parts:
        path = safe_child(path, part)
        if not path.is_dir() or (path / 'project.json').exists():
            raise ProjectError('Choose an existing folder outside a project.')

    return path


def host_directory(root: Path, value: str) -> Path:
    if not isinstance(value, str) or '\x00' in value:
        raise ProjectError('Enter an existing parent folder.')

    if os.name == 'nt' and len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]

    path = Path(value)
    if not path.is_absolute():
        return choose_parent(root, value.replace(os.sep, '/'))

    if os.name == 'nt' and str(path).startswith(('\\\\.\\', '\\\\?\\')):
        msg = 'Choose a folder using a drive letter or a network share.'
        raise ProjectError(msg)

    try:
        parent = path.resolve(strict=True)
        if not parent.is_dir():
            msg = 'The parent folder must be an existing directory.'
            raise ProjectError(msg)
    except (OSError, RuntimeError) as error:
        msg = (
            'The parent folder cannot be opened. '
            'Check the path and its permissions.'
        )
        raise ProjectError(msg) from error

    return parent


def capture_destination(roots: dict, root_id: str, relative: str) -> Path:
    if not isinstance(root_id, str) or root_id not in roots:
        raise ProjectError('Choose an authorized capture root.')
    if not isinstance(relative, str):
        raise ProjectError('Choose a folder relative to the capture root.')

    state = app_data_root()
    root = outside_state(roots[root_id], state)
    folder = root
    parts = relative.split('/') if relative else ()

    for part in parts:
        folder = safe_child(folder, part)

    if not folder.is_dir():
        raise ProjectError('Choose an existing capture folder.')

    return outside_state(folder, state)


def storage_lock(
    path: Path,
    *,
    persistent: bool = False,
    thread_local: bool = True,
) -> FileLock:
    # Keep the Windows lock file in place across unlocks so a concurrently
    # starting instance never resolves a delete-pending name.
    return FileLock(
        path,
        timeout=5,
        thread_local=thread_local,
        preserve_lock_file=persistent or os.name == 'nt',
    )


def project_capture_lock(folder) -> FileLock:
    key = hashlib.sha256(os.fsencode(os.path.normcase(folder))).hexdigest()
    path = Path(tempfile.gettempdir()) / f'opencapture-project-{key}.lock'
    return storage_lock(path, thread_local=False)


def reserve_capture_project(lock: FileLock):
    try:
        return lock.acquire(timeout=0)
    except Timeout as error:
        msg = 'Finish the capture, frame review or cleanup first.'
        raise ProjectError(msg, 409) from error


def _is_project_manifest(manifest):
    try:
        with manifest.open('rb') as source:
            record = json.loads(source.read(_MANIFEST_PROBE_BYTES))
    except (FileNotFoundError, UnicodeError, ValueError, RecursionError):
        return False

    return (
        isinstance(record, dict)
        and record.get('schemaVersion') == 1
        and 'setupVersion' in record
        and 'id' in record
    )


def project_parent(root: Path, value: str) -> Path:
    parent = host_directory(root, value)
    nested_msg = 'Choose a parent folder outside an existing project.'

    for ancestor in (parent, *parent.parents):
        if ancestor == root:
            break

        manifest = ancestor / 'project.json'
        if not manifest.is_file():
            continue

        # Treat any project.json under the default root as an existing project.
        if ancestor.is_relative_to(root):
            raise ProjectError(nested_msg)

        if _is_project_manifest(manifest):
            raise ProjectError(nested_msg)

    return parent
