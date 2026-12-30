import math
from dataclasses import dataclass, replace
from fractions import Fraction

from ..profiles.records import (
    CameraProfile,
    DiodeLaserProfile,
    FlashlampLaserProfile,
)
from ..projects.settings import DEFAULT_DIODE_PULSE_DURATION_US
from ..validation import CAMERA_OUTPUT_FUNCTIONS, CAMERA_SLOTS, ProjectError
from ._waveform import (
    FiniteWaveform,
    _exact_number,
    finite_waveform,
    synchronizer_config,
)
from .camera import ResolvedCamera


__all__ = [
    'FiniteWaveform',
    'SEQUENCE_PROFILE',
    'camera_only_plan',
    'camera_recovery_us',
    'check_camera_interval',
    'finite_waveform',
    'minimum_single_interval_us',
    'plan_sequence',
    'synchronizer_config',
]

SEQUENCE_PROFILE = 'piv-v1'


@dataclass(frozen=True, slots=True)
class _ShutterWindow:
    earliest_open: int | Fraction
    latest_open: int | Fraction
    earliest_close: int | Fraction
    latest_close: int | Fraction


def _check_range(label, value, minimum, maximum):
    exact = _exact_number(value)
    if minimum is not None and exact < _exact_number(minimum):
        raise ProjectError(f'{label} is below the equipment profile minimum.')
    if maximum is not None and exact > _exact_number(maximum):
        raise ProjectError(f'{label} exceeds the equipment profile maximum.')


def _validation_period(capture, cameras, laser):
    frequency = capture.repetition_frequency_hz
    minimum = laser.min_frequency_hz
    maximum = laser.max_frequency_hz

    if frequency is not None:
        _check_range('Sample frequency', frequency, minimum, maximum)
    elif capture.sample_count > 1:
        frame_rates = [row.rate_limit for row in cameras]
        if maximum == 0 or 0 in frame_rates:
            msg = 'Repeated samples require a positive equipment rate.'
            raise ProjectError(msg)

        # All recovery and between-sample spacing constraints ease as
        # the period grows. Test the longest period the laser permits.
        frequency = minimum

    if frequency is None or frequency == 0:
        return None

    return Fraction(1_000_000) / _exact_number(frequency)


def _shutter_window(exposure, profile, timing):
    exposure_exact = _exact_number(exposure)
    delay = _exact_number(timing.get('triggerDelayUs'))
    trigger_jitter = _exact_number(profile.trigger_jitter_us)
    exposure_jitter = _exact_number(profile.exposure_jitter_us)

    earliest_open = max(0, delay - trigger_jitter)
    latest_open = delay + trigger_jitter

    return _ShutterWindow(
        earliest_open=earliest_open,
        latest_open=latest_open,
        earliest_close=earliest_open + exposure_exact - exposure_jitter,
        latest_close=latest_open + exposure_exact + exposure_jitter,
    )


def camera_recovery_us(
    exposure_us: int | float,
    profile: CameraProfile,
    timing: dict,
) -> int | Fraction:
    window = _shutter_window(exposure_us, profile, timing)
    return window.latest_close + _exact_number(profile.blind_time_us)


def minimum_single_interval_us(
    exposure_us: int | float,
    profile: CameraProfile,
    timing: dict,
) -> int | Fraction:
    window = _shutter_window(exposure_us, profile, timing)
    recovered = window.latest_close + _exact_number(profile.blind_time_us)
    gap = _exact_number(timing['minInterframeUs'])
    next_open = window.latest_close + gap

    return max(recovered, next_open - window.earliest_open)


def check_camera_interval(
    profile: CameraProfile,
    exposure_us: int | float,
    interval_us: int | float | Fraction,
    depth: str = 'Mono8',
) -> None:
    if interval_us <= _exact_number(profile.trigger_ttl_width_us or 1):
        msg = 'Camera trigger TTL width must fit between triggers.'
        raise ProjectError(msg)

    timing = profile.timing(depth)
    if interval_us < minimum_single_interval_us(exposure_us, profile, timing):
        msg = (
            'Camera recovery and the shutter gap must fit between triggers.'
        )
        raise ProjectError(msg)

    _check_range(
        'Camera frame rate',
        Fraction(1_000_000) / interval_us,
        None,
        timing['maxFrameRateHz'],
    )


def _pair_timing(camera):
    delay = camera.timing.get('triggerDelayUs')
    gap = camera.timing.get('minInterframeUs')

    if delay is None or gap is None:
        msg = (
            'Double Exposure requires trigger delay (triggerDelayUs) and '
            'minimum shutter gap (minInterframeUs) in the camera profile '
            f'for {camera.alias}.'
        )
        raise ProjectError(msg)

    return (
        _exact_number(delay),
        _exact_number(camera.exposure_us),
        _exact_number(gap),
    )


def _pair_offsets(cameras, spacing, width):
    timing = _pair_timing(cameras[0])
    if any(_pair_timing(camera) != timing for camera in cameras[1:]):
        msg = (
            'Double Exposure requires identical camera trigger delays, '
            'exposures and minimum shutter gaps.'
        )
        raise ProjectError(msg)

    _, exposure, gap = timing
    width_exact = _exact_number(width)
    if spacing < gap + width_exact:
        msg = (
            'Interframe time must cover the shutter gap plus the optical '
            f'pulse duration (at least {float(gap + width_exact):g} µs).'
        )
        raise ProjectError(msg)

    interval = exposure + gap
    windows = [
        _shutter_window(exposure, camera.profile, camera.timing)
        for camera in cameras
    ]
    first_end = min(window.earliest_close for window in windows)
    first = first_end - width_exact
    second = first + spacing - interval

    for camera, window in zip(cameras, windows, strict=True):
        outside_first = (
            first < window.latest_open
            or first + width_exact > window.earliest_close
        )
        outside_second = second < window.latest_open or (
            camera.shutter_mode == 'single'
            and second + width_exact > window.earliest_close
        )
        if outside_first or outside_second:
            msg = 'The light pulses must fit in every camera exposure.'
            raise ProjectError(msg)

        available = interval + window.earliest_open - window.latest_close
        if available < _exact_number(camera.profile.blind_time_us):
            msg = (
                f'The shutter gap for {camera.alias} must allow camera '
                'recovery after accounting for jitter.'
            )
            raise ProjectError(msg)

    offsets = _recorded_offsets(0, [interval, first, first + spacing])
    if offsets is None:
        msg = 'The Double Exposure offsets cannot be represented.'
        raise ProjectError(msg)

    return offsets[0], offsets[1:]


def _check_camera_period(camera, capture, period, interval):
    spacing = _exact_number(interval)
    remaining = period - spacing
    exposure = camera.exposure_us
    profile = camera.profile
    window = _shutter_window(exposure, profile, camera.timing)

    if camera.shutter_mode != 'single':
        if period <= window.latest_open + spacing:
            msg = 'The second exposure must open within the sample period.'
            raise ProjectError(msg)
        if capture.sample_count > 1:
            _check_range(
                'PIV pair rate',
                1_000_000 / period,
                None,
                camera.rate_limit,
            )
        return

    if window.latest_close > remaining:
        raise ProjectError('The exposures exceed the sample period.')
    if capture.sample_count == 1:
        return

    if interval is None:
        check_camera_interval(
            profile,
            exposure,
            remaining,
            camera.pixel_format,
        )
        return

    recovery = camera_recovery_us(exposure, profile, camera.timing)
    if remaining < max(spacing, recovery):
        msg = 'The camera must finish recovery before the next pair.'
        raise ProjectError(msg)

    _check_range(
        'Camera frame rate',
        2_000_000 / period,
        None,
        camera.rate_limit,
    )


def _output_routes(cameras, opensync, pulses):
    outputs = opensync['outputs']
    count = opensync['profile'].output_channels
    if not isinstance(outputs, list) or len(outputs) != count:
        raise ProjectError('Assign every output of the synchronizer profile.')

    routes = {}
    for channel, function in enumerate(outputs, 1):
        if function == 'unassigned':
            continue
        if not isinstance(function, str) or function in routes:
            raise ProjectError('Assign each output function exactly once.')
        routes[function] = channel

    expected = set()
    camera_outputs = []
    for camera in cameras:
        slot = CAMERA_SLOTS.index(camera.alias)
        function = CAMERA_OUTPUT_FUNCTIONS[slot]
        if function not in routes:
            raise ProjectError(f'Missing synchronizer output for {function}.')
        expected.add(function)
        camera_outputs.append(routes[function])

    if isinstance(opensync['laser_profile'], DiodeLaserProfile):
        light = ['diode-1'] * pulses
        expected.add('diode-1')
    else:
        light = ['q-switch-1', 'q-switch-2'][:pulses]
        expected.update(('flashlamp-1', 'q-switch-1'))
        if pulses == 2 or {'flashlamp-2', 'q-switch-2'} & routes.keys():
            expected.update(('flashlamp-2', 'q-switch-2'))

    if routes.keys() != expected:
        msg = 'Outputs must match the camera slots and laser profile.'
        raise ProjectError(msg)

    return camera_outputs, [routes[function] for function in light]


def _output_widths(laser, count, requested):
    if isinstance(laser, DiodeLaserProfile):
        width = (
            DEFAULT_DIODE_PULSE_DURATION_US
            if requested is None
            else requested
        )
        _check_range(
            'Diode pulse duration',
            width,
            laser.min_duration_us,
            laser.max_duration_us,
        )
        durations = [width] * count
    else:
        durations = []
        for oscillator in laser.oscillators[:count]:
            width = oscillator.q_switch_width_us
            durations.append(1 if width is None else width)

    if any(width <= 0 for width in durations):
        raise ProjectError('Set a positive illumination pulse duration.')

    return durations


def _validate_light_timing(capture, laser, outputs, durations, period):
    spacing = capture.interframe_us
    minimum = laser.min_separation_us

    if len(outputs) == 2:
        _check_range(
            'Illumination pulse separation',
            spacing,
            minimum,
            laser.max_separation_us,
        )
        if outputs[0] == outputs[1] and durations[0] >= spacing:
            raise ProjectError('The light output must go low between pulses.')

    repeated = period is not None and capture.sample_count > 1
    oscillators = (
        laser.oscillators if isinstance(laser, FlashlampLaserProfile) else ()
    )

    for oscillator in oscillators[:len(outputs)]:
        width = oscillator.flashlamp_width_us
        if width is None:
            width = 1
        if width <= 0:
            raise ProjectError('Set a positive flashlamp pulse width.')
        if repeated and _exact_number(width) >= period:
            msg = 'The flashlamp output must go low before its next pulse.'
            raise ProjectError(msg)

    if repeated:
        gap = period - spacing if len(outputs) == 2 else period
        _check_range('Between-sample pulse spacing', gap, minimum, None)
        reuse_gap = gap if outputs[-1] == outputs[0] else period
        if _exact_number(max(durations)) >= reuse_gap:
            msg = 'A light output is still active at its next pulse.'
            raise ProjectError(msg)


def _recorded_offsets(start, shifts):
    offsets = []
    for shift in shifts:
        exact = start + shift
        emitted = int(exact) if exact.denominator == 1 else float(exact)
        if _exact_number(emitted) != exact:
            return None
        offsets.append(emitted)

    return offsets


def _light_offsets(spacing, durations, window):
    earliest, close = window
    shifts = [0] if len(durations) == 1 else [0, spacing]
    latest = min(
        close - _exact_number(width) - shift
        for width, shift in zip(durations, shifts)
    )
    if earliest > latest:
        msg = 'The light pulses must fit in every camera exposure.'
        raise ProjectError(msg)

    offsets = _recorded_offsets(earliest, shifts)
    if offsets is not None:
        return offsets

    whole = math.ceil(earliest)
    if whole <= latest:
        return [whole + shift for shift in shifts]

    # No whole microsecond fits. The last offset has the coarsest float
    # resolution; stepping it finds a 15-digit decimal that round-trips.
    span = shifts[-1]
    last = float(earliest + span)
    while (start := _exact_number(last) - span) <= latest:
        if start >= earliest:
            offsets = _recorded_offsets(start, shifts)
            if offsets is not None:
                return offsets
        last = math.nextafter(last, math.inf)

    msg = 'The pulse offsets cannot be represented inside the exposure.'
    raise ProjectError(msg)


def _sample_events(
    triggers,
    camera_outputs,
    offsets,
    light_outputs,
    durations,
):
    lights = {
        offset: (output, width)
        for offset, output, width in zip(offsets, light_outputs, durations)
    }

    events = []
    for offset in sorted(triggers.keys() | lights.keys()):
        role = triggers.get(offset)
        output, duration = lights.get(offset, (None, None))
        events.append(
            {
                'offset_us': offset,
                'camera_outputs': camera_outputs if role is not None else [],
                'frame_role': role,
                'illumination_output': output,
                'illumination_duration_us': duration,
            }
        )

    return events


def plan_sequence(
    capture,
    cameras: list[ResolvedCamera],
    opensync: dict,
) -> tuple[dict, list[ResolvedCamera]]:
    mode = capture.mode
    paired = mode == 'double_exposure_ab'
    pulses = 1 if mode == 'single_exposure' else 2
    camera_outputs, light_outputs = _output_routes(cameras, opensync, pulses)

    laser = opensync['laser_profile']
    period = _validation_period(capture, cameras, laser)
    widths = _output_widths(laser, pulses, capture.diode_pulse_duration_us)
    _validate_light_timing(capture, laser, light_outputs, widths, period)

    spacing = capture.interframe_us
    interval = None
    durations = widths

    if paired:
        if isinstance(laser, FlashlampLaserProfile):
            durations = [0, 0]
        interval, offsets = _pair_offsets(cameras, spacing, durations[0])
        triggers = {0: 'A'}

        if any(camera.shutter_mode == 'single' for camera in cameras):
            if any(camera.shutter_mode != 'single' for camera in cameras):
                msg = 'Double Exposure requires matching shutter modes.'
                raise ProjectError(msg)
            triggers[interval] = 'B'
    else:
        windows = [
            _shutter_window(
                camera.exposure_us,
                camera.profile,
                camera.timing,
            )
            for camera in cameras
        ]
        window = (
            max(row.latest_open for row in windows),
            min(row.earliest_close for row in windows),
        )
        offsets = _light_offsets(spacing, durations, window)
        triggers = {0: mode}

    if period is not None:
        for camera in cameras:
            _check_camera_period(camera, capture, period, interval)

    events = _sample_events(
        triggers,
        camera_outputs,
        offsets,
        light_outputs,
        durations,
    )
    emitted_pulses = sum(
        event['illumination_output'] is not None for event in events
    )
    if emitted_pulses != pulses:
        msg = 'The sequence must emit one edge per illumination pulse.'
        raise ProjectError(msg)

    roles = ['A', 'B'] if paired else [mode]
    expected = capture.sample_count * len(roles)
    resolved = [
        replace(camera, synchronizer_output=output, expected_frames=expected)
        for camera, output in zip(cameras, camera_outputs, strict=True)
    ]
    separation = spacing if pulses == 2 else None
    sequence = {
        'profile': SEQUENCE_PROFILE,
        'events_per_sample': events,
        'frame_roles': roles,
        'programmed_ab_spacing_us': interval,
        'programmed_illumination_separation_us': separation,
    }

    return sequence, resolved


def camera_only_plan(
    cameras: list[dict],
    outputs: list[str],
    mode: str,
    rate: int | float,
    max_width: int | float,
    level: str,
    profile: dict,
) -> dict:
    timed = mode == 'timed'
    if not timed and not profile['externalTrigger']:
        raise ProjectError('The synchronizer has no external trigger input.')

    channels = list(dict.fromkeys(row['opensync_output'] for row in cameras))
    events = _sample_events({0: 'single_exposure'}, channels, [], [], [])
    capture = {
        'mode': 'single_exposure',
        'timing': 'free_run' if timed else 'hardware',
        'interframe_us': None,
        'samples': None,
        'repetition_frequency_hz': rate if timed else None,
        'minimum_period_us': max(100, max_width + 10),
        'trigger_delay_us': 0,
        'trigger_skips': 0,
        'warm_up_triggers': 0,
    }

    return {
        'capture': capture,
        'cameras': cameras,
        'synchronizer': {
            'profile': profile,
            'laser_profile': None,
            'outputs': outputs,
            'trigger': (
                ['disabled' if timed else 'rising']
                if profile['externalTrigger']
                else []
            ),
            'gate': ['disabled'] if profile['externalGate'] else [],
            'output_levels': [level] * len(outputs),
        },
        'sequence': {
            'events_per_sample': events,
            'frame_roles': ['single_exposure'],
        },
    }
