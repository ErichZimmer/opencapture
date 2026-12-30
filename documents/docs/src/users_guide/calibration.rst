Calibration Images
==================

Open **Acquisition -> Calibration Images** to focus lenses, check seeding or
target alignment, and record synchronized multi-camera calibration-plate
images with optional physical Z-position tags.

.. figure:: ../_static/opencapture_acquire_cal.png
   :alt: Capture Calibration Images dialog showing the camera preview pane with Software Trigger, Capture groups list with Unsaved and Saved entries, Timed and On trigger settings, Z position and units, and Clear, Save, Start, and Stop controls.
   :class: opencapture-hero
   :width: 75%
   :align: center

   The **Capture Calibration Images** dialog.

Previewing with Software Trigger
--------------------------------

* **Camera selector** -- Chooses which assigned camera slot (``cam0``--
  ``cam7``) is previewed in the main viewport.
* **Software Trigger** -- Grabs one fresh single frame directly from the
  selected camera while the synchronizer remains idle.
* **Camera settings source** -- Uses the exposure, bit depth, gain, binning,
  and ROI currently saved in ``devices/camN.json``.

Use **Software Trigger** during optical setup to adjust lens focus, aperture,
camera tilt/Scheimpflug angle, and field of view without firing a laser or
stepping OpenSync. Opening the calibration dialog, switching camera slots, or
editing rates never triggers exposures automatically, and software-triggered
preview frames do not increment group counters or create files on disk.

Timed and externally triggered capture
--------------------------------------

* **Z position (optional) and Units** -- Leave blank for single-plane planar
  calibration, or enter the calibration target's physical traverse coordinate
  (zero, negative, or fractional) in ``mm``, ``µm``, ``cm``, ``m``, or ``in``
  for multi-plane stereo or 3D calibration.
* **Timed (Rate (Hz))** -- Drives OpenSync internally at the chosen rate to
  capture synchronized multi-camera calibration groups when **Start** is
  clicked.
* **On trigger** -- Arms all assigned cameras for external rising-edge
  triggers via OpenSync (when supported by the synchronizer profile). On
  qualified firmware builds, **Trigger** emits a synchronized ``*TRG`` command
  for one-click multi-camera snapshots.
* **Retain in RAM and Capture groups** -- Holds newly captured groups under
  **Unsaved** so you can inspect each camera view, delete blurred or bumped
  frames (**Remove...**), or discard the batch (**Clear...**) after clicking
  **Stop** before publishing to disk. Previously saved groups remain visible
  under **Saved**.

Use **Timed** or **On trigger** capture whenever multiple cameras must image
the same calibration plate simultaneously—for example, when translating a
dual-plane target through a laser sheet for Stereo-PIV or 3D-PTV calibration.
Update **Z position** before triggering each traverse step so every saved
TIFF filename encodes its exact target plane automatically.

Saving and history archiving
----------------------------

* **Save** -- Writes all retained **Unsaved** groups to a temporary staging
  directory, reads back every TIFF to verify file integrity, and atomically
  publishes the complete set into the project's ``calibration/`` folder.
* **Filename format**:

  * ``calibration/cam0_cal_00005.tiff`` (no Z position recorded)
  * ``calibration/cam1_cal_00006_z-1.5mm.tiff`` (Z position of -1.5 mm)

* **Automatic archiving** -- Whenever a new calibration set replaces an
  existing ``calibration/`` folder, OpenCapture moves the previous set intact
  into ``calibration_history/calibration_0/``, ``calibration_1/``, and so on.

All calibration images are saved as uncompressed 8-bit or 16-bit grayscale
TIFFs matching each camera's configured pixel format. Because prior
calibration sets are archived rather than overwritten, you can recalibrate
between test runs (for example, after bumping a camera or changing lenses)
without losing the calibration that matches earlier PIV runs in the same
project.

Physical wiring override
------------------------

By default, calibration reads camera trigger lines and synchronizer output
channels from the open project's device assignments (with external output
gating disabled). If you need a dedicated bench wiring map or want to enable
synchronized ``*TRG`` on a verified firmware build, pass
``--calibration-hardware wiring.json`` to ``opencapture serve``:

.. code-block:: json

   {
     "syncIdentity": "manufacturer,OpenSync,device-serial,firmware",
     "pulseWidthUs": 10,
     "outputLevel": "LVTTL",
     "cameras": {
       "40192001": {"input": "Line4", "output": 2},
       "40192002": {"input": "Line2", "output": 3}
     },
     "softwareTriggerBuilds": []
   }

For multi-camera physical calibration, each camera stream must identify the
common hardware trigger edge (the GenICam adapter enables ``Counter1`` on the
wired input line with counter-value chunks). Incomplete groups, skipped
frames, or overtriggers automatically discard the affected group and re-arm
the cameras so every saved calibration group contains synchronized frames from
all assigned cameras.
