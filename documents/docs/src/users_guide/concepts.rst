Core concepts
=============

This chapter explains the design decisions behind OpenCapture so you can
predict how profiles, timing rules, and capture runs behave before connecting
hardware.

Offline workspace vs. live hardware
-----------------------------------

OpenCapture separates *offline configuration* from *live hardware access*. The
browser workspace runs locally on the capture host (``127.0.0.1``) and stores
data in two locations:

**Project folder**
   Self-contained directory for one experiment campaign. Contains
   ``project.json``, ``notes.md``, per-device operating settings
   (``devices/cam0.json`` through ``devices/cam7.json`` and
   ``devices/opensync.json``), ``calibration/``, ``calibration_history/``, and
   recorded runs under ``images/``.

**Shared equipment library**
   Host-wide directory at ``~/.opencapture/`` (overridable with
   ``OPENCAPTURE_PROFILE_ROOT``). Stores reusable camera, synchronizer, and
   laser profiles; installed Python adapters; imported GenTL ``.cti`` bundles;
   and the local project registry (``projects/locations.json``). Every file in
   this directory is tracked against a SHA-256 manifest.

You can open projects, inspect TIFFs, change exposure or timing values, and
review pulse diagrams without cameras or a synchronizer connected. OpenCapture
opens physical devices only when you explicitly scan hardware, verify a camera
assignment, trigger a calibration preview, send timing to the synchronizer, or
start a capture.

Because both the browser server and the CLI share the same capture host, three
lock files prevent conflicting access:

* ``opencapture-acquisition.lock`` (OS temp directory, or
  ``OPENCAPTURE_HOST_LOCK``) allows one discovery, calibration, or acquisition
  session to control physical devices at a time.
* ``opencapture-project-<hash>.lock`` blocks concurrent capture or deletion on
  an active project folder.
* ``~/.opencapture/projects/locks/registry.lock`` guards updates to the
  project list.

Profiles vs. adapters
---------------------

Hardware support splits into two independent parts:

* A **profile** is a declarative JSON file describing *what a hardware model
  can do* (sensor resolution, supported pixel formats, trigger pin, trigger
  delay per bit depth, minimum interframe time, shutter mode, maximum frame
  rates, laser delays, or synchronizer channel counts). Profiles contain no
  driver code.
* An **adapter** is a Python module describing *how OpenCapture communicates
  with that hardware* (GenICam/GenTL via Harvester for cameras, or SCPI over
  USB serial for OpenSync).

Binding a profile to a physical device happens when you assign a camera or
register a synchronizer. At assignment time, OpenCapture verifies that the
connected camera's native sensor dimensions match the profile's
``resolutionX`` and ``resolutionY`` values so you cannot accidentally run one
camera model under another model's timing limits.

Acquisition modes
-----------------

.. list-table::
   :widths: 24 40 18 18
   :header-rows: 1

   * - Mode
     - Exposures per sample
     - Frames / camera (*N* samples)
     - Light pulses / sample
   * - ``single_exposure``
     - One exposure
     - *N*
     - 1
   * - ``double_exposure_ab``
     - Exposure A, then Exposure B
     - *2N*
     - 2
   * - ``autocorrelation``
     - One exposure containing both pulses
     - *N*
     - 2

In **Single exposure** mode, each trigger opens one exposure and fires one
illumination pulse inside the common exposure window of all assigned cameras.
In **Autocorrelation** mode, each trigger opens one exposure and fires two
pulses separated by ``interframe_us`` onto the same frame.

End-anchored pulse timing (Double Exposure)
-------------------------------------------

In **Double Exposure (A/B)** mode, OpenCapture uses *end-anchored*
(frame-straddling) placement to reach short interframe times while limiting
ambient light in Frame A.

Let :math:`D` be the camera's bit-depth ``triggerDelayUs``, :math:`E_1` be
Frame A's exposure (``exposure_1``), :math:`G` be the sensor's
``minInterframeUs``, :math:`W` be the illumination pulse width (``0`` for
Q-switched flashlamp pulses), and :math:`\Delta t` be the requested
``interframe_us``.

1. Frame A opens at :math:`t = D` and closes at:

   .. math::

      t_{1,\mathrm{end}} = D + E_1

2. Pulse 1 is anchored flush against the end of Frame A, spanning
   :math:`[t_{1,\mathrm{end}} - W,\; t_{1,\mathrm{end}}]`, with its center at:

   .. math::

      t_1 = t_{1,\mathrm{end}} - \frac{W}{2}

3. Pulse 2 is centered at :math:`t_2 = t_1 + \Delta t`, spanning
   :math:`[t_{1,\mathrm{end}} - W + \Delta t,\; t_{1,\mathrm{end}} + \Delta t]`
   inside Frame B.

OpenCapture rejects a timing plan unless all three constraints hold:

.. math::

   W \le E_1, \qquad
   \Delta t \ge G + W

In single-shutter double-pulse mode (cameras without a hardware PIV shutter),
Frame B also closes after :math:`E_1`, so OpenCapture enforces:

.. math::

   \Delta t \le G + E_1

For flashlamp Nd:YAG lasers, OpenCapture linearly interpolates the
lamp-to-Q-switch delay between the profile's low-power (0%) and full-power
(100%) values using **Pulse energy (%)**, schedules the flashlamp pulse ahead
of the Q-switch pulse, and shifts ``T0`` forward so no channel emits at a
negative timestamp.

.. figure:: ../_static/opencapture_utilities_timing.png
   :alt: Visualize Timing dialog displaying flashlamp, Q-switch, and camera trigger waveforms with interactive A/B cursors.
   :class: opencapture-hero
   :width: 78%
   :align: center

   End-anchored flashlamp sequence rendered by **Utilities → Visualize Timing**.
   ``Flashlamp 1`` and ``Flashlamp 2`` lead their corresponding Q-switch pulses
   inside the two camera trigger windows.

Why camera timing is stored per bit depth
-----------------------------------------

Switching between 8-bit, 10-bit, and 12-bit readout changes a CMOS sensor's
ADC conversion clock and line time. That alters maximum frame rate, minimum
interframe dead time, *and* the internal trigger-to-exposure delay:

* Basler ace 2 cameras (Sony IMX392) shift from ``18 µs`` in ``Mono8`` to
  ``20 µs`` in ``Mono12``.
* Basler ace U cameras (PYTHON 5000) hold ``3.4 µs`` across ``Mono8`` and
  ``Mono10``.

Storing timing constants per bit depth keeps illumination pulses aligned inside
Frames A and B whenever you switch pixel formats.

PIV shutter vs. single-shutter double pulse
-------------------------------------------

Camera profiles select one of two hardware strategies for Double Exposure A/B
acquisition:

**PIV shutter enabled** (hardware burst sequencer)
   OpenSync emits **one** trigger pulse per image pair. On Basler sequencer
   cameras (for example, ``acA2500-60um`` and ``a2A1920-160umPRO``), Frame A
   runs at your configured ``Exposure 1`` and Frame B automatically runs at the
   camera's live readout period (``1,000,000 / ResultingFrameRate`` µs). If you
   crop the vertical ROI, Frame B shortens automatically.

**PIV shutter disabled** (single-shutter double pulse)
   OpenSync emits **two** trigger pulses per pair separated by
   :math:`E_1 + G`. OpenCapture checks that Frame A's exposure is long enough
   for sensor readout to finish before Frame B closes:

   .. math::

      E_1 \ge \frac{1{,}000{,}000}{\text{ResultingFrameRate}} - G

Run lifecycle and RAM buffering
-------------------------------

Every capture progresses through five states:

.. code-block:: text

   Preparing → Armed → Acquiring → Draining → Finalized

1. **Preparing:** Acquires the host capture lock, creates
   ``run_yymmdd_hhmmss/``, writes ``experiment.yaml`` and initial ``run.yaml``,
   programs the synchronizer while idle, configures every camera, checks
   available host RAM against an 80% budget (Windows and Linux), and confirms
   camera readiness.
2. **Armed:** Arms OpenSync. In ``software`` start mode, starts the sequence
   immediately over USB serial. In ``physical`` start mode, waits for the
   hardware Run button on OpenSync.
3. **Acquiring:** Streams incoming frames directly into RAM so disk latency
   cannot drop frames or overflow camera buffers.
4. **Draining:** Stops or completes the sequence, drains remaining camera
   buffers, disarms OpenSync, and closes cameras.
5. **Finalized:** Writes lossless uncompressed TIFFs to disk, commits
   ``frames.csv`` and final ``run.yaml``, and releases the host lock.

If a frame-count fault or operator stop occurs, two project preferences govern
what happens next:

* **Continue after frame count faults** (``on_overtrigger: continue``) lets
  the run finish collecting remaining triggers after an overtrigger or missing
  frame instead of aborting immediately. The run is still marked ``failure``.
* **Keep images from incomplete captures** (``keep_incomplete_capture: true``)
  flushes buffered frames to disk rather than discarding them. Frames whose
  pair assignment cannot be proven are written as ``unpaired_XXXXXX.tif`` so
  they cannot be confused with verified A/B pairs.

Both settings are frozen into each run's ``experiment.yaml``.
