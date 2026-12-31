import math
import time
from collections import deque
from threading import Event
from time import monotonic

import numpy as np
from PIL import Image, ImageDraw

from opencapture.acquisition.sequence import finite_waveform
from opencapture.adapters.camera import CameraStream, Frame, StreamEvent
from opencapture.calibration.rig import camera_records, project_exposures
from opencapture.validation import (
    ProjectError,
    check_camera_output,
    saved_camera_output,
)


__all__ = [
    'EmptyInventory',
    'FakeCalibrationRig',
    'FakeCamera',
    'FakeDevices',
]

_PHYSICAL_START_DELAY = 0.2


class EmptyInventory:
    latest = None

    def snapshot(self, refresh: bool = False) -> dict:
        return {
            'devices': [],
            'cameraDevices': [],
            'issues': [],
            'producers': [],
        }

    def verify_camera_profile(self, slot, device, profile) -> None:
        return None


def _fake_region(camera: dict) -> tuple[int, int, int, int]:
    size = 1 if camera.get('sensor_binning') else 2
    roi = camera.get('roi')
    if roi is None:
        return 0, 0, size, size

    for axis in ('x', 'y'):
        if roi[axis + 'End'] > size:
            slot = camera['alias']
            raise ValueError(f'{slot}: {axis.upper()} end exceeds {size}.')

    return roi['xStart'], roi['yStart'], roi['xEnd'], roi['yEnd']


def _camera_trigger_offsets(plan, shift):
    sequence = plan['sequence']
    roles = tuple(sequence['frame_roles'])
    events = sequence['events_per_sample']

    offsets = [
        (shift + event['offset_us']) / 1_000_000
        for event in events
        if event['camera_outputs']
    ]
    if roles == ('A', 'B') and len(offsets) == 1:
        interval = sequence['programmed_ab_spacing_us']
        camera = plan['cameras'][0]
        timing = camera['profile']['timingByDepth'][camera['pixel_format']]
        delay = timing['triggerDelayUs']
        offsets.append((shift + delay + interval) / 1_000_000)

    return offsets


def _illumination_end_offsets(events, roles, shift):
    pulse_ends = [
        (shift + event['offset_us'] + event['illumination_duration_us'])
        / 1_000_000
        for event in events
        if event['illumination_output'] is not None
    ]
    if roles == ('autocorrelation',):
        return [max(pulse_ends)]

    return pulse_ends


def _build_pattern_pixels(slot, sample, order, bits, gain, binned, region):
    peak = (1 << bits) - 1
    first = sample & peak if binned else int(slot[3:])
    raw = (first, sample & peak, order & peak, peak)
    scaled = [min(peak, round(value * gain)) for value in raw]

    x, y, right, bottom = region
    dtype = np.uint8 if bits == 8 else np.uint16

    return np.array(
        [
            [scaled[2 * row + col] for col in range(x, right)]
            for row in range(y, bottom)
        ],
        dtype=dtype,
    )


class FakeCamera(CameraStream):
    def __init__(self, sync: 'FakeDevices', camera: dict) -> None:
        self.sync = sync
        self.slot = camera['alias']
        self.serial = camera['serial']
        self.bits = int(camera['pixel_format'].removeprefix('Mono'))
        self.binned = camera.get('sensor_binning', False)

        gain_db = max(-120, min(120, camera.get('gain_db', 0)))
        self.gain = 10 ** (gain_db / 20)
        self.region = _fake_region(camera)
        self.first_edge = 0
        self.order = 0
        self.armed = False
        self.end_order = None

    @property
    def finishing(self) -> bool:
        return self.end_order is not None

    def arm(self) -> None:
        self.first_edge = self.sync.current_edges()
        self.armed = True

    def read_event(self) -> StreamEvent | None:
        return None

    def frame_size_bytes(self) -> int:
        x, y, right, bottom = self.region
        bytes_per_pixel = 1 if self.bits == 8 else 2
        return (right - x) * (bottom - y) * bytes_per_pixel

    def read(self) -> Frame | StreamEvent | None:
        if not self.armed:
            raise RuntimeError(f'{self.slot} is not armed.')

        if self.finishing and self.order >= self.end_order:
            return StreamEvent.DRAINED

        edge = self.first_edge + self.order
        if edge >= self.sync.edges:
            return None

        roles = self.sync.roles
        awaiting_pulse = edge >= self.sync.illuminated
        if awaiting_pulse and not self.finishing:
            return None

        sample_index, role_index = divmod(edge, len(roles))
        self.order += 1

        pixels = _build_pattern_pixels(
            self.slot,
            sample_index + 1,
            self.order,
            self.bits,
            self.gain,
            self.binned,
            self.region,
        )
        if awaiting_pulse:
            return Frame(None, None, pixels)

        return Frame(sample_index + 1, roles[role_index], pixels)

    def finish(self) -> int:
        if not self.finishing:
            self.end_order = self.sync.current_edges() - self.first_edge

        return self.end_order

    def close(self) -> None:
        self.armed = False


class FakeDevices:
    def __init__(
        self,
        selector: str,
        transcript: list | None = None,
        **_kwargs,
    ) -> None:
        self.selector = selector
        self.transcript = [] if transcript is None else transcript
        self.diagnostics = {}
        self.camera_adapters = {}
        self.state = 'IDLE'
        self.edges = 0
        self.illuminated = 0
        self.total = 0
        self.roles = ()
        self.offsets = []
        self.light_offsets = []
        self.sample_duration = 0.0
        self.frequency = None
        self.warm_up = 0
        self.sequence_end = None
        self.skips = 0
        self.skips_left = 0
        self.first_edge_at = None
        self.running_since = 0.0
        self.sample_base = 0
        self.physical_start_mode = False
        self.physical_start_at = None
        self.armed = False
        self.stopped = False

    def program_until_stopped(
        self,
        plan: dict,
        stop_requested: Event | None = None,
    ) -> None:
        if stop_requested is not None and stop_requested.is_set():
            return

        for camera in plan['cameras']:
            _fake_region(camera)

        sequence = plan['sequence']
        self.roles = tuple(sequence['frame_roles'])

        waveform = finite_waveform(plan)
        shift = waveform.event_shift_us
        self.offsets = _camera_trigger_offsets(plan, shift)
        self.light_offsets = _illumination_end_offsets(
            sequence['events_per_sample'],
            self.roles,
            shift,
        )
        self.sample_duration = waveform.end_us / 1_000_000

        capture = plan['capture']
        self.total = capture['samples'] * len(self.roles)
        self.frequency = capture['repetition_frequency_hz']
        self.warm_up = capture['warm_up_triggers'] or 0
        self.sequence_end = None

        if self.frequency is not None:
            final_period = self.warm_up + capture['samples'] - 1
            self.sequence_end = (
                final_period / self.frequency + self.sample_duration
            )

        self.skips = capture['trigger_skips'] or 0
        self.skips_left = self.skips
        self.first_edge_at = None
        self.edges = 0
        self.illuminated = 0
        self.state = 'IDLE'
        self.physical_start_mode = capture['start'] == 'physical'
        self.physical_start_at = None
        self.armed = False
        self.stopped = False

    def send(
        self,
        plan: dict,
        cancelled: Event | None = None,
    ) -> None:
        self.program_until_stopped(plan, cancelled)

    def arm_sequence(self) -> None:
        self.armed = True
        self.stopped = False
        if self.physical_start_mode:
            self.physical_start_at = time.monotonic() + _PHYSICAL_START_DELAY

    def open_camera(self, camera: dict) -> CameraStream:
        return FakeCamera(self, camera)

    def _timed_count(self, elapsed, offsets):
        due = 0
        for offset in offsets:
            periods = math.floor((elapsed - offset) * self.frequency)
            due += max(0, periods + 1 - self.warm_up)

        return min(self.total, due)

    def _update_timed_edges(self, now):
        elapsed = now - self.running_since
        self.edges = self._timed_count(elapsed, self.offsets)
        self.illuminated = self._timed_count(elapsed, self.light_offsets)

    def _external_input(self, now):
        if self.skips_left:
            self.skips_left -= 1
            return

        self.skips_left = self.skips
        if self.warm_up:
            self.warm_up -= 1
            return

        self.sample_base = self.edges
        self.first_edge_at = now

    def _update_external_edges(self, now):
        if self.first_edge_at is None:
            return

        due = sum(
            now >= self.first_edge_at + offset for offset in self.offsets
        )
        lit = sum(
            now >= self.first_edge_at + offset for offset in self.light_offsets
        )
        self.edges = self.sample_base + due
        self.illuminated = self.sample_base + lit

        if now >= self.first_edge_at + self.sample_duration:
            self.first_edge_at = None

    def status(self) -> str:
        if (
            self.physical_start_at is not None
            and time.monotonic() >= self.physical_start_at
        ):
            self.physical_start_at = None
            self.running_since = time.monotonic()
            self.state = 'RUNNING'

        if self.state == 'RUNNING':
            now = time.monotonic()
            if self.frequency is None:
                if self.first_edge_at is None and self.edges < self.total:
                    self._external_input(now)
                self._update_external_edges(now)
                finished = self.first_edge_at is None
            else:
                self._update_timed_edges(now)
                finished = now - self.running_since >= self.sequence_end

            if self.edges == self.total and finished:
                self.state = 'IDLE'
                return 'RUNNING'

        return self.state

    def start(self) -> None:
        self.running_since = time.monotonic()
        self.state = 'RUNNING'

    def current_edges(self) -> int:
        if self.state == 'RUNNING':
            now = time.monotonic()
            if self.frequency is None:
                self._update_external_edges(now)
            else:
                self._update_timed_edges(now)

        return self.edges

    def stop(self) -> str | None:
        self.current_edges()
        self.physical_start_at = None
        self.armed = False
        self.stopped = True
        self.state = 'IDLE'
        return 'IDLE'

    def close(self) -> str | None:
        self.physical_start_at = None
        self.armed = False
        return 'IDLE' if self.state == 'IDLE' else None


def _fixture_output(slot, record, profile):
    output = saved_camera_output(record)
    check_camera_output(slot, output, profile)

    bits = int(output['bitDepth'][4:])
    factor = 2 if output['sensorBinning'] else 1
    width, height = 640 // factor, 384 // factor
    roi = record.get('roi') or {
        'xStart': 0,
        'yStart': 0,
        'xEnd': width,
        'yEnd': height,
    }
    if roi['xEnd'] > width:
        raise ProjectError(f'{slot}: X end exceeds {width}.')
    if roi['yEnd'] > height:
        raise ProjectError(f'{slot}: Y end exceeds {height}.')

    gain_db = max(-120, min(120, output['gainDb']))

    return roi, bits, factor, gain_db


def _project_target(x, y, dx, dy, factor):
    projected_x = 78 + x * (1 - y * 0.00024) + y * 0.12 + dx
    projected_y = 36 + y - x * 0.032 + dy
    return projected_x / factor, projected_y / factor


class FakeCalibrationRig:
    source = 'Test cameras'
    sync_available = True
    supports_trigger = True
    min_rate = 0
    max_rate = 30.0

    def __init__(self, workspace: dict) -> None:
        self.cameras = camera_records(workspace)
        self.exposures = project_exposures(workspace)
        self.limits = {}
        self.outputs = {}

        profiles = {
            row['id']: row for row in workspace['opensync']['cameraProfiles']
        }
        for camera in workspace['project']['cameras']:
            slot = camera['slot']
            device_id = camera['deviceId']
            profile = profiles[camera['profileId']]
            self.limits[device_id] = (
                max(1, math.ceil(profile.get('minExposureUs') or 1)),
                profile.get('maxExposureUs'),
            )
            record = workspace['cameraFiles'][slot]
            self.outputs[device_id] = _fixture_output(slot, record, profile)

        self.trigger_count = 0
        self.pending = deque()
        self.mode = None
        self.period = None
        self.due = 0.0

    def open(self) -> None:
        pass

    def preview(self, device_id: str) -> Image.Image:
        return self._image(device_id, int(monotonic() * 3))

    def _image(self, device_id, pose):
        index = 0
        for i, camera in enumerate(self.cameras):
            if camera['deviceId'] == device_id:
                index = i
                break

        phase = (pose % 60) * math.tau / 60
        dx = 7 * math.sin(phase) + index * 12
        dy = 5 * math.cos(phase) - index * 3

        exposure_ratio = self.exposures[device_id] / 300
        gain = min(2.1, max(0.08, math.sqrt(exposure_ratio)))
        roi, bits, factor, gain_db = self.outputs[device_id]
        gain *= 10 ** (gain_db / 20)

        width = roi['xEnd'] - roi['xStart']
        height = roi['yEnd'] - roi['yStart']
        dx -= roi['xStart'] * factor
        dy -= roi['yStart'] * factor

        image = Image.new('L', (width, height), 34)
        drawing = ImageDraw.Draw(image)
        corners = [
            _project_target(0, 0, dx, dy, factor),
            _project_target(490, 0, dx, dy, factor),
            _project_target(490, 318, dx, dy, factor),
            _project_target(0, 318, dx, dy, factor),
        ]
        drawing.polygon(corners, fill=191)

        for row in range(9):
            for col in range(14):
                x, y = _project_target(
                    24 + 34 * col,
                    23 + 34 * row,
                    dx,
                    dy,
                    factor,
                )
                r = (7.3 - 0.09 * row) / factor
                drawing.ellipse((x - r, y - r, x + r, y + r), fill=26)
                if row == 4 and col == 6:
                    span = r * 1.8
                    drawing.line((x - span, y, x + span, y), fill=26, width=3)
                    drawing.line((x, y - span, x, y + span), fill=26, width=3)

        levels = [min(255, round(value * gain)) for value in range(256)]
        image = image.point(levels)
        if bits > 8:
            pixels = np.asarray(image, dtype=np.uint16) << (bits - 8)
            image = Image.fromarray(pixels)
            image.info['sensorBits'] = bits

        return image

    def start(self, mode: str, rate: float | None) -> None:
        self.pending.clear()
        self.mode = mode
        self.period = None
        if mode == 'timed':
            self.period = 1 / rate
            self.due = monotonic() + self.period

    def software_trigger(self) -> None:
        if self.mode == 'triggered':
            self.trigger_count += 1
            self.pending.append(self.trigger_count)

    def next_group(self):
        if self.mode == 'timed' and monotonic() >= self.due:
            self.trigger_count += 1
            self.pending.append(self.trigger_count)
            self.due += self.period

        if not self.pending:
            return None

        trigger = self.pending.popleft()
        frames = {
            device: {
                'triggerId': trigger,
                'exposureUs': exposure,
                'image': self._image(device, trigger),
            }
            for device, exposure in self.exposures.items()
        }

        return trigger, frames

    def stop(self) -> None:
        self.mode = None
        self.pending.clear()

    def finish_groups(self):
        stopped = monotonic()
        while self.mode == 'timed' and self.due <= stopped:
            self.trigger_count += 1
            self.pending.append(self.trigger_count)
            self.due += self.period

        self.mode = None
        while self.pending:
            yield self.next_group()

    def close(self) -> None:
        self.stop()
