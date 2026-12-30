PIV Acquisition and Timing
==========================

Open **Acquisition -> PIV Images** to configure pulse separation, laser
illumination, repetition timing, and capture mode, then send timing to
OpenSync or run a synchronized finite capture.

.. figure:: ../_static/opencapture_acquire_piv.png
   :alt: PIV Images dialog showing interframe time, pulse energy, pair count, Free Run and Triggered timing cards, warm-up triggers, acquisition mode, and Save, Send, and Start Capture actions.
   :class: opencapture-hero
   :width: 75%
   :align: center

   The **PIV Images** acquisition dialog.

Dialog controls
---------------

Camera card
^^^^^^^^^^^

* **Interframe time (us)** -- Sets the programmed time separation ``dt``
  between the centers of the two illumination pulses in **Double Exposure**
  and **Autocorrelation** modes (disabled in **Single exposure**).
* **Pulse energy (%)** / **Diode pulse duration (us)** -- Switches
  automatically based on the assigned laser profile. Flashlamp lasers show
  **Pulse energy (%)** (0--100%, interpolating the lamp-to-Q-switch delay);
  diode lasers show **Diode pulse duration (us)** (setting the optical pulse
  width directly).
* **Pair count** / **Samples** -- Total number of image pairs (Double
  Exposure) or single frames (Single Exposure / Autocorrelation) to record
  (1--1,000,000).

Use the **Camera** card to set the flow-specific PIV timing parameters for a
given test condition. Choose **Interframe time (us)** from the expected flow
velocity, optical magnification, and interrogation-window size so particles
displace roughly one-quarter of an interrogation window between pulses; choose
**Diode pulse duration (us)** short enough to freeze particle streak blur
while still delivering usable signal-to-noise ratio.

Free Run vs. Triggered
^^^^^^^^^^^^^^^^^^^^^^

* **Free Run (Rep. frequency (Hz))** -- Drives the capture sequence from
  OpenSync's internal master clock at the requested sample or pair rate
  (default 1 Hz). OpenCapture automatically disables OpenSync's external
  trigger input (``:PULS0:TRIG:MOD DIS``) in Free Run mode, so you do not need
  to change your saved trigger polarity under **Devices -> Assign
  Synchronizers...**.
* **Triggered (Full ROI max trigger rate, Trigger skips, Trigger delay)** --
  Advances each sample or pair on an external trigger edge configured on
  OpenSync (``Rising`` or ``Falling``).

  * **Full ROI max trigger rate** -- Displays the lower of the slowest
    assigned camera's full-sensor rate limit (for the active bit depth and
    mode) and the assigned laser's maximum or fundamental frequency.
  * **Trigger skips** -- Number of external trigger edges ignored between
    recorded samples (0 records every trigger; 1 records every second trigger,
    and so on).
  * **Trigger delay (us)** -- Delay between the external trigger edge and
    the start of the programmed pulse sequence (useful for phase-locked PIV).

Use **Free Run** for steady flows, statistical turbulence sampling, or initial
bench verification where an internal clock is sufficient. Use **Triggered**
mode for phase-locked measurements (for example, synchronizing to a rotating
blade, piston crank angle, or pulsing jet trigger). At full sensor ROI in
**Triggered** mode, OpenCapture floors OpenSync's clock period (``:PULS0:PER``)
to the full-ROI maximum rate period so mechanical switch bounce or over-rate
external edges cannot trigger a new burst while the camera is still reading
out. If you crop a camera's ROI to run faster than its full-frame rating, that
full-ROI floor is lifted automatically.

Warm-up triggers, Acquisition Mode, and Run actions
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

* **Warm-up triggers** -- Number of initial synchronizer cycles emitted before
  camera acquisition begins (commonly used to stabilize flashlamp Nd:YAG
  thermal lensing before recording).
* **Acquisition Mode** -- Selects ``Single exposure``, ``Double Exposure``, or
  ``Autocorrelation``.
* **Start (Software / Physical button)** -- Selects whether OpenCapture starts
  OpenSync over USB serial after arming the cameras (``Software``) or waits
  indefinitely while armed until you press the physical Run button on OpenSync
  (``Physical button``).
* **Save** -- Writes the current acquisition settings to ``project.json``
  offline without contacting hardware.
* **Send** -- Validates all assigned cameras (including live exposure and
  readout timing checks) and loads the computed timing sequence into OpenSync
  while idle, displaying the exact SCPI command transcript and illumination
  summary.
* **Start Capture** -- Displays a pre-capture confirmation (mode, camera
  count, total images, and estimated RAM usage) and launches the finite
  recorded run when **Save TIFFs** is checked. While running, the button
  switches to **Stop Capture**.

Always use **Send** after changing wiring, profiles, or timing parameters so
you can inspect the SCPI transcript and confirm that every camera accepts its
exposure and timing constraints before running a full recording. **Start
Capture** then executes the exact same validated plan with cameras armed and
frames captured to RAM.

Acquisition modes and pulse timing
----------------------------------

.. list-table::
   :widths: 26 38 18 18
   :header-rows: 1

   * - Mode
     - Frame roles per sample
     - Frames / camera (N samples)
     - Light pulses / sample
   * - ``single_exposure``
     - One exposure
     - N
     - 1
   * - ``double_exposure_ab``
     - Exposure A, then Exposure B
     - 2N
     - 2
   * - ``autocorrelation``
     - One exposure containing both pulses
     - N
     - 2

Single exposure and Autocorrelation
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

In **Single exposure** mode, each trigger opens one camera exposure and fires
one illumination pulse inside the common exposure window of all assigned
cameras (after accounting for each camera's bit-depth ``triggerDelayUs``).
**Autocorrelation** mode opens a single exposure per sample and fires two
illumination pulses separated by ``interframe_us`` inside that same exposure
window, recording both particle positions onto one frame.

Double Exposure (A/B) end-anchored pulse placement
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

In **Double Exposure** mode, OpenCapture places the two illumination pulses
using an **end-anchored** (frame-straddling) timing geometry so short
interframe times are achieved cleanly with minimal ambient background in
Frame A:

1. **Frame A (Exposure 1)** opens after the camera's bit-depth
   ``triggerDelayUs`` and closes at ``t1_end = triggerDelayUs + exposure_1``.
2. **Pulse 1** is anchored flush against the end of Frame A, occupying
   ``[t1_end - w, t1_end]`` with pulse center at ``t1 = t1_end - w / 2``
   (where ``w`` is the diode pulse width, or ``0`` for Q-switched flashlamp
   pulses).
3. **Pulse 2** is placed at ``t2 = t1 + interframe_us``, occupying
   ``[t1_end - w + interframe_us, t1_end + interframe_us]`` inside Frame B.

Because the effective PIV time separation ``dt`` for finite-duration diode
pulses is measured center-to-center between the two pulses, anchoring Pulse 1
to the trailing edge of Frame A establishes a repeatable reference point and
ensures Pulse 2 enters Frame B cleanly after the sensor's ``minInterframeUs``
dead time. OpenCapture checks automatically that:

* ``w <= exposure_1`` (Pulse 1 fits inside Frame A),
* ``interframe_us >= minInterframeUs + w`` (Pulse 2 starts after Frame B
  opens), and
* in single-shutter double-pulse mode (cameras without PIV shutter),
  ``interframe_us <= minInterframeUs + exposure_1`` (Pulse 2 finishes before
  Frame B closes).

See :doc:`profiles_and_adapters` for how **PIV shutter** (single-trigger
GenICam sequencer) and **Single-shutter double pulse** (two external triggers)
execute Frame A and Frame B on camera hardware.

Run lifecycle, RAM buffering, and automatic saving
--------------------------------------------------

Every acquisition run follows a deterministic five-state machine:

.. code-block:: text

   Preparing -> Armed -> Acquiring -> Draining -> Finalized

1. **Preparing** -- Acquires the host capture lock, allocates a timestamped
   ``run_yymmdd_hhmmss/`` directory, writes ``experiment.yaml`` and initial
   ``run.yaml``, programs OpenSync while quiescent, opens and configures every
   camera, checks available host RAM against an 80% memory budget (Windows and
   Linux), and verifies camera readiness.
2. **Armed** -- Arms OpenSync (``:PULS0:STAT 1``). In ``software`` start
   mode, issues ``:DEV:START`` immediately; in ``physical`` start mode, waits
   until the physical Run button is pressed.
3. **Acquiring** -- Polls OpenSync status and streams every incoming frame
   directly into system RAM so disk write latency never causes dropped frames
   or camera buffer overflows.
4. **Draining** -- Once OpenSync returns to ``IDLE`` (or an operator stop /
   fault aborts the sequence), drains all remaining camera buffers, closes
   cameras (restoring factory ``Default`` user set on GenICam cameras), and
   disarms OpenSync.
5. **Finalized** -- Automatically flushes all eligible RAM-buffered frames to
   lossless uncompressed TIFF files on disk, indexes every committed image in
   ``frames.csv``, writes the final atomic ``run.yaml``, releases the capture
   host lock, and refreshes the workspace project tree.

Fault handling and recovery
^^^^^^^^^^^^^^^^^^^^^^^^^^^

Two project preferences in the **Preferences** menu control how OpenCapture
behaves when an overtrigger, dropped frame, or operator stop occurs:

* **Continue after frame count faults** (``on_overtrigger: continue`` vs.
  default ``stop``) -- Continues collecting remaining triggers after an
  overtrigger or counter gap instead of stopping OpenSync immediately. The
  run is still recorded as ``failure``.
* **Keep images from incomplete captures** (``keep_incomplete_capture: true``)
  -- Flushes captured frames from an aborted or faulted run to disk instead of
  discarding them from RAM. When frame-to-trigger alignment cannot be proven,
  images are saved with ``unpaired_XXXXXX.tif`` filenames so they cannot be
  mistaken for verified A/B pairs.

If device cleanup or report writing stalls (for example after a USB cable
disconnect), the host remains locked until the fault clears and you click
**Retry cleanup** (or the CLI retries automatically).

Saved dataset structure
-----------------------

Each recorded capture creates a timestamped ``run_yymmdd_hhmmss/`` directory
under the project's ``images/`` folder (appending ``_1``, ``_2``, ... only on
same-second collisions) containing:

* ``experiment.yaml`` -- Frozen, resolved experiment plan and equipment
  profiles (can be replayed directly via ``opencapture run``).
* ``run.yaml`` -- Final run report with UTC timestamps, expected/received/saved
  counts, OpenSync SCPI command transcript, camera diagnostics, faults, and
  outcome.
* ``frames.csv`` -- UTF-8 frame index listing relative TIFF paths, camera
  slots, acquisition order, sample index, exposure role, device frame ID and
  timestamp ticks, and programmed interframe time.
* ``images/`` -- Uncompressed 8-bit or 16-bit grayscale TIFFs stored in either
  ``Per camera`` (``images/cam0/img_000001_a.tif``) or ``Single folder``
  (``images/cam0_img_000001_a.tif``) layout.

For complete schema details, see :doc:`../api_reference/experiment_yaml` and
:doc:`../api_reference/dataset_format`.
