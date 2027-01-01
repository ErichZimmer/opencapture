Quick start
============

This walkthrough introduces the workspace, timing visualizer, and Experiment
YAML validation using the bundled ``jet-experiment`` sample project. No
physical camera or laser is required for offline inspection and validation.

Prerequisites
-------------

* OpenCapture installed (see :doc:`installation`).
* A writable folder outside ``~/.opencapture/`` for project copies.

Locate the bundled sample projects
----------------------------------

Print the path to the sample projects installed with ``opencapture``:

.. code-block:: console

   python -c "from pathlib import Path; import opencapture; print(Path(opencapture.__file__).parent / 'samples')"

Copy ``jet-experiment`` into a writable directory such as
``~/PIV Experiments/jet-demo``. Do not edit the copy inside your Python
environment.

Option A: inspect in the browser workspace
------------------------------------------

1. Start OpenCapture:

   .. code-block:: console

      opencapture serve --port 5107

   Open ``http://127.0.0.1:5107`` in a browser.

2. Select **Projects → Load Project...**, choose your copied
   ``jet-demo`` folder, and open it.

   **Verify:** ``jet-demo`` appears in the project tree, and **Assigned
   Devices** lists ``cam0`` (``a2A1920-160umBAS``) and the saved ``OpenSync``
   assignment.

3. Select **Utilities → Visualize Timing**.

   **Verify:** The timing diagram displays ``Flashlamp 1``, ``Q-switch 1``,
   ``Flashlamp 2``, ``Q-switch 2``, and ``cam0 trigger`` with a 500 µs pulse
   separation. Close the dialog.

4. Expand ``images/`` in the project tree and click one of the bundled sample
   TIFF files.

   **Verify:** The sample jet particle image loads in the Image Viewer.

Option B: validate from the CLI
-------------------------------

1. Validate ``experiment.yaml`` without creating any output files or contacting
   hardware:

   .. code-block:: console

      opencapture validate path/to/jet-demo/experiment.yaml --projects path/to/output

   **Verify:** The command prints the resolved acquisition plan as JSON and
   exits with status ``0``.

2. When connected to physical hardware configured in your own
   ``experiment.yaml``, run a capture directly with:

   .. code-block:: console

      opencapture run path/to/experiment.yaml --projects path/to/output

Inspect the output dataset
--------------------------

Every completed run writes four items inside ``run_yymmdd_hhmmss/``:

.. code-block:: text

   run_yymmdd_hhmmss/
     experiment.yaml
     run.yaml
     frames.csv
     images/

* Open ``run.yaml`` and confirm ``outcome: success`` and matching expected,
  received, and saved frame counts.
* Open ``frames.csv`` and confirm two rows per sample (exposure roles ``A`` and
  ``B``) with ``interframe_us`` set to ``500``.
* Review :doc:`../api_reference/dataset_format` for the full column and TIFF
  metadata definitions.

Next steps
----------

Read :doc:`concepts` to understand profiles, adapters, and pulse timing before
connecting physical hardware. When you are ready to test real cameras and an
OpenSync unit, follow :doc:`bench_qualification`.
