Calibration Images
==================

Open **Acquisition -> Calibration Images** to launch **Capture Calibration
Images**, collect synchronized calibration-plate exposures across all assigned
cameras, and optionally tag each group with its physical Z position.

.. figure:: ../_static/opencapture_acquire_cal.png
   :alt: Capture Calibration Images dialog showing the camera preview pane with Software Trigger, Capture groups list with Unsaved and Saved entries, Timed and On trigger settings, Z position and units, and Clear, Save, Start, and Stop controls.
   :class: opencapture-hero
   :width: 75%
   :align: center

   The **Capture Calibration Images** dialog.

Previewing with Software Trigger
--------------------------------

While idle, select any assigned camera slot in the **Preview** header and
click **Software Trigger** to grab one fresh frame.

* Software Trigger uses camera-only triggering with no OpenSync signal,
  group number, TIFF file, or history entry.
* Opening the window, switching cameras, and changing rates do not trigger
  exposures.
* Camera exposure, bit depth, gain, binning, and ROI come from each camera's
  saved ``devices/camN.json`` settings.

Timed and externally triggered capture
--------------------------------------

* **Z position (optional)** -- Leave blank for freehand calibration, or enter
  a numeric position (zero, negative, or fractional) and select **Units**
  (``mm``, ``µm``, ``cm``, ``m``, or ``in``). Set the new Z position before
  triggering the next group.
* **Timed** -- Acquires synchronized multi-camera groups at the selected
  **Rate (Hz)** within the synchronizer profile's internal rate limits when
  **Start** is clicked.
* **On trigger** -- Arms the cameras for external rising-edge triggers when
  the synchronizer profile supports external triggering. Clicking **Trigger**
  issues a synchronized software trigger (``*TRG``) on qualified firmware
  builds.
* **Retain in RAM** -- Enabled by default so incoming **Unsaved** groups in
  the **Capture groups** panel can be reviewed, individually removed
  (**Remove...**), or discarded (**Clear...**) after **Stop** before
  committing to disk. Previously published groups remain selectable under
  **Saved**.

Saving and history archiving
----------------------------

Clicking **Save** writes all retained groups to a temporary staging folder,
reads back every TIFF to verify integrity, and publishes the set into the
project's ``calibration/`` folder:

* ``calibration/cam0_cal_00005.tiff`` (no Z position recorded)
* ``calibration/cam1_cal_00006_z-1.5mm.tiff`` (Z position of -1.5 mm)

Files are uncompressed 8-bit or 16-bit grayscale TIFFs. Replacing an existing
calibration set moves the previous ``calibration/`` directory unchanged into
``calibration_history/calibration_0/``, ``calibration_1/``, and so on.
Archived sets are never deleted automatically and remain browsable in the
project tree even when hardware is disconnected.

Physical wiring override
------------------------

By default, calibration uses the camera profiles and synchronizer output
assignments configured in the project (with output gating disabled). To
override wiring or enable synchronized ``*TRG`` on a verified firmware build,
pass ``--calibration-hardware wiring.json`` to ``opencapture serve``:

.. code-block:: json

   {
     "syncIdentity": "manufacturer,OpenSync,device-serial,firmware",
     "pulseWidthUs": 10,
     "outputLevel": "LVTTL",
     "cameras": {
       "40192001": {"input": "Line1", "output": 5},
       "40192002": {"input": "Line1", "output": 6}
     },
     "softwareTriggerBuilds": []
   }

For multi-camera physical calibration, each camera stream must identify the
common trigger edge (the GenICam adapter uses ``Counter1`` on the wired input
with counter-value chunks). Incomplete groups, skipped frames, or
overtriggers discard the affected group and re-arm the cameras.
