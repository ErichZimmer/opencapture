Calibration images
==================

Use **Acquisition → Calibration Images** to focus lenses, check target
alignment, and record synchronized multi-camera calibration sets with optional
physical Z-position tags.

.. figure:: ../_static/opencapture_acquire_cal.png
   :alt: Capture Calibration Images dialog showing the camera preview pane with Software Trigger, Unsaved and Saved capture groups, Timed and On trigger modes, Z position and units, and Clear, Save, Start, and Stop controls.
   :class: opencapture-hero
   :width: 75%
   :align: center

   The **Capture Calibration Images** dialog.

Preview and focus with Software Trigger
---------------------------------------

Opening the calibration dialog, switching camera slots, or editing rates never
triggers exposures automatically.

1. Open **Acquisition → Calibration Images**.
2. Select a camera slot (``cam0`` through ``cam7``) from the camera selector.
3. Click **Software Trigger** to grab one frame using the exposure, bit depth,
   gain, binning, and ROI saved in ``devices/camN.json``.

   **Verify:** The image updates in the preview pane without firing OpenSync or
   creating files on disk.

4. Repeat while adjusting focus, aperture, Scheimpflug tilt, and field of view.

Record synchronized calibration groups
--------------------------------------

1. If imaging a multi-plane target (stereo-PIV or 3D-PTV), enter the target
   traverse coordinate in **Z position (optional)** (zero, negative, or
   fractional) and pick **Units** (``mm``, ``µm``, ``cm``, ``m``, or ``in``).
   Leave **Z position** blank for single-plane planar calibration.
2. Choose a capture timing mode:

   * **Timed** — Set **Rate (Hz)** to drive OpenSync internally across all
     assigned cameras.
   * **On trigger** — Arms all cameras for external rising-edge triggers on
     OpenSync (when supported by the synchronizer profile). On qualified
     firmware builds, click **Trigger** to send a synchronized ``*TRG`` pulse.

3. Click **Start** to record groups into RAM.
4. Click **Stop** once you have captured the target plane.
5. Inspect each newly recorded group under **Unsaved**.

   * Click **Remove...** to drop blurred or bumped frames.
   * Click **Clear...** to discard the entire unsaved batch.

6. For additional Z planes, update **Z position** and repeat steps 3 through 5.

Save and archive calibration sets
---------------------------------

Click **Save** to publish all retained **Unsaved** groups to disk. OpenCapture
stages the uncompressed 8-bit or 16-bit grayscale TIFFs in a temporary folder,
reads every file back to verify integrity, and atomically publishes the set to
``calibration/``:

* Without a Z tag: ``calibration/cam0_cal_00005.tiff``
* With a Z tag (``-1.5 mm``): ``calibration/cam1_cal_00006_z-1.5mm.tiff``

If an earlier ``calibration/`` folder already exists, OpenCapture moves it
intact into ``calibration_history/calibration_0/``, ``calibration_1/``, and so
on. Earlier calibration sets are never overwritten.

.. note::

   During multi-camera physical calibration, incomplete groups, skipped frames,
   or overtriggers discard the affected group and re-arm the cameras so every
   saved group contains synchronized frames from all assigned cameras.

Override calibration wiring (optional)
--------------------------------------

By default, calibration reads trigger lines and output channels from
``devices/camN.json`` and ``devices/opensync.json`` (with external output
gating disabled). To apply a dedicated bench wiring map or enable synchronized
``*TRG`` on a verified firmware build, start the server with:

.. code-block:: console

   opencapture serve --calibration-hardware wiring.json

Example ``wiring.json``:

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
