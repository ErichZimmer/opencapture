from ..validation import (
    ADAPTER_ID,
    DEFAULT_EXPOSURE_US,
    MAX_PROFILE_CHANNELS,
    ProjectError,
    camera_capabilities,
    camera_exposure,
    check_trigger_limits,
    object_fields,
)
from .records import (
    CameraProfile,
    DiodeLaserProfile,
    FlashlampLaserProfile,
    OscillatorTiming,
    SynchronizerProfile,
)


__all__ = [
    'PROFILE_CATEGORIES',
    'PROFILE_TYPES',
    'current_synchronizer_profile',
    'parse_profile',
    'parse_profile_record',
]

PROFILE_CATEGORIES = {
    'camera': 'cameraProfiles',
    'synchronizer': 'profiles',
    'laser': 'laserProfiles',
}
PROFILE_TYPES = tuple(PROFILE_CATEGORIES.values())

_CAMERA_VALUES = (
    'minExposureUs',
    'maxExposureUs',
    'defaultExposureUs',
    'triggerJitterUs',
    'exposureJitterUs',
    'blindTimeUs',
)
_TRIGGER_RATES = (
    'minInternalRateHz',
    'maxInternalRateHz',
    'minExternalRateHz',
    'maxExternalRateHz',
)
_OSCILLATOR_VALUES = (
    'flashlampWidthUs',
    'qSwitchWidthUs',
    'qSwitchToLightDelayUs',
    'fullPowerDelayUs',
    'lowPowerDelayUs',
)
_LASER_COMMON = ('minSeparationUs', 'maxSeparationUs', 'minFrequencyHz')


def parse_profile(category, payload, identifier):
    if category not in PROFILE_TYPES:
        raise ProjectError('Unknown profile type.', 404)
    if not isinstance(payload, dict):
        raise ProjectError('Expected a profile.')

    name = payload.get('name')
    if not isinstance(name, str) or not name.strip() or len(name) > 120:
        msg = 'Enter a profile name of up to 120 characters.'
        raise ProjectError(msg)

    name = name.strip()
    if category == 'laserProfiles':
        return _laser_profile(payload, identifier, name)

    adapter_id = payload.get('adapter')
    if not isinstance(adapter_id, str) or not ADAPTER_ID.fullmatch(adapter_id):
        msg = 'Use the lowercase ID of an installed adapter.'
        raise ProjectError(msg)

    if category == 'profiles':
        return _synchronizer_profile(payload, identifier, name, adapter_id)

    return _camera_profile(payload, identifier, name, adapter_id)


def parse_profile_record(category, record):
    if not isinstance(record, dict) or not isinstance(record.get('id'), str):
        raise ProjectError('Invalid profile ID.', 409)

    fields = {key: value for key, value in record.items() if key != 'id'}
    return parse_profile(category, fields, record['id'])


def current_synchronizer_profile(saved, profiles):
    # Refresh input capabilities and rates; output routing stays with the
    # project.
    for profile in profiles:
        if profile['id'] != saved['id']:
            continue

        updated = dict(saved)
        updated['name'] = profile['name']
        updated['externalTrigger'] = profile['externalTrigger']
        updated['externalGate'] = profile['externalGate']
        for key in _TRIGGER_RATES:
            updated[key] = profile.get(key)
        return updated

    return saved


def _check_numbers(source, keys):
    for key in keys:
        value = source.get(key)
        if value is None:
            continue

        if type(value) not in (int, float) or not 0 <= value <= 1e308:
            msg = f'{key} must be a finite, nonnegative number or blank.'
            raise ProjectError(msg)


def _check_limits(source, low, high):
    minimum = source.get(low)
    maximum = source.get(high)

    if minimum is not None and maximum is not None and minimum > maximum:
        raise ProjectError(f'{low} cannot exceed {high}.')


def _synchronizer_profile(payload, identifier, name, adapter):
    required = (
        'adapter',
        'outputChannels',
        'externalTrigger',
        'externalGate',
    )
    object_fields(payload, ('name', *required, *_TRIGGER_RATES), required)

    count = payload['outputChannels']
    if type(count) is not int or not 1 <= count <= MAX_PROFILE_CHANNELS:
        msg = f'Set 1 to {MAX_PROFILE_CHANNELS} output channels.'
        raise ProjectError(msg)

    for key in ('externalTrigger', 'externalGate'):
        if type(payload[key]) is not bool:
            raise ProjectError(f'{key} must be true or false.')

    check_trigger_limits(payload)

    return SynchronizerProfile(
        id=identifier,
        name=name,
        adapter=adapter,
        output_channels=count,
        external_trigger=payload['externalTrigger'],
        external_gate=payload['externalGate'],
        min_internal_rate_hz=payload.get('minInternalRateHz'),
        max_internal_rate_hz=payload.get('maxInternalRateHz'),
        min_external_rate_hz=payload.get('minExternalRateHz'),
        max_external_rate_hz=payload.get('maxExternalRateHz'),
    )


def _shutter_settings(payload, depths):
    native = payload.get('pivShutter', False)
    if type(native) is not bool:
        raise ProjectError('PIV Shutter must be checked or unchecked.')

    if native:
        fixed = payload.get('fixedExposures', False)
        if type(fixed) is not bool:
            msg = 'Fixed Exposures must be checked or unchecked.'
            raise ProjectError(msg)
    else:
        fixed = False

    table = payload.get('timingByDepth')
    if not depths or not isinstance(table, dict) or set(table) != set(depths):
        raise ProjectError('Provide timing for each enabled bit depth.')

    fields = ['triggerDelayUs', 'minInterframeUs', 'maxFrameRateHz']
    if native:
        fields.append('maxPivRateHz')
    if fixed:
        fields.append('exposure1Us')

    zero_ok = ('triggerDelayUs', 'minInterframeUs')
    timings = {}
    for depth in depths:
        row = table[depth]
        object_fields(row, fields, fields)
        _check_numbers(row, fields)
        for key in fields:
            value = row[key]
            if value is None or (key not in zero_ok and value == 0):
                raise ProjectError(f'Enter a valid {key} for {depth}.')
        timings[depth] = dict(row)

    piv_exposure = None
    if native and not fixed:
        exposure = payload.get('pivExposure')
        bounds = ('minExposureUs', 'maxExposureUs', 'defaultExposureUs')
        object_fields(exposure, bounds, bounds)

        for key in ('minExposureUs', 'maxExposureUs'):
            camera_exposure(exposure[key], f'PIV {key}')

        camera_exposure(
            exposure['defaultExposureUs'],
            'PIV default',
            exposure,
        )
        piv_exposure = dict(exposure)

    return {
        'timing_by_depth': timings,
        'piv_shutter': native,
        'fixed_exposures': fixed,
        'piv_exposure': piv_exposure,
    }


def _camera_profile(payload, identifier, name, adapter):
    fields = (
        'name',
        'adapter',
        'resolutionX',
        'resolutionY',
        'triggerInput',
        'triggerTtlWidthUs',
        'bitDepths',
        'pivShutter',
        'fixedExposures',
        'pivExposure',
        'timingByDepth',
        'minGainDb',
        'maxGainDb',
        'sensorBinning',
        *_CAMERA_VALUES,
    )
    required = (
        'adapter',
        'resolutionX',
        'resolutionY',
        'bitDepths',
        'timingByDepth',
    )
    object_fields(payload, fields, required)

    dimensions = (
        ('resolutionX', 'Resolution X'),
        ('resolutionY', 'Resolution Y'),
    )
    for key, label in dimensions:
        size = payload[key]
        if type(size) is not int or size < 1:
            msg = f'{label} must be a positive whole number of pixels.'
            raise ProjectError(msg)

    _check_numbers(payload, _CAMERA_VALUES)
    _check_limits(payload, 'minExposureUs', 'maxExposureUs')

    for key in ('minExposureUs', 'maxExposureUs'):
        limit = payload.get(key)
        if limit is not None and (type(limit) is not int or limit < 1):
            msg = f'{key} must be positive whole µs or blank.'
            raise ProjectError(msg)

    default = camera_exposure(
        payload.get('defaultExposureUs', DEFAULT_EXPOSURE_US),
        'Default exposure',
        payload,
    )

    capabilities = camera_capabilities(payload)
    pin = payload.get('triggerInput')
    if 'triggerInput' in payload and (
        type(pin) is not int or not 0 <= pin <= 7
    ):
        msg = 'Choose a camera trigger input from 0 to 7.'
        raise ProjectError(msg)

    shutter = _shutter_settings(payload, capabilities['bit_depths'])
    return CameraProfile(
        id=identifier,
        name=name,
        adapter=adapter,
        resolution_x=payload['resolutionX'],
        resolution_y=payload['resolutionY'],
        trigger_input=pin,
        **capabilities,
        **shutter,
        trigger_jitter_us=payload.get('triggerJitterUs'),
        exposure_jitter_us=payload.get('exposureJitterUs'),
        blind_time_us=payload.get('blindTimeUs'),
        min_exposure_us=payload.get('minExposureUs'),
        max_exposure_us=payload.get('maxExposureUs'),
        default_exposure_us=default,
    )


def _oscillator(payload):
    object_fields(payload, _OSCILLATOR_VALUES)
    _check_numbers(payload, _OSCILLATOR_VALUES)
    delay = payload.get('qSwitchToLightDelayUs') or 0
    return OscillatorTiming(
        flashlamp_width_us=payload.get('flashlampWidthUs'),
        q_switch_width_us=payload.get('qSwitchWidthUs'),
        q_switch_to_light_delay_us=delay,
        full_power_delay_us=payload.get('fullPowerDelayUs'),
        low_power_delay_us=payload.get('lowPowerDelayUs'),
    )


def _laser_profile(payload, identifier, name):
    kind = payload.get('kind')
    if kind == 'flashlamp':
        numbers = (*_LASER_COMMON, 'fundamentalFrequencyHz')
        fields = ('name', 'kind', *numbers, 'oscillators')
    elif kind == 'diode':
        numbers = (
            *_LASER_COMMON,
            'minDurationUs',
            'maxDurationUs',
            'maxFrequencyHz',
        )
        fields = ('name', 'kind', *numbers)
    else:
        raise ProjectError('Select Flashlamp or Diode.')

    object_fields(payload, fields)
    _check_numbers(payload, numbers)
    _check_limits(payload, 'minSeparationUs', 'maxSeparationUs')

    if kind == 'flashlamp':
        timings = payload.get('oscillators')
        if not isinstance(timings, list) or len(timings) != 2:
            raise ProjectError('Set the timing for both oscillators.')

        _check_limits(payload, 'minFrequencyHz', 'fundamentalFrequencyHz')
        oscillators = (_oscillator(timings[0]), _oscillator(timings[1]))
        
        return FlashlampLaserProfile(
            id=identifier,
            name=name,
            min_separation_us=payload.get('minSeparationUs'),
            max_separation_us=payload.get('maxSeparationUs'),
            min_frequency_hz=payload.get('minFrequencyHz'),
            fundamental_frequency_hz=payload.get('fundamentalFrequencyHz'),
            oscillators=oscillators,
        )

    _check_limits(payload, 'minDurationUs', 'maxDurationUs')
    _check_limits(payload, 'minFrequencyHz', 'maxFrequencyHz')
    
    return DiodeLaserProfile(
        id=identifier,
        name=name,
        min_separation_us=payload.get('minSeparationUs'),
        max_separation_us=payload.get('maxSeparationUs'),
        min_frequency_hz=payload.get('minFrequencyHz'),
        min_duration_us=payload.get('minDurationUs'),
        max_duration_us=payload.get('maxDurationUs'),
        max_frequency_hz=payload.get('maxFrequencyHz'),
    )
