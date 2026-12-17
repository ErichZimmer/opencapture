import csv
import json
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from io import SEEK_END, StringIO
from pathlib import Path
from uuid import UUID, uuid4

import imageio.v3 as iio
import numpy as np
from PIL import Image
from ruamel.yaml import YAML

from .adapters.camera import validate_frame_pixels
from .projects.folders import capture_destination
from .validation import ProjectError, settings_changes


__all__ = [
    'RunDataset',
    'read_frame',
]

_INDEX_FIELDS = (
    'path',
    'camera_slot',
    'acquisition_order',
    'sample',
    'exposure_role',
    'device_frame_id',
    'device_timestamp_ticks',
    'interframe_us',
)


def read_frame(path: Path | str) -> np.ndarray:
    """
    Read the first frame of a saved grayscale TIFF image as a NumPy array.

    Parameters
    ----------
    path : Path or str
        Path to a saved dataset TIFF file.

    Returns
    -------
    numpy.ndarray
        Two-dimensional array preserving the stored unsigned pixel dtype.

    Raises
    ------
    OSError
        If ``path`` cannot be opened or decoded as a TIFF image.
    """
    return iio.imread(path, plugin='pillow', index=0)


@contextmanager
def _output_file(path, *, stage_name=None, replace=False):
    output = path.with_name(stage_name) if stage_name else path
    stream = output.open('xb')
    try:
        with stream:
            yield stream

        if stage_name:
            if not replace and (path.exists() or path.is_symlink()):
                raise FileExistsError(path)
            output.replace(path)
    except BaseException:
        output.unlink(missing_ok=True)
        raise


def _write_tiff(path, pixels, metadata):
    with _output_file(path) as stream:
        iio.imwrite(
            stream,
            pixels,
            extension='.tif',
            plugin='pillow',
            compression='raw',
            tiffinfo={270: json.dumps(metadata)},
        )


def _yaml_bytes(document):
    dumper = YAML(typ='safe', pure=True)
    dumper.default_flow_style = False
    dumper.sort_base_mapping_type_on_output = False
    dumper.allow_unicode = True

    buffer = StringIO()
    dumper.dump(document, buffer)
    return buffer.getvalue().encode('utf-8')


def _index_append_offset(index):
    end = index.seek(0, SEEK_END)
    boundary = end
    while boundary:
        index.seek(boundary - 1)
        if index.read(1) == b'\n':
            if boundary < end:
                index.truncate(boundary)
            return boundary
        boundary -= 1

    raise OSError('The frame index has no complete header.')


def _frame_name(roles, acquisition_order, sample, exposure_role):
    if type(acquisition_order) is not int or acquisition_order < 1:
        raise ValueError('Acquisition order must be a positive integer.')

    if sample is not None and (type(sample) is not int or sample < 1):
        raise ValueError('Sample must be a positive integer when known.')

    if exposure_role is None:
        return f'unpaired_{acquisition_order:06d}.tif'

    if exposure_role not in roles or sample is None:
        msg = 'Supply a known sample and an exposure role from the plan.'
        raise ValueError(msg)

    if exposure_role in ('A', 'B'):
        return f'pair_{sample:06d}_{exposure_role.lower()}.tif'
    return f'frame_{sample:06d}.tif'


class _SampleCounter:
    def __init__(self, folder, slots, roles):
        self.folder = folder
        self.saved = dict.fromkeys(slots, 0)
        self.expected = {(slot, role) for slot in slots for role in roles}
        self.partial_samples = {}
        self.completed = 0
        self.first_image = None

    def record(self, path, slot, sample, role):
        if self.first_image is None:
            self.first_image = self.folder / path
        self.saved[slot] += 1
        if not sample:
            return

        sample_number = int(sample)
        identities = self.partial_samples.setdefault(sample_number, set())
        identities.add((slot, role))
        if identities == self.expected:
            self.completed += 1
            del self.partial_samples[sample_number]


class RunDataset:
    """
    Create and maintain one capture run directory, its TIFFs, and CSV index.

    Allocates a unique ``run_<id>`` directory under the validated capture
    destination, writes lossless grayscale TIFF frames with embedded JSON
    identity metadata, and appends committed rows atomically to
    ``frames.csv``.

    Parameters
    ----------
    plan : CapturePlan
        Frozen capture plan defining cameras, roles, and destination.
    roots : mapping of str to Path or str
        Trusted mapping of root identifiers to host directories.
    image_layout : str or None, optional
        Override image layout (``'Per camera'`` or ``'Single folder'``).
        Defaults to the layout stored in ``plan``.
    initialize_images : bool, optional
        When ``True`` (default), create ``images/`` and the ``frames.csv``
        header immediately.
    allocation_id : UUID or None, optional
        Preferred UUID for the ``run_<id>`` directory name. If it already
        exists on disk, a fresh UUID is allocated.

    Attributes
    ----------
    folder : Path
        Allocated ``run_<id>`` directory on disk.
    closed : bool
        ``True`` after ``close()`` has been called.

    Raises
    ------
    ProjectError
        If the image layout is invalid or the capture destination changed
        after plan validation.
    OSError
        If creating the run directory or initializing ``images/`` fails.
    """

    def __init__(
        self,
        plan,
        roots: Mapping[str, Path | str],
        image_layout: str | None = None,
        *,
        initialize_images: bool = True,
        allocation_id: UUID | None = None,
    ) -> None:
        snapshot = plan.as_dict()
        if image_layout is None:
            image_layout = snapshot.get('image_layout', 'Per camera')

        settings = settings_changes({'imageLayout': image_layout})
        self._per_camera = settings['imageLayout'] == 'Per camera'
        self._roles = snapshot['sequence']['frame_roles']
        self._interframe_us = snapshot['capture']['interframe_us']
        self._formats = {}
        self._rois = {}

        for camera in snapshot['cameras']:
            slot = camera['alias']
            self._formats[slot] = camera['pixel_format']
            self._rois[slot] = camera.get('roi')

        selection = snapshot['destination']
        destination = capture_destination(
            roots,
            selection['root'],
            selection['folder'],
        )
        if destination.parts != Path(selection['path']).parts:
            msg = 'The capture destination changed after validation.'
            raise ProjectError(msg)

        self.closed = False
        self.first_image = None

        while True:
            run_id = allocation_id or uuid4()
            self.folder = destination / f'run_{run_id.hex}'
            try:
                self.folder.mkdir()
            except FileExistsError:
                allocation_id = None
                continue
            break

        if initialize_images:
            self.initialize_images()

    def initialize_images(self) -> None:
        """
        Create the ``images/`` directory tree and ``frames.csv`` header.

        Creates ``images/`` inside ``self.folder``, adds one subdirectory per
        assigned camera slot under the ``'Per camera'`` layout, and writes
        the initial ``frames.csv`` column header. Intended for datasets
        constructed with ``initialize_images=False``.

        Raises
        ------
        FileExistsError
            If ``images/`` or ``frames.csv`` already exists on disk.
        OSError
            If creating directories or writing the header fails.
        """
        images = self.folder / 'images'
        images.mkdir()
        if self._per_camera:
            for slot in self._formats:
                (images / slot).mkdir()

        self._append_index_row(_INDEX_FIELDS, header=True)

    def close(self) -> None:
        """
        Mark the dataset closed to prevent additional frame or plan writes.

        Sets ``self.closed`` to ``True``. Subsequent calls to ``save_frame``
        or ``write_yaml('experiment.yaml', ...)`` raise ``ValueError``, while
        ``write_yaml('run.yaml', ...)`` remains permitted so final run
        reports can still be published.
        """
        self.closed = True

    def write_yaml(self, name: str, document: dict) -> None:
        """
        Atomically write ``experiment.yaml`` or ``run.yaml`` for this run.

        Parameters
        ----------
        name : {'experiment.yaml', 'run.yaml'}
            Metadata filename to write.
        document : dict
            YAML-serializable metadata mapping.

        Raises
        ------
        ValueError
            If ``name`` is unsupported or ``experiment.yaml`` is written
            after ``close()``.
        FileExistsError
            If ``experiment.yaml`` already exists in the run folder.
        OSError
            If staging or replacing the metadata file fails.
        """
        if name not in ('experiment.yaml', 'run.yaml'):
            raise ValueError('Unknown acquisition metadata file.')
        if self.closed and name != 'run.yaml':
            raise ValueError('The dataset is closed.')

        path = self.folder / name
        stage_name = f'{uuid4().hex}.tmp'
        with _output_file(
            path,
            stage_name=stage_name,
            replace=name == 'run.yaml',
        ) as stream:
            stream.write(_yaml_bytes(document))

    def report_matches(self, report: dict) -> bool:
        try:
            actual = (self.folder / 'run.yaml').read_bytes()
        except FileNotFoundError:
            return False

        return actual == _yaml_bytes(report)

    def reconcile_writes(
        self,
        outstanding: Iterable[dict],
    ) -> tuple[dict[str, int], int, set[tuple[str, int]]]:
        unindexed = {
            (item['camera_slot'], item['acquisition_order']): item
            for item in outstanding
        }
        counter = _SampleCounter(self.folder, self._formats, self._roles)
        self.first_image = None

        try:
            self._scan_committed_index(unindexed, counter)
            unpublished = self._reconcile_unindexed_tiffs(unindexed, counter)
        finally:
            self.first_image = counter.first_image

        return counter.saved, counter.completed, unpublished

    def _scan_committed_index(self, unindexed, counter):
        with (self.folder / 'frames.csv').open('r+b') as index:
            index.readline()
            while True:
                start = index.tell()
                line = index.readline()
                if not line:
                    break
                if not line.endswith(b'\n'):
                    index.truncate(start)
                    break

                row = next(csv.reader([line.decode('utf-8')]))
                path, slot, order, sample, role, *_ = row
                unindexed.pop((slot, int(order)), None)
                counter.record(path, slot, sample, role)

    def _reconcile_unindexed_tiffs(self, unindexed, counter):
        unpublished = set()
        for key, identity in unindexed.items():
            relative = self._frame_path(
                identity['camera_slot'],
                identity['acquisition_order'],
                identity['sample'],
                identity['exposure_role'],
            )
            try:
                stream = (self.folder / relative).open('rb')
            except FileNotFoundError:
                unpublished.add(key)
                continue

            with stream, Image.open(stream) as image:
                metadata = json.loads(image.tag_v2[270])

            slot = identity['camera_slot']
            expected_metadata = {
                **identity,
                'pixel_format': self._formats[slot],
                'path': relative.as_posix(),
            }
            if metadata != expected_metadata:
                msg = (
                    'TIFF identity differs from the pending write: '
                    f'{relative}'
                )
                raise ValueError(msg)

            self._append_frame_row(metadata)
            counter.record(
                relative,
                slot,
                identity['sample'],
                identity['exposure_role'],
            )

        return unpublished

    def _append_index_row(self, row, *, header=False):
        text = StringIO(newline='')
        csv.writer(text).writerow(row)
        record = text.getvalue().encode('utf-8')

        mode = 'xb' if header else 'r+b'
        with (self.folder / 'frames.csv').open(mode, buffering=0) as index:
            # A failed append may also have lost its rollback. Trim back to
            # the last newline so retries preserve previously committed rows.
            start = 0 if header else _index_append_offset(index)

            try:
                if index.write(record) != len(record):
                    raise OSError('Incomplete frame index write.')
            except OSError as error:
                try:
                    index.truncate(start)
                except OSError as rollback:
                    msg = (
                        f'{error}. Could not roll back the index: {rollback}'
                    )
                    raise OSError(msg) from error
                raise

    def _append_frame_row(self, metadata):
        fields = {**metadata, 'interframe_us': self._interframe_us}
        self._append_index_row([fields[key] for key in _INDEX_FIELDS])

    def _frame_path(
        self,
        camera_slot,
        acquisition_order,
        sample,
        exposure_role,
    ):
        name = _frame_name(
            self._roles,
            acquisition_order,
            sample,
            exposure_role,
        )
        if self._per_camera:
            return Path('images', camera_slot, name)
        return Path('images', f'{camera_slot}_{name}')

    def validate_pixels(self, camera_slot: str, pixels: np.ndarray) -> None:
        """
        Validate pixel shape, dtype, and ROI bounds for ``camera_slot``.

        Parameters
        ----------
        camera_slot : str
            Assigned camera slot alias.
        pixels : numpy.ndarray
            Candidate two-dimensional grayscale pixel array.

        Raises
        ------
        ValueError
            If ``camera_slot`` is unassigned or ``pixels`` does not match the
            planned pixel format or ROI.
        """
        if camera_slot not in self._formats:
            raise ValueError('Choose an assigned camera slot.')

        validate_frame_pixels(
            pixels,
            self._formats[camera_slot],
            self._rois[camera_slot],
        )

    def save_frame(
        self,
        pixels: np.ndarray,
        *,
        camera_slot: str,
        acquisition_order: int,
        sample: int | None,
        exposure_role: str | None,
        device_frame_id: int | None = None,
        device_timestamp_ticks: int | None = None,
    ) -> Path:
        """
        Publish a grayscale TIFF frame and append its row to ``frames.csv``.

        Parameters
        ----------
        pixels : numpy.ndarray
            Two-dimensional array of unsigned samples matching
            ``camera_slot``.
        camera_slot : str
            Assigned camera slot alias.
        acquisition_order : int
            One-based acquisition sequence index for ``camera_slot``.
        sample : int or None
            One-based sample number, or ``None`` when unresolved.
        exposure_role : str or None
            Plan exposure role (for example, ``'A'``, ``'B'``, or
            ``'single_exposure'``), or ``None`` for an unresolved exposure.
        device_frame_id : int or None, optional
            Optional camera-reported hardware frame identifier.
        device_timestamp_ticks : int or None, optional
            Optional camera-reported hardware timestamp in device ticks.

        Returns
        -------
        Path
            Path to the published TIFF file on disk.

        Raises
        ------
        ValueError
            If the dataset is closed or pixels/identities are invalid.
        FileExistsError
            If the target TIFF filename already exists.
        OSError
            If TIFF encoding or ``frames.csv`` appending fails.
        """
        if self.closed:
            raise ValueError('The dataset is closed.')

        self.validate_pixels(camera_slot, pixels)
        relative = self._frame_path(
            camera_slot,
            acquisition_order,
            sample,
            exposure_role,
        )
        metadata = {
            'path': relative.as_posix(),
            'camera_slot': camera_slot,
            'acquisition_order': acquisition_order,
            'sample': sample,
            'exposure_role': exposure_role,
            'pixel_format': self._formats[camera_slot],
            'device_frame_id': device_frame_id,
            'device_timestamp_ticks': device_timestamp_ticks,
        }
        path = self.folder / relative
        _write_tiff(path, pixels, metadata)
        self._append_frame_row(metadata)
        return path
