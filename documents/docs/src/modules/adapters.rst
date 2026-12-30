Hardware Adapters and GenTL CTI
===============================

Extend OpenCapture with custom camera or synchronizer adapters, or manage
local GenTL producer bundles.

Adapters are self-contained Python modules installed into
``~/.opencapture/adapters/`` (via **Adapters -> Manage Adapters...** or
``opencapture serve --install-adapter``) and verified against the state
SHA-256 manifest before execution. Hardware-specific SDK imports and protocol
logic stay encapsulated inside each adapter file:

* **Camera adapters** subclass :class:`~opencapture.adapters.camera.CameraAdapter`
  (or :class:`~opencapture.adapters.genicam.GenICamAdapter` for GenICam/GenTL
  cameras) and export the concrete class as ``camera_adapter``. Subclasses
  implement zero-argument ``scan()``, ``create_stream()``, output check/set
  hooks (``_check_bit_depth`` / ``_set_bit_depth``, ``_check_resolution``,
  ``_check_roi`` / ``_set_roi``), and session methods. Adapters that also
  consult managed app state (such as GenTL CTI bundles) may optionally define
  ``from_state(state)`` and ``producer_paths(state)`` classmethods.
* **Synchronizer adapters** subclass
  :class:`~opencapture.adapters.synchronizer.SynchronizerAdapter` and export
  the concrete class as ``synchronizer_adapter``. ``load(clock_params,
  pulse_params)`` receives the resolved OpenSync-format clock and per-channel
  pulse dictionaries directly.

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
