Workspace and Menus
===================

Running ``opencapture`` (or ``opencapture serve``) starts a local Flask server
and serves the browser workspace. All project persistence, device discovery,
timing validation, and hardware control execute locally on the capture host.

Workspace layout
----------------

On first launch, the workspace opens with **No project open** and initializes
``~/.opencapture/`` with its SHA-256 manifest, profile library, hardware
adapters, and project registry (``~/.opencapture/projects/locations.json``).

Once a project is open, the workspace is organized into four areas:

* **Top menu bar and status indicator** -- Provides seven menus
  (**Projects**, **Acquisition**, **Devices**, **Profiles**, **Adapters**,
  **Utilities**, and **Preferences**) alongside the live workspace status
  badge (for example, ``Ready`` or ``Acquisition settings saved``).
* **Project tree** (left) -- Displays the active project folder, including
  recorded runs under ``images/``, saved calibration sets under
  ``calibration/`` and ``calibration_history/``, per-device configuration
  files under ``devices/`` (``cam0.json``--``cam7.json`` and
  ``opensync.json``), ``project.json``, and ``notes.md``.
* **Assigned Devices** (lower left) -- Shows each bound camera slot (model,
  transport, and ``Profile matched`` status) and the assigned synchronizer
  connection state.
* **Image Viewer** (right) -- Previews selected project or calibration TIFFs
  offline, offers **Download original TIFF**, and hosts the live progress and
  review bar during capture runs.

Projects
--------

The **Projects** menu creates, opens, edits, and unregisters experiment
directories on the capture host.

.. figure:: ../_static/opencapture_project.png
   :alt: Projects menu dropdown showing Create Project, Load Project, Project Settings, and Remove Projects.
   :class: opencapture-hero
   :width: 60%
   :align: center

   The **Projects** menu dropdown.

``Create Project...``
^^^^^^^^^^^^^^^^^^^^^

Opens the **Create Project** dialog with **Properties** and **Notes** tabs:

* **Properties** -- Sets **Project name**, **Parent folder** (defaults to
  ``~/PIV Experiments``, ``--projects DIRECTORY``, or
  ``OPENCAPTURE_PROJECT_ROOT``, with **Browse...** to pick another directory),
  computed **Project path**, **Project type** (``Planar`` or ``Stereo``),
  **Image layout** (``Single folder`` or ``Per camera``, fixed at creation),
  **Time zone**, and optional **Experiment ID** and **Operator** fields.
* **Notes** -- Records free-form experiment notes saved with the project and
  accessible via ``notes.md`` in the project tree.

.. figure:: ../_static/opencapture_project_create.png
   :alt: Create Project dialog Properties tab showing project name, parent folder, project type, image layout, time zone, experiment ID, and operator fields.
   :class: opencapture-hero
   :width: 72%
   :align: center

   The **Create Project** dialog (**Properties** tab).

.. figure:: ../_static/opencapture_project_notes.png
   :alt: Create Project dialog Notes tab showing the project notes text editor.
   :class: opencapture-hero
   :width: 68%
   :align: center

   The **Create Project** dialog (**Notes** tab).

``Load Project...`` and ``Project Settings...``
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

* **Load Project...** -- Opens a host folder picker to register and open an
  existing directory containing ``project.json`` (``setupVersion: 2``).
* **Project Settings...** -- Reopens the **Properties** and **Notes** tabs for
  the active project so you can update its name, ``Planar``/``Stereo`` type,
  time zone, experiment ID, operator, or notes (the TIFF image layout chosen
  at creation remains fixed).

``Remove Projects...``
^^^^^^^^^^^^^^^^^^^^^^

Opens **Remove Projects**, listing every registered project name and directory
path. Unregistering projects removes them from
``~/.opencapture/projects/locations.json`` while leaving their files intact by
default; checking **Remove data** permanently deletes the selected project
folders from disk when no capture is active.

.. figure:: ../_static/opencapture_project_remove.png
   :alt: Remove Projects dialog listing registered project names and directories with a Remove data checkbox.
   :class: opencapture-hero
   :width: 70%
   :align: center

   The **Remove Projects** dialog.

Acquisition
-----------

The **Acquisition** menu launches the two capture workflows:

* **Acquisition -> PIV Images** -- Configures interframe separation, laser
  pulse energy or diode pulse duration, pair/sample count, **Free Run** or
  **Triggered** timing, warm-up triggers, and acquisition mode
  (``Single exposure``, ``Double Exposure``, or ``Autocorrelation``), with
  offline **Save**, idle synchronizer **Send**, and RAM-buffered **Start
  Capture**. See :doc:`acquisition` for the complete walkthrough.
* **Acquisition -> Calibration Images** -- Opens **Capture Calibration
  Images** for single-camera **Software Trigger** framing previews and
  synchronized multi-camera **Timed** or **On trigger** calibration groups
  with optional Z-position tagging and archived calibration history. See
  :doc:`calibration` for details.

Devices
-------

The **Devices** menu binds discovered hardware to the active project and
inspects adapter discovery results.

.. figure:: ../_static/opencapture_devices.png
   :alt: Devices menu dropdown showing Assign Cameras, Assign Synchronizers, and Discovery Details.
   :class: opencapture-hero
   :width: 60%
   :align: center

   The **Devices** menu dropdown.

``Assign Cameras...`` and ``devices/camN.json``
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

**Assign Cameras** scans active camera adapters (**Refresh**), displays each
detected camera's transport and GenTL producer (for example, ``USB3`` via
``ProducerU3V.cti``), model and serial number, **Camera profile** selector,
and **Project slot** (``cam0``--``cam7``). When saving a connected camera,
OpenCapture opens the camera to verify that its sensor dimensions match the
profile's ``resolutionX`` and ``resolutionY``, then marks ``Profile matched``
under **Assigned Devices**.

.. figure:: ../_static/opencapture_devices_cam.png
   :alt: Assign Cameras dialog showing a detected USB3 Basler acA2500-60um bound to profile acA2500-60um and slot cam0.
   :class: opencapture-hero
   :width: 72%
   :align: center

   The **Assign Cameras** dialog.

Once assigned, select ``devices/camN.json`` in the project tree to edit
per-camera output parameters offline without opening hardware:

* **Exposure (us)** -- Whole microseconds within the assigned profile bounds.
* **Bit Depth** -- Unpacked monochrome pixel format supported by the profile.
* **Gain (dB)** -- Manual gain within profile limits (auto-gain disabled where
  supported).
* **Sensor Binning** -- Optional 2x2 sensor sum (restored to 1x1 on cleanup).
* **Region of interest** -- Inclusive ``xStart``, ``yStart`` and exclusive
  ``xEnd``, ``yEnd`` crop in output pixels, or blank for full frame.

``Assign Synchronizers...`` and ``devices/opensync.json``
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

**Assign Synchronizer** manages synchronizer registration and channel routing:

* **Unregistered / Registered Devices** -- Associates a detected synchronizer
  (displaying its serial port and ``*IDN?`` identity string) with a
  **Device profile** via **Register**, or releases it with **Unregister**.
* **Laser profile** -- Selects the diode or flashlamp profile governing
  illumination pulse timing for the project.
* **Output assignments** -- Maps each hardware output channel to a role
  (``Flashlamp 1/2``, ``Q-switch 1/2``, ``Diode 1``, ``cam0``--``cam7``, or
  ``Unassigned``), logic **Output mode** (``LVTTL (3.3 V)`` or ``TTL (5 V)``),
  and per-channel external **Gated** enable, alongside trigger and gate input
  polarity and voltage thresholds saved with ``devices/opensync.json``.

.. figure:: ../_static/opencapture_devices_sync.png
   :alt: Assign Synchronizer dialog showing a registered OpenSync device on COM6, EverGreen 200 laser profile, and output channel assignments.
   :class: opencapture-hero
   :width: 75%
   :align: center

   The **Assign Synchronizer** dialog.

``Discovery Details...``
^^^^^^^^^^^^^^^^^^^^^^^^

Opens **Device Discovery**, listing the total number of detected cameras and
synchronizers, their reported names, serial numbers, and ports, every active
GenTL ``.cti`` producer path scanned on the host, and any adapter or producer
diagnostic messages, with a **Refresh** button to rescan under the host lock.

.. figure:: ../_static/opencapture_devices_discover.png
   :alt: Device Discovery dialog showing a detected Basler acA2500-60um camera, an OpenSync synchronizer on COM6, and active Basler GenTL producer paths.
   :class: opencapture-hero
   :width: 68%
   :align: center

   The **Device Discovery** dialog.

Profiles
--------

The **Profiles** menu edits the shared equipment library stored under
``~/.opencapture/profiles/`` (or a standalone directory specified by
``OPENCAPTURE_PROFILE_ROOT``).

.. figure:: ../_static/opencapture_profiles.png
   :alt: Profiles menu dropdown showing Camera Profiles, Synchronizer Profiles, and Laser Profiles.
   :class: opencapture-hero
   :width: 60%
   :align: center

   The **Profiles** menu dropdown.

``Camera Profiles...``
^^^^^^^^^^^^^^^^^^^^^^

Defines reusable camera capabilities offline: **Profile name**, camera
**Adapters** binding (such as ``GenICam``), **Resolution**
(``Resolution X (px)``, ``Resolution Y (px)``), **Supported bit depths**
(``Mono8`` required; optional ``Mono10`` and ``Mono12``), **2x2 Binning**
(``Sensor Binning``), **Gain** bounds (dB), **Trigger** input line, TTL width,
and delay, **Single shutter** exposure bounds, optional native **PIV shutter**
settings (fixed or adjustable ``Exposure 1``), and **Timing by bit depth**
(``Min interframe time (us)``, ``Max FPS · Single shutter``, and
``Max FPS · Double shutter``).

.. figure:: ../_static/opencapture_profiles_camera.png
   :alt: Camera Profiles dialog showing acA2500-60um resolution, supported bit depths, binning, gain, trigger, shutter, and timing by bit depth settings.
   :class: opencapture-hero
   :width: 76%
   :align: center

   The **Camera Profiles** editor.

``Synchronizer Profiles...``
^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Declares the synchronizer **Profile name**, **Adapters** driver (such as
``OpenSync``), **Output channels** count, **External trigger** and
**External gate** support, and inclusive **Trigger rate limits** (minimum and
maximum Hz for internal and external triggers).

.. figure:: ../_static/opencapture_profiles_sync.png
   :alt: Synchronizer Profiles dialog showing OpenSync with 8 output channels, external trigger and gate checkboxes, and trigger rate limits.
   :class: opencapture-hero
   :width: 72%
   :align: center

   The **Synchronizer Profiles** editor.

``Laser Profiles...``
^^^^^^^^^^^^^^^^^^^^^

Configures either **Flashlamp** or **Diode** illumination profiles:

* **Flashlamp** -- Sets **Pulse separation** bounds, per-cavity
  **Oscillator 1** and **Oscillator 2** timing (``Flashlamp TTL pulse width``,
  ``Q-switch TTL pulse width``, ``Q-switch to light delay``, and
  ``Lamp-to-Q-switch delay`` at full and low output), and **Repetition
  frequency** (``Minimum frequency`` and ``Fundamental frequency``).
* **Diode** -- Sets optional **Pulse separation** bounds, **Pulse duration**
  bounds, and **Repetition frequency** minimum and maximum limits.

.. figure:: ../_static/opencapture_profiles_laser_flashlamp.png
   :alt: Laser Profiles dialog in Flashlamp mode showing pulse separation, dual-oscillator flashlamp and Q-switch delays, and repetition frequency.
   :class: opencapture-hero
   :width: 72%
   :align: center

   The **Laser Profiles** editor (**Flashlamp** mode).

.. figure:: ../_static/opencapture_profiles_laser_diode.png
   :alt: Laser Profiles dialog in Diode mode showing pulse separation, pulse duration, and repetition frequency limits.
   :class: opencapture-hero
   :width: 72%
   :align: center

   The **Laser Profiles** editor (**Diode** mode).

Adapters
--------

The **Adapters** menu opens **Manage Adapters...** and also lists quick-access
shortcuts for each installed hardware adapter (``GenICam``, ``OpenSync``, and
any custom adapters).

.. figure:: ../_static/opencapture_adapters.png
   :alt: Adapters menu dropdown showing Manage Adapters along with shortcuts for GenICam and OpenSync.
   :class: opencapture-hero
   :width: 60%
   :align: center

   The **Adapters** menu dropdown.

In the **Adapters** dialog, you can inspect an adapter's **Installed path**
under ``~/.opencapture/adapters/``, rename it, click **New Adapter** to add a
custom ``CameraAdapter`` or ``SynchronizerAdapter`` module, or click
**Browse...** to validate, load, and hash-index a replacement ``.py`` file.

.. figure:: ../_static/opencapture_adapters_manage.png
   :alt: Adapters dialog showing installed GenICam and OpenSync adapters, installed path, and Python file browser.
   :class: opencapture-hero
   :width: 72%
   :align: center

   The **Adapters** management dialog.

Utilities
---------

The **Utilities** menu provides offline timing verification tools for the open
project.

.. figure:: ../_static/opencapture_utilities.png
   :alt: Utilities menu dropdown showing Visualize Timing.
   :class: opencapture-hero
   :width: 60%
   :align: center

   The **Utilities** menu dropdown.

**Utilities -> Visualize Timing** renders one active sequence relative to
``T0`` directly from saved project settings and assigned profiles without
contacting hardware. Toggle **Used channels only** or **Full period**, hover
any channel row to inspect pulse edges, and drag or enter **Cursor A (us)**
and **Cursor B (us)** to read out ``Δ (B - A)`` pulse separations.

.. figure:: ../_static/opencapture_utilities_timing.png
   :alt: Visualize Timing dialog showing synchronizer flashlamp, Q-switch, and camera trigger channels with interactive A/B cursors.
   :class: opencapture-hero
   :width: 76%
   :align: center

   The **Visualize Timing** utility dialog.

Preferences
-----------

The **Preferences** menu configures image-viewer display options and run fault
policies:

.. figure:: ../_static/opencapture_preferences.png
   :alt: Preferences menu dropdown showing Show frame filename, Autoscale images, Continue after frame count faults, Keep images from incomplete captures, and About OpenCapture.
   :class: opencapture-hero
   :width: 60%
   :align: center

   The **Preferences** menu dropdown.

* **Show frame filename** -- Overlays the active TIFF filename inside the
  Image Viewer.
* **Autoscale images** -- Stretches preview contrast for display without
  altering saved 8-bit or 16-bit TIFF pixel values.
* **Continue after frame count faults** -- Sets ``on_overtrigger: continue``
  instead of stopping immediately on an overtrigger or frame-count gap.
* **Keep images from incomplete captures** -- Sets
  ``keep_incomplete_capture: true`` so buffered frames from an aborted or
  faulted run are retained for review rather than discarded.
* **About OpenCapture...** -- Displays version and license details.

Host files and locks
--------------------

OpenCapture coordinates concurrent CLI and browser processes using explicit
lock files:

* ``~/.opencapture/projects/locks/registry.lock`` -- Guards project registry
  updates.
* ``opencapture-acquisition.lock`` (in the OS temp directory, or set via
  ``OPENCAPTURE_HOST_LOCK``) -- Serializes hardware discovery, acquisition,
  calibration, and project removal on the capture host.
* ``opencapture-project-<hash>.lock`` -- Protects active browser captures
  and project removal for a specific project directory.
