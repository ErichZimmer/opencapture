import math
import time
from threading import Event

import numpy as np

from ..adapters.camera import CameraStream, Frame, StreamEvent
from .sequence import finite_waveform


__all__ = [
    'SimulatedCamera',
    'SimulatedDevices',
    'simulated_region',
]

_SIMULATED_PHYSICAL_DELAY = 0.2


def simulated_region(camera: dict) -> tuple[int, int, int, int]:
    # The two-pixel test pattern bottoms out at one output pixel.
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
        # A native shutter opens B internally after Exposure 1 and the gap.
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
    # Both autocorrelation pulses illuminate the same camera frame.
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


class SimulatedCamera:
    def __init__(self, sync: 'SimulatedDevices', camera: dict) -> None:
        self.sync = sync
        self.slot = camera['alias']
        self.serial = camera['serial']
        self.bits = int(camera['pixel_format'].removeprefix('Mono'))
        self.binned = camera.get('sensor_binning', False)

        gain_db = max(-120, min(120, camera.get('gain_db', 0)))
        self.gain = 10 ** (gain_db / 20)
        self.region = simulated_region(camera)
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


class SimulatedDevices:
    """
    Deterministic simulated synchronizer implementing ``CaptureDevices``.

    Advances firmware states and camera/illumination edge counts using
    ``time.monotonic`` so demo and simulated CLI captures exercise the same
    lifecycle as physical hardware.

    Parameters
    ----------
    selector : str
        Device selector label recorded on the instance.
    transcript : list of dict or None, optional
        Optional mutable command log exposed on ``self.transcript``.

    Attributes
    ----------
    selector : str
        Device selector label.
    transcript : list of dict
        Mutable command transcript list matching ``HardwareDevices``.
    diagnostics : dict
        Per-camera diagnostic metadata dictionary.
    camera_adapters : dict
        Empty mapping matching ``HardwareDevices.camera_adapters``.
    """

    def __init__(
        self,
        selector: str,
        transcript: list | None = None,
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
        """
        Load sequence timing from ``plan`` and reset simulated edge counters.

        Parameters
        ----------
        plan : dict
            Resolved capture plan dictionary.
        stop_requested : threading.Event or None, optional
            Cancellation event checked before programming.

        Raises
        ------
        ValueError
            If a camera ROI exceeds the simulated sensor dimensions.
        """
        if stop_requested is not None and stop_requested.is_set():
            return

        for camera in plan['cameras']:
            simulated_region(camera)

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
        """
        Arm the loaded simulated sequence and schedule physical start if set.
        """
        self.armed = True
        self.stopped = False
        if self.physical_start_mode:
            self.physical_start_at = (
                time.monotonic() + _SIMULATED_PHYSICAL_DELAY
            )

    def open_camera(self, camera: dict) -> CameraStream:
        """
        Create an unarmed simulated camera stream for ``camera``.

        Parameters
        ----------
        camera : dict
            Serialized camera assignment from the resolved plan.

        Returns
        -------
        CameraStream
            Unarmed simulated camera stream bound to ``camera``.
        """
        return SimulatedCamera(self, camera)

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
        """
        Advance and return the simulated synchronizer firmware state.

        Returns
        -------
        str
            Current simulated state (such as ``'IDLE'`` or ``'RUNNING'``).
        """
        if (
            self.physical_start_at is not None
            and time.monotonic() >= self.physical_start_at
        ):
            self.physical_start_at = None
            self.state = 'ARMING'

        observed = self.state

        if observed == 'ARMING':
            self.running_since = time.monotonic()
            self.state = 'RUNNING'
        elif observed == 'RUNNING':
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
                self.state = 'DISARMING'
        elif observed == 'DISARMING':
            self.state = 'IDLE'
        elif observed == 'ABORT_REQUESTED':
            self.state = 'ABORTING'
        elif observed == 'ABORTING':
            self.state = 'ABORTED'

        return observed

    def start(self) -> None:
        """
        Transition the armed simulated sequence into ``'ARMING'``.
        """
        self.state = 'ARMING'

    def current_edges(self) -> int:
        if self.state == 'RUNNING':
            now = time.monotonic()
            if self.frequency is None:
                self._update_external_edges(now)
            else:
                self._update_timed_edges(now)

        return self.edges

    def stop(self) -> str | None:
        """
        Request an abort on the simulated synchronizer.

        Returns
        -------
        None
            Abort settles through subsequent ``status()`` observations.
        """
        self.current_edges()
        self.physical_start_at = None
        self.armed = False
        if not self.stopped:
            self.stopped = True
            self.state = 'ABORT_REQUESTED'
        return None

    def close(self) -> str | None:
        """
        Release simulated session state and return any quiescent status.

        Returns
        -------
        str or None
            Current quiescent state if ``'IDLE'`` or ``'ABORTED'``.
        """
        self.physical_start_at = None
        self.armed = False
        return self.state if self.state in ('IDLE', 'ABORTED') else None
