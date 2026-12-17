import hashlib
import logging
import os
import re
import stat
import tempfile
from pathlib import Path

from .profiles.definitions import PROFILE_CATEGORIES
from .projects._records import (
    MAX_RECORD_BYTES,
    STATE_TEMP_PREFIX,
    contained_path,
    decode_record,
    encode_record,
    write_bytes,
    write_record,
)
from .projects.folders import storage_lock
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

_LOG = logging.getLogger(__name__)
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
        # Windows prevents a read across the locked byte even in an empty file.
        if os.fstat(source.fileno()).st_size == 0:
            return hashlib.sha256(b'').hexdigest()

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


def _check_pending_update(pending, files, manifest_name, profile_prefix):
    msg = 'Invalid pending OpenCapture file update.'
    if not isinstance(pending, dict):
        raise ProjectError(msg, 409)

    file = pending.get('file')
    profile_path = rf'{re.escape(profile_prefix)}{_FILE_STEM}\.json'
    adapter_path = rf'adapters/{_FILE_STEM}\.py'
    allowed_path = rf'(?:{profile_path}|{adapter_path})'

    if (
        not isinstance(file, str)
        or not re.fullmatch(allowed_path, file)
        or file in files
        or file == manifest_name
        or not _valid_digest(pending.get('sha256'))
    ):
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

    if 'pending' in manifest:
        _check_pending_update(
            manifest['pending'],
            files,
            path.name,
            profile_prefix,
        )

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

    Tracks every managed file beneath ``root`` in a SHA-256 manifest,
    serializes updates with an external file lock, and recovers journaled
    staged or retired files after an interrupted write.

    Parameters
    ----------
    root : Path or str
        App-data directory (or standalone profile library root when
        ``profiles_only=True``).
    profiles_only : bool, optional
        When ``True``, manage only profile JSON files directly under
        ``root`` using ``profiles-manifest.json``.
    initialize : bool, optional
        When ``True``, create ``root`` if absent, seed starter defaults on
        first launch, and recover any pending update journal.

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

        # Keep the lock outside the hashed tree so manifest replacement is
        # atomic without creating an unindexed file inside self.root.
        target = os.path.normcase(str(self.root / self.manifest_name))
        lock_key = hashlib.sha256(os.fsencode(target)).hexdigest()
        lock_path = (
            Path(tempfile.gettempdir()) / f'opencapture-state-{lock_key}.lock'
        )
        self.lock = storage_lock(lock_path)

        if not initialize:
            return

        self.root.mkdir(parents=True, exist_ok=True)
        with self.lock:
            if not self._manifest_path().exists():
                self._clear_staged_writes()
                self._initialize(profiles_only)
            else:
                manifest = self.manifest()
                self._clear_staged_writes(manifest['files'])
                self.finish_pending(manifest)

    def _manifest_path(self):
        return contained_path(self.root, self.manifest_name)

    def manifest(self) -> dict:
        return _checked_manifest(self._manifest_path(), self.profile_prefix)

    def manifest_for_update(self) -> dict:
        manifest = self.manifest()
        self.finish_pending(manifest)
        return manifest

    def _clear_staged_writes(self, indexed=()):
        if self.staging_dir is None:
            return

        folders = (
            self.root,
            contained_path(self.root, 'profiles'),
            contained_path(self.root, 'adapters'),
            contained_path(self.root, 'projects'),
        )
        pattern = re.escape(STATE_TEMP_PREFIX) + r'[a-z0-9_]{8}'

        for folder in folders:
            for path in folder.glob(f'{STATE_TEMP_PREFIX}*'):
                if not re.fullmatch(pattern, path.name):
                    continue

                file = path.relative_to(self.root).as_posix()
                if file not in indexed:
                    regular_file(path)
                    path.unlink()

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
            With status 409 if an update is pending, any indexed file is
            missing or modified, or an unindexed file exists in the tree.
        """
        with self.lock:
            manifest = self.manifest()
            if 'pending' in manifest:
                msg = (
                    'An interrupted update needs recovery. '
                    'Start OpenCapture and verify again.'
                )
                raise ProjectError(msg, 409)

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

    def project_registry_lock(self):
        directory = state_path(self.root, 'projects')
        locks = state_path(self.root, 'projects/locks')
        lock_file = 'projects/locks/registry.lock'
        locations = 'projects/locations.json'
        seed_files = ((lock_file, b''), (locations, b'{}\n'))

        with self.lock:
            manifest = self.manifest_for_update()
            directory.mkdir(exist_ok=True)
            locks.mkdir(exist_ok=True)
            added = []
            try:
                for name, contents in seed_files:
                    if name in manifest['files']:
                        continue
                    with state_path(self.root, name).open('xb') as target:
                        added.append(name)
                        target.write(contents)

                if added:
                    self.update_manifest(manifest, added=added)
            except (OSError, ProjectError):
                for name in added:
                    state_path(self.root, name).unlink(missing_ok=True)
                raise

        return storage_lock(state_path(self.root, lock_file), persistent=True)

    def project_locations(self) -> dict:
        file = 'projects/locations.json'
        with self.lock:
            _, contents = self.read(self.manifest(), file)
            return decode_record(contents, file)

    def save_project_locations(self, locations: dict) -> None:
        file = 'projects/locations.json'
        path = state_path(self.root, file)

        with self.lock:
            manifest = self.manifest_for_update()
            _, previous = self.read(manifest, file)
            write_record(path, locations, staging_dir=self.staging_dir)
            try:
                self.update_manifest(manifest, added=[file])
            except (OSError, ProjectError):
                write_bytes(path, previous, staging_dir=self.staging_dir)
                raise

    def profile_file(self, kind: str, record: dict) -> tuple[str, bytes]:
        identifier = re.sub(r'[^a-z0-9_-]+', '-', record['id'].lower())[:24]
        relative_file = f'{self.profile_prefix}{kind}-{identifier}.json'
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
        elif read_regular_file(destination) != contents:
            # Preserve the existing file and index the starter under its
            # content-derived name.
            relative_file, _ = self._version_path(relative_file, contents)
            self._stage(relative_file, contents)

        return relative_file

    @staticmethod
    def _version_path(file, contents):
        stem, suffix = file.rsplit('.', 1)
        digest = hashlib.sha256(contents).hexdigest()
        return f'{stem}-{digest}.{suffix}', digest

    def _stage(self, file, contents):
        path = state_path(self.root, file)
        if path.exists():
            if read_regular_file(path) != contents:
                msg = f'The existing copy of {file} has unexpected contents.'
                raise ProjectError(msg, 409)
            return

        write_bytes(path, contents, staging_dir=self.staging_dir)

    def finish_pending(self, manifest: dict) -> None:
        pending = manifest.pop('pending', None)
        if not pending:
            return

        file = pending['file']
        path = state_path(self.root, file)
        retained = ()
        if path.exists():
            if file_digest(path) != pending['sha256']:
                msg = f'An interrupted update left a modified file at {file}.'
                raise ProjectError(msg, 409)

            try:
                path.unlink()
            except OSError as error:
                _LOG.warning(
                    'Retaining %s in the OpenCapture manifest: %s',
                    file,
                    error,
                )
                retained = (file,)

        self.update_manifest(manifest, added=retained)

    def replace(
        self,
        manifest: dict,
        entries: dict,
        identifier: str,
        file: str | None,
        contents: bytes | None,
    ) -> None:
        previous = entries.get(identifier)
        updated = None
        prepared = self.manifest()

        if previous is not None:
            self.read(prepared, previous)

        try:
            if contents is None:
                del entries[identifier]
            else:
                updated = self._stage_update(
                    prepared,
                    previous,
                    file,
                    contents,
                )
                entries[identifier] = updated

            retired = (previous,) if previous and previous != updated else ()
            if retired:
                manifest['pending'] = {
                    'file': previous,
                    'sha256': prepared['files'][previous],
                }

            added = (updated,) if updated else ()
            self.update_manifest(manifest, added=added, removed=retired)
        except Exception:
            if 'pending' in prepared:
                try:
                    self.finish_pending(self.manifest())
                except (OSError, ProjectError):
                    _LOG.warning(
                        'An OpenCapture state update will finish on restart.',
                        exc_info=True,
                    )
            raise

        self.finish_pending(manifest)

    def _stage_update(self, manifest, previous, file, contents):
        updated, digest = self._version_path(file, contents)
        groups = [manifest['adapters'], *manifest['profiles'].values()]
        already_mapped = any(updated in group.values() for group in groups)

        if updated != previous and already_mapped:
            msg = (
                f'The managed file {updated} is already mapped to '
                'another entry.'
            )
            raise ProjectError(msg, 409)

        if updated not in manifest['files']:
            if state_path(self.root, updated).exists():
                msg = (
                    f'The managed file {updated} is already present '
                    'without an index.'
                )
                raise ProjectError(msg, 409)

            # Record the staged file before writing it so restart can discard
            # an orphan if the process terminates before commit.
            manifest['pending'] = {
                'file': updated,
                'sha256': digest,
            }
            self.update_manifest(manifest)

        self._stage(updated, contents)
        return updated
