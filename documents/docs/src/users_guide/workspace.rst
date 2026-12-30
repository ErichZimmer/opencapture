Workspace and Menus
===================

Running ``opencapture`` (or ``opencapture serve``) starts a local Flask server
and opens the browser workspace. All project storage, hardware discovery,
timing validation, and device control execute locally on the capture host, so
the browser acts strictly as an operator console.

This chapter walks through the workspace layout and each menu dialog,
explaining what each control panel is used for in a PIV workflow and how its
settings interact with the rest of the system. Equipment profiles and hardware
adapters are covered in depth in :doc:`profiles_and_adapters`.

Workspace layout
----------------

On first launch, OpenCapture initializes ``~/.opencapture/`` with its SHA-256
state manifest, starter equipment profiles, default hardware adapters, and the
local project registry (``~/.opencapture/projects/locations.json``). Once a
project is open, the workspace divides into four functional areas:

* **Top menu bar and status badge** -- Organizes every workflow into seven
  menus (**Projects**, **Acquisition**, **Devices**, **Profiles**,
  **Adapters**, **Utilities**, and **Preferences**), paired with a live status
  indicator (for example, ``Ready`` or ``Acquisition settings saved``).
* **Project tree** (upper left) -- Displays the active project directory
  structure: recorded capture runs under ``images/``, published and archived
  calibration sets under ``calibration/`` and ``calibration_history/``,
  per-device configuration records under ``devices/`` (``cam0.json``--
  ``cam7.json`` and ``opensync.json``), ``project.json``, and ``notes.md``.
* **Assigned Devices** (lower left) -- Summarizes the hardware bound to the
  active project: each camera slot's model, transport, and ``Profile matched``
  verification state, plus the assigned synchronizer's connection status.
* **Image Viewer** (right) -- Displays selected PIV or calibration TIFFs
  offline with optional display autoscaling and **Download original TIFF**,
  and hosts the live capture progress bar during active runs.

The workspace intentionally separates *offline configuration* from *live
hardware access*. You can open any project, inspect recorded runs, edit camera
parameters, adjust timing, and inspect pulse diagrams without cameras or a
synchronizer plugged in. Hardware connections are only opened when you
explicitly scan devices, verify a camera assignment, run a calibration
preview, send timing to the synchronizer, or start a capture.

Projects
--------

The **Projects** menu manages experiment directories on the capture host. An
OpenCapture project is a self-contained folder that keeps equipment snapshots,
acquisition parameters, calibration sets, experiment notes, and recorded runs
together so a dataset remains self-describing long after the experiment ends.

.. figure:: ../_static/opencapture_project.png
   :alt: Projects menu dropdown showing Create Project, Load Project, Project Settings, and Remove Projects.
   :class: opencapture-hero
   :width: 60%
   :align: center

   The **Projects** menu dropdown.

``Create Project...``
^^^^^^^^^^^^^^^^^^^^^

.. figure:: ../_static/opencapture_project_create.png
   :alt: Create Project dialog Properties tab showing project name, parent folder, project type, image layout, time zone, experiment ID, and operator fields.
   :class: opencapture-hero
   :width: 72%
   :align: center

   The **Create Project** dialog (**Properties** tab).

* **Project name** -- Folder name and workspace display title for the
  experiment.
* **Parent folder** -- Host directory where the new project folder will be
  created (defaults to ``~/PIV Experiments``, ``--projects DIRECTORY``, or
  ``OPENCAPTURE_PROJECT_ROOT``). Click **Browse...** to choose another
  directory on the capture host.
* **Project path** -- Read-only preview of the full resolved path on disk.
* **Project type** -- Classifies the campaign as ``Planar`` or ``Stereo`` in
  project metadata.
* **Image layout** -- Selects ``Single folder`` (all cameras written into
  ``images/camN_...tif`` inside each run) or ``Per camera`` (separate
  ``images/camN/`` subdirectories inside each run).
* **Time zone**, **Experiment ID**, and **Operator** -- Metadata recorded with
  the project for lab notebook traceability.

Use **Create Project** at the start of a new test campaign or flow condition
to isolate its calibration plates, camera crops, and image runs from earlier
work. **Image layout** is locked at project creation so every run inside the
same project follows one consistent directory structure for downstream PIV
processing scripts (such as OpenPIV or MATLAB/Python batch loaders).

Choose ``Single folder`` when running a single camera or when your processing
pipeline filters filenames by camera prefix (``cam0_img_000001_a.tif``);
choose ``Per camera`` for multi-camera stereo or multi-view setups where each
camera's sequence is processed or calibrated from its own folder.

.. figure:: ../_static/opencapture_project_notes.png
   :alt: Create Project dialog Notes tab showing the project notes text editor.
   :class: opencapture-hero
   :width: 68%
   :align: center

   The **Create Project** dialog (**Notes** tab).

* **Notes** -- Free-form text area saved inside the project and also exposed
  as ``notes.md`` in the project tree.

Use the **Notes** tab as an inline lab log for details that hardware cannot
measure automatically: tunnel velocity, seeding material, lens focal length
and f-stop, laser power dial setting, optical filter, or physical test-section
geometry. Keeping these notes inside the project folder ensures they travel
with the dataset when archived or shared.

``Load Project...`` and ``Project Settings...``
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

* **Load Project...** -- Opens a capture-host directory chooser to register
  and open an existing project folder containing ``project.json``
  (``setupVersion: 2``).
* **Project Settings...** -- Reopens the **Properties** and **Notes** tabs for
  the active project so you can revise its name, ``Planar``/``Stereo`` type,
  time zone, experiment ID, operator, or notes.

**Load Project** is used to reopen archived experiments for offline image
inspection, to import a project copied from another workstation, or to load
one of the bundled demo projects (``jet-experiment`` or ``wake-experiment``).
In **Project Settings**, the **Image layout** field remains read-only to
prevent mixing incompatible folder layouts within one project.

``Remove Projects...``
^^^^^^^^^^^^^^^^^^^^^^

.. figure:: ../_static/opencapture_project_remove.png
   :alt: Remove Projects dialog listing registered project names and directories with a Remove data checkbox.
   :class: opencapture-hero
   :width: 70%
   :align: center

   The **Remove Projects** dialog.

* **Project list** -- Displays every project currently registered in
  ``~/.opencapture/projects/locations.json`` with its full path on disk.
* **Remove data** -- Optional destructive flag that deletes the selected
  project folders and all contained TIFFs from disk when checked.

**Remove Projects** cleans up the workspace project list without risking
accidental data loss: by default, removing a project only unregisters it from
OpenCapture while leaving its directory and images untouched on disk. Enable
**Remove data** only when discarding scratch or test projects; OpenCapture
blocks deletion whenever a capture or calibration session is active on the
target project.

Acquisition
-----------

The **Acquisition** menu launches the two hardware recording workflows:

* **Acquisition -> PIV Images** -- Opens the main PIV capture console for
  configuring interframe separation, illumination pulse width or energy,
  sample count, **Free Run** or **Triggered** timing, and acquisition mode
  (``Single exposure``, ``Double Exposure``, or ``Autocorrelation``). See
  :doc:`acquisition` for the complete operating and timing manual.
* **Acquisition -> Calibration Images** -- Opens the calibration console for
  single-camera **Software Trigger** framing checks and synchronized
  multi-camera **Timed** or **On trigger** target captures with optional Z
  tagging and automatic history archiving. See :doc:`calibration`.

Devices
-------

The **Devices** menu connects physical hardware discovered on the capture host
to logical slots inside the open project. Whereas **Profiles** describe what a
*model* of camera or synchronizer can do, **Devices** bind *specific physical
serial numbers* to the project and store per-project operating parameters.

.. figure:: ../_static/opencapture_devices.png
   :alt: Devices menu dropdown showing Assign Cameras, Assign Synchronizers, and Discovery Details.
   :class: opencapture-hero
   :width: 60%
   :align: center

   The **Devices** menu dropdown.

``Assign Cameras...`` and ``devices/camN.json``
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

.. figure:: ../_static/opencapture_devices_cam.png
   :alt: Assign Cameras dialog showing a detected USB3 Basler acA2500-60um bound to profile acA2500-60um and slot cam0.
   :class: opencapture-hero
   :width: 72%
   :align: center

   The **Assign Cameras** dialog.

* **Refresh** -- Acquires the capture-host lock and runs ``scan()`` across all
  installed camera adapters to refresh the list of connected cameras.
* **Detected camera rows** -- Show each camera's model, serial number, and
  transport/GenTL producer (for example, ``USB3`` via ``ProducerU3V.cti``).
* **Camera profile** -- Binds a profile from the shared library to this
  physical camera, defining its timing rules, trigger line, and exposure
  limits.
* **Project slot** -- Assigns the camera to a logical project slot
  (``cam0``--``cam7``) used for synchronizer output routing and TIFF filenames.

This dialog establishes the physical-to-logical mapping for the project. When
you click **Save** for a connected camera, OpenCapture opens a brief session
through the profile's adapter to read the camera's native sensor dimensions
and confirm they match the profile's ``resolutionX`` and ``resolutionY``
values. A verified match appears as ``Profile matched`` under **Assigned
Devices**; a mismatch is rejected immediately so you cannot accidentally run
one camera model under another model's timing delays or readout limits.

Once a camera is assigned to a slot, clicking ``devices/camN.json`` in the
project tree opens the **Camera Parameters** dialog for that slot so you can
adjust per-project sensor settings offline:

* **Exposure (us)** -- First-frame exposure time in whole microseconds,
  bounded by the assigned camera profile (and by the profile's PIV exposure
  bounds when in Double Exposure mode with PIV shutter enabled).
* **Bit Depth** -- Unpacked monochrome pixel format (``Mono8``, ``Mono10``,
  ``Mono12``, etc.) restricted to formats declared in the profile. Changing
  bit depth also selects the corresponding row in the profile's timing table.
* **Gain (dB)** -- Manual analog/digital gain within profile limits. Auto-gain
  is always disabled during capture so image intensity stays repeatable across
  frames.
* **Sensor Binning** -- Optional 2x2 hardware binning when supported by the
  camera profile (automatically restored to 1x1 during cleanup).
* **Region of interest** -- Inclusive ``xStart``, ``yStart`` and exclusive
  ``xEnd``, ``yEnd`` bounds in output pixels, or all blank for full sensor
  readout. Cropping the vertical height reduces sensor readout time and allows
  higher live frame rates on most CMOS cameras.

``Assign Synchronizers...`` and ``devices/opensync.json``
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

.. figure:: ../_static/opencapture_devices_sync.png
   :alt: Assign Synchronizer dialog showing a registered OpenSync device on COM6, EverGreen 200 laser profile, and output channel assignments.
   :class: opencapture-hero
   :width: 75%
   :align: center

   The **Assign Synchronizer** dialog.

* **Unregistered / Registered Devices** -- Lists discovered synchronizers with
  their serial port and ``*IDN?`` identity string. Use **Register** to bind a
  synchronizer to a **Device profile** (such as ``OpenSync``), or
  **Unregister** to detach it while retaining saved wiring if desired.
* **Laser profile** -- Selects the diode or flashlamp laser profile whose
  pulse timing rules govern illumination placement for this project.
* **Output assignments** -- Maps each physical BNC/TTL channel on the
  synchronizer to a functional role (``cam0``--``cam7``, ``Diode 1``,
  ``Flashlamp 1/2``, ``Q-switch 1/2``, or ``Unassigned``), selects its logic
  **Output mode** (``LVTTL (3.3 V)`` or ``TTL (5 V)``), and configures
  per-channel external **Gated** inhibit.
* **External trigger and gate inputs** -- Configures external trigger edge
  polarity (``Disabled``, ``Rising``, ``Falling``), gate polarity
  (``Disabled``, ``Active high``, ``Active low``), and input voltage
  thresholds stored in ``devices/opensync.json``.

**Assign Synchronizer** acts as the software patch panel for your bench
wiring. OpenCapture validates channel assignments against the selected laser
profile and assigned cameras before generating any waveform—for example, a
double-exposure flashlamp run requires ``Flashlamp 1``, ``Q-switch 1``,
``Flashlamp 2``, and ``Q-switch 2`` (or single-oscillator routes where
applicable), and every assigned camera slot must be wired to an output
channel. Match the **Output mode** (``LVTTL`` vs. ``TTL``) carefully to your
camera GPIO and laser controller input specifications to avoid damaged inputs
or missed trigger thresholds.

``Discovery Details...``
^^^^^^^^^^^^^^^^^^^^^^^^

.. figure:: ../_static/opencapture_devices_discover.png
   :alt: Device Discovery dialog showing a detected Basler acA2500-60um camera, an OpenSync synchronizer on COM6, and active Basler GenTL producer paths.
   :class: opencapture-hero
   :width: 68%
   :align: center

   The **Device Discovery** dialog.

* **Detected hardware inventory** -- Lists every camera and synchronizer found
  during the latest scan, with serial numbers, ports, and transport strings.
* **Active GenTL producers** -- Displays the exact ``.cti`` producer file
  paths scanned from ``GENICAM_GENTL64_PATH`` and
  ``~/.opencapture/adapters/cti/``.
* **Diagnostics and Refresh** -- Surfaces any adapter or producer warnings
  (such as busy serial ports, missing runtime DLLs, or cameras held open by
  another application) and lets you rescan under the host lock.

Open **Discovery Details** whenever a camera or OpenSync fails to appear in
the assignment dialogs. It tells you immediately whether the issue is a
missing GenTL ``.cti`` producer, a USB/COM port conflict, or an adapter error,
without having to drop to a terminal.

Profiles and Adapters
---------------------

The **Profiles** and **Adapters** menus manage the shared hardware definitions
and Python driver modules stored under ``~/.opencapture/`` (or
``OPENCAPTURE_PROFILE_ROOT``). Unlike project device assignments, profiles and
adapters are shared across every project on the capture host.

.. figure:: ../_static/opencapture_profiles.png
   :alt: Profiles menu dropdown showing Camera Profiles, Synchronizer Profiles, and Laser Profiles.
   :class: opencapture-hero
   :width: 60%
   :align: center

   The **Profiles** menu dropdown.

.. figure:: ../_static/opencapture_adapters.png
   :alt: Adapters menu dropdown showing Manage Adapters along with shortcuts for GenICam and OpenSync.
   :class: opencapture-hero
   :width: 60%
   :align: center

   The **Adapters** menu dropdown.

See :doc:`profiles_and_adapters` for a complete guide to **Camera Profiles**,
**Synchronizer Profiles**, **Laser Profiles**, how profiles interact with
hardware adapters, and how to install or write custom adapters.

Utilities
---------

The **Utilities** menu hosts offline verification tools that operate directly
on the open project's saved configuration and profiles without touching
hardware.

.. figure:: ../_static/opencapture_utilities.png
   :alt: Utilities menu dropdown showing Visualize Timing.
   :class: opencapture-hero
   :width: 60%
   :align: center

   The **Utilities** menu dropdown.

``Visualize Timing``
^^^^^^^^^^^^^^^^^^^^

.. figure:: ../_static/opencapture_utilities_timing.png
   :alt: Visualize Timing dialog showing synchronizer flashlamp, Q-switch, and camera trigger channels with interactive A/B cursors.
   :class: opencapture-hero
   :width: 76%
   :align: center

   The **Visualize Timing** utility dialog.

* **Channel traces** -- Plots one complete sample period relative to ``T0``
  for each active synchronizer output (camera trigger pulses, diode pulses, or
  flashlamp/Q-switch pairs) plus the resulting exposure windows.
* **Used channels only / Full period** -- Filters out unassigned channels or
  zooms between the active pulse cluster and the full repetition period.
* **Interactive cursors** -- Drag or enter **Cursor A (us)** and
  **Cursor B (us)** to measure exact edge-to-edge or pulse-center separations
  ``Δ (B - A)``.

Use **Visualize Timing** as a virtual oscilloscope before energizing a laser
or sending timing to OpenSync. Because it renders the exact sequence generated
by OpenCapture's timing solver, you can visually verify flashlamp-to-Q-switch
lead times, confirm that illumination pulses land cleanly inside Frame A and
Frame B after accounting for each camera's bit-depth trigger delay, and check
that no channels overlap or violate pulse-width constraints.

Preferences
-----------

The **Preferences** menu controls offline viewer presentation and how the
acquisition controller reacts to hardware faults or aborted captures.

.. figure:: ../_static/opencapture_preferences.png
   :alt: Preferences menu dropdown showing Show frame filename, Autoscale images, Continue after frame count faults, Keep images from incomplete captures, and About OpenCapture.
   :class: opencapture-hero
   :width: 60%
   :align: center

   The **Preferences** menu dropdown.

* **Show frame filename** -- Overlays the active TIFF filename in the Image
  Viewer when browsing saved runs or calibration sets.
* **Autoscale images** -- Stretches display contrast in the browser preview
  without modifying any saved 8-bit or 16-bit TIFF pixel values. Useful when
  inspecting dim 10-bit or 12-bit particle images stored in 16-bit containers.
* **Continue after frame count faults** -- Sets ``on_overtrigger: continue``
  instead of the default ``stop``. When unchecked, an overtrigger or missing
  frame immediately aborts the synchronizer to protect data integrity; when
  checked, OpenCapture finishes the remaining triggers while still flagging
  the run as failed.
* **Keep images from incomplete captures** -- Sets
  ``keep_incomplete_capture: true``. When unchecked (default), frames buffered
  in RAM during an aborted or faulted run are discarded so incomplete data
  does not clutter the project; when checked, all captured frames are flushed
  to disk (using ``unpaired_XXXXXX.tif`` names when pairing cannot be proven).
* **About OpenCapture...** -- Displays installed version and license
  information.

Viewer preferences (**Show frame filename** and **Autoscale images**) affect
display only and never alter raw pixel data. Fault preferences are saved in
``project.json`` and copied into every run's frozen ``experiment.yaml`` so
post-processing records always reflect the exact policy active during the run.

Host files and locks
--------------------

Because both the browser server and CLI commands can target the same capture
host, OpenCapture serializes hardware and project mutations with explicit
lock files:

* ``~/.opencapture/projects/locks/registry.lock`` -- Guards updates to the
  registered project list.
* ``opencapture-acquisition.lock`` (in the OS temp directory, or set via
  ``OPENCAPTURE_HOST_LOCK``) -- Ensures only one discovery, calibration, or
  acquisition session accesses physical cameras and OpenSync at a time.
* ``opencapture-project-<hash>.lock`` -- Protects an active project directory
  against concurrent capture or deletion.
