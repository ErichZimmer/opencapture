"""
===========
Acquisition
===========

Finite PIV camera acquisition controller, device session interfaces, and
hardware capture device backends.

Package Exports
===============
AcquisitionController - Coordinate exclusive host locking, device
lifecycles, and run snapshots

CameraCounts - Immutable per-camera expected, received, saved, and fault
counts

CameraStream - Abstract base class owning one camera's frames from arm through
close

CaptureDevices - Abstract base class for synchronizer and camera stream
session ownership

Frame - Immutable captured frame array and optional sample/role metadata

RunSnapshot - Immutable point-in-time status snapshot for a capture run

StreamEvent - Ordered or out-of-band camera stream fault and drain markers

Submodules
==========
controller - ``AcquisitionController``, ``RunSnapshot``, ``CameraCounts``,
and ``CaptureDevices``

hardware - ``HardwareDevices`` physical synchronizer and camera session
owner
"""

from ..adapters.camera import CameraStream, Frame, StreamEvent
from .controller import (
    AcquisitionController,
    CameraCounts,
    CaptureDevices,
    RunSnapshot,
)


__all__ = [
    'AcquisitionController',
    'CameraCounts',
    'CameraStream',
    'CaptureDevices',
    'Frame',
    'RunSnapshot',
    'StreamEvent',
]
