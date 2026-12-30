Hardware adapters and GenTL CTI
===============================

Extend OpenCapture with custom camera or synchronizer drivers, or manage local
GenTL producer bundles.

Writing custom adapters
-----------------------

Adapters are standalone Python modules stored in ``~/.opencapture/adapters/``
(installed via **Adapters → Manage Adapters...** or
``opencapture serve --install-adapter``) and verified against the SHA-256
manifest before loading. Keep all vendor SDK imports inside the adapter file.

Built-in adapters:

* ``generic_genicam.py`` — :class:`~opencapture.adapters.genicam.GenICamAdapter`
  using Harvester 1.4.3 and 64-bit vendor GenTL ``.cti`` producers. Checks GPIO
  pin direction before setting ``LineMode``, queries live frame rates across
  SFNC node names, enables hardware chunk counters/events where supported, and
  handles single-shutter and single-shutter double-pulse capture.
* ``basler.py`` — Subclasses :class:`~opencapture.adapters.genicam.GenICamAdapter`
  to add Basler's Path-0/Path-1 SFNC PIV burst sequencer.
* ``opensync.py`` — Discovers OpenSync over USB CDC serial (VID/PID filter plus
  ``*IDN?`` check), sends ``:PULS0`` through ``:PULS8`` SCPI commands with
  ``:SYST:ERR?`` verification on every write, and manages arm, start, status
  polling, and stop sequences.

To add a new driver:

* **Camera adapter** — Subclass
  :class:`~opencapture.adapters.genicam.GenICamAdapter` (GenICam cameras needing
  a vendor-specific sequencer) or
  :class:`~opencapture.adapters.camera.CameraAdapter` (proprietary SDKs) and
  export the concrete class as ``camera_adapter`` (plus a
  :class:`~opencapture.adapters.camera.CameraStream` subclass if inheriting
  from ``CameraAdapter``). Implement zero-argument ``scan()``, ``connect()`` /
  ``close()``, paired ``_check_*`` / ``_set_*`` hooks (bit depth, resolution,
  ROI, gain, exposure, optional binning), ``check_capture_timing()``, and
  ``create_stream()``. Optionally define ``from_state(state)`` and
  ``producer_paths(state)`` classmethods to read managed app state.
* **Synchronizer adapter** — Subclass
  :class:`~opencapture.adapters.synchronizer.SynchronizerAdapter` and export
  the concrete class as ``synchronizer_adapter``. Implement ``scan()``,
  ``connect()`` / ``close()``, ``capabilities()``, ``load(clock_params,
  pulse_params)``, ``arm()``, ``status()``, ``start()``, and ``stop()``.

Camera adapter interface
------------------------

.. currentmodule:: opencapture.adapters.camera

.. autoclass:: CameraAdapter
   :members:

.. autoclass:: CameraStream
   :members:

.. autoclass:: Frame
   :members:

.. autoclass:: StreamEvent
   :members:

.. currentmodule:: opencapture.adapters.genicam

.. autoclass:: GenICamAdapter

.. autoclass:: GenTLStream

Synchronizer adapter interface
------------------------------

.. currentmodule:: opencapture.adapters.synchronizer

.. autoclass:: SynchronizerAdapter
   :members:

.. autoclass:: SynchronizerCapabilities
   :members:

.. autoexception:: SynchronizerOpenError
   :members:

Adapter registry and CTI bundles
--------------------------------

.. currentmodule:: opencapture.adapters.registry

.. autoclass:: AdapterRegistry
   :members: installed, available, catalog, load, camera, synchronizer,
      install

.. autofunction:: selected_camera

.. autofunction:: selected_synchronizer

.. currentmodule:: opencapture.adapters.cti

.. autofunction:: install_cti

.. autofunction:: producer_paths

Managed application state
-------------------------

.. currentmodule:: opencapture.user_state

.. autoclass:: UserState
   :members: verify
