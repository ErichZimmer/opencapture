Troubleshooting
===============

Start with **Devices → Discovery Details...** (or ``opencapture devices`` in a
terminal) whenever hardware is missing or a capture fails to prepare. The
JSON output lists detected devices, active GenTL ``.cti`` producer paths, and
specific adapter warnings under ``issues``.

Common symptoms and resolutions
-------------------------------

.. list-table::
   :widths: 27 33 40
   :header-rows: 1

   * - Symptom
     - Likely cause
     - Resolution
   * - Camera does not appear in **Assign Cameras**
     - Missing 64-bit GenTL ``.cti`` producer, unplugged cable, or another
       program holds the camera open.
     - Close vendor viewers (such as pylon Viewer). Verify
       ``GENICAM_GENTL64_PATH`` or run ``opencapture install-cti`` to import
       the vendor bundle, then run ``opencapture devices``.
   * - Camera assignment rejected after clicking **Save**
     - Connected camera's native sensor dimensions do not match the profile's
       ``resolutionX`` / ``resolutionY``.
     - Select the profile matching your camera model, or duplicate and update
       the profile dimensions in **Profiles → Camera Profiles...**.
   * - Custom camera settings reset after connecting
     - The GenICam adapter restores the camera's factory ``Default`` user set
       on both connect and close.
     - Expected behavior. Re-import saved presets with your vendor utility when
       using the camera outside OpenCapture.
   * - OpenSync missing or serial port busy
     - Another terminal, IDE, or OpenCapture process holds the USB serial port.
     - Close other serial tools, reconnect OpenSync, and click **Refresh** in
       **Devices → Discovery Details...**.
   * - ``Synchronizer output N has overlapping pulses``
     - Two pulses scheduled on the same channel collide or lack recovery time
       (for example, diode ``interframe_us`` shorter than pulse width plus
       recovery gap).
     - Increase ``interframe_us``, shorten the diode pulse duration, or inspect
       the edges in **Utilities → Visualize Timing**.
   * - ``External trigger delay must allow X µs of pulse lead``
     - In **Triggered** mode, a flashlamp or camera pulse needs to start before
       ``T0`` (for example, lamp-to-Q-switch pump delay).
     - Set **Trigger delay (µs)** in **PIV Images** to at least the reported
       lead value.
   * - ``Cameras sharing output N must use the same trigger TTL width and edge``
     - Two cameras wired to one split synchronizer output specify conflicting
       ``triggerTtlWidthUs`` or ``trigger_edge`` settings.
     - Match both values in their profiles and ``devices/camN.json``, or wire
       each camera to its own output channel.
   * - Capture rejected before arming for RAM usage
     - Estimated buffer size exceeds 80% of free host RAM (Windows and Linux).
     - Lower **Pair count** / **Samples**, crop the vertical ROI, switch to
       ``Mono8`` if appropriate, or free host memory.
   * - Capture stops with overtrigger or missing-frame fault
     - External trigger rate exceeded camera readout speed, or trigger edges
       dropped/bounced.
     - Lower trigger rate or increase **Trigger skips**, check cable integrity
       and logic levels (``LVTTL`` vs. ``TTL``), and inspect ``run.yaml``.
   * - ``unpaired_XXXXXX.tif`` files appear in ``images/``
     - **Keep images from incomplete captures** is enabled and a run aborted or
       faulted before frame-to-trigger pairing could be proven.
     - Treat these frames as diagnostic data only; do not feed them into PIV
       pair cross-correlation.
   * - Capture host stays locked after a USB disconnect
     - Device cleanup or report writing has not yet confirmed a safe stop.
     - Reconnect the device or storage volume. In the browser, click **Retry
       cleanup**; on the CLI, wait for automatic retry.
   * - App-data integrity error on startup
     - A file under ``~/.opencapture/`` does not match its SHA-256 entry in
       ``manifest.json``.
     - Run ``opencapture serve --verify-state`` to identify the modified file,
       then restore or reinstall the affected profile or adapter.
   * - ``opencapture run`` exits with code ``2``
     - Invalid CLI flags, rejected Experiment YAML v2 schema, missing
       ``--projects`` / ``OPENCAPTURE_PROJECT_ROOT``, or busy host lock.
     - Run ``opencapture validate`` to inspect the exact validation error, and
       ensure no other OpenCapture session is running.
