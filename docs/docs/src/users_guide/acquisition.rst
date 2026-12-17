PIV Acquisition and Datasets
============================

Open **Acquisition -> PIV Images** to configure capture mode, timing, and run
options.

.. figure:: ../_static/opencapture_acquire_piv.png
   :alt: PIV Images dialog showing interframe time, pulse energy, pair count, Free Run and Triggered timing cards, warm-up triggers, acquisition mode, and Save, Send, and Start Capture actions.
   :class: opencapture-hero
   :width: 75%
   :align: center

   The **PIV Images** acquisition dialog.

Dialog controls
---------------

* **Camera card** -- Sets **Interframe time (us)** between illumination pulse
  centers, **Pulse energy (%)** (when a flashlamp laser profile is assigned)
  or **Diode pulse duration (us)** (when a diode laser profile is assigned),
  and **Pair count** / sample count (1--1,000,000).
* **Free Run vs. Triggered** -- Selects internal repetition rate timing
  (**Rep. frequency (Hz)**) or external hardware triggering (**Trigger skips**
  and **Trigger delay (us)**).
* **Warm-up triggers and Acquisition Mode** -- Configures initial synchronizer
  warm-up cycles before camera triggers begin and selects ``Single exposure``,
  ``Double Exposure``, or ``Autocorrelation``.
* **Output and run actions** -- **Save** writes settings to ``project.json``
  offline. **Send** validates assigned cameras and uploads timing parameters
  to the synchronizer while idle. With **Save TIFFs** checked and **Start**
  set to ``Software`` or ``Physical button``, **Start Capture** displays a
  pre-capture summary (frame counts, timing, and estimated RAM usage) before
  submitting a finite run to the host controller; while active, the button
  switches to **Stop Capture** (**Send live** is reserved and disabled).

Acquisition modes
-----------------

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

Timing and synchronization
--------------------------

* **Interframe time (us)** (``interframe_us``) sets the programmed separation
  between illumination pulse centers. Defaults are 100 us for Double
  Exposure and 60 us for Autocorrelation.
* **Free Run** (``timing: free_run``) drives captures from the synchronizer's
  internal rate timer at the configured repetition frequency (Hz, default
  1 Hz).
* **Triggered** (``timing: hardware``) advances samples on an active external
  trigger input (``rising`` or ``falling``) with optional ``trigger_delay_us``,
  ``trigger_skips``, and ``warm_up_triggers``.
* **Start mode** independently selects ``software`` (controller starts the
  synchronizer after arming all cameras) or ``physical`` (operator presses
  the physical Run button on OpenSync while armed).

Run lifecycle and fault handling
--------------------------------

Every acquisition run follows a deterministic state machine:

.. code-block:: text

   Preparing -> Armed -> Acquiring -> Draining -> Finalized

During capture, frames are buffered in RAM per camera after checking expected
memory usage (against an 80% available-RAM budget on Windows and Linux). When
the run finishes with retained frames, the browser offers **Review buffered
capture** so you can inspect frames across cameras, mark unwanted samples
with **Remove sample** / **Keep sample** on aligned runs, and write the
selected TIFFs with **Close and save TIFFs**. The CLI saves eligible frames
immediately after acquisition and device cleanup complete.

Two preferences control behavior when faults or operator stops occur:

* **Preferences -> Continue after frame count faults**
  (``on_overtrigger: continue`` vs. default ``stop``) -- Continues collecting
  after an overtrigger, extra frame, or counter gap instead of stopping the
  synchronizer immediately. The run is still marked failed.
* **Preferences -> Keep images from incomplete captures**
  (``keep_incomplete_capture: true``) -- Retains valid buffered frames from
  an aborted or failed run instead of discarding them.

If device cleanup or report publication stalls (for example after a serial
disconnect or temporary storage outage), the capture host stays reserved
until the fault clears and you trigger **Retry cleanup** (or the CLI retries
automatically).

Saved dataset structure
-----------------------

Each recorded capture creates a unique ``run_<id>/`` folder containing:

* ``experiment.yaml`` -- Frozen, resolved experiment plan and profiles.
* ``run.yaml`` -- Final run report with UTC timestamps, counts, device
  transcripts, faults, and outcome.
* ``frames.csv`` -- UTF-8 frame index listing relative TIFF paths, camera
  slots, acquisition order, sample index, exposure role, device metadata, and
  interframe time.
* ``images/`` -- Uncompressed 8-bit or 16-bit grayscale TIFFs stored in
  either ``Per camera`` (``images/cam0/pair_000001_a.tif``) or
  ``Single folder`` (``images/cam0_pair_000001_a.tif``) layout.

For complete schema details, see :doc:`../api_reference/experiment_yaml` and
:doc:`../api_reference/dataset_format`.
