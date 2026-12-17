import re
from sys import float_info
from urllib.parse import unquote

from .projects.settings import AcquisitionSettings


__all__ = [
    'ACQUISITION_DEFAULTS',
    'ADAPTER_ID',
    'CALIBRATION_DEFAULTS',
    'CALIBRATION_UNITS',
    'CAMERA_FORMATS',
    'CAMERA_OUTPUT_FUNCTIONS',
    'CAMERA_SLOTS',
    'CATALOGS',
    'DEFAULT_EXPOSURE_US',
    'MAX_PROFILE_CHANNELS',
    'OUTPUT_FIELDS',
    'PREFERENCES_DEFAULTS',
    'ProjectError',
    'SETTINGS',
    'SIGNAL_FIELDS',
    'acquisition_settings',
    'calibration_settings',
    'camera_capabilities',
    'camera_exposure',
    'camera_identity',
    'camera_roi',
    'check_camera_output',
    'check_device_exposure',
    'check_internal_rate',
    'check_sensor_binning',
    'check_trigger_limits',
    'existing_id',
    'exposure_profile',
    'gain_value',
    'gentl_identity',
    'object_fields',
    'preferences_settings',
    'read_acquisition_settings',
    'saved_camera_output',
    'saved_synchronizer_selector',
    'settings_changes',
    'validate_cameras',
    'validate_signal_settings',
    'validate_synchronizer',
]


class ProjectError(ValueError):
    """
    Domain validation or conflict error carrying an HTTP status code.

    Parameters
    ----------
    message : str
        Human-readable diagnostic explaining why the request or record was
        rejected.
    status : int, optional
        HTTP status code reported by workspace API routes (default 422).

    Attributes
    ----------
    status : int
        Associated HTTP status code.
    """

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


SETTINGS = {
    'name': 120,
    'projectType': 30,
    'imageLayout': 40,
    'timeZone': 80,
    'experimentId': 120,
    'operator': 160,
    'notes': 16000,
}

CAMERA_FORMATS = ('Mono8', 'Mono10', 'Mono12')
OUTPUT_FIELDS = ('bitDepth', 'gainDb', 'sensorBinning')
DEFAULT_EXPOSURE_US = 300
ACQUISITION_DEFAULTS = AcquisitionSettings().as_record()
PREFERENCES_DEFAULTS = {
    'showFrameFilename': False,
    'autoscaleImages': False,
}
CALIBRATION_UNITS = ('mm', 'µm', 'cm', 'm', 'in')
CALIBRATION_DEFAULTS = {
    'timing': 'timed',
    'retain': True,
    'rateHz': 1,
    'z': None,
    'units': 'mm',
    'camera': None,
}
CATALOGS = (
    'devices',
    'profiles',
    'laserProfiles',
    'cameraDevices',
    'cameraProfiles',
    'outputFunctions',
    'triggerFunctions',
    'gateFunctions',
)
SIGNAL_FIELDS = {
    'outputLevels': 'output_levels',
    'gated': 'gated',
    'triggerVoltages': 'trigger_voltages',
    'gateVoltages': 'gate_voltages',
}

# Bound the number of input controls a catalog can ask the workspace to render.
MAX_PROFILE_CHANNELS = 256
ADAPTER_ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,44}')

CAMERA_SLOTS = tuple(f'cam{index}' for index in range(8))
CAMERA_OUTPUT_FUNCTIONS = tuple(
    f'camera-{index}' for index in range(len(CAMERA_SLOTS))
)

_CALIBRATION_SLOT = re.compile(r'cam(?:1[01]|[0-9])')
_PROJECT_TYPES = ('Planar', 'Stereo')
_IMAGE_LAYOUTS = ('Single folder', 'Per camera')
_ACQUISITION_MODES = (
    'single_exposure',
    'double_exposure_ab',
    'autocorrelation',
)
_ROI_LABELS = {
    'xStart': 'X start',
    'yStart': 'Y start',
    'xEnd': 'X end',
    'yEnd': 'Y end',
}


def _is_finite_number(value):
    return type(value) in (int, float) and abs(value) <= float_info.max


def _is_positive_finite(value):
    return type(value) in (int, float) and 0 < value <= float_info.max


def _is_nonnegative_finite(value):
    return type(value) in (int, float) and 0 <= value <= float_info.max


def object_fields(value, allowed, required=()) -> dict:
    if not isinstance(value, dict):
        raise ProjectError('Expected a JSON object.')

    fields = set(value)
    if fields - set(allowed):
        raise ProjectError('The request contains an unsupported field.')
    if set(required) - fields:
        raise ProjectError('The request is missing a required field.')

    return value


def settings_changes(value: dict) -> dict[str, str]:
    object_fields(value, SETTINGS)
    changes = {}

    for key, text in value.items():
        if not isinstance(text, str) or len(text) > SETTINGS[key]:
            raise ProjectError(f'Invalid value for {key}.')

        try:
            text.encode('utf-8')
        except UnicodeError as error:
            msg = f'Invalid text encoding for {key}.'
            raise ProjectError(msg) from error

        changes[key] = text if key == 'notes' else text.strip()

    if 'name' in changes and not changes['name']:
        raise ProjectError('Enter a project name.')
    if (
        'projectType' in changes
        and changes['projectType'] not in _PROJECT_TYPES
    ):
        raise ProjectError('Choose a supported project type.')
    if (
        'imageLayout' in changes
        and changes['imageLayout'] not in _IMAGE_LAYOUTS
    ):
        raise ProjectError('Choose a supported image layout.')
    if 'timeZone' in changes and not changes['timeZone']:
        raise ProjectError('Enter a time zone.')

    return changes


def preferences_settings(value: dict) -> dict[str, bool]:
    object_fields(value, PREFERENCES_DEFAULTS)
    result = dict(PREFERENCES_DEFAULTS)

    for key in PREFERENCES_DEFAULTS:
        if key not in value:
            continue

        flag = value[key]
        if type(flag) is not bool:
            raise ProjectError(f'Invalid value for {key}.')
        result[key] = flag

    return result


def calibration_settings(value: dict) -> dict:
    object_fields(value, CALIBRATION_DEFAULTS)
    result = dict(CALIBRATION_DEFAULTS)

    if 'timing' in value:
        timing = value['timing']
        if timing not in ('timed', 'triggered'):
            msg = 'Choose timed or triggered calibration timing.'
            raise ProjectError(msg)
        result['timing'] = timing

    if 'retain' in value:
        retain = value['retain']
        if type(retain) is not bool:
            msg = 'Choose whether to retain calibration images in RAM.'
            raise ProjectError(msg)
        result['retain'] = retain

    if 'rateHz' in value:
        rate = value['rateHz']
        if rate is not None and not _is_positive_finite(rate):
            msg = (
                'Calibration rate must be a positive finite number in Hz.'
            )
            raise ProjectError(msg)
        result['rateHz'] = rate

    if 'z' in value:
        position = value['z']
        if position is not None and not _is_finite_number(position):
            msg = (
                'Calibration Z position must be a finite number or blank.'
            )
            raise ProjectError(msg)
        result['z'] = position

    if 'units' in value:
        units = value['units']
        if units not in CALIBRATION_UNITS:
            msg = 'Choose supported calibration position units.'
            raise ProjectError(msg)
        result['units'] = units

    if 'camera' in value:
        camera = value['camera']
        invalid_slot = camera is not None and (
            not isinstance(camera, str)
            or _CALIBRATION_SLOT.fullmatch(camera) is None
        )
        if invalid_slot:
            raise ProjectError('Choose a valid calibration camera slot.')
        result['camera'] = camera

    return result


def check_trigger_limits(profile: dict) -> None:
    for source in ('Internal', 'External'):
        low = profile.get(f'min{source}RateHz')
        high = profile.get(f'max{source}RateHz')

        for value in (low, high):
            if value is not None and not _is_positive_finite(value):
                msg = (
                    f'{source} Trigger limits must be positive finite '
                    'numbers in Hz or blank.'
                )
                raise ProjectError(msg)

        if low is not None and high is not None and low > high:
            msg = f'{source} Trigger minimum cannot exceed its maximum.'
            raise ProjectError(msg)


def check_internal_rate(
    profile: dict | None,
    rate: int | float | None,
) -> None:
    if profile is None or rate is None:
        return

    low = profile.get('minInternalRateHz')
    high = profile.get('maxInternalRateHz')
    if (low is None or low <= rate) and (high is None or rate <= high):
        return

    if low is None:
        permitted = f'at most {high} Hz'
    elif high is None:
        permitted = f'at least {low} Hz'
    else:
        permitted = f'{low} to {high} Hz'

    name = profile['name']
    msg = (
        f'{rate} Hz is outside the Internal Trigger rate limits for '
        f'{name} ({permitted}).'
    )
    raise ProjectError(msg)


def acquisition_settings(value: dict, profile: dict | None = None) -> dict:
    object_fields(value, ACQUISITION_DEFAULTS, ACQUISITION_DEFAULTS)

    mode = value['mode']
    if mode not in _ACQUISITION_MODES:
        raise ProjectError('Choose a supported acquisition mode.')
    if value['start'] not in ('software', 'physical'):
        raise ProjectError('Choose Software or Physical button for Start.')
    if value['triggerMode'] not in ('free', 'triggered'):
        raise ProjectError('Choose Free Run or Triggered.')
    if value['onOvertrigger'] not in ('stop', 'continue'):
        msg = 'Choose stop or continue for frame count faults.'
        raise ProjectError(msg)
    if type(value['keepIncompleteCapture']) is not bool:
        msg = 'Choose whether to keep images from incomplete captures.'
        raise ProjectError(msg)

    # Browser number inputs can represent integers exactly up to this limit.
    max_count = 2**53 - 1
    integer_fields = (
        (
            'interframeUs',
            'Interframe time (µs)',
            1,
            1_000_000,
            mode == 'single_exposure',
        ),
        ('pulseEnergyPercent', 'Pulse energy (%)', 0, 100, False),
        ('sampleCount', 'Sample count', 1, 1_000_000, False),
        ('triggerSkips', 'Trigger skips', 0, max_count, True),
        ('warmUpTriggers', 'Warm-up triggers', 0, max_count, True),
    )

    for key, label, minimum, maximum, optional in integer_fields:
        number = value[key]
        if optional and number is None:
            continue
        if type(number) is not int or not minimum <= number <= maximum:
            msg = (
                f'{label} must be a whole number from '
                f'{minimum:,} to {maximum:,}.'
            )
            raise ProjectError(msg)

    duration = value['diodePulseDurationUs']
    if not _is_positive_finite(duration):
        msg = 'Diode pulse duration must be positive and finite.'
        raise ProjectError(msg)

    rate = value['repetitionFrequencyHz']
    if rate is not None:
        if type(rate) in (int, float) and value['triggerMode'] == 'free':
            check_internal_rate(profile, rate)
        if not _is_positive_finite(rate):
            msg = 'Rep. frequency must be positive and finite or blank.'
            raise ProjectError(msg)

    delay = value['triggerDelayUs']
    if delay is not None and not _is_nonnegative_finite(delay):
        msg = 'Trigger delay (µs) must be blank or finite and nonnegative.'
        raise ProjectError(msg)

    for key, label in (('saveTiffs', 'Save TIFFs'), ('sendLive', 'Send live')):
        if type(value[key]) is not bool:
            msg = f'{label} must be checked or unchecked.'
            raise ProjectError(msg)

    return value


def read_acquisition_settings(record: dict) -> AcquisitionSettings:
    validated = acquisition_settings(record)
    return AcquisitionSettings.from_record(validated)


def existing_id(value: object, choices, label: str) -> None:
    if not isinstance(value, str) or value not in choices:
        raise ProjectError(f'Choose an existing {label}.')


def validate_signal_settings(
    settings: dict,
    outputs: int,
    triggers: int,
    gates: int,
) -> None:
    counts = {
        'output_levels': outputs,
        'gated': outputs,
        'trigger_voltages': triggers,
        'gate_voltages': gates,
    }

    for field, values in settings.items():
        label = field.replace('_', ' ')
        if (
            field in ('trigger_voltages', 'gate_voltages')
            and not counts[field]
        ):
            raise ProjectError(f'{label} requires a supported input.')
        if not isinstance(values, list) or len(values) != counts[field]:
            raise ProjectError(f'Set {label} for every profile channel.')

        if field == 'output_levels':
            if any(level not in ('LVTTL', 'TTL') for level in values):
                raise ProjectError('Choose LVTTL or TTL for each output.')
        elif field == 'gated':
            # A null override follows the assigned function's default.
            if any(v is not None and type(v) is not bool for v in values):
                msg = 'Choose a valid gate setting per output.'
                raise ProjectError(msg)
        elif not all(
            type(v) in (int, float) and 1.6 <= v <= 20 for v in values
        ):
            raise ProjectError(f'Set {label} between 1.6 and 20 V.')


def _validate_registrations(registrations, ids):
    if (
        not isinstance(registrations, list)
        or len(registrations) > len(ids['devices'])
    ):
        msg = 'The assignment must include the registered synchronizers.'
        raise ProjectError(msg)

    profiles_by_device = {}
    registration_fields = ('deviceId', 'profileId')
    for entry in registrations:
        object_fields(entry, registration_fields, registration_fields)
        registered_device = entry['deviceId']
        registered_profile = entry['profileId']

        existing_id(registered_device, ids['devices'], 'synchronizer')
        existing_id(
            registered_profile,
            ids['profiles'],
            'synchronizer profile',
        )
        saved_synchronizer_selector(
            ids['devices'][registered_device],
            ids['profiles'][registered_profile]['adapter'],
        )

        if registered_device in profiles_by_device:
            raise ProjectError('A synchronizer can be registered only once.')
        profiles_by_device[registered_device] = registered_profile

    return profiles_by_device


def validate_synchronizer(value: dict, ids: dict) -> None:
    fields = (
        'deviceId',
        'profileId',
        'laserProfileId',
        'outputs',
        'trigger',
        'gate',
        'registrations',
    )
    object_fields(value, (*fields, *SIGNAL_FIELDS), fields)

    device_id = value['deviceId']
    profile_id = value['profileId']
    laser_profile_id = value['laserProfileId']

    if device_id is not None:
        existing_id(device_id, ids['devices'], 'synchronizer')
    if profile_id is not None or device_id is not None:
        existing_id(profile_id, ids['profiles'], 'synchronizer profile')
    if laser_profile_id is not None:
        existing_id(laser_profile_id, ids['laserProfiles'], 'laser profile')

    profiles_by_device = _validate_registrations(value['registrations'], ids)
    if (
        device_id is not None
        and profiles_by_device.get(device_id) != profile_id
    ):
        msg = 'Register the selected synchronizer with its selected profile.'
        raise ProjectError(msg)

    profile = ids['profiles'].get(profile_id, {})
    channel_count = profile.get('outputChannels', 0)
    signals = {
        field: value[key]
        for key, field in SIGNAL_FIELDS.items()
        if key in value
    }
    validate_signal_settings(signals, channel_count, 1, 1)

    outputs = value['outputs']
    if not isinstance(outputs, list) or len(outputs) != channel_count:
        msg = (
            f'Set a function for each of the {channel_count} '
            'output channels.'
        )
        raise ProjectError(msg)

    for output in outputs:
        existing_id(output, ids['outputFunctions'], 'output function')

    for kind in ('trigger', 'gate'):
        existing_id(value[kind], ids[f'{kind}Functions'], f'{kind} input')


def saved_synchronizer_selector(device: dict, adapter: str) -> str:
    if device.get('adapter') != adapter:
        msg = 'The selected profile uses a different device adapter.'
        raise ProjectError(msg)

    identifier = device['id']
    if adapter == 'opensync':
        serial = device.get('serial')
        invalid_opensync = (
            not isinstance(serial, str)
            or not serial.strip()
            or identifier != f'opensync:{serial}'
        )
        if invalid_opensync:
            msg = 'The OpenSync ID conflicts with the saved serial number.'
            raise ProjectError(msg)

    return identifier


def gentl_identity(identifier: str) -> tuple[str, str] | None:
    if identifier.startswith('gentl-cti:'):
        parts = identifier.split(':')
        if len(parts) != 7 or not all(parts[1:]):
            raise ProjectError('Invalid managed GenTL camera ID.')
        return unquote(parts[-2]), unquote(parts[-1])

    if identifier.startswith('gentl:'):
        raise ProjectError('Use a managed GenTL camera ID.')

    return None


def camera_identity(device: dict) -> tuple[str, str]:
    vendor = device.get('vendor') or ''
    identity = gentl_identity(device['id'])
    if not vendor and identity:
        vendor = identity[0]

    manufacturer = vendor.strip().casefold()
    serial = str(device.get('serial') or '').strip()
    return manufacturer, serial


def exposure_profile(profile: dict, mode: str) -> dict:
    if mode == 'double_exposure_ab' and profile.get('pivShutter'):
        return profile.get('pivExposure') or {}

    return profile


def camera_exposure(
    value: object,
    label: str,
    profile: dict | None = None,
) -> int:
    if type(value) is not int or value < 1:
        raise ProjectError(f'{label} must be positive whole µs.')

    if profile is not None:
        low = profile.get('minExposureUs')
        high = profile.get('maxExposureUs')
        if low is not None and value < low:
            msg = f'{label} is below the profile minimum ({low} µs).'
            raise ProjectError(msg)
        if high is not None and value > high:
            msg = f'{label} exceeds the profile maximum ({high} µs).'
            raise ProjectError(msg)

    return value


def check_device_exposure(
    slot: str,
    value: int | float,
    limits: tuple[int | float, int | float],
) -> None:
    low, high = limits
    if not low <= value <= high:
        msg = f'{slot} exposure must be between {low} and {high} µs.'
        raise ProjectError(msg)


def gain_value(value: object, label: str) -> int | float:
    if not _is_finite_number(value):
        raise ProjectError(f'{label} must be a finite number in dB.')

    return value


def camera_capabilities(payload: dict) -> dict:
    choices = payload.get('bitDepths')
    invalid_choices = (
        not isinstance(choices, list)
        or 'Mono8' not in choices
        or any(item not in CAMERA_FORMATS for item in choices)
        or len(set(choices)) != len(choices)
    )
    if invalid_choices:
        msg = 'Select Mono8 and optionally Mono10 and Mono12.'
        raise ProjectError(msg)

    formats = tuple(item for item in CAMERA_FORMATS if item in choices)

    if ('minGainDb' in payload) != ('maxGainDb' in payload):
        raise ProjectError('Specify both gain limits in dB.')

    low = gain_value(payload.get('minGainDb', 0), 'Minimum gain')
    high = gain_value(payload.get('maxGainDb', 0), 'Maximum gain')
    if low > high:
        raise ProjectError('Minimum gain cannot exceed maximum gain.')

    if type(payload.get('sensorBinning', False)) is not bool:
        raise ProjectError('sensorBinning must be true or false.')

    width = payload.get('triggerTtlWidthUs')
    if 'triggerTtlWidthUs' in payload and not _is_positive_finite(width):
        msg = (
            'Trigger TTL width (triggerTtlWidthUs) must be positive '
            'and finite.'
        )
        raise ProjectError(msg)

    return {
        'trigger_ttl_width_us': width,
        'bit_depths': formats,
        'min_gain_db': low,
        'max_gain_db': high,
        'sensor_binning': payload.get('sensorBinning', False),
    }


def saved_camera_output(record: dict) -> dict:
    return {key: record[key] for key in OUTPUT_FIELDS}


def check_camera_output(
    slot: str,
    output: dict,
    profile: dict | None = None,
) -> None:
    depth = output['bitDepth']
    if not isinstance(depth, str):
        raise ProjectError(f'{slot}: Bit Depth must be a format name.')

    gain = gain_value(output['gainDb'], f'{slot} Gain')
    check_sensor_binning(slot, output['sensorBinning'], profile)

    # Allow a saved choice to be displayed even after capabilities change.
    if profile is None:
        return

    if depth not in profile['bitDepths']:
        msg = f'{slot}: unsupported Bit Depth {depth!r} in this profile.'
        raise ProjectError(msg)

    low = profile.get('minGainDb', 0)
    high = profile.get('maxGainDb', 0)
    if not low <= gain <= high:
        raise ProjectError(f'{slot}: Gain must be {low} to {high} dB.')


def check_sensor_binning(
    slot: str,
    enabled: object,
    profile: dict | None,
) -> None:
    if type(enabled) is not bool:
        raise ProjectError(f'{slot}: sensorBinning must be true or false.')

    if not enabled or profile is None:
        return

    if profile.get('sensorBinning') is not True:
        msg = f'{slot}: profile does not support Sensor Binning.'
        raise ProjectError(msg)


def camera_roi(value: object, slot: str) -> dict[str, int] | None:
    if value is None:
        return None

    if not isinstance(value, dict) or value.keys() - _ROI_LABELS.keys():
        raise ProjectError(f'{slot}: invalid Region of interest fields.')

    for key, label in _ROI_LABELS.items():
        bound = value.get(key)
        if type(bound) is not int or bound < 0:
            msg = f'{slot}: {label} must be a nonnegative integer.'
            raise ProjectError(msg)

    for axis in ('x', 'y'):
        if value[axis + 'End'] <= value[axis + 'Start']:
            name = axis.upper()
            msg = f'{slot}: {name} end must exceed {name} start.'
            raise ProjectError(msg)

    return value


def validate_cameras(value: object, ids: dict) -> None:
    if not isinstance(value, list) or len(value) > len(CAMERA_SLOTS):
        raise ProjectError('Assign up to eight project cameras.')

    devices = set()
    slots = set()
    manufacturers = {}
    fields = ('deviceId', 'profileId', 'slot')

    for camera in value:
        object_fields(camera, fields, fields)
        device_id = camera['deviceId']
        slot = camera['slot']

        existing_id(device_id, ids['cameraDevices'], 'camera')
        existing_id(
            camera['profileId'],
            ids['cameraProfiles'],
            'camera profile',
        )

        if not isinstance(slot, str) or slot not in CAMERA_SLOTS:
            msg = 'Choose an available camera slot from cam0 through cam7.'
            raise ProjectError(msg)
        if slot in slots or device_id in devices:
            msg = 'Assign each camera and project slot at most once.'
            raise ProjectError(msg)

        vendor, serial = camera_identity(ids['cameraDevices'][device_id])
        vendors = manufacturers.setdefault(serial, set())
        duplicate_physical = (
            serial
            and vendors
            and (not vendor or '' in vendors or vendor in vendors)
        )
        if duplicate_physical:
            msg = 'Assign each physical camera to only one project slot.'
            raise ProjectError(msg)

        vendors.add(vendor)
        slots.add(slot)
        devices.add(device_id)
