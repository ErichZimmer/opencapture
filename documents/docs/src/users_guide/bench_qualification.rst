Bench qualification
===================

Run this procedure once for every new camera model, GenTL driver version,
OpenSync firmware build, or bench wiring change before starting a measurement
campaign.

.. warning::

   Keep laser emission disabled or shuttered during initial trigger, camera,
   and oscilloscope checks. When verifying live illumination timing, follow
   your facility laser safety plan and wear rated eye protection.

.. warning::

   Export custom camera user sets with your vendor utility before connecting
   cameras to OpenCapture. The GenICam adapter restores the factory ``Default``
   user set on connect and close.

Prerequisites
-------------

* OpenCapture installed on the capture host with 64-bit vendor GenTL drivers
  (see :doc:`installation`).
* Oscilloscope or logic analyzer available for electrical timing checks.
* OpenSync disconnected from USB for Step 1.

Qualification procedure
-----------------------

1. Launch OpenCapture on the capture host:

   .. code-block:: console

      opencapture serve --port 5107

   Open ``http://127.0.0.1:5107`` and create a scratch test project.

2. Select **Devices → Assign Cameras...** and click **Refresh**.

   **Verify:** Each camera appears with the expected serial number and GenTL
   transport (for example, ``USB3`` via ``ProducerU3V.cti``).

3. Bind the matching camera profile (for example, ``acA1920-150um``,
   ``acA2500-60um``, ``a2A1920-160umPRO``, or ``a2A1920-160umBAS``), assign a
   slot, and click **Save**.

   **Verify:** **Assigned Devices** displays ``Profile matched``.

4. Open **Acquisition → Calibration Images** and click **Software Trigger**.

   **Verify:** A single frame appears with expected dimensions and bit depth,
   and the camera releases cleanly when you close the dialog.

5. Connect OpenSync over USB, open **Devices → Assign Synchronizers...**, and
   click **Refresh**.

   **Verify:** OpenSync lists the expected serial port and ``*IDN?`` response.

6. Register OpenSync with its synchronizer profile, select the laser profile,
   verify **Output mode** (``LVTTL`` vs. ``TTL``) against device datasheets,
   assign output channels, and click **Save**.

7. Open ``devices/cam0.json`` in the project tree and confirm exposure, bit
   depth, gain, and ROI.

8. Open **Utilities → Visualize Timing** and check pulse widths, lead times,
   and separation relative to ``T0``.

9. Open **Acquisition → PIV Images**, choose ``Single exposure`` (then repeat
   later for ``Double Exposure`` and ``Autocorrelation``), set **Start** to
   ``Software``, and click **Send**.

   **Verify:** OpenSync accepts every SCPI command with ``0,"No error"`` and
   returns to ``IDLE``.

10. Probe the active camera trigger and illumination outputs with an
    oscilloscope or logic analyzer.

    **Verify:** Measured pulse widths, voltage levels, trigger-to-exposure
    delay, and pulse placement inside shutter windows match the profile and
    **Visualize Timing**.

11. Check **Save TIFFs**, set **Samples** (or **Pair count**) to ``5``, and
    click **Start Capture**.

    **Verify:** The run finalizes with exact expected/received/saved counts and
    writes ``images/run_yymmdd_hhmmss/``.

12. Open ``frames.csv`` and at least one saved TIFF in the Image Viewer.

    **Verify:** Filenames match the chosen mode and layout, pixel values are
    unscaled, and metadata rows match the capture.

13. Start another short run and test both the UI **Stop Capture** button and
    the physical Run/Stop controls (if using physical start mode). Also test
    one **Timed** or **On trigger** calibration capture.

    **Verify:** Buffered frames drain cleanly and the capture host unlocks
    after finalization.

Qualification evidence to retain
--------------------------------

Archive these records with your laboratory QA log for each qualified
configuration:

.. list-table::
   :widths: 30 70
   :header-rows: 1

   * - Record
     - Contents
   * - Software provenance
     - Installed ``opencapture`` version (and lockfile hashes if used), Python
       version, Harvester version, and GenTL ``.cti`` paths from
       ``opencapture devices`` or **Devices → Discovery Details...**.
   * - Run artifacts
     - ``experiment.yaml``, final ``run.yaml`` (including SCPI transcript and
       camera readbacks), ``frames.csv``, and one original TIFF for each tested
       mode.
   * - Timing captures
     - Oscilloscope or logic-analyzer traces showing trigger pulses, voltage
       levels, trigger-to-exposure delay, and illumination placement inside open
       shutter windows.
   * - Control checks
     - Notes confirming operator **Stop Capture**, physical Run/Stop (where
       applicable), **Software Trigger** preview, and Calibration capture.
