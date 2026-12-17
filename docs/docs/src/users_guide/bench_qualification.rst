Bench Qualification
===================

While simulated mode exercises all three PIV acquisition modes, calibration
workflows, and fault policies offline, physical qualification verifies real
cameras, GenTL transport drivers, flashed OpenSync firmware, laser timing,
and trigger wiring on the laboratory bench.

Shortest bench qualification run
--------------------------------

Launch OpenCapture on the capture host with ``opencapture serve --port 5107``
and open a test project:

1. **Camera discovery** -- With OpenSync disconnected, open
   **Devices -> Assign Cameras -> Refresh**, verify the Basler serial and
   transport, and save the camera profile, wired trigger input, and slot.
2. **Preview check** -- Open **Acquisition -> Calibration Images** and click
   **Software Trigger** to confirm image dimensions, pixel dtype, exposure,
   and clean reopen after stopping.
3. **Synchronizer identification** -- Connect OpenSync, open
   **Devices -> Assign Synchronizers -> Refresh**, confirm the ``*IDN?``
   reply and serial, and save the synchronizer, laser profile, and output
   assignments.
4. **Idle timing send** -- Save a valid exposure in ``devices/cam0.json``,
   choose **Single exposure**, software start, and 5 Hz in **PIV Images**,
   and click **Send**. Confirm OpenSync accepts ``:PULS0:PER 200000US`` and
   returns to ``IDLE``.
5. **Short recorded run** -- Check **Save TIFFs**, record a 2-sample run,
   verify exact counts and final ``IDLE``, and inspect the saved TIFF and
   ``frames.csv``.

Evidence to retain
------------------

For each qualified camera, firmware, and wiring combination, retain:

* Installed wheel SHA-256 (and ``uv.lock`` / ``requirements.lock`` when
  used), Python version, Harvester version, and GenTL producer paths
  reported by ``opencapture devices`` or **Devices -> Discovery Details...**.
* Effective ``experiment.yaml``, final ``run.yaml`` (including SCPI
  transcript and camera readbacks), ``frames.csv``, and an original TIFF for
  each mode tested (Single exposure, Double Exposure, Autocorrelation).
* Oscilloscope or logic-analyzer timing captures confirming camera trigger
  pulses and illumination placement inside the open shutter windows.
* Verification of operator Stop, physical Run/Stop, **Software Trigger**
  preview, and Calibration capture.
