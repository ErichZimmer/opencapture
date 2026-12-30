Projects and workspace
======================

Start the workspace with ``opencapture`` (or ``opencapture serve --demo`` for
simulated hardware) and open ``http://127.0.0.1:5000`` in a browser. All
processing and hardware control run locally on the capture host; the browser
displays state and sends operator actions.

Workspace layout
----------------

When a project is open, the browser console has four regions:

* **Top menu bar and status badge** — Seven menus (**Projects**,
  **Acquisition**, **Devices**, **Profiles**, **Adapters**, **Utilities**, and
  **Preferences**) plus the current status indicator (for example, ``Ready``).
* **Project tree (upper left)** — Shows ``images/``, ``calibration/``,
  ``calibration_history/``, ``devices/`` (``cam0.json`` through ``cam7.json``
  and ``opensync.json``), ``project.json``, and ``notes.md``.
* **Assigned Devices (lower left)** — Displays each bound camera slot's model,
  transport, and ``Profile matched`` status, plus the assigned synchronizer's
  connection state.
* **Image Viewer (right)** — Renders saved TIFFs offline with optional display
  autoscaling, provides **Download original TIFF**, and shows capture progress
  during active runs.

Create a project
----------------

Create a separate project for each test campaign or flow condition so
calibration plates, camera crops, and image runs stay isolated.

.. figure:: ../_static/opencapture_project.png
   :alt: Projects menu dropdown showing Create Project, Load Project, Project Settings, and Remove Projects.
   :class: opencapture-hero
   :width: 55%
   :align: center

   The **Projects** menu.

1. Select **Projects → Create Project...**.

   .. figure:: ../_static/opencapture_project_create.png
      :alt: Create Project dialog Properties tab showing project name, parent folder, project type, image layout, time zone, experiment ID, and operator fields.
      :class: opencapture-hero
      :width: 72%
      :align: center

      The **Create Project** dialog (**Properties** tab).

2. Enter a **Project name**. This sets both the display title and folder name.

3. Confirm **Parent folder** (defaults to ``~/PIV Experiments``,
   ``--projects DIRECTORY``, or ``OPENCAPTURE_PROJECT_ROOT``), or click
   **Browse...** to choose another directory outside ``~/.opencapture/``.
   Check **Project path** to verify the resolved path.

4. Choose **Project type** (``Planar`` or ``Stereo``).

5. Choose **Image layout**:

   * ``Single folder`` writes every camera into ``images/`` inside each run
     (for example, ``cam0_img_000001_a.tif``).
   * ``Per camera`` writes separate ``images/camN/`` subdirectories per
     camera. Choose this for multi-camera stereo or multi-view workflows.

   .. note::

      **Image layout** cannot be changed after project creation. All runs
      inside a project share one directory layout.

6. Fill in **Time zone**, **Experiment ID**, and **Operator** as needed for
   traceability.

7. Switch to the **Notes** tab and record conditions that hardware cannot log
   automatically: tunnel velocity, seeding material, lens focal length and
   f-stop, optical filter, laser dial setting, or test-section geometry. Notes
   are stored in ``notes.md`` inside the project folder.

   .. figure:: ../_static/opencapture_project_notes.png
      :alt: Create Project dialog Notes tab showing the free-form experiment log editor.
      :class: opencapture-hero
      :width: 68%
      :align: center

      The **Create Project** dialog (**Notes** tab).

8. Click **Create** (or save) to initialize the folder and open it in the
   project tree.

Open or edit an existing project
--------------------------------

* To register and open an existing folder containing ``project.json``
  (``setupVersion: 2``)—such as an archived run or a copied demo project—select
  **Projects → Load Project...** and pick the directory.
* To update the name, type, time zone, experiment ID, operator, or notes of the
  active project, select **Projects → Project Settings...**. **Image layout**
  remains read-only.

Remove a project
----------------

.. figure:: ../_static/opencapture_project_remove.png
   :alt: Remove Projects dialog listing registered project names and directories with a Remove data checkbox.
   :class: opencapture-hero
   :width: 70%
   :align: center

   The **Remove Projects** dialog.

1. Select **Projects → Remove Projects...**.
2. Select one or more projects from the list.
3. Leave **Remove data** unchecked to unregister the project while keeping its
   folder and TIFFs on disk.

   .. warning::

      Checking **Remove data** permanently deletes the selected project folders
      and all recorded images from disk. Use it only for scratch or test
      projects. Deletion is blocked while a capture or calibration session is
      active on that project.

4. Confirm removal.

Inspect timing offline
----------------------

Select **Utilities → Visualize Timing** to inspect one sample period relative
to ``T0`` without sending anything to OpenSync.

.. figure:: ../_static/opencapture_utilities.png
   :alt: Utilities menu dropdown showing Visualize Timing.
   :class: opencapture-hero
   :width: 55%
   :align: center

   The **Utilities** menu.

.. figure:: ../_static/opencapture_utilities_timing.png
   :alt: Visualize Timing dialog showing synchronizer output waveforms and interactive A/B cursors.
   :class: opencapture-hero
   :width: 76%
   :align: center

   The **Visualize Timing** dialog.

* Toggle **Used channels only** to hide unassigned outputs.
* Toggle **Full period** to switch between the active pulse cluster and the full
  repetition period.
* Drag **Cursor A (µs)** and **Cursor B (µs)** (or type exact timestamps) to
  read the edge-to-edge or center-to-center interval ``Δ (B − A)``.

Configure preferences
---------------------

.. figure:: ../_static/opencapture_preferences.png
   :alt: Preferences menu dropdown showing viewer display toggles and fault-handling options.
   :class: opencapture-hero
   :width: 55%
   :align: center

   The **Preferences** menu.

**Viewer options (display only — never alter saved TIFF pixels):**

* **Show frame filename** — Overlays the active TIFF filename in the Image
  Viewer.
* **Autoscale images** — Stretches preview contrast for dim 10-bit or 12-bit
  images stored in 16-bit TIFF containers.

**Fault-handling options (saved to ``project.json`` and copied into each run's
``experiment.yaml``):**

* **Continue after frame count faults** — Sets ``on_overtrigger: continue``
  instead of ``stop``. When checked, OpenCapture finishes the remaining
  triggers after an overtrigger or missing frame while still marking the run
  ``failure``.
* **Keep images from incomplete captures** — Sets
  ``keep_incomplete_capture: true``. When checked, buffered frames from an
  aborted or faulted run are written to disk (unresolved frames use
  ``unpaired_XXXXXX.tif``) rather than discarded.

Choose **Preferences → About OpenCapture...** to view the installed version and
license.
