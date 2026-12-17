import math
import re
from pathlib import Path
from shutil import rmtree
from tempfile import mkdtemp

from PIL import Image

from ..preview import image_encoding_bits
from ..projects.store import contained_path
from ..validation import ProjectError


__all__ = [
    'CalibrationDataset',
    'FRAME_NAME',
]

FRAME_NAME = re.compile(
    r'(cam(?:[0-9]|1[01]))_cal_([0-9]{5,18})'
    r'(?:_z(-?[0-9]+(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?)(mm|µm|cm|m|in))?'
    r'\.tiff'
)


def _groups(folder):
    if not folder.exists():
        return []

    # A saved set keeps its directory identity when moved into history.
    directory = folder.stat()
    set_id = f'{directory.st_dev}:{directory.st_ino}'
    groups = {}

    for path in folder.iterdir():
        match = FRAME_NAME.fullmatch(path.name)
        if not match or not contained_path(folder, path.name).is_file():
            continue

        slot, digits, position, units = match.groups()
        number = int(digits)
        z = None
        if position is not None:
            z = float(position)
            if not math.isfinite(z):
                continue

        if number not in groups:
            groups[number] = {
                'setId': set_id,
                'number': number,
                'z': z,
                'units': units,
                'frames': [],
            }

        group = groups[number]
        duplicate_slot = any(
            frame['slot'] == slot for frame in group['frames']
        )
        if (group['z'], group['units']) != (z, units) or duplicate_slot:
            msg = f'Conflicting calibration TIFFs for capture {number}.'
            raise ProjectError(msg)

        group['frames'].append({
            'slot': slot,
            'path': f'calibration/{path.name}',
        })

    for group in groups.values():
        group['frames'].sort(key=lambda frame: int(frame['slot'][3:]))

    return [groups[number] for number in sorted(groups, reverse=True)]


def _write_frame(path, image):
    # MaxSampleValue preserves the preview scale for sub-16-bit sensors.
    default_bits = 8 if image.mode == 'L' else 16
    bits = image.info.get('sensorBits', default_bits)
    tags = {281: 2**bits - 1}
    image.save(path, format='TIFF', compression='raw', tiffinfo=tags)

    with path.open('rb') as stream, Image.open(stream) as stored:
        valid = (
            stored.format == 'TIFF'
            and stored.mode in ('L', 'I;16', 'I;16L')
            and stored.size == image.size
            and stored.tobytes() == image.tobytes()
        )
        if not valid:
            msg = f'TIFF verification failed for {path.name}.'
            raise OSError(msg)


class CalibrationDataset:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def groups(self) -> list[dict]:
        return _groups(self.folder)

    def frame(
        self,
        number: int,
        slot: str,
        set_id: str,
        selected_path: str,
    ) -> Image.Image:
        for group in self.groups():
            if group['setId'] != set_id or group['number'] != number:
                continue

            for frame in group['frames']:
                if frame['slot'] != slot or frame['path'] != selected_path:
                    continue

                path = contained_path(self.folder, Path(frame['path']).name)
                with path.open('rb') as stream, Image.open(stream) as image:
                    original = image.copy()
                    bits = image_encoding_bits(image)
                    if bits is not None:
                        original.info['sensorBits'] = bits
                    return original

        msg = 'The saved calibration set has changed.'
        raise ProjectError(msg, 409)

    def save(self, retained) -> list[dict]:
        retained = tuple(retained)
        if not retained:
            raise ProjectError('Retain at least one group before saving.')

        stage = Path(mkdtemp(dir=self.folder.parent, prefix='.cal-'))
        try:
            for number, (group, images) in enumerate(retained, start=1):
                if not images:
                    raise ProjectError('Cannot save an empty capture group.')

                z = group['z']
                suffix = '' if z is None else f"_z{z}{group['units']}"
                for slot, image in images.items():
                    name = f'{slot}_cal_{number:05d}{suffix}.tiff'
                    if not FRAME_NAME.fullmatch(name):
                        raise ProjectError('Invalid calibration frame name.')
                    _write_frame(stage / name, image)

            saved = _groups(stage)
            self._replace(stage)
        except Exception:
            rmtree(stage)
            raise

        return saved

    def _replace(self, stage):
        current = contained_path(self.folder.parent, 'calibration')
        if not current.exists():
            stage.rename(current)
            return

        if not any(current.iterdir()):
            # New projects already have an empty calibration directory.
            current.rmdir()
            try:
                stage.rename(current)
            except OSError:
                current.mkdir()
                raise
            return

        history = contained_path(self.folder.parent, 'calibration_history')
        history.mkdir(exist_ok=True)

        next_number = 0
        for entry in history.iterdir():
            match = re.fullmatch(r'calibration_([0-9]+)', entry.name)
            if match:
                next_number = max(next_number, int(match[1]) + 1)

        archive = contained_path(history, f'calibration_{next_number}')
        current.rename(archive)
        try:
            stage.rename(current)
        except OSError:
            archive.rename(current)
            raise
