"""
===========
Acquisition
===========

Finite PIV camera acquisition controller, device session protocols, and
hardware or simulated capture device backends.

Package Exports
===============
AcquisitionController - Coordinate exclusive host locking, device
lifecycles, and run snapshots

CameraCounts - Immutable per-camera expected, received, saved, and fault
counts

CameraStream - Protocol owning one camera's frames from arm through close

CaptureDevices - Protocol for synchronizer and camera stream session
ownership

Frame - Immutable captured frame array and optional sample/role metadata

RunSnapshot - Immutable point-in-time status snapshot for a capture run

StreamEvent - Ordered or out-of-band camera stream fault and drain markers

Submodules
==========
controller - ``AcquisitionController``, ``RunSnapshot``, ``CameraCounts``,
and ``CaptureDevices``

hardware - ``HardwareDevices`` physical synchronizer and camera session
owner

simulated - ``SimulatedDevices`` deterministic simulated device session
owner
"""

from ..adapters.camera import CameraStream, Frame, StreamEvent


__all__ = [
    'AcquisitionController',
    'CameraCounts',
    'CameraStream',
    'CaptureDevices',
    'Frame',
    'RunSnapshot',
    'StreamEvent',
]


def __getattr__(name: str):
    # Experiment planning imports acquisition.camera before the dataset
    # writer can import the experiment's path helpers.
    if name not in __all__:
        raise AttributeError(name)

    from . import controller

    return getattr(controller, name)
