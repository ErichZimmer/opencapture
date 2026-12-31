PIV acquisition
===============

Use this procedure to configure timing, check pulse placement, and record a
synchronized PIV dataset from **Acquisition → PIV Images**.

.. warning::

   Before clicking **Send** or **Start Capture** on a live laser bench, confirm
   that laser interlocks are closed, rated eye protection is worn, beam paths
   are contained, and the physical emergency stop is within reach.

Prerequisites
-------------

* Active project open with cameras assigned (``Profile matched``) and
  synchronizer/laser wiring saved (see :doc:`profiles_and_adapters`).
* Exposure, bit depth, gain, binning, and ROI configured in
  ``devices/camN.json``.
* Calibration images captured if required for your campaign (see
  :doc:`calibration`).

.. figure:: ../_static/opencapture_acquire_piv.png
   :alt: PIV Images dialog showing interframe time, pulse energy, pair count, Free Run and Triggered controls, warm-up triggers, acquisition mode, and Save, Send, and Start Capture buttons.
   :class: opencapture-hero
   :width: 75%
   :align: center

   The **PIV Images** dialog.

Configure acquisition parameters
--------------------------------

1. Open **Acquisition → PIV Images**.
2. Select **Acquisition Mode**: ``Single exposure``, ``Double Exposure``, or
   ``Autocorrelation``.
3. If running **Double Exposure** or **Autocorrelation**, enter **Interframe
   time (µs)**. Choose ``dt`` from expected flow velocity, magnification, and
   interrogation-window size so particles displace roughly one-quarter of an
   interrogation window between pulses.
4. Set illumination intensity:

   * For flashlamp lasers, enter **Pulse energy (%)** (0 to 100%).
   * For diode/LED lasers, enter **Diode pulse duration (µs)**—short enough to
     limit streak blur while keeping particle signal above sensor noise.

5. Enter **Pair count** (or **Samples**), from ``1`` to ``1,000,000``.
6. Select the timing source:

   * **Free Run** — Uses OpenSync's internal clock at **Rep. frequency (Hz)**
     (default ``1`` Hz). OpenCapture automatically disables external triggering
     on OpenSync (``:PULS0:TRIG:MOD DIS``) without changing your saved wiring.
   * **Triggered** — Advances one sample or pair per external edge configured
     in ``devices/opensync.json``. Check **Full ROI max trigger rate** (the
     slower of your cameras' full-sensor limit and laser frequency limit), and
     set **Trigger skips** (``0`` records every trigger; ``1`` records every
     second trigger) and **Trigger delay (µs)** for phase-locked measurements.

   .. note::

      At full sensor ROI in **Triggered** mode, OpenCapture floors OpenSync's
      period to the full-ROI maximum rate so bounce or over-rate edges cannot
      re-trigger a camera mid-readout. Cropping the ROI lifts this floor
      automatically.

7. If your flashlamp laser requires thermal stabilization before recording,
   enter **Warm-up triggers**.
8. Choose **Start**:

   * ``Software`` starts OpenSync automatically over USB serial after cameras
     arm.
   * ``Physical button`` arms all devices and waits until you press the Run
     button on OpenSync.

9. Click **Save** to write these settings to ``project.json`` offline.

Verify timing before energizing the laser
-----------------------------------------

1. Open **Utilities → Visualize Timing**.
2. Inspect the pulse traces relative to ``T0`` and place **Cursor A (µs)** and
   **Cursor B (µs)** to verify:

   * Flashlamp lead time matches your laser profile (if using a flashlamp).
   * Illumination pulses land cleanly inside Frame A and Frame B after each
     camera's bit-depth trigger delay.
   * No output channel overlaps or violates minimum pulse width or recovery
     time.

3. Close **Visualize Timing**.
4. In **PIV Images**, click **Send** while keeping laser shutters closed or at
   safe diagnostic power.

   **Verify:** Every assigned camera passes live exposure and readout checks,
   and OpenSync accepts the SCPI command transcript with ``0,"No error"`` and
   returns to ``IDLE``.

Record the run
--------------

1. Check **Save TIFFs** in **PIV Images**.
2. Click **Start Capture**.
3. Confirm mode, camera count, total frames, and estimated RAM usage in the
   pre-capture prompt.

   On Windows and Linux, runs exceeding 80% of free host RAM are rejected
   before arming. On macOS, check available memory manually before starting
   large captures.

4. Wait for the progress bar to reach the planned sample count, or click
   **Stop Capture** to abort early and drain remaining buffers.

   **Verify:** The run transitions to ``Finalized``, the project tree refreshes,
   and a new ``run_yymmdd_hhmmss/`` folder appears under ``images/``.

   .. note::

      If cleanup stalls (for example, after a USB cable disconnect), the capture
      host stays locked until the device reconnects and you click **Retry
      cleanup**.

Inspect saved output
--------------------

Each completed run creates ``images/run_yymmdd_hhmmss/`` containing:

* ``experiment.yaml`` — Frozen plan and resolved hardware profiles (replayable
  with ``opencapture run``).
* ``run.yaml`` — Final timestamps, counts, SCPI transcript, diagnostics, and
  outcome.
* ``frames.csv`` — Frame index mapping every TIFF to slot, sample, exposure
  role, device frame ID, timestamp ticks, and ``interframe_us``.
* ``images/`` — Uncompressed 8-bit or 16-bit grayscale TIFFs in the project's
  ``Single folder`` or ``Per camera`` layout.

For complete schema and filename specifications, see
:doc:`../api_reference/experiment_yaml` and
:doc:`../api_reference/dataset_format`. For pulse-placement equations and the
five-state run lifecycle, see :doc:`concepts`.
