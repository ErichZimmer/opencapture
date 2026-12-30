import math
import os
import time
from collections import deque
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import unquote

import numpy as np
from genicam import genapi, gentl
from harvesters.core import Callback, ParameterKey, ParameterSet
from harvesters.util.pfnc import dict_by_ints
from PIL import Image

from opencapture.adapters.camera import (
    DEFAULT_DRAIN_TIMEOUT,
    CameraAdapter,
    Frame,
    StreamEvent,
    sensor_requested,
)
from opencapture.adapters.cti import (
    camera_route,
    open_producer,
    producer_paths,
)
from opencapture.validation import ProjectError, gentl_identity


__all__ = [
    'GenICamAdapter',
    'GenTLStream',
    'camera_adapter',
]

_MONO_DTYPES = {
    'Mono8': np.dtype('uint8'),
    'Mono10': np.dtype('uint16'),
    'Mono12': np.dtype('uint16'),
    'Mono16': np.dtype('uint16'),
}
_SEQUENCER_CONFIG_NODES = (
    'SequencerSetSelector',
    'SequencerPathSelector',
    'SequencerTriggerSource',
    'SequencerSetNext',
    'SequencerSetSave',
)


class _IncompleteBuffer(Callback):
    def __init__(self, events):
        self._events = events

    def emit(self, context):
        self._events.append(StreamEvent.OVERFLOW)


def _buffer_info(buffer, name, default=None):
    try:
        return getattr(buffer, name)
    except (gentl.NotAvailableException, gentl.NotImplementedException):
        return default


def _resolve_mono_dtype(buffer, pixel_format):
    format_name = dict_by_ints.get(pixel_format)
    dtype = _MONO_DTYPES.get(format_name)
    if dtype is None:
        msg = f'Unsupported GenTL pixel format {pixel_format:#010x}.'
        raise ValueError(msg)

    if dtype.itemsize != 2:
        return dtype

    endian = _buffer_info(buffer, 'pixel_endianness')
    if endian == gentl.PIXELENDIANNESS_IDS.PIXELENDIANNESS_BIG:
        return dtype.newbyteorder('>')
    if endian == gentl.PIXELENDIANNESS_IDS.PIXELENDIANNESS_LITTLE:
        return dtype.newbyteorder('<')
    if buffer.tl_type == 'U3V':
        return dtype.newbyteorder('<')

    msg = 'Producer did not identify the sample byte order.'
    raise ValueError(msg)


def _copy_image(buffer, output):
    pixel_format, width, height = output
    payload_type = buffer.payload_type
    valid_payloads = (
        gentl.PAYLOADTYPE_INFO_IDS.PAYLOAD_TYPE_IMAGE,
        gentl.PAYLOADTYPE_INFO_IDS.PAYLOAD_TYPE_CHUNK_DATA,
    )
    if payload_type not in valid_payloads:
        raise ValueError('Expected a GenTL image payload.')

    if (buffer.pixel_format, buffer.width, buffer.height) != output:
        msg = 'Delivered format or size differs from the configured image.'
        raise ValueError(msg)

    dtype = _resolve_mono_dtype(buffer, pixel_format)
    itemsize = dtype.itemsize
    stride = width * itemsize + _buffer_info(buffer, 'padding_x', 0)
    filled = buffer.size_filled
    offset = _buffer_info(buffer, 'image_offset')
    if offset is None:
        plain_image = (
            payload_type == gentl.PAYLOADTYPE_INFO_IDS.PAYLOAD_TYPE_IMAGE
        )
        if not plain_image or height * stride != filled:
            raise ValueError('Producer did not identify the image offset.')
        offset = 0

    pixel_end = offset + (height - 1) * stride + width * itemsize
    if pixel_end > filled:
        raise ValueError('Incomplete image in the GenTL buffer.')

    view = np.ndarray(
        (height, width),
        dtype=dtype,
        buffer=buffer.raw_buffer,
        offset=offset,
        strides=(stride, itemsize),
    )
    return view.astype(dtype.newbyteorder('='), order='C', copy=True)


def _deduplicate_paths(paths):
    seen = set()
    unique = []
    for raw_path in paths:
        resolved = Path(raw_path).resolve()
        key = os.path.normcase(str(resolved))
        if key not in seen:
            seen.add(key)
            unique.append(resolved)

    return unique


def _gentl64_producers():
    raw = os.environ.get('GENICAM_GENTL64_PATH', '')
    entries = [
        part.strip().strip('"')
        for part in raw.split(os.pathsep)
        if part.strip().strip('"')
    ]

    discovered = []
    for entry in entries:
        path = Path(entry).expanduser()
        if path.is_file() and path.suffix.lower() == '.cti':
            discovered.append(path)
        elif path.is_dir():
            for candidate in path.glob('*.cti'):
                if candidate.is_file():
                    discovered.append(candidate)

    unique = _deduplicate_paths(discovered)
    unique.sort(key=lambda path: (path.name.casefold(), str(path)))
    return unique


def _frame_id_skipped(last_id, frame_id, buffer):
    if frame_id is None or last_id is None:
        return False
    if frame_id == last_id + 1:
        return False

    # GigE Vision 16-bit block IDs wrap from 65535 back to 1 (0 is reserved).
    if last_id == 65535 and frame_id == 1 and buffer.tl_type == 'GEV':
        return False
    return True


def _enum_entry_available(node, name: str) -> bool:
    getter = getattr(node, 'get_entry_by_name', None)
    if getter is not None:
        try:
            entry = getter(name)
        except Exception:
            return False
        return entry is not None and genapi.is_available(entry)

    return name in getattr(node, 'symbolics', ())


def _numeric_tolerance(node, default: float = 0.0) -> float:
    has_inc = getattr(node, 'has_inc', None)
    if callable(has_inc) and has_inc():
        return float(node.inc) / 2 + 1e-6
    return default


class GenICamAdapter(CameraAdapter):
    @classmethod
    def discover_producers(cls) -> list[Path]:
        return _gentl64_producers()

    @classmethod
    def producer_paths(cls, state=None) -> list[Path]:
        combined = (*producer_paths(state), *cls.discover_producers())
        return _deduplicate_paths(combined)

    def __init__(self, state=None) -> None:
        self.state = state
        self.resources = ExitStack()
        self.acquirer = None
        self.nodes = None
        self.undo = []
        self.serial = None
        self.route = None
        self.shutter_mode = 'single'

    @classmethod
    def from_state(cls, state=None) -> 'GenICamAdapter':
        return cls(state)

    @classmethod
    def scan(
        cls,
        producers: Sequence[Path] | None = None,
    ) -> tuple[list[dict], list[str]]:
        from opencapture.adapters.discovery import scan_genicam

        if producers is None:
            producers = cls.producer_paths()
        return scan_genicam(producers)

    def _resolve(self, assignment, paths):
        serial = assignment['serial']
        identifier = assignment.get('device_id')
        if identifier is not None:
            identity = gentl_identity(identifier)
            if identity is None or identity[1] != serial:
                msg = (
                    'The GenTL ID conflicts with the saved camera identity.'
                )
                raise ProjectError(msg)
            return identifier

        records, issues = self.scan(paths)
        matches = [row['id'] for row in records if row['serial'] == serial]
        if len(matches) != 1:
            problem = 'ambiguous' if matches else 'unavailable'
            msg = ' '.join([f'Camera {serial} is {problem}.', *issues])
            raise ProjectError(msg)
        return matches[0]

    def _attach(self, paths, serial):
        parts = self.route.split(':')
        bundle, filename, _, device_id = map(unquote, parts[1:5])
        path = None
        for candidate in paths:
            if (candidate.parent.name, candidate.name) == (bundle, filename):
                path = candidate
                break

        if path is None:
            msg = f'Managed producer {bundle}/{filename} is unavailable.'
            raise ProjectError(msg)

        with ExitStack() as resources:
            producer = resources.enter_context(open_producer(path))
            matches = [
                info
                for info in producer.device_info_list
                if (
                    info.id_ == device_id
                    and camera_route(path, info) == self.route
                )
            ]
            if len(matches) != 1:
                problem = 'ambiguous' if matches else 'unavailable'
                msg = f'Camera {serial} on {filename} is {problem}.'
                raise ProjectError(msg)

            config = ParameterSet(
                {
                    ParameterKey.ENABLE_EVENT_MONITOR: True,
                    ParameterKey.TIMEOUT_PERIOD_ON_UPDATE_EVENT_DATA_CALL: 1,
                }
            )
            self.acquirer = producer.create(matches[0], config=config)
            self.resources = resources.pop_all()

        self.nodes = self.acquirer.remote_device.node_map

    def _check_lock(self) -> bool:
        mode = self.optional('SequencerMode')
        return mode is not None and mode.value == 'On'

    def _require_unlocked(self) -> None:
        if self._check_lock():
            msg = (
                f'{self.serial}: sequencer is locked; unlock before '
                'modifying camera settings.'
            )
            raise RuntimeError(msg)

    def _disable_sequencer(self) -> None:
        config_mode = self.optional('SequencerConfigurationMode')
        if config_mode is not None and config_mode.value != 'Off':
            config_mode.value = 'Off'

        mode = self.optional('SequencerMode')
        if mode is not None and mode.value != 'Off':
            mode.value = 'Off'

    def _unlock_sequencer(self) -> None:
        mode = self.optional('SequencerMode')
        if mode is None:
            msg = f'{self.serial}: SequencerMode is unavailable.'
            raise ValueError(msg)
        if mode.value != 'Off':
            mode.value = 'Off'

        config_mode = self.optional('SequencerConfigurationMode')
        if config_mode is None:
            msg = f'{self.serial}: SequencerConfigurationMode is unavailable.'
            raise ValueError(msg)
        if config_mode.value != 'On':
            config_mode.value = 'On'

    def _lock_sequencer(self) -> None:
        config_mode = self.optional('SequencerConfigurationMode')
        if config_mode is not None and config_mode.value != 'Off':
            config_mode.value = 'Off'

        mode = self.optional('SequencerMode')
        if mode is None:
            msg = f'{self.serial}: SequencerMode is unavailable.'
            raise ValueError(msg)
        if mode.value != 'On':
            mode.value = 'On'

    def _reset_to_default(self) -> None:
        self._disable_sequencer()
        selector = self.optional('UserSetSelector')
        loader = self.optional('UserSetLoad')
        if (
            selector is not None
            and loader is not None
            and _enum_entry_available(selector, 'Default')
        ):
            selector.value = 'Default'
            loader.execute()
        self.undo.clear()

    def connect(self, assignment: dict) -> None:
        paths = self.producer_paths(self.state)
        self.serial = assignment['serial']
        self.route = self._resolve(assignment, paths)
        self._attach(paths, self.serial)
        self._reset_to_default()

        defaults = (
            ('AcquisitionMode', 'Continuous'),
            ('AcquisitionFrameRateEnable', False),
            ('ExposureMode', 'Timed'),
            ('ExposureAuto', 'Off'),
            ('GainAuto', 'Off'),
        )
        for name, value in defaults:
            if self.optional(name) is not None:
                self.set_feature(name, value)

        selector = self.optional('TriggerSelector')
        if selector is not None:
            for trigger in selector.symbolics:
                if not _enum_entry_available(selector, trigger):
                    continue
                self.set_feature('TriggerSelector', trigger)
                if self.optional('TriggerMode') is not None:
                    self.set_feature('TriggerMode', 'Off')
            if _enum_entry_available(selector, 'FrameStart'):
                self.set_feature('TriggerSelector', 'FrameStart')
        elif self.optional('TriggerMode') is not None:
            self.set_feature('TriggerMode', 'Off')

    def optional(self, name: str):
        node = getattr(self.nodes, name, None)
        if node is not None and genapi.is_available(node):
            return node
        return None

    def set_feature(self, name: str, value, *, tolerance: float = 0):
        node = self.optional(name)
        if node is None:
            msg = f'{self.serial}: {name} is unavailable.'
            raise ValueError(msg)

        previous = node.value
        if previous != value:
            # Record every selector transition to restore banked features
            # and dependent ROI limits in reverse configuration order.
            self.undo.append((name, previous))
            node.value = value

        actual = node.value
        within_tolerance = tolerance and math.isclose(
            actual,
            value,
            abs_tol=tolerance,
        )
        if actual != value and not within_tolerance:
            msg = f'{name}={value!r} read back {actual!r}.'
            raise ValueError(msg)

        return actual

    def restore(self, checkpoint: int) -> None:
        while len(self.undo) > checkpoint:
            name, value = self.undo[-1]
            node = getattr(self.nodes, name)
            if node.value != value:
                node.value = value
            if node.value != value:
                msg = f'Could not restore {name}={value!r}.'
                raise RuntimeError(msg)
            self.undo.pop()

    def close(self) -> None:
        try:
            if self.acquirer is not None:
                self.acquirer.stop()
                self._reset_to_default()
        finally:
            if self.acquirer is not None:
                self.acquirer.destroy()
                self.acquirer = None
                self.nodes = None
            self.undo.clear()
            self.resources.close()

    def configure_shutter(self, mode: str) -> None:
        if mode == 'piv_fixed':
            msg = (
                'GenICam PIV shutter uses an adjustable first exposure; '
                'disable Fixed Exposures in the camera profile.'
            )
            raise ValueError(msg)
        if mode not in ('single', 'piv_adjustable'):
            msg = f'Unsupported shutter mode {mode!r}.'
            raise ValueError(msg)

        self.shutter_mode = mode

    def _check_bit_depth(self, pixel_format: str) -> None:
        if pixel_format not in _MONO_DTYPES:
            msg = f'Unsupported monochrome format {pixel_format}.'
            raise ValueError(msg)

        node = self.optional('PixelFormat')
        if node is None or not _enum_entry_available(node, pixel_format):
            msg = f'PixelFormat {pixel_format} is unavailable.'
            raise ValueError(msg)

    def _set_bit_depth(self, pixel_format: str) -> None:
        self._require_unlocked()
        self.set_feature('PixelFormat', pixel_format)

    def _check_gain(self, gain_db: float) -> None:
        gain = self.optional('Gain')
        if gain is None:
            return super()._check_gain(gain_db)

        if not gain.min <= gain_db <= gain.max:
            msg = f'Gain {gain_db} dB outside {gain.min} to {gain.max} dB.'
            raise ValueError(msg)

    def _set_gain(self, gain_db: float) -> None:
        self._require_unlocked()
        if self.optional('GainAuto') is not None:
            self.set_feature('GainAuto', 'Off')

        gain = self.optional('Gain')
        if gain is None:
            return super()._set_gain(gain_db)

        tolerance = _numeric_tolerance(gain, default=0.05 + 1e-6)
        self.set_feature('Gain', gain_db, tolerance=tolerance)

    def _check_binning(self, enabled: bool) -> None:
        if not enabled:
            return

        selector = self.optional('BinningSelector')
        if selector is None or not _enum_entry_available(selector, 'Sensor'):
            msg = 'Sensor Binning is unavailable on this camera.'
            raise ValueError(msg)

        for axis in ('BinningHorizontal', 'BinningVertical'):
            node = self.optional(axis)
            if node is None or not node.min <= 2 <= node.max:
                msg = f'{axis} does not support 2× Sensor Binning.'
                raise ValueError(msg)

    def _set_binning(self, enabled: bool) -> None:
        if not enabled:
            return

        self._require_unlocked()
        self.set_feature('BinningSelector', 'Sensor')
        self._check_resolution()
        for name in ('Width', 'Height'):
            self.set_feature(name, getattr(self.nodes, name).min)

        for axis in ('BinningHorizontal', 'BinningVertical'):
            self.set_feature(axis, 2)
            mode_name = axis + 'Mode'
            if self.optional(mode_name) is not None:
                self.set_feature(mode_name, 'Sum')

    def _verify_binning(self) -> None:
        if self.nodes.BinningSelector.value != 'Sensor':
            raise ValueError('Camera changed the selected binning stage.')

        for axis in ('BinningHorizontal', 'BinningVertical'):
            mode = self.optional(axis + 'Mode')
            sum_mode = mode is None or mode.value == 'Sum'
            if getattr(self.nodes, axis).value != 2 or not sum_mode:
                msg = f'{axis} did not retain 2× Sensor Sum.'
                raise ValueError(msg)

    def _check_resolution(self) -> tuple[int, int]:
        self._require_unlocked()
        for name in ('OffsetX', 'OffsetY'):
            if self.optional(name) is not None:
                self.set_feature(name, 0)
        return self.nodes.Width.max, self.nodes.Height.max

    def _check_roi(
        self,
        roi: dict | None,
        resolution: tuple[int, int],
    ) -> None:
        if roi is None:
            return

        max_width, max_height = resolution
        x = roi['xStart']
        y = roi['yStart']
        width = roi['xEnd'] - x
        height = roi['yEnd'] - y
        in_bounds = (
            x >= 0
            and y >= 0
            and width > 0
            and height > 0
            and x + width <= max_width
            and y + height <= max_height
        )
        if not in_bounds:
            msg = f'ROI exceeds sensor resolution {max_width} × {max_height}.'
            raise ValueError(msg)

    def _set_roi(
        self,
        roi: dict | None,
        resolution: tuple[int, int],
    ) -> None:
        self._require_unlocked()
        width, height = resolution
        x = 0
        y = 0
        if roi is not None:
            x = roi['xStart']
            y = roi['yStart']
            width = roi['xEnd'] - x
            height = roi['yEnd'] - y

        settings = {'Width': width, 'Height': height}
        for name, value in (('OffsetX', x), ('OffsetY', y)):
            if value or self.optional(name) is not None:
                settings[name] = value

        for name, value in settings.items():
            self.set_feature(name, value)
        for name, value in settings.items():
            if getattr(self.nodes, name).value != value:
                raise ValueError(f'{name} did not retain {value}.')

    def _check_exposure(self, exposure_us: float) -> None:
        exposure = self.optional('ExposureTime')
        if exposure is None:
            msg = f'{self.serial}: ExposureTime is unavailable.'
            raise ValueError(msg)
        if not exposure.min <= exposure_us <= exposure.max:
            msg = (
                f'Exposure {exposure_us} µs outside '
                f'{exposure.min} to {exposure.max} µs.'
            )
            raise ValueError(msg)

    def _set_exposure(self, exposure_us: float) -> None:
        self._require_unlocked()
        exposure = self.nodes.ExposureTime
        tolerance = _numeric_tolerance(exposure, default=1e-3)
        self.set_feature('ExposureTime', exposure_us, tolerance=tolerance)

    def _get_pin_info(self, line: str) -> str | None:
        selector = self.optional('LineSelector')
        if selector is None or not _enum_entry_available(selector, line):
            return None

        self.set_feature('LineSelector', line)
        line_mode = self.optional('LineMode')
        if line_mode is None:
            return None

        can_in = _enum_entry_available(line_mode, 'Input')
        can_out = _enum_entry_available(line_mode, 'Output')
        if can_in and can_out:
            return 'both'
        if can_in:
            return 'input'
        if can_out:
            return 'output'
        return None

    def _set_trigger_pin(
        self,
        line: str,
        activation: str,
        *,
        burst: bool = False,
    ) -> dict:
        self._require_unlocked()
        pin_info = self._get_pin_info(line)
        if pin_info == 'output':
            msg = f'{self.serial}: {line} is output-only.'
            raise ValueError(msg)
        if pin_info == 'both':
            self.set_feature('LineSelector', line)
            self.set_feature('LineMode', 'Input')

        applied = {}
        if burst:
            selector = self.optional('TriggerSelector')
            has_burst = selector is not None and _enum_entry_available(
                selector,
                'FrameBurstStart',
            )
            if not has_burst:
                msg = f'{self.serial}: FrameBurstStart is unavailable.'
                raise ValueError(msg)

            if _enum_entry_available(selector, 'FrameStart'):
                self.set_feature('TriggerSelector', 'FrameStart')
                self.set_feature('TriggerMode', 'Off')

            applied['TriggerSelector'] = self.set_feature(
                'TriggerSelector',
                'FrameBurstStart',
            )
            self.set_feature('TriggerMode', 'Off')
            applied['TriggerSource'] = self.set_feature('TriggerSource', line)
            applied['TriggerActivation'] = self.set_feature(
                'TriggerActivation',
                activation,
            )
            applied['AcquisitionBurstFrameCount'] = self.set_feature(
                'AcquisitionBurstFrameCount',
                2,
            )
            applied['TriggerMode'] = self.set_feature('TriggerMode', 'On')
            return applied

        selector = self.optional('TriggerSelector')
        if selector is not None and _enum_entry_available(
            selector,
            'FrameStart',
        ):
            applied['TriggerSelector'] = self.set_feature(
                'TriggerSelector',
                'FrameStart',
            )
        applied['TriggerMode'] = self.set_feature('TriggerMode', 'Off')
        applied['TriggerSource'] = self.set_feature('TriggerSource', line)
        applied['TriggerActivation'] = self.set_feature(
            'TriggerActivation',
            activation,
        )
        return applied

    def _get_second_exposure(self) -> float:
        rate_node = self.optional('ResultingFrameRate')
        if rate_node is None:
            rate_node = self.optional('ResultingFrameRateAbs')
        if rate_node is None:
            msg = f'{self.serial}: ResultingFrameRate is unavailable.'
            raise ValueError(msg)

        frame_rate = float(rate_node.value)
        if frame_rate <= 0:
            msg = f'{self.serial}: ResultingFrameRate must be positive.'
            raise ValueError(msg)

        return 1_000_000.0 / frame_rate

    def _write_sequencer_exposure(self, exposure_us: float) -> None:
        node = self.optional('ExposureTime')
        if node is None:
            msg = f'{self.serial}: ExposureTime is unavailable.'
            raise ValueError(msg)

        clamped = min(
            max(float(exposure_us), float(node.min)),
            float(node.max),
        )
        tolerance = _numeric_tolerance(node, default=1.0)
        node.value = clamped
        actual = float(node.value)
        if not math.isclose(actual, clamped, abs_tol=tolerance):
            msg = f'ExposureTime={clamped!r} read back {actual!r}.'
            raise ValueError(msg)

    def _setup_sequencer_exposure_1(self, exposure_us: float) -> None:
        self.nodes.SequencerSetSelector.value = 0
        self._write_sequencer_exposure(exposure_us)

        self.nodes.SequencerPathSelector.value = 0
        source = self.nodes.SequencerTriggerSource
        if _enum_entry_available(source, 'SoftwareSignal1'):
            source.value = 'SoftwareSignal1'
        elif _enum_entry_available(source, 'Off'):
            source.value = 'Off'

        self.nodes.SequencerPathSelector.value = 1
        source.value = 'FrameStart'
        self.nodes.SequencerSetNext.value = 1

        self.nodes.SequencerSetSave.execute()

    def _setup_sequencer_exposure_2(self, exposure_us: float) -> None:
        self.nodes.SequencerSetSelector.value = 1
        self._write_sequencer_exposure(exposure_us)

        self.nodes.SequencerPathSelector.value = 1
        self.nodes.SequencerSetNext.value = 0

        self.nodes.SequencerSetSave.execute()

    def _setup_sequencer(self, exp1_us: float, exp2_us: float) -> None:
        self._unlock_sequencer()
        try:
            missing = [
                name
                for name in _SEQUENCER_CONFIG_NODES
                if self.optional(name) is None
            ]
            if missing:
                names = ', '.join(missing)
                msg = (
                    f'{self.serial}: PIV sequencer requires unavailable '
                    f'features ({names}).'
                )
                raise ValueError(msg)

            self._setup_sequencer_exposure_1(exp1_us)
            self._setup_sequencer_exposure_2(exp2_us)
            start_set = self.optional('SequencerSetStart')
            if start_set is not None:
                start_set.value = 0
        except Exception:
            self._disable_sequencer()
            raise

        self._lock_sequencer()

    def _set_exposure_1(self, exposure_us: float) -> None:
        self._unlock_sequencer()
        try:
            self.nodes.SequencerSetSelector.value = 0
            loader = self.optional('SequencerSetLoad')
            if loader is not None:
                loader.execute()
            self._write_sequencer_exposure(exposure_us)
            self.nodes.SequencerSetSave.execute()
        except Exception:
            self._disable_sequencer()
            raise

        self._lock_sequencer()

    def check_capture_timing(
        self,
        assignment: dict,
        mode: str,
        interframe_us: int | float | None = None,
    ) -> None:
        if mode != 'double_exposure_ab':
            return

        profile = assignment.get('profile') or {}
        timings = profile.get('timingByDepth') or {}
        timing = timings.get(assignment['pixel_format']) or {}
        gap = float(timing.get('minInterframeUs') or 0)
        readout_us = self._get_second_exposure()
        shutter_mode = assignment.get('shutter_mode', 'single')

        if shutter_mode == 'single':
            minimum = max(0.0, readout_us - gap)
            exposure_us = float(assignment['exposure_us'])
            if exposure_us < minimum:
                slot = assignment['alias']
                msg = (
                    f'{slot} ({self.serial}) Exposure: double exposure '
                    f'without PIV shutter requires at least {minimum:.1f} µs '
                    f'for the current ROI and bit depth (got '
                    f'{exposure_us:g} µs).'
                )
                raise ValueError(msg)
            return

        if shutter_mode == 'piv_adjustable' and interframe_us is not None:
            maximum = gap + readout_us
            if float(interframe_us) > maximum:
                slot = assignment['alias']
                msg = (
                    f'{slot} ({self.serial}) Timing: interframe time '
                    f'{interframe_us:g} µs exceeds the second exposure '
                    f'window ({maximum:.1f} µs for the current ROI and bit '
                    'depth).'
                )
                raise ValueError(msg)

    @property
    def exposure_us(self) -> float:
        return self.nodes.ExposureTime.value

    @property
    def exposure_limits(self) -> tuple[float, float]:
        exposure = self.nodes.ExposureTime
        return exposure.min, exposure.max

    @property
    def pixel_format(self) -> str:
        return self.nodes.PixelFormat.value

    def output(self) -> tuple[int, int, int]:
        return (
            self.nodes.PixelFormat.get_int_value(),
            self.nodes.Width.value,
            self.nodes.Height.value,
        )

    def start(self) -> None:
        if len(self.acquirer.data_streams) != 1:
            msg = 'Expected one GenTL image stream per camera.'
            raise ValueError(msg)
        self.acquirer.start()

    def preview(self) -> Image.Image:
        self._require_unlocked()
        checkpoint = len(self.undo)
        try:
            self.set_feature('TriggerMode', 'Off')
            self.set_feature('TriggerSource', 'Software')
            self.set_feature('TriggerMode', 'On')
            output = self.output()
            self.start()
            self.nodes.TriggerSoftware.execute()

            timeout = 1 + self.exposure_us / 1_000_000
            buffer = self.acquirer.try_fetch(timeout=timeout, is_raw=True)
            if buffer is None:
                msg = f'{self.serial}: software trigger timed out.'
                raise TimeoutError(msg)

            try:
                pixels = _copy_image(buffer, output)
            finally:
                buffer.parent.queue_buffer(buffer)

            image = Image.fromarray(pixels)
            image.info['sensorBits'] = int(self.pixel_format[4:])
            return image
        finally:
            self.acquirer.stop()
            self.restore(checkpoint)

    def create_stream(
        self,
        assignment: dict,
        roles,
        cancelled=None,
    ) -> 'GenTLStream':
        return GenTLStream(self, assignment, roles, cancelled)


class GenTLStream:
    requires_complete_sequence = True

    def __init__(
        self,
        adapter: GenICamAdapter,
        assignment: dict,
        roles,
        cancelled=None,
    ) -> None:
        sensor_requested(assignment)
        self.adapter = adapter
        self.assignment = assignment
        self.roles = roles
        self.cancelled = cancelled
        self.slot = assignment['alias']
        self.serial = assignment['serial']
        self.owns_session = adapter.acquirer is None
        self.piv_burst = (
            assignment.get('shutter_mode') == 'piv_adjustable'
            and len(roles) > 1
        )
        self.burst_count = len(roles) if self.piv_burst else 1
        self.checkpoint = None
        self.reader = None
        self.events = deque()
        self.diagnostics = {'overtrigger_supported': False, 'settings': {}}
        self.event_token = None
        self.counter_source = None
        self.baseline = None
        self.last_edge = 0
        self.burst_phase = 0
        self.frame_count = 0
        self.last_id = None
        self.intact = True
        self.finish_deadline = None
        self.cutoff = False
        self.input_edges = None
        self.output = None
        self.check_ready = False
        self.started = False

    def _set(self, name, value):
        actual = self.adapter.set_feature(name, value)
        self.diagnostics['settings'][name] = actual

    def _configure_counter(self, line, activation):
        adapter = self.adapter
        selector = adapter.optional('CounterSelector')
        if selector is None or not _enum_entry_available(selector, 'Counter1'):
            return

        checkpoint = len(adapter.undo)
        self._set('CounterSelector', 'Counter1')

        source_node = adapter.optional('CounterEventSource')
        has_line = (
            source_node is not None
            and _enum_entry_available(source_node, line)
        )
        has_frame = (
            source_node is not None
            and _enum_entry_available(source_node, 'FrameStart')
        )
        source = line if has_line else ('FrameStart' if has_frame else None)
        chunk_active = adapter.optional('ChunkModeActive')
        if source is None or chunk_active is None:
            adapter.restore(checkpoint)
            return

        self._set('ChunkModeActive', True)
        chunks = adapter.optional('ChunkSelector')
        if chunks is None or not _enum_entry_available(chunks, 'CounterValue'):
            adapter.restore(checkpoint)
            return

        self._set('CounterEventSource', source)
        if source == line:
            required = (
                'CounterEventActivation',
                'CounterValue',
                'CounterStatus',
            )
            if all(adapter.optional(name) is not None for name in required):
                self._set('CounterEventActivation', activation)
            elif has_frame:
                source = 'FrameStart'
                self._set('CounterEventSource', source)
            else:
                adapter.restore(checkpoint)
                return

        self._set('ChunkSelector', 'CounterValue')
        if adapter.optional('ChunkEnable') is None:
            adapter.restore(checkpoint)
            return

        self._set('ChunkEnable', True)
        self.counter_source = source

    def _on_overtrigger(self, node, context):
        self.events.append(StreamEvent.OVERTRIGGER)

    def _configure_events(self, *, burst: bool = False):
        acquirer = self.adapter.acquirer
        acquirer.add_callback(
            acquirer.Events.INCOMPLETE_BUFFER,
            _IncompleteBuffer(self.events),
        )
        selector = self.adapter.optional('EventSelector')
        if selector is None:
            return

        candidates = (
            (
                (
                    'FrameBurstStartOvertrigger',
                    'EventFrameBurstStartOvertriggerData',
                ),
                ('FrameStartOvertrigger', 'EventFrameStartOvertriggerData'),
            )
            if burst
            else (('FrameStartOvertrigger', 'EventFrameStartOvertriggerData'),)
        )
        chosen = None
        for event_name, data_node in candidates:
            if _enum_entry_available(selector, event_name):
                chosen = (event_name, data_node)
                break
        if chosen is None:
            return

        # Harvester 1.4.3 exposes remote registration status only through
        # its per-module monitor threads. Node callbacks alone are local.
        remote = acquirer.remote_device
        monitor = acquirer._module_event_monitor_thread_dict.get(remote)
        if monitor is None or not monitor.is_running():
            return

        event_name, data_node = chosen
        self._set('EventSelector', event_name)
        if self.adapter.optional('EventNotification') is None:
            return

        self.event_token = remote.register_node_callback(
            node_name=data_node,
            callback=self._on_overtrigger,
        )
        if self.event_token is not None:
            self._set('EventNotification', 'On')
            self.diagnostics['overtrigger_supported'] = True

    def arm(self) -> None:
        adapter = self.adapter
        if self.owns_session:
            adapter.connect(self.assignment)
            adapter.configure_output(self.assignment)
        self.checkpoint = len(adapter.undo)
        if self.cancelled is not None and self.cancelled.is_set():
            return

        line = self.assignment['trigger_input']
        rising = self.assignment['trigger_edge'] == 'rising'
        activation = 'RisingEdge' if rising else 'FallingEdge'
        exp1_us = self.assignment['exposure_us']
        adapter.set_exposure(exp1_us)
        self.diagnostics['settings']['ExposureTime'] = adapter.exposure_us

        if len(self.roles) > 1:
            adapter.check_capture_timing(
                self.assignment,
                'double_exposure_ab',
                self.assignment.get('interframe_us'),
            )

        if self.piv_burst:
            exp2_us = adapter._get_second_exposure()
            applied = adapter._set_trigger_pin(line, activation, burst=True)
            self.diagnostics['settings'].update(applied)
            self._configure_counter(line, activation)
            self._configure_events(burst=True)

            has_pair_identity = self.identifies_trigger_edges or (
                self.counter_source
                and self.diagnostics['overtrigger_supported']
            )
            if not has_pair_identity:
                msg = f'{self.serial}: cannot identify A/B trigger order.'
                raise ValueError(msg)

            adapter._setup_sequencer(exp1_us, exp2_us)
            self.diagnostics['settings']['SequencerMode'] = 'On'
            self.diagnostics['settings']['SequencerExposure1Us'] = exp1_us
            self.diagnostics['settings']['SequencerExposure2Us'] = exp2_us
            wait_candidates = ('FrameBurstTriggerWait', 'FrameTriggerWait')
        else:
            applied = adapter._set_trigger_pin(line, activation, burst=False)
            self.diagnostics['settings'].update(applied)
            self._configure_counter(line, activation)
            self._configure_events(burst=False)

            has_pair_identity = self.identifies_trigger_edges or (
                self.counter_source
                and self.diagnostics['overtrigger_supported']
            )
            if len(self.roles) > 1 and not has_pair_identity:
                msg = f'{self.serial}: cannot identify A/B trigger order.'
                raise ValueError(msg)

            self._set('TriggerMode', 'On')
            wait_candidates = ('FrameTriggerWait',)

        status = adapter.optional('AcquisitionStatusSelector')
        wait_status = None
        if status is not None:
            for candidate in wait_candidates:
                if _enum_entry_available(status, candidate):
                    wait_status = candidate
                    break
        self.check_ready = wait_status is not None
        if self.check_ready:
            self._set('AcquisitionStatusSelector', wait_status)
        self.output = adapter.output()
        if self.cancelled is not None and self.cancelled.is_set():
            return

        adapter.start()
        self.started = True
        if self.identifies_trigger_edges:
            if adapter.nodes.CounterStatus.value == 'CounterActive':
                self.baseline = int(adapter.nodes.CounterValue.value)
            elif len(self.roles) > 1:
                msg = f'{self.serial}: input counter is inactive.'
                raise RuntimeError(msg)
            else:
                self.counter_source = None

        self.verify_ready()

    def verify_ready(self) -> None:
        adapter = self.adapter
        if not adapter.acquirer.is_armed():
            msg = f'{self.serial}: acquisition is not armed.'
            raise RuntimeError(msg)

        if self.check_ready:
            deadline = time.monotonic() + 1.5
            while not adapter.nodes.AcquisitionStatus.value:
                if time.monotonic() >= deadline:
                    msg = f'{self.serial}: trigger wait timed out.'
                    raise TimeoutError(msg)
                time.sleep(0.001)

        buffer = adapter.acquirer.try_fetch(timeout=0.001, is_raw=True)
        if buffer is not None:
            buffer.parent.queue_buffer(buffer)
        if buffer is not None or self.events or self.counted_input_edges():
            msg = f'{self.serial}: camera activity before capture start.'
            raise RuntimeError(msg)

    def frame_size_bytes(self) -> int:
        _, width, height = self.output
        bytes_per_pixel = (
            1 if self.assignment['pixel_format'] == 'Mono8' else 2
        )
        return width * height * bytes_per_pixel

    @property
    def identifies_trigger_edges(self) -> bool:
        return self.counter_source == self.assignment['trigger_input']

    def counted_input_edges(self) -> int | None:
        if self.identifies_trigger_edges and self.baseline is not None:
            return int(self.adapter.nodes.CounterValue.value) - self.baseline
        return None

    def read_event(self) -> StreamEvent | None:
        return self.events.popleft() if self.events else None

    def begin_read(self):
        if self.reader is None:
            self.reader = ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix=self.slot,
            )
        return self.reader.submit(self.read)

    def _chunk_count(self):
        nodes = self.adapter.nodes
        selector = self.adapter.optional('ChunkCounterSelector')
        if selector is None:
            if self.identifies_trigger_edges:
                msg = 'Cannot select Counter1 for input-edge chunks.'
                raise ValueError(msg)
            return int(nodes.ChunkCounterValue.value)

        previous = selector.value
        if previous == 'Counter1':
            return int(nodes.ChunkCounterValue.value)

        # Chunk nodes belong to the fetched buffer. Restore its selection
        # while the same chunk is still attached to the remote node map.
        try:
            selector.value = 'Counter1'
            return int(nodes.ChunkCounterValue.value)
        finally:
            selector.value = previous

    def _frame(self, buffer):
        pixels = _copy_image(buffer, self.output)
        frame_id = _buffer_info(buffer, 'frame_id')
        timestamp = _buffer_info(buffer, 'timestamp')

        if self.piv_burst and self.identifies_trigger_edges:
            expected_edge = (
                self.last_edge + 1
                if self.burst_phase == 0
                else self.last_edge
            )
            edge = expected_edge
            if self.counter_source:
                try:
                    count = self._chunk_count()
                    if self.baseline is None:
                        self.baseline = count - 1
                    edge = count - self.baseline
                except Exception as error:
                    self.intact = False
                    self.events.append(StreamEvent.OVERFLOW)
                    self.diagnostics['counter_error'] = str(error)

            if edge != expected_edge:
                self.intact = False
                gap = edge > expected_edge
                event = (
                    StreamEvent.INPUT_GAP if gap else StreamEvent.OVERFLOW
                )
                self.events.append(event)
            elif _frame_id_skipped(self.last_id, frame_id, buffer):
                self.intact = False
                self.events.append(StreamEvent.OVERFLOW)

            self.last_id = frame_id
            self.last_edge = max(self.last_edge, edge)
            phase = self.burst_phase
            self.burst_phase = (self.burst_phase + 1) % self.burst_count
            self.frame_count += 1
            if not self.intact:
                return Frame(None, None, pixels, frame_id, timestamp)

            return Frame(
                edge,
                self.roles[phase],
                pixels,
                frame_id,
                timestamp,
            )

        edge = self.last_edge + 1
        if self.counter_source:
            try:
                count = self._chunk_count()
                if self.baseline is None:
                    self.baseline = count - 1
                edge = count - self.baseline
            except Exception as error:
                self.intact = False
                self.events.append(StreamEvent.OVERFLOW)
                self.diagnostics['counter_error'] = str(error)

        if edge != self.last_edge + 1:
            self.intact = False
            gap = self.identifies_trigger_edges and edge > self.last_edge + 1
            event = StreamEvent.INPUT_GAP if gap else StreamEvent.OVERFLOW
            self.events.append(event)
        elif _frame_id_skipped(self.last_id, frame_id, buffer):
            self.intact = False
            self.events.append(StreamEvent.OVERFLOW)

        self.last_id = frame_id
        self.last_edge = max(self.last_edge, edge)
        self.frame_count += 1
        if not self.intact:
            return Frame(None, None, pixels, frame_id, timestamp)

        sample, phase = divmod(edge - 1, len(self.roles))
        return Frame(
            sample + 1,
            self.roles[phase],
            pixels,
            frame_id,
            timestamp,
        )

    def read(self) -> Frame | StreamEvent | None:
        if not self.started:
            return StreamEvent.DRAINED

        buffer = self.adapter.acquirer.try_fetch(timeout=0.001, is_raw=True)
        if buffer is not None:
            try:
                return self._frame(buffer)
            finally:
                buffer.parent.queue_buffer(buffer)

        if self.finish_deadline is None:
            return None
        if not self.cutoff:
            self._observe_input_edges()

        expected_frames = (
            self.input_edges * self.burst_count
            if self.input_edges is not None
            else None
        )
        missing = (
            expected_frames is not None
            and expected_frames > self.frame_count
        )
        if self.input_edges is None or missing:
            if time.monotonic() < self.finish_deadline:
                return None
            if missing:
                self.events.append(StreamEvent.INPUT_GAP)

        return StreamEvent.DRAINED

    def _observe_input_edges(self):
        observed = self.counted_input_edges()
        if observed is not None:
            if observed < max(self.last_edge, self.input_edges or 0):
                self.events.append(StreamEvent.OVERFLOW)
            self.input_edges = max(self.input_edges or 0, observed)

    def stop_accepting_triggers(self) -> None:
        if self.started and not self.cutoff:
            # Leave transport buffers queued until the controller drains them.
            try:
                self._observe_input_edges()
            finally:
                self.adapter.nodes.AcquisitionStop.execute()
            self.cutoff = True

    def finish_by(self, deadline: float) -> None:
        self.finish_deadline = deadline

    def finish(self) -> None:
        self.finish_by(time.monotonic() + DEFAULT_DRAIN_TIMEOUT)

    def close(self) -> None:
        if self.reader is not None:
            self.reader.shutdown()
            self.reader = None

        acquirer = self.adapter.acquirer
        if acquirer is None:
            self.adapter.close()
            return

        try:
            acquirer.stop()
            self.started = False
            acquirer.remove_callback(acquirer.Events.INCOMPLETE_BUFFER)
            if self.event_token is not None:
                acquirer.remote_device.deregister_node_callback(
                    self.event_token
                )
                self.event_token = None
            self.adapter._disable_sequencer()
            if self.piv_burst:
                self.adapter._reset_to_default()
            elif self.checkpoint is not None:
                self.adapter.restore(self.checkpoint)
        except Exception:
            self.adapter.close()
            raise

        if self.owns_session:
            self.adapter.close()


camera_adapter = GenICamAdapter
