"""
========
Adapters
========

Abstract camera and synchronizer interfaces, hardware discovery, managed
adapter loading, and GenTL producer registration.

Camera Interface
================
CameraAdapter - Abstract base class for camera sessions and capture streams

CameraStream - Protocol owning one camera's frames from arm through close

Frame - Immutable captured frame with optional sample and role metadata

StreamEvent - Ordered or out-of-band camera stream fault and drain markers

Synchronizer Interface
======================
SynchronizerAdapter - Abstract base class for synchronizer sessions

SynchronizerCapabilities - Immutable trigger and rate capabilities descriptor
"""

from .camera import CameraAdapter, CameraStream, Frame, StreamEvent
from .synchronizer import SynchronizerAdapter, SynchronizerCapabilities


__all__ = [
    'CameraAdapter',
    'CameraStream',
    'Frame',
    'StreamEvent',
    'SynchronizerAdapter',
    'SynchronizerCapabilities',
]
