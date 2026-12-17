Acquisition Controller
======================

Coordinate exclusive capture-host locking, synchronizer programming, camera
arming, RAM buffering, drain timeouts, and run snapshots.

Controller and snapshots
------------------------

.. currentmodule:: opencapture.acquisition.controller

.. autoclass:: AcquisitionController
   :members:

.. autoclass:: RunSnapshot
   :members:

.. autoclass:: CameraCounts
   :members:

.. autoclass:: CaptureDevices
   :members:

Device sessions
---------------

.. currentmodule:: opencapture.acquisition.hardware

.. autoclass:: HardwareDevices
   :members: program_until_stopped, open_camera, arm_sequence, status, start,
      stop, close

.. currentmodule:: opencapture.acquisition.simulated

.. autoclass:: SimulatedDevices
   :members: program_until_stopped, open_camera, arm_sequence, status, start,
      stop, close
