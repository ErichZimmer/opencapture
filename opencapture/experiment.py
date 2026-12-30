import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.composer import Composer
from ruamel.yaml.constructor import SafeConstructor
from ruamel.yaml.error import YAMLError
from ruamel.yaml.events import AliasEvent, ScalarEvent

from .acquisition.camera import ResolvedCamera
from .acquisition.sequence import (
    SEQUENCE_PROFILE,
    plan_sequence,
    synchronizer_config,
)
from .adapters.opensync import OpenSyncAdapter
from .profiles.definitions import (
    PROFILE_CATEGORIES,
    current_synchronizer_profile,
    parse_profile,
)
from .profiles.records import DiodeLaserProfile
from .projects._records import (
    MAX_RECORD_BYTES,
    camera_files,
    check_project_manifest,
    contained_path,
    read_record,
)
from .projects.assignments import (
    catalog_index,
    project_catalog,
    read_camera_assignments,
    read_synchronizer_assignment,
)
from .projects.folders import (
    app_data_root,
    capture_destination,
    folder_part,
    outside_state,
    resolve_selection,
)
from .validation import (
    ACQUISITION_DEFAULTS,
    CAMERA_SLOTS,
    SIGNAL_FIELDS,
    ProjectError,
    camera_exposure,
    camera_identity,
    camera_roi,
    check_camera_output,
    check_internal_rate,
    exposure_profile,
    gentl_identity,
    object_fields,
    read_acquisition_settings,
    saved_camera_output,
    settings_changes,
    validate_signal_settings,
)


__all__ = [
    'CAPTURE_SETTINGS',
    'CapturePlan',
    'EXPERIMENT_SCHEMA_VERSION',
    'MAX_YAML_BYTES',
    'PIXEL_FORMATS',
    'camera_assignment',
    'load_experiment',
    'load_project_plan',
    'project_experiment',
    'resolve_acquisition',
    'resolve_experiment',
    'saved_camera_serial',
]

EXPERIMENT_SCHEMA_VERSION = 2
MAX_YAML_BYTES = 256 * 1024
CAPTURE_SETTINGS = {
    'mode': 'mode',
    'on_overtrigger': 'onOvertrigger',
    'keep_incomplete_capture': 'keepIncompleteCapture',
    'samples': 'sampleCount',
    'interframe_us': 'interframeUs',
    'pulse_energy_percent': 'pulseEnergyPercent',
    'diode_pulse_duration_us': 'diodePulseDurationUs',
    'repetition_frequency_hz': 'repetitionFrequencyHz',
    'trigger_skips': 'triggerSkips',
    'trigger_delay_us': 'triggerDelayUs',
    'warm_up_triggers': 'warmUpTriggers',
    'save_tiffs': 'saveTiffs',
}
PIXEL_FORMATS = ('Mono8', 'Mono10', 'Mono12', 'Mono16')

_SURROGATE = re.compile(r'[\ud800-\udfff]')
_TRIGGER_LINE = re.compile(r'Line[0-9]+')
_ALLOWED_YAML_KINDS = ('map', 'seq', 'str', 'int', 'float', 'null', 'bool')


class _ExperimentComposer(Composer):
    def __init__(self, loader=None):
        super().__init__(loader=loader)
        self.nodes = 0

    def compose_document(self):
        version = self.parser.peek_event().version
        if version is not None and version not in ((1, 1), (1, 2)):
            msg = 'Only YAML 1.1 or 1.2 may be explicitly declared.'
            raise ProjectError(msg)

        return super().compose_document()

    def compose_node(self, parent, index):
        self.nodes += 1
        if self.depth >= 32 or self.nodes > 8192:
            raise ProjectError('The YAML document is too complex.')

        event = self.parser.peek_event()
        unsupported = (
            isinstance(event, AliasEvent)
            or event.anchor is not None
            or event.tag is not None
        )
        if unsupported:
            msg = 'YAML anchors, aliases and tags are unsupported.'
            raise ProjectError(msg)

        if isinstance(event, ScalarEvent):
            if len(event.value) > 4096:
                raise ProjectError('The YAML scalar is too long.')
            if _SURROGATE.search(event.value):
                # JSON exports can escape one character as a UTF-16 pair.
                units = event.value.encode(
                    'utf-16-le',
                    errors='surrogatepass',
                )
                event.value = units.decode('utf-16-le')

        node = super().compose_node(parent, index)

        kind = node.tag.removeprefix('tag:yaml.org,2002:')
        if kind not in _ALLOWED_YAML_KINDS:
            raise ProjectError(f'Unsupported YAML value type: {kind}.')

        return node


class _ExperimentConstructor(SafeConstructor):
    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            if key_node.tag != 'tag:yaml.org,2002:str':
                raise ProjectError('YAML field names must be strings.')

            key = key_node.value
            if key in result:
                raise ProjectError(f'Duplicate YAML field: {key}.')
            result[key] = self.construct_object(value_node, deep=deep)

        return result


def _read_yaml(path):
    if not path.is_file() or path.is_symlink():
        raise ProjectError(f'{path.name} must be a regular file.')

    with path.open('rb') as source:
        contents = source.read(MAX_YAML_BYTES + 1)
    if len(contents) > MAX_YAML_BYTES:
        msg = f'{path.name} exceeds the {MAX_YAML_BYTES:,}-byte size limit.'
        raise ProjectError(msg)

    loader = YAML(typ='safe', pure=True)
    loader.Composer = _ExperimentComposer
    loader.Constructor = _ExperimentConstructor

    try:
        return loader.load(contents.decode('utf-8-sig'))
    except ProjectError:
        raise
    except (ValueError, OverflowError, YAMLError) as error:
        msg = f'Invalid {path.name}: {error}'
        raise ProjectError(msg) from error


@dataclass(frozen=True, slots=True)
class CapturePlan:
    """
    Immutable JSON snapshot of a validated and resolved acquisition plan.

    Resolvers construct ``CapturePlan`` instances only after validating all
    capture settings, hardware profiles, routing, and waveforms.

    Attributes
    ----------
    snapshot : str
        Canonical JSON serialization of the resolved plan.
    """

    snapshot: str

    def as_dict(self) -> dict:
        """
        Return an independent mutable copy of the resolved plan dictionary.

        Returns
        -------
        dict
            Deserialized copy of ``snapshot``.
        """
        return json.loads(self.snapshot)


def _canonical_numbers(value):
    if isinstance(value, dict):
        return {key: _canonical_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_canonical_numbers(item) for item in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _text(value, label, *, max_length=120):
    invalid = (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > max_length
        or not value.isprintable()
    )
    if invalid:
        raise ProjectError(f'Invalid {label}.')

    return value.strip()


class _ProfileFiles:
    def __init__(self, directory):
        self.directory = directory
        self.records = {}

    def read(self, reference):
        if self.directory is None:
            raise ProjectError('Saved project profiles must be embedded.')

        *parents, filename = reference.split('/')
        parts = [folder_part(part) for part in parents if part != '.']
        path = self.directory.joinpath(*parts, folder_part(filename))
        canonical = resolve_selection(self.directory, path)

        if canonical not in self.records:
            self.records[canonical] = _read_yaml(canonical)

        return self.records[canonical]


def _profile(source, kind, files):
    if isinstance(source, str):
        source = files.read(source)

    if not isinstance(source, dict):
        raise ProjectError(f'Expected a {kind} profile record.')

    record = dict(source)
    if record.pop('type', kind) != kind:
        raise ProjectError(f'Expected a {kind} profile.')

    identifier = _text(record.pop('id', None), 'profile ID')
    profile = parse_profile(PROFILE_CATEGORIES[kind], record, identifier)
    if _SURROGATE.search(profile.name):
        msg = 'The profile name contains an unpaired surrogate.'
        raise ProjectError(msg)

    return profile


def _capture(value):
    required = ('mode', 'samples', 'timing')
    object_fields(value, (*CAPTURE_SETTINGS, 'timing', 'start'), required)

    timing = value['timing']
    if timing not in ('free_run', 'hardware'):
        raise ProjectError('Choose free_run or hardware sample timing.')

    start = value.get('start', 'software')
    if start not in ('software', 'physical'):
        raise ProjectError('Choose a software or physical run start.')

    settings = ACQUISITION_DEFAULTS.copy()
    if timing == 'free_run':
        settings.update(triggerDelayUs=None, triggerSkips=None)
    else:
        settings['repetitionFrequencyHz'] = None

    if value['mode'] == 'autocorrelation':
        settings['interframeUs'] = 60

    for field, key in CAPTURE_SETTINGS.items():
        if field in value:
            settings[key] = value[field]

    settings['triggerMode'] = 'free' if timing == 'free_run' else 'triggered'
    capture = read_acquisition_settings(settings)

    if capture.mode == 'single_exposure':
        capture = replace(capture, interframe_us=None)

    if timing == 'free_run':
        has_hardware_options = (
            capture.trigger_delay_us is not None
            or capture.trigger_skips is not None
        )
        if has_hardware_options:
            msg = 'Trigger delay and skips require hardware timing.'
            raise ProjectError(msg)
        if capture.repetition_frequency_hz is None:
            capture = replace(capture, repetition_frequency_hz=1)
    elif capture.repetition_frequency_hz is not None:
        msg = 'Repetition frequency requires free-run timing.'
        raise ProjectError(msg)

    return capture, start


def _channels(value, count, choices):
    if not isinstance(value, list) or len(value) != count:
        raise ProjectError('Assign each synchronizer input in the profile.')
    if any(item not in choices for item in value):
        raise ProjectError('Unsupported synchronizer input function.')

    return value


def _synchronizer(value, capture, files):
    fields = (
        'device',
        'profile',
        'laser_profile',
        'outputs',
        'trigger',
        'gate',
    )
    optional = ('sequence_profile', *SIGNAL_FIELDS.values())
    object_fields(value, (*fields, *optional), fields)

    if value.get('sequence_profile', SEQUENCE_PROFILE) != SEQUENCE_PROFILE:
        raise ProjectError('Unsupported synchronizer sequence profile.')

    device = _text(value['device'], 'synchronizer device selector')
    if device.endswith(':'):
        msg = 'The synchronizer device selector is missing its ID.'
        raise ProjectError(msg)

    profile = _profile(value['profile'], 'synchronizer', files)
    if profile.adapter == 'opensync':
        OpenSyncAdapter.validate_selector(device)

    check_internal_rate(profile.as_record(), capture.repetition_frequency_hz)
    if capture.trigger_mode == 'triggered' and not profile.external_trigger:
        msg = 'Hardware timing requires an external trigger input.'
        raise ProjectError(msg)

    trigger = _channels(
        value['trigger'],
        int(profile.external_trigger),
        ('disabled', 'rising', 'falling'),
    )
    gate = _channels(
        value['gate'],
        int(profile.external_gate),
        ('disabled', 'active-high', 'active-low'),
    )
    if capture.trigger_mode == 'triggered':
        active = sum(edge != 'disabled' for edge in trigger)
        if active != 1:
            msg = 'Enable one trigger input for hardware timing.'
            raise ProjectError(msg)
    else:
        trigger = ['disabled'] * len(trigger)

    signals = {
        key: value[key]
        for key in SIGNAL_FIELDS.values()
        if key in value
    }
    validate_signal_settings(
        signals,
        profile.output_channels,
        int(profile.external_trigger),
        int(profile.external_gate),
    )
    if not profile.external_gate:
        signals.pop('gated', None)

    laser = _profile(value['laser_profile'], 'laser', files)
    return {
        'device': device,
        'profile': profile,
        'laser_profile': laser,
        'outputs': value['outputs'],
        'trigger': trigger,
        'gate': gate,
        **signals,
        'sequence_profile': SEQUENCE_PROFILE,
    }


def _build_resolved_camera(row, alias, serial, selector, profile, mode):
    output = {
        'bitDepth': row.get('pixel_format', 'Mono8'),
        'gainDb': row.get('gain_db', 0),
        'sensorBinning': row.get('sensor_binning', False),
    }
    if output['bitDepth'] not in PIXEL_FORMATS:
        msg = f'{alias}: choose an unpacked monochrome pixel format.'
        raise ProjectError(msg)

    settings = profile.as_record()
    check_camera_output(alias, output, settings)

    native = mode == 'double_exposure_ab' and profile.piv_shutter
    if native and profile.fixed_exposures:
        shutter = 'piv_fixed'
        exposure = profile.timing(output['bitDepth'])['exposure1Us']
    else:
        shutter = 'piv_adjustable' if native else 'single'
        exposure = camera_exposure(
            row.get('exposure_us'),
            f'{alias} exposure',
            exposure_profile(settings, mode),
        )

    line = _text(row['trigger_input'], 'camera trigger input')
    if not _TRIGGER_LINE.fullmatch(line):
        raise ProjectError('Choose a numbered camera trigger input.')
    if row['trigger_edge'] not in ('rising', 'falling'):
        msg = 'Choose a rising or falling camera trigger edge.'
        raise ProjectError(msg)

    return ResolvedCamera(
        alias=alias,
        serial=serial,
        profile=profile,
        device_id=selector,
        roi=camera_roi(row.get('roi'), alias),
        pixel_format=output['bitDepth'],
        gain_db=output['gainDb'],
        sensor_binning=output['sensorBinning'],
        exposure_us=exposure,
        shutter_mode=shutter,
        trigger_input=line,
        trigger_edge=row['trigger_edge'],
    )


def _cameras(rows, files, mode):
    if not isinstance(rows, list) or not 1 <= len(rows) <= len(CAMERA_SLOTS):
        raise ProjectError('Assign one to eight cameras.')

    required = (
        'alias',
        'serial',
        'trigger_input',
        'trigger_edge',
        'profile',
    )
    optional = (
        'exposure_us',
        'device_id',
        'roi',
        'pixel_format',
        'gain_db',
        'sensor_binning',
    )
    allowed = (*required, *optional)

    cameras = []
    aliases = set()
    serials = {}
    devices = set()

    for row in rows:
        object_fields(row, allowed, required)
        alias = row['alias']
        if alias not in CAMERA_SLOTS or alias in aliases:
            raise ProjectError('Choose unique slots cam0–cam7.')
        aliases.add(alias)

        serial = _text(row['serial'], 'camera serial number')
        profile = _profile(row['profile'], 'camera', files)
        selector = None

        if 'device_id' in row:
            selector = _text(
                row['device_id'],
                'camera device ID',
                max_length=MAX_RECORD_BYTES,
            )
            if selector in devices:
                raise ProjectError('Assign each physical camera only once.')

            identity = gentl_identity(selector)
            if identity and identity[1] != serial:
                msg = (
                    'The GenTL ID conflicts with the saved camera identity.'
                )
                raise ProjectError(msg)
            devices.add(selector)

        identity = (profile.adapter, serial)
        missing_disambiguator = (
            identity in serials
            and (selector is None or serials[identity] is None)
        )
        if missing_disambiguator:
            msg = (
                'Provide distinct device IDs for cameras sharing a serial.'
            )
            raise ProjectError(msg)
        serials[identity] = selector

        cameras.append(
            _build_resolved_camera(
                row,
                alias,
                serial,
                selector,
                profile,
                mode,
            )
        )

    return sorted(cameras, key=lambda camera: camera.alias)


def resolve_experiment(
    document: dict,
    roots: Mapping[str, Path | str],
    directory: Path | None = None,
) -> CapturePlan:
    """
    Validate an Experiment YAML v2 mapping and freeze it into a CapturePlan.

    Parameters
    ----------
    document : dict
        Parsed experiment document declaring ``schema_version: 2``.
    roots : mapping of str to Path or str
        Trusted mapping of authorized root identifiers to host directories.
    directory : Path or None, optional
        Base directory for resolving relative equipment profile file paths.
        When ``None``, equipment profiles must be embedded in ``document``.

    Returns
    -------
    CapturePlan
        Immutable JSON snapshot of the validated acquisition plan.

    Raises
    ------
    ProjectError
        If the schema version, fields, destination, profiles, routing, or
        sequence timing are invalid.
    OSError
        If reading a referenced profile file under ``directory`` fails.
    """
    version = (
        document.get('schema_version') if isinstance(document, dict) else None
    )
    if type(version) is not int or version != EXPERIMENT_SCHEMA_VERSION:
        msg = (
            'Unsupported experiment schema version. '
            f'Expected version {EXPERIMENT_SCHEMA_VERSION}.'
        )
        raise ProjectError(msg)

    fields = (
        'schema_version',
        'name',
        'destination',
        'capture',
        'synchronizer',
        'cameras',
    )
    object_fields(document, (*fields, 'image_layout'), fields)

    settings = settings_changes({
        'name': document['name'],
        'imageLayout': document.get('image_layout', 'Per camera'),
    })

    destination = document['destination']
    object_fields(destination, ('root', 'folder'), ('root', 'folder'))
    folder = capture_destination(
        roots,
        destination['root'],
        destination['folder'],
    )

    snapshot = {
        'schema_version': version,
        'name': settings['name'],
        'image_layout': settings['imageLayout'],
        'destination': {**destination, 'path': str(folder)},
        **resolve_acquisition(document, directory),
    }
    return CapturePlan(json.dumps(snapshot, sort_keys=True, allow_nan=False))


def resolve_acquisition(
    document: dict,
    directory: Path | None = None,
) -> dict:
    capture, start = _capture(document['capture'])
    files = _ProfileFiles(directory)
    sync = _synchronizer(document['synchronizer'], capture, files)
    cameras = _cameras(document['cameras'], files, capture.mode)

    laser = sync['laser_profile']
    diode = isinstance(laser, DiodeLaserProfile)

    if diode and 'pulse_energy_percent' in document['capture']:
        msg = (
            'Diode profiles use pulse duration. Remove '
            'pulse_energy_percent or select a flashlamp profile.'
        )
        raise ProjectError(msg)

    if not diode and 'diode_pulse_duration_us' in document['capture']:
        msg = 'diode_pulse_duration_us requires a diode profile.'
        raise ProjectError(msg)

    sequence, cameras = plan_sequence(capture, cameras, sync)
    snapshot = {
        'capture': capture.as_capture(start, include_energy=not diode),
        'synchronizer': {
            **sync,
            'profile': sync['profile'].as_record(),
            'laser_profile': laser.as_record(),
        },
        'cameras': [camera.as_record() for camera in cameras],
        'sequence': sequence,
    }
    canonical = _canonical_numbers(snapshot)
    clock, pulses = synchronizer_config(canonical)
    canonical['sequence'].update(clock_params=clock, pulse_params=pulses)
    return canonical


def load_experiment(
    path: Path | str,
    roots: Mapping[str, Path | str],
) -> CapturePlan:
    """
    Load and resolve an Experiment YAML v2 file and its relative profiles.

    Also accepts a previously saved ``experiment.yaml`` run snapshot by
    stripping derived sequence and per-camera planning fields before
    re-validating from first principles. Resolution only reads files.

    Parameters
    ----------
    path : Path or str
        Path to the experiment YAML file.
    roots : mapping of str to Path or str
        Trusted mapping of root identifiers to host directories.

    Returns
    -------
    CapturePlan
        Frozen capture plan snapshot.

    Raises
    ------
    ProjectError
        If the YAML document, referenced profiles, destination, or timing are
        invalid.
    OSError
        If reading the experiment file or referenced profiles fails.
    """
    path = Path(path)
    try:
        directory = path.parent.resolve(strict=True)
    except RuntimeError as error:
        msg = 'Cannot resolve the experiment directory.'
        raise ProjectError(msg) from error

    path = resolve_selection(directory, directory / path.name)
    document = _read_yaml(path)

    if isinstance(document, dict) and 'sequence' in document:
        # Allow re-loading a saved run's resolved experiment.yaml snapshot.
        document.pop('sequence')
        if isinstance(document.get('destination'), dict):
            document['destination'].pop('path', None)

        if isinstance(document.get('cameras'), list):
            for camera in document['cameras']:
                if isinstance(camera, dict):
                    camera.pop('shutter_mode', None)
                    camera.pop('expected_frames', None)
                    camera.pop('opensync_output', None)

    return resolve_experiment(document, roots, directory)


def saved_camera_serial(device: dict) -> str:
    manufacturer, serial = camera_identity(device)
    if not serial or not isinstance(device.get('serial'), str):
        raise ProjectError('Assign a camera with a serial number.')

    identity = gentl_identity(device['id'])
    if identity:
        vendor, discovered_serial = identity
        if (vendor.casefold(), discovered_serial) != (manufacturer, serial):
            msg = 'The GenTL ID conflicts with the saved camera identity.'
            raise ProjectError(msg)

    return serial


def camera_assignment(
    slot: str,
    device: dict,
    profile: dict,
    records: Mapping[str, dict],
) -> dict:
    record = records[slot]
    output = saved_camera_output(record)
    check_camera_output(slot, output, profile)

    camera = {
        'alias': slot,
        'serial': saved_camera_serial(device),
        'device_id': device['id'],
        'exposure_us': record['exposureUs'],
        'profile': profile,
        'pixel_format': output['bitDepth'],
        'gain_db': output['gainDb'],
        'sensor_binning': output['sensorBinning'],
    }
    roi = record['roi']
    if roi is not None:
        camera['roi'] = roi

    return camera


def _project_document(
    folder,
    project,
    ids,
    destination,
    start,
    on_overtrigger,
    camera_slot,
    capture_mode,
):
    assignments = read_camera_assignments(project['cameras'], ids)
    sync = read_synchronizer_assignment(project['synchronizer'], ids)
    if sync.device_id is None or sync.laser_profile_id is None:
        raise ProjectError('Assign a synchronizer and a laser profile.')

    settings = read_acquisition_settings(project['acquisition'])
    if capture_mode is not None:
        settings = replace(settings, mode=capture_mode)

    if settings.trigger_mode == 'free':
        settings = replace(settings, trigger_skips=None, trigger_delay_us=None)
    else:
        settings = replace(settings, repetition_frequency_hz=None)

    if on_overtrigger is not None:
        settings = replace(settings, on_overtrigger=on_overtrigger)

    laser = ids['laserProfiles'][sync.laser_profile_id]
    capture = settings.as_capture(
        start,
        include_energy=laser['kind'] != 'diode',
    )

    if camera_slot is not None:
        assignments = [row for row in assignments if row.slot == camera_slot]

    records = camera_files(folder, assignments)
    cameras = []
    for assignment in assignments:
        device = ids['cameraDevices'][assignment.device_id]
        profile = ids['cameraProfiles'][assignment.profile_id]
        trigger_input = profile.get('triggerInput')
        if trigger_input is None:
            msg = 'Choose Trigger input in the camera profile.'
            raise ProjectError(msg)

        cameras.append({
            **camera_assignment(assignment.slot, device, profile, records),
            'trigger_input': f'Line{trigger_input}',
            'trigger_edge': 'rising',
        })

    profile = ids['profiles'][sync.profile_id]
    signals = sync.signal_settings()
    inputs = {}
    for kind, supported in (
        ('trigger', profile['externalTrigger']),
        ('gate', profile['externalGate']),
    ):
        if not supported:
            inputs[kind] = []
            signals.pop(f'{kind}_voltages', None)
        elif kind == 'trigger' and settings.trigger_mode == 'free':
            inputs[kind] = ['disabled']
        else:
            inputs[kind] = [getattr(sync, kind)]

    if not profile['externalGate']:
        signals.pop('gated', None)

    return {
        'schema_version': EXPERIMENT_SCHEMA_VERSION,
        'name': project['name'],
        'image_layout': project['imageLayout'],
        'destination': destination,
        'capture': capture,
        'cameras': cameras,
        'synchronizer': {
            'device': sync.device_id,
            'profile': profile,
            'laser_profile': laser,
            'outputs': list(sync.outputs),
            **inputs,
            **signals,
        },
    }


def load_project_plan(
    folder: Path | str,
    roots: Mapping[str, Path | str],
    destination: dict,
    *,
    start: str = 'software',
    on_overtrigger: str | None = None,
    synchronizer_profiles: Iterable[dict] = (),
    camera_profiles: Iterable[dict] = (),
    laser_profiles: Iterable[dict] = (),
) -> CapturePlan:
    """
    Resolve a saved workspace project into a frozen CapturePlan.

    Host callers supply current camera, laser, and synchronizer profiles so
    updated hardware limits apply without rewriting ``project.json``.
    Standalone callers use the project's saved records directly without
    opening a profile library.

    Parameters
    ----------
    folder : Path or str
        Project directory containing ``project.json`` and ``devices/``.
    roots : mapping of str to Path or str
        Trusted mapping of authorized root identifiers to host directories.
    destination : dict
        Destination selection with ``root`` ID and relative ``folder``.
    start : {'software', 'physical'}, optional
        Run start policy (default ``'software'``).
    on_overtrigger : {'stop', 'continue'} or None, optional
        Override for the saved frame-count fault policy.
    synchronizer_profiles : iterable of dict, optional
        Current host synchronizer profiles used to refresh synchronizer
        profile metadata, trigger/gate capabilities, and rate limits.
    camera_profiles : iterable of dict, optional
        Current host camera profiles overriding saved copies by ID.
    laser_profiles : iterable of dict, optional
        Current host laser profiles overriding saved copies by ID.

    Returns
    -------
    CapturePlan
        Frozen capture plan snapshot.

    Raises
    ------
    ProjectError
        If saved project files, equipment records, destination, or timing are
        invalid.
    OSError
        If reading project or device files fails.
    """
    document = project_experiment(
        folder,
        destination,
        start,
        on_overtrigger,
        synchronizer_profiles=synchronizer_profiles,
        camera_profiles=camera_profiles,
        laser_profiles=laser_profiles,
    )
    return resolve_experiment(document, roots)


def project_experiment(
    folder: Path | str,
    destination: dict | None,
    start: str = 'software',
    on_overtrigger: str | None = None,
    *,
    synchronizer_profiles: Iterable[dict] = (),
    camera_profiles: Iterable[dict] = (),
    laser_profiles: Iterable[dict] = (),
    camera_slot: str | None = None,
    capture_mode: str | None = None,
) -> dict:
    folder = outside_state(folder, app_data_root())
    project = read_record(contained_path(folder, 'project.json'))

    try:
        check_project_manifest(project)
        ids = catalog_index(project_catalog(project))

        for profile in camera_profiles:
            if profile['id'] in ids['cameraProfiles']:
                ids['cameraProfiles'][profile['id']] = profile

        for profile in laser_profiles:
            if profile['id'] in ids['laserProfiles']:
                ids['laserProfiles'][profile['id']] = profile

        for key, saved in ids['profiles'].items():
            ids['profiles'][key] = current_synchronizer_profile(
                saved,
                synchronizer_profiles,
            )

        document = _project_document(
            folder,
            project,
            ids,
            destination,
            start,
            on_overtrigger,
            camera_slot,
            capture_mode,
        )
    except (AttributeError, KeyError, TypeError, IndexError) as error:
        msg = f'Invalid saved project setup: {error}'
        raise ProjectError(msg) from error

    return document
