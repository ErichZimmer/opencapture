import math
from dataclasses import dataclass
from fractions import Fraction

from ..adapters.opensync import format_us, pulse_buffer
from ..validation import ProjectError


__all__ = [
    'CLOCK_DIVIDER',
    'FiniteWaveform',
    'finite_waveform',
    'synchronizer_config',
]

CLOCK_DIVIDER = 1


def _ceil_ns(microseconds):
    rounded = round(math.ceil(microseconds * 1000) / 1000, 3)
    return int(rounded) if rounded.is_integer() else rounded


def _exact_number(value):
    if isinstance(value, float):
        # Whole settings retain all their integer bits, including above 2^53.
        if value.is_integer():
            return int(value)
        return Fraction(str(value))

    return value or 0


@dataclass(frozen=True)
class FiniteWaveform:
    edges: dict[int, list[float]]
    event_shift_us: float
    end_us: int | Fraction | float


def _camera_trigger_specs(cameras):
    triggers = {}

    for row in cameras:
        channel = row['opensync_output']
        width = _exact_number(row['profile'].get('triggerTtlWidthUs', 1))
        trigger = (width, row['trigger_edge'])

        if triggers.setdefault(channel, trigger) != trigger:
            msg = (
                f'Cameras sharing output {channel} must use the same '
                'trigger TTL width and edge.'
            )
            raise ProjectError(msg)

    return triggers


def _flashlamp_event_pulses(event_at, light_channel, sync, laser, energy_pct):
    number = int(sync['outputs'][light_channel - 1][-1])
    oscillator = laser['oscillators'][number - 1]
    full = oscillator['fullPowerDelayUs']
    low = oscillator['lowPowerDelayUs']

    if full is None or low is None:
        msg = 'Set the flashlamp power delays in the laser profile.'
        raise ProjectError(msg)

    q_at = event_at - _exact_number(oscillator.get('qSwitchToLightDelayUs'))
    q_width = _exact_number(oscillator['qSwitchWidthUs']) or 1

    energy = Fraction(energy_pct, 100)
    low_exact = _exact_number(low)
    pump_delay = low_exact + (_exact_number(full) - low_exact) * energy
    lead = math.floor(pump_delay + Fraction(1, 2))

    lamp = sync['outputs'].index(f'flashlamp-{number}') + 1
    lamp_width = _exact_number(oscillator['flashlampWidthUs']) or 1

    return q_at, q_width, lamp, q_at - lead, lamp_width


def _collect_sample_pulses(plan, camera_triggers):
    sync = plan['synchronizer']
    laser = sync['laser_profile']
    events = plan['sequence']['events_per_sample']
    pulses = {}
    light_end = 0

    for event in events:
        at = _exact_number(event['offset_us'])

        for channel in event['camera_outputs']:
            width, edge = camera_triggers[channel]
            start = at - width if edge == 'falling' else at
            pulses.setdefault(channel, []).append((start, width))

        light = event['illumination_output']
        if light is None:
            continue

        width = _exact_number(event['illumination_duration_us'])
        light_end = max(light_end, at + width)

        if laser['kind'] == 'flashlamp':
            at, width, lamp, lamp_at, lamp_width = _flashlamp_event_pulses(
                at,
                light,
                sync,
                laser,
                plan['capture']['pulse_energy_percent'],
            )
            pulses.setdefault(lamp, []).append((lamp_at, lamp_width))

        pulses.setdefault(light, []).append((at, width))

    return pulses, light_end


def _compute_event_shift(pulses, capture):
    first = min(at for output in pulses.values() for at, _ in output)
    delay = _exact_number(capture['trigger_delay_us'])

    if capture['timing'] == 'hardware':
        if first + delay < 0:
            lead = float(-first)
            msg = (
                f'External trigger delay must allow {lead:g} µs of pulse lead.'
            )
            raise ProjectError(msg)
        return delay

    return -min(0, first)


def _build_channel_edges(pulses, shift, light_end, camera_triggers):
    edges = {}
    last_end = light_end + shift

    for channel, output in pulses.items():
        times = []

        for at, width in sorted(output):
            rising = at + shift
            falling = rising + width
            if rising < 0 or (times and rising <= times[-1]):
                msg = (
                    f'Synchronizer output {channel} has overlapping pulses.'
                )
                raise ProjectError(msg)
            times.extend((rising, falling))

        seconds = [float(t / 1_000_000) for t in times]
        if channel in camera_triggers and any(
            a >= b for a, b in zip(seconds, seconds[1:])
        ):
            msg = f'Camera pulse edges on output {channel} are too close.'
            raise ProjectError(msg)

        edges[channel] = seconds
        last_end = max(times[-1], last_end)

    return edges, last_end


def finite_waveform(plan: dict) -> FiniteWaveform:
    camera_triggers = _camera_trigger_specs(plan['cameras'])
    pulses, light_end = _collect_sample_pulses(plan, camera_triggers)
    shift = _compute_event_shift(pulses, plan['capture'])
    edges, last_end = _build_channel_edges(
        pulses,
        shift,
        light_end,
        camera_triggers,
    )

    return FiniteWaveform(edges, float(shift), last_end)


def _check_opensync_camera_period(channel, edges, period_s):
    # Match :PULS0:PER in pulse_settings. Each buffer duration is
    # rounded separately, including delays before and between pulses.
    period_us = Fraction(format_us(period_s * 1_000_000).removesuffix('US'))
    durations = pulse_buffer(channel, edges).split(',')[1::2]
    total_us = sum(Fraction(token.removesuffix('US')) for token in durations)

    if total_us >= period_us:
        msg = (
            f'Camera output {channel} must end before the next '
            'OpenSync sample period.'
        )
        raise ProjectError(msg)


def _camera_rate_limit_hz(camera, mode):
    profile = camera.get('profile') or {}
    depth = camera.get('pixel_format')
    timing = (profile.get('timingByDepth') or {}).get(depth)
    if not timing:
        return None

    if mode == 'double_exposure_ab':
        if profile.get('pivShutter'):
            return timing.get('maxPivRateHz')
        rate = timing.get('maxFrameRateHz')
        return rate / 2 if rate else None

    return timing.get('maxFrameRateHz')


def _hardware_minimum_period_us(plan):
    capture = plan['capture']
    minimum = capture.get('minimum_period_us', 0)
    mode = capture['mode']
    rates = []

    for camera in plan['cameras']:
        if camera.get('roi') is not None:
            continue
        rate = _camera_rate_limit_hz(camera, mode)
        if rate:
            rates.append(rate)

    laser = plan['synchronizer'].get('laser_profile')
    if laser:
        laser_rate = (
            laser.get('maxFrequencyHz')
            or laser.get('fundamentalFrequencyHz')
        )
        if laser_rate:
            rates.append(laser_rate)

    if rates:
        minimum = max(
            minimum,
            _ceil_ns(Fraction(1_000_000) / _exact_number(min(rates))),
        )

    return minimum


def _resolve_sample_period_us(plan, waveform):
    capture = plan['capture']
    sync = plan['synchronizer']
    frequency = capture['repetition_frequency_hz']

    if frequency:
        period_us = 1_000_000 / frequency
        if not math.isfinite(period_us):
            raise ProjectError('The sample period is too long to program.')
        period_us = round(period_us, 3)
        if period_us.is_integer():
            period_us = int(period_us)
    else:
        period_us = max(
            _ceil_ns(waveform.end_us + 1),
            _hardware_minimum_period_us(plan),
        )

    rate = frequency
    if not rate and sync['laser_profile'] and capture['samples'] > 1:
        rate = sync['laser_profile']['minFrequencyHz']

    # The rounded clock period can exceed the exact interval.
    fills_interval = (
        rate and waveform.end_us * _exact_number(rate) >= 1_000_000
    )
    if fills_interval or period_us <= waveform.end_us:
        raise ProjectError('The waveform must fit in the sample period.')

    return period_us


def _first_enabled(values):
    for value in values:
        if value != 'disabled':
            return value
    return None


def synchronizer_config(plan: dict) -> tuple[dict, dict]:
    capture = plan['capture']
    sync = plan['synchronizer']
    waveform = finite_waveform(plan)

    period_us = _resolve_sample_period_us(plan, waveform)
    period_s = period_us / 1_000_000

    channels = {camera['opensync_output'] for camera in plan['cameras']}
    for channel in channels:
        edges = waveform.edges[channel]
        # Conversion to seconds can erase the gap before the next trigger.
        if edges[-1] >= period_s:
            msg = f'Camera output {channel} must fit in the sample period.'
            raise ProjectError(msg)
        if sync['profile']['adapter'] == 'opensync':
            _check_opensync_camera_period(channel, edges, period_s)

    warm_up = capture['warm_up_triggers'] or 0
    samples = capture['samples'] or 0
    skips = capture['trigger_skips'] or 0
    trigger = _first_enabled(sync['trigger'])
    gate = _first_enabled(sync['gate'])

    functions = sync['outputs']
    overrides = sync.get('gated', [None] * len(functions))
    gated = [
        role.startswith(('q-switch-', 'diode-')) if override is None
        else override
        for role, override in zip(functions, overrides, strict=True)
    ]
    channel_gate = bool(gate and any(gated))
    levels = sync.get('output_levels', ['LVTTL'] * len(functions))

    clock = {
        'state': False,
        'divider': CLOCK_DIVIDER,
        'period': period_s,
        'bcounter': (samples + warm_up) * (1 + skips),
        'pcounter': 1,
        'ocounter': 0,
        'trigger_mode': 'TRIG' if trigger else 'DIS',
        'trigger_edge': 'FALL' if trigger == 'falling' else 'RIS',
        'gate_mode': 'CHAN' if channel_gate else 'DIS',
        'gate_level': 'LOW' if gate == 'active-low' else 'HIGH',
    }
    for kind in ('trigger', 'gate'):
        voltage_key = f'{kind}_voltages'
        if voltage_key in sync:
            clock[voltage_key] = list(sync[voltage_key])

    pulses = {}
    for channel in range(1, len(functions) + 1):
        edges = waveform.edges.get(channel, [])
        pulse = {
            'state': bool(edges),
            'divider': CLOCK_DIVIDER,
            'data': edges,
            'wcounter': warm_up * (1 + skips) + skips,
            'bcounter': samples,
            'pcounter': 1,
            'ocounter': skips,
            'sync': 'T0',
            'output_level': levels[channel - 1],
        }
        if channel_gate:
            pulse['gate_mode'] = 'OUTP' if gated[channel - 1] else 'DIS'
            pulse['gate_level'] = clock['gate_level']

        pulses[f'channel_{channel}'] = pulse

    return clock, pulses
