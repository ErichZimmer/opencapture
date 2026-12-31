import hashlib
import os
import re
import stat
import threading
from pathlib import Path

from .profiles.definitions import PROFILE_CATEGORIES
from .projects._records import (
    MAX_RECORD_BYTES,
    contained_path,
    decode_record,
    encode_record,
    write_bytes,
    write_record,
)
from .validation import ADAPTER_ID, ProjectError


__all__ = [
    'MANIFEST',
    'MAX_MANIFEST_BYTES',
    'PROFILES_MANIFEST',
    'STARTER',
    'UserState',
    'file_digest',
    'read_regular_file',
    'regular_file',
    'safe_file_name',
    'state_path',
]

STARTER = Path(__file__).resolve().parent / 'defaults'
MANIFEST = 'manifest.json'
PROFILES_MANIFEST = 'profiles-manifest.json'
MAX_MANIFEST_BYTES = 8 * MAX_RECORD_BYTES

_FILE_STEM = r'[a-z0-9][a-z0-9_-]{0,109}'
_SHA256_DIGEST = re.compile(r'[0-9a-f]{64}')
_FORBIDDEN_NAME = re.compile(r'[<>:"\\|?*\x00-\x1f]')


def regular_file(path: Path) -> None:
    if not stat.S_ISREG(path.lstat().st_mode):
        msg = f'{path.name} must be a regular file.'
        raise ProjectError(msg, 409)


def read_regular_file(
    path: Path,
    *,
    limit: int = MAX_RECORD_BYTES,
) -> bytes:
    try:
        regular_file(path)
        with path.open('rb') as source:
            contents = source.read(limit + 1)
    except FileNotFoundError as error:
        msg = f'OpenCapture is missing {path.name}.'
        raise ProjectError(msg, 409) from error

    if len(contents) > limit:
        limit_mib = limit / MAX_RECORD_BYTES
        msg = f'{path.name} exceeds the {limit_mib:g} MiB file size limit.'
        raise ProjectError(msg, 409)

    return contents


def safe_file_name(relative_file: object) -> bool:
    if (
        not isinstance(relative_file, str)
        or _FORBIDDEN_NAME.search(relative_file)
    ):
        return False

    for part in relative_file.split('/'):
        if part in ('', '.', '..') or part.endswith((' ', '.')):
            return False

    return True


def state_path(root: Path, relative_file: str) -> Path:
    path = root
    for part in relative_file.split('/'):
        path = contained_path(path, part)

    return path


def file_digest(path: Path) -> str:
    regular_file(path)
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def _valid_digest(value):
    return (
        isinstance(value, str)
        and _SHA256_DIGEST.fullmatch(value) is not None
    )


def _check_adapter_details(manifest, adapters):
    msg = 'Invalid OpenCapture adapter index.'
    revision = manifest.get('adapterRevision', 1)
    details = manifest.get('adapterDetails', {})

    if type(revision) is not int or revision < 1:
        raise ProjectError(msg, 409)

    if not isinstance(details, dict) or details.keys() - adapters.keys():
        raise ProjectError(msg, 409)

    for identifier in adapters:
        if not ADAPTER_ID.fullmatch(identifier):
            raise ProjectError(msg, 409)

    for record in details.values():
        name = record.get('name') if isinstance(record, dict) else None
        if not isinstance(name, str) or not name.strip() or len(name) > 120:
            raise ProjectError(msg, 409)


def _checked_manifest(path, profile_prefix):
    contents = read_regular_file(path, limit=MAX_MANIFEST_BYTES)
    manifest = decode_record(contents, path.name, limit=MAX_MANIFEST_BYTES)

    invalid_manifest = 'Invalid OpenCapture state manifest.'
    if not isinstance(manifest, dict):
        raise ProjectError(invalid_manifest, 409)

    schema = manifest.get('schemaVersion')
    revision = manifest.get('profileRevision')
    if (
        type(schema) is not int
        or schema != 1
        or manifest.get('algorithm') != 'sha256'
        or type(revision) is not int
        or revision < 1
    ):
        raise ProjectError(invalid_manifest, 409)

    files = manifest.get('files')
    profiles = manifest.get('profiles')
    adapters = manifest.get('adapters')
    if (
        not isinstance(files, dict)
        or not isinstance(profiles, dict)
        or set(profiles) != set(PROFILE_CATEGORIES)
        or not isinstance(adapters, dict)
        or (not profile_prefix and adapters)
    ):
        raise ProjectError(invalid_manifest, 409)

    _check_adapter_details(manifest, adapters)

    invalid_file = 'Invalid file entry in the OpenCapture state manifest.'
    if path.name in files:
        raise ProjectError(invalid_file, 409)

    for file, digest in files.items():
        if not safe_file_name(file) or not _valid_digest(digest):
            raise ProjectError(invalid_file, 409)

    groups = [
        (entries, profile_prefix, '.json')
        for entries in profiles.values()
    ]
    groups.append((adapters, 'adapters/', '.py'))
    seen_paths = set()

    for entries, prefix, suffix in groups:
        if not isinstance(entries, dict):
            msg = 'Invalid OpenCapture state manifest index.'
            raise ProjectError(msg, 409)

        pattern = re.escape(prefix) + _FILE_STEM + re.escape(suffix)
        for file in entries.values():
            if (
                not isinstance(file, str)
                or not re.fullmatch(pattern, file)
                or file not in files
                or file in seen_paths
            ):
                msg = (
                    'Invalid or duplicate file entry in '
                    'the OpenCapture state manifest.'
                )
                raise ProjectError(msg, 409)

            seen_paths.add(file)

    return manifest


def _verify_bytes(root, file, digest):
    path = state_path(root, file)
    contents = read_regular_file(path)
    actual_digest = hashlib.sha256(contents).hexdigest()

    if actual_digest != digest:
        msg = (
            f'SHA-256 mismatch for {file}. '
            'Restore the managed file before using it.'
        )
        raise ProjectError(msg, 409)

    return path, contents


def _raise_walk_error(error):
    raise error


def _tree_files(root, manifest_name):
    result = set()
    walk = os.walk(root, onerror=_raise_walk_error, followlinks=False)

    for folder, children, files in walk:
        directory = Path(folder)

        for name in children:
            contained_path(directory, name)

        for name in files:
            file = contained_path(directory, name)
            relative = file.relative_to(root).as_posix()
            if relative == manifest_name:
                continue

            if not safe_file_name(relative):
                msg = f'Invalid app-data filename: {relative}.'
                raise ProjectError(msg, 409)

            regular_file(file)
            result.add(relative)

    return result


class UserState:
    """
    Integrity-checked local app-data store for profiles, adapters, and index.

    Tracks every managed file beneath ``root`` in a SHA-256 manifest and
    serializes updates with an in-process lock.

    Parameters
    ----------
    root : Path or str
        App-data directory (or standalone profile library root when
        ``profiles_only=True``).
    profiles_only : bool, optional
        When ``True``, manage only profile JSON files directly under
        ``root`` using ``profiles-manifest.json``.
    initialize : bool, optional
        When ``True``, create ``root`` if absent and seed starter defaults on
        first launch.

    Attributes
    ----------
    root : Path
        Resolved managed state directory.

    Raises
    ------
    ProjectError
        When ``initialize=True`` and the state directory or manifest fails
        validation or initialization.
    OSError
        When ``initialize=True`` and creating directories, acquiring the
        state lock, or updating files fails.
    """

    def __init__(
        self,
        root: Path | str,
        *,
        profiles_only: bool = False,
        initialize: bool = True,
    ) -> None:
        self.root = Path(root).expanduser().resolve()
        self.profile_prefix = '' if profiles_only else 'profiles/'
        self.manifest_name = (
            PROFILES_MANIFEST if profiles_only else MANIFEST
        )
        self.staging_dir = None if profiles_only else self.root.parent
        self.lock = threading.RLock()

        if not initialize:
            return

        self.root.mkdir(parents=True, exist_ok=True)
        with self.lock:
            if not self._manifest_path().exists():
                self._initialize(profiles_only)
            else:
                self.manifest()

    def _manifest_path(self):
        return contained_path(self.root, self.manifest_name)

    def manifest(self) -> dict:
        return _checked_manifest(self._manifest_path(), self.profile_prefix)

    def read(self, manifest: dict, file: str) -> tuple[Path, bytes]:
        return _verify_bytes(self.root, file, manifest['files'][file])

    def verify(self) -> int:
        """
        Verify that every file under ``self.root`` matches the manifest.

        Returns
        -------
        int
            Number of verified files recorded in the manifest.

        Raises
        ------
        ProjectError
            With status 409 if any indexed file is missing or modified, or
            an unindexed file exists in the tree.
        """
        with self.lock:
            manifest = self.manifest()
            expected = manifest['files']
            actual = _tree_files(self.root, self.manifest_name)
            missing_files = expected.keys() - actual
            added_files = actual - expected.keys()

            if missing_files:
                file = min(missing_files)
                msg = f'Missing OpenCapture file: {file}.'
                raise ProjectError(msg, 409)

            if added_files:
                file = min(added_files)
                msg = f'Unindexed OpenCapture file: {file}.'
                raise ProjectError(msg, 409)

            for file, digest in expected.items():
                path = state_path(self.root, file)
                if file_digest(path) != digest:
                    msg = f'SHA-256 mismatch for {file}.'
                    raise ProjectError(msg, 409)

            return len(expected)

    def update_manifest(
        self,
        manifest: dict,
        *,
        added=(),
        removed=(),
    ) -> None:
        files = manifest['files']

        for file in removed:
            del files[file]

        for file in sorted(added):
            path = state_path(self.root, file)
            files[file] = file_digest(path)

        write_record(
            self._manifest_path(),
            manifest,
            limit=MAX_MANIFEST_BYTES,
            staging_dir=self.staging_dir,
        )

    def ensure_project_locations(self) -> None:
        directory = state_path(self.root, 'projects')
        locations = 'projects/locations.json'

        with self.lock:
            manifest = self.manifest()
            if locations in manifest['files']:
                return

            directory.mkdir(exist_ok=True)
            path = state_path(self.root, locations)
            try:
                with path.open('xb') as target:
                    target.write(b'{}\n')
                self.update_manifest(manifest, added=(locations,))
            except (OSError, ProjectError):
                path.unlink(missing_ok=True)
                raise

    def project_locations(self) -> dict:
        file = 'projects/locations.json'
        with self.lock:
            _, contents = self.read(self.manifest(), file)
            return decode_record(contents, file)

    def save_project_locations(self, locations: dict) -> None:
        file = 'projects/locations.json'
        path = state_path(self.root, file)

        with self.lock:
            manifest = self.manifest()
            _, previous = self.read(manifest, file)
            write_record(path, locations, staging_dir=self.staging_dir)
            try:
                self.update_manifest(manifest, added=[file])
            except (OSError, ProjectError):
                write_bytes(path, previous, staging_dir=self.staging_dir)
                raise

    def profile_file(self, kind: str, record: dict) -> tuple[str, bytes]:
        identifier = re.sub(r'[^a-z0-9_-]+', '-', record['id'].lower())[:64]
        if identifier.startswith(f'{kind}-'):
            stem = identifier
        else:
            stem = f'{kind}-{identifier}'
        relative_file = f'{self.profile_prefix}{stem}.json'
        contents = encode_record({'type': kind, **record}, relative_file)
        return relative_file, contents

    def _initialize(self, profiles_only):
        starter_path = contained_path(STARTER, MANIFEST)
        starter = _checked_manifest(starter_path, 'profiles/')

        if profiles_only:
            profiles = self.root
        else:
            profiles = contained_path(self.root, 'profiles')
            for file in _tree_files(self.root, self.manifest_name):
                is_project = (
                    file.casefold().startswith('projects/')
                    or Path(file).name.casefold() == 'project.json'
                )
                if is_project:
                    msg = (
                        'Choose a project directory outside '
                        'the OpenCapture app-data folder.'
                    )
                    raise ProjectError(msg, 403)

            contained_path(self.root, 'adapters').mkdir(exist_ok=True)

        profiles.mkdir(exist_ok=True)

        manifest = {
            'schemaVersion': 1,
            'algorithm': 'sha256',
            'profileRevision': starter['profileRevision'],
            'profiles': {},
            'adapters': {},
            'files': {},
        }
        for kind, entries in starter['profiles'].items():
            manifest['profiles'][kind] = {
                key: self._copy_starter(starter, file, self.profile_prefix)
                for key, file in entries.items()
            }

        if profiles_only:
            added = set()
            for entries in manifest['profiles'].values():
                added.update(entries.values())
        else:
            manifest['adapters'] = {
                key: self._copy_starter(starter, file, 'adapters/')
                for key, file in starter['adapters'].items()
            }
            added = _tree_files(self.root, self.manifest_name)

        self.update_manifest(manifest, added=added)

    def _copy_starter(self, starter, file, prefix):
        path, contents = _verify_bytes(STARTER, file, starter['files'][file])
        relative_file = prefix + path.name
        destination = state_path(self.root, relative_file)

        if not destination.exists():
            write_bytes(destination, contents, staging_dir=self.staging_dir)

        return relative_file

    def replace(
        self,
        manifest: dict,
        entries: dict,
        identifier: str,
        file: str | None,
        contents: bytes | None,
    ) -> None:
        previous = entries.get(identifier)
        if previous is not None:
            self.read(manifest, previous)

        if contents is None:
            del entries[identifier]
            state_path(self.root, previous).unlink(missing_ok=True)
            self.update_manifest(manifest, removed=(previous,))
            return

        target = previous or file
        groups = [manifest['adapters'], *manifest['profiles'].values()]
        already_mapped = any(target in group.values() for group in groups)
        if target != previous and already_mapped:
            msg = (
                f'The managed file {target} is already mapped to '
                'another entry.'
            )
            raise ProjectError(msg, 409)

        destination = state_path(self.root, target)
        if target != previous and destination.exists():
            msg = (
                f'The managed file {target} is already present '
                'without an index.'
            )
            raise ProjectError(msg, 409)

        write_bytes(destination, contents, staging_dir=self.staging_dir)
        entries[identifier] = target
        self.update_manifest(manifest, added=(target,))
