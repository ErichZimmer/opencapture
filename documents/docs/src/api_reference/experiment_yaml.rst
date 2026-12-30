Experiment YAML v2
==================

OpenCapture uses a strict YAML 1.1/1.2 subset (``schema_version: 2``) as the
canonical experiment specification shared by the CLI, browser workspace,
simulator, and saved run snapshots.

Minimal example
---------------

The following experiment requests three double-exposure A/B pairs at 5 Hz
from one Basler camera driven by OpenSync:

.. code-block:: yaml

   schema_version: 2
   name: Jet experiment
   destination: {root: projects, folder: ""}
   capture:
     mode: double_exposure_ab
     samples: 3
     timing: free_run
     repetition_frequency_hz: 5
     interframe_us: 100
     diode_pulse_duration_us: 20
     start: software
     on_overtrigger: stop
     keep_incomplete_capture: false
   cameras:
     - alias: cam0
       serial: "40192001"
       pixel_format: Mono8
       exposure_us: 300
       trigger_input: Line1
       trigger_edge: rising
       profile:
         id: camera-a2a1920-160umbas
         name: a2A1920-160umBAS
         adapter: generic_genicam
         resolutionX: 1920
         resolutionY: 1200
         bitDepths: [Mono8, Mono12]
         triggerTtlWidthUs: 100
         minExposureUs: 100
         maxExposureUs: 1000000
         defaultExposureUs: 6250
         pivShutter: false
         timingByDepth:
           Mono8: {triggerDelayUs: 18, minInterframeUs: 65, maxFrameRateHz: 160}
           Mono12: {triggerDelayUs: 20, minInterframeUs: 130, maxFrameRateHz: 80}
   synchronizer:
     device: "opensync:SYNC001"
     sequence_profile: piv-v1
     profile:
       id: sync-standard
       name: OpenSync
       adapter: opensync
       outputChannels: 8
       externalTrigger: true
       externalGate: true
     laser_profile: {id: demo-diode, name: Simulated diode, kind: diode}
     outputs:
       - diode-1
       - camera-0
       - unassigned
       - unassigned
       - unassigned
       - unassigned
       - unassigned
       - unassigned
     trigger: [disabled]
     gate: [active-high]
     gated: [true, false, false, false, false, false, false, false]
     output_levels: [LVTTL, TTL, LVTTL, LVTTL, LVTTL, LVTTL, LVTTL, LVTTL]
     trigger_voltages: [5.0]
     gate_voltages: [3.3]

Top-level sections
------------------

.. list-table::
   :widths: 24 76
   :header-rows: 1

   * - Field
     - Purpose
   * - ``schema_version``
     - Must be ``2``. Distinguishes the ``synchronizer`` section from version
       1's ``opensync`` section.
   * - ``name``
     - Human-readable experiment title.
   * - ``image_layout``
     - Optional TIFF layout: ``Per camera`` (default) or ``Single folder``.
   * - ``destination``
     - Mapping with ``root: projects`` and a relative ``folder`` under the
       authorized ``--projects`` root (empty string for the root itself).
   * - ``capture``
     - Acquisition mode, sample count (1--1,000,000), timing source
       (``free_run`` or ``hardware``), interframe separation, laser pulse
       duration or energy percentage, start mode, and fault retention policy.
   * - ``cameras``
     - List of 1--8 camera assignments (unique aliases ``cam0``--``cam7``),
       serials, optional ``device_id``, pixel format, exposure, gain, sensor
       binning, optional ROI, trigger line/edge, and embedded or relative-file
       camera profile.
   * - ``synchronizer``
     - Device selector (for example ``opensync:<serial>``), synchronizer and
       laser profiles, output function routing, logic levels (``LVTTL`` or
       ``TTL``), trigger/gate modes, voltages (1.6--20 V), and per-output
       gating flags.

Section fields
--------------

* ``capture`` -- Required: ``mode`` (``single_exposure``,
  ``double_exposure_ab``, or ``autocorrelation``), ``samples``
  (1--1,000,000), and ``timing`` (``free_run`` or ``hardware``). Optional:
  ``start`` (``software`` or ``physical``), ``interframe_us``,
  ``repetition_frequency_hz`` (``free_run`` only, default ``1``),
  ``trigger_delay_us`` and ``trigger_skips`` (``hardware`` only),
  ``warm_up_triggers``, ``diode_pulse_duration_us`` (diode lasers),
  ``pulse_energy_percent`` (flashlamp lasers), ``on_overtrigger``
  (``stop`` or ``continue``), ``keep_incomplete_capture`` (boolean), and
  ``save_tiffs`` (boolean, default ``true``).
* ``cameras`` -- Each item requires ``alias`` (unique ``cam0``--``cam7``),
  ``serial``, ``trigger_input`` (``LineN``), ``trigger_edge`` (``rising`` or
  ``falling``), and ``profile`` (embedded mapping or relative profile file).
  Optional: ``device_id``, ``pixel_format`` (``Mono8``, ``Mono10``,
  ``Mono12``, or ``Mono16``; default ``Mono8``), ``exposure_us``,
  ``gain_db``, ``sensor_binning``, and ``roi`` (``xStart``, ``yStart``,
  ``xEnd``, ``yEnd``).
* ``synchronizer`` -- Required: ``device``, ``profile``, ``laser_profile``,
  ``outputs`` (one entry per channel), ``trigger``, and ``gate``. Optional:
  ``sequence_profile`` (``piv-v1``), ``output_levels`` (``LVTTL`` or
  ``TTL``), ``gated`` (per-output booleans), ``trigger_voltages``, and
  ``gate_voltages`` (1.6--20 V).

Validation constraints
----------------------

* Documents are parsed with ``ruamel.yaml`` in pure-Python safe mode (UTF-8,
  maximum 256 KiB, at most 32 nesting levels, 8,192 nodes, and
  4,096-character scalars). Anchors, aliases, tags, merge keys, and
  duplicate keys are rejected.
* Referenced profile files (YAML or JSON) must reside beneath the experiment
  directory and are resolved once into the frozen run snapshot.
* Destination paths are checked against path traversal, symlinks, and
  ``~/.opencapture`` exclusion before any dataset directory is created.
* Timing validation enforces camera trigger delay ``D``, exposure ``E``,
  minimum shutter gap ``G``, diode width ``W``, flashlamp pump/Q-switch lead,
  and per-format maximum frame or pair rates.
