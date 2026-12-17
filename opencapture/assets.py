import hashlib
import json
import re
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath


__all__ = [
    'verify_hashes',
    'verify_starter',
    'verify_vendor',
]

_MANIFEST_ENTRY = re.compile(r'([0-9a-f]{64})  (.+)')
_CACHE_SUFFIXES = ('.pyc', '.pyo', '.pyd')


def verify_vendor(directory: Path) -> int:
    manifest = directory / 'manifest.sha256'
    records = {}

    for line in manifest.read_text(encoding='utf-8').splitlines():
        match = _MANIFEST_ENTRY.fullmatch(line)
        if not match:
            raise ValueError('Malformed vendor SHA-256 manifest entry.')

        digest, name = match.groups()
        path = PurePosixPath(name)
        unsafe_path = (
            path.is_absolute()
            or '..' in path.parts
            or name != path.as_posix()
        )
        if unsafe_path or name in records:
            msg = f'Unsafe or duplicate vendor asset name: {name}'
            raise ValueError(msg)

        records[name] = digest

    return verify_hashes(directory, manifest, records, 'vendor')


def verify_starter(directory: Path) -> int:
    manifest = directory / 'manifest.json'
    data = json.loads(manifest.read_bytes())

    return verify_hashes(
        directory,
        manifest,
        data['files'],
        'starter',
        _CACHE_SUFFIXES,
    )


def verify_hashes(
    directory: Path,
    manifest: Path,
    records: Mapping[str, str],
    label: str,
    excluded_suffixes: Iterable[str] = (),
) -> int:
    excluded = tuple(excluded_suffixes)
    assets = {}
    for file in directory.rglob('*'):
        if (
            not file.is_file()
            or file == manifest
            or file.suffix in excluded
        ):
            continue
        assets[file.relative_to(directory).as_posix()] = file

    if not records or assets.keys() != records.keys():
        msg = (
            f'The {label} directory and SHA-256 manifest contain '
            'different files.'
        )
        raise ValueError(msg)

    for name, file in assets.items():
        with file.open('rb') as source:
            digest = hashlib.file_digest(source, 'sha256').hexdigest()
        if digest != records[name]:
            msg = f'{label.capitalize()} SHA-256 mismatch: {name}'
            raise ValueError(msg)

    return len(assets)


def _main(argv):
    package = Path(__file__).parent
    vendor = verify_vendor(package / 'static' / 'vendor')
    starter = verify_starter(package / 'defaults')

    if len(argv) == 1:
        verify_vendor(Path(argv[0]))

    print(f'Verified {vendor} vendor files and {starter} starter files.')


if __name__ == '__main__':
    _main(sys.argv[1:])
