import json
import math
import re
from collections.abc import Callable
from pathlib import Path

from ..experiment import camera_assignment
from ..projects.assignments import CameraAssignment
from .cameras import CalibrationCameras
from .rig import HardwareCaptureRig
from .synchronizer import CalibrationSynchronizer


__all__ = [
    'assigned_wiring',
    'hardware_rig_factory',
    'load_wiring',
    'project_calibration_wiring',
    'project_cameras',
]


def _validate_camera_wiring(serial, wires):
    msg = (
        'Set an input line and positive synchronizer output for '
        f'camera {serial}.'
    )
    if not serial or not isinstance(wires, dict):
        raise ValueError(msg)

    output = wires.get('output')
    input_line = wires.get('input')
    if type(output) is not int or output < 1:
        raise ValueError(msg)
    if (
        not isinstance(input_line, str)
        or not re.fullmatch(r'Line\d+', input_line)
    ):
        raise ValueError(msg)


def _valid_software_trigger_builds(builds):
    if not isinstance(builds, list):
        return False

    for pair in builds:
        if not isinstance(pair, list) or len(pair) != 2:
            return False
        if not all(isinstance(item, str) and item for item in pair):
            return False

    return True


def load_wiring(path: Path | str) -> dict:
    content = Path(path).read_text(encoding='utf-8-sig')
    config = json.loads(content)

    identity = (
        config.get('syncIdentity') if isinstance(config, dict) else None
    )
    if not isinstance(identity, str) or not identity.strip():
        msg = (
            'Set syncIdentity to the identity reported by the wired '
            'synchronizer.'
        )
        raise ValueError(msg)

    width = config.get('pulseWidthUs')
    valid_width = (
        type(width) in (int, float)
        and math.isfinite(width)
        and 0.05 <= width <= 100000
    )
    if not valid_width:
        msg = (
            'Set pulseWidthUs to a supported camera trigger width from '
            '0.05 to 100000 µs.'
        )
        raise ValueError(msg)

    if config.get('outputLevel') not in ('LVTTL', 'TTL'):
        msg = (
            'Set outputLevel to the logic level supported by the wired '
            'camera inputs.'
        )
        raise ValueError(msg)

    cameras = config.get('cameras')
    if not isinstance(cameras, dict) or not cameras:
        msg = 'Declare camera wiring by camera device ID or serial number.'
        raise ValueError(msg)

    for serial, wires in cameras.items():
        _validate_camera_wiring(serial, wires)

    builds = config.get('softwareTriggerBuilds', [])
    if not _valid_software_trigger_builds(builds):
        msg = (
            'Each softwareTriggerBuilds entry must contain firmware and '
            'command versions.'
        )
        raise ValueError(msg)

    return config


def project_cameras(workspace: dict) -> dict:
    catalog = workspace['opensync']
    devices = {row['id']: row for row in catalog['cameraDevices']}
    profiles = {row['id']: row for row in catalog['cameraProfiles']}
    assignments = {}

    for row in workspace['project']['cameras']:
        camera = CameraAssignment.from_record(row)
        device = devices[camera.device_id]
        assignments[device['id']] = camera_assignment(
            camera.slot,
            device,
            profiles[camera.profile_id],
            workspace['cameraFiles'],
        )

    return assignments


def project_calibration_wiring(assignments: dict, synchronizer: dict) -> dict:
    channels = enumerate(synchronizer['outputs'], 1)
    outputs = {function: channel for channel, function in channels}
    cameras = {}

    for device, camera in assignments.items():
        trigger = camera['profile'].get('triggerInput')
        function = 'camera-' + camera['alias'][3:]
        cameras[device] = {
            'input': f'Line{trigger}' if trigger is not None else None,
            'output': outputs.get(function),
        }

    return {
        'pulseWidthUs': 1,
        'cameras': cameras,
    }


def assigned_wiring(config: dict, assignments: dict) -> dict:
    channels = {}
    used = set()

    for device, camera in assignments.items():
        serial = camera['serial']
        key = None
        for item in (device, serial):
            if item in config['cameras']:
                key = item
                break
        
        if key is None:
            continue
        
        if key in used:
            msg = (
                f'Serial {serial} identifies multiple cameras. '
                'Use their device IDs in the wiring file.'
            )
            raise ValueError(msg)

        channels[device] = config['cameras'][key]
        used.add(key)

    return {**config, 'cameras': channels}


def hardware_rig_factory(
    path: Path | str | None = None,
    registry=None,
) -> Callable[[dict], HardwareCaptureRig]:
    configured_wiring = load_wiring(path) if path is not None else None

    def create_rig(workspace: dict) -> HardwareCaptureRig:
        assignments = project_cameras(workspace)
        if configured_wiring is None:
            wiring = project_calibration_wiring(
                assignments,
                workspace['project']['synchronizer'],
            )
        else:
            wiring = assigned_wiring(configured_wiring, assignments)

        cameras = CalibrationCameras(wiring, assignments, registry)
        synchronizer = CalibrationSynchronizer(
            wiring,
            workspace['opensync'],
            registry,
            assignments,
        )
        
        return HardwareCaptureRig(workspace, cameras, synchronizer)

    return create_rig
