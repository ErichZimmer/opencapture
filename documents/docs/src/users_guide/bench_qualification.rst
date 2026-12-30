Bench Qualification
===================

While simulated mode exercises all three PIV acquisition modes, calibration
workflows, and fault policies offline, physical qualification verifies real
cameras, GenTL transport drivers, flashed OpenSync firmware, laser timing,
and trigger wiring on the laboratory bench before a measurement campaign.

.. warning::

   Before connecting a camera to OpenCapture for the first time, back up any
   custom camera presets stored on the device. The GenICam adapter restores
   the factory ``Default`` user set on connect and close.

Shortest bench qualification run
--------------------------------

Launch OpenCapture on the capture host with ``opencapture serve --port 5107``
and open a test project:

1. **Camera discovery** -- With OpenSync disconnected, open
   **Devices -> Assign Cameras -> Refresh**, verify the camera serial number
   and GenTL transport, bind the matching camera profile (for example,
   ``acA2500-60um``, ``a2A1920-160umPRO``, or ``a2A1920-160umBAS``), and save
   the slot assignment. Confirm ``Profile matched`` appears under **Assigned
   Devices**.
2. **Preview check** -- Open **Acquisition -> Calibration Images** and click
   **Software Trigger** to confirm image dimensions, bit depth, exposure, and
   clean camera release.
3. **Synchronizer identification** -- Connect OpenSync, open
   **Devices -> Assign Synchronizers -> Refresh**, confirm the ``*IDN?``
   reply and serial, and save the synchronizer profile, laser profile, and
   output channel assignments.
4. **Idle timing send** -- Verify the camera exposure in ``devices/cam0.json``,
   inspect the pulse layout in **Utilities -> Visualize Timing**, then select
   **Single exposure** (or **Double Exposure**), software start, and click
   **Send** in **PIV Images**. Confirm OpenSync accepts all SCPI commands with
   ``0,"No error"`` and returns to ``IDLE``.
5. **Short recorded run** -- Check **Save TIFFs**, record a short 2--5 sample
   run, confirm exact frame counts and automatic flush to
   ``images/run_yymmdd_hhmmss/``, and inspect both the saved TIFFs
   (``img_000001_a.tif`` / ``img_000001_b.tif`` or ``frame_000001.tif``) and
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
  pulses, trigger-to-exposure delay, and illumination placement inside the
  open shutter windows.
* Verification of operator Stop, physical Run/Stop, **Software Trigger**
  preview, and Calibration capture.
