Quick start
============

This walkthrough takes you through a complete simulated double-exposure PIV
capture using the bundled ``jet-experiment`` project. No physical camera or
laser is required.

Prerequisites
-------------

* OpenCapture installed (see :doc:`installation`).
* A writable folder outside ``~/.opencapture/`` for project copies and
  simulated output.

Locate the bundled sample projects
----------------------------------

Print the path to the sample projects installed with ``opencapture``:

.. code-block:: console

   python -c "from pathlib import Path; import opencapture; print(Path(opencapture.__file__).parent / 'samples')"

Copy ``jet-experiment`` into a writable directory such as
``~/PIV Experiments/jet-demo``. Do not edit the copy inside your Python
environment.

Option A: run from the browser workspace
----------------------------------------

1. Start OpenCapture in simulated mode:

   .. code-block:: console

      opencapture serve --demo --port 5107

   Open ``http://127.0.0.1:5107`` in a browser.

2. Select **Projects → Load Project...**, choose your copied
   ``jet-demo`` folder, and open it.

   **Verify:** ``jet-demo`` appears in the project tree, and **Assigned
   Devices** lists ``cam0`` (``a2A1920-160umBAS``) and the simulated
   ``OpenSync`` unit.

3. Select **Utilities → Visualize Timing**.

   **Verify:** The timing diagram displays ``Flashlamp 1``, ``Q-switch 1``,
   ``Flashlamp 2``, ``Q-switch 2``, and ``cam0 trigger`` with a 500 µs pulse
   separation. Close the dialog.

4. Select **Acquisition → PIV Images**.

5. Change **Pair count** from ``100`` to ``5`` for a fast test run. Keep
   **Acquisition Mode** set to ``Double Exposure``, **Free Run** at ``1`` Hz,
   **Start** set to ``Software``, and **Save TIFFs** checked.

6. Click **Send** to validate the timing plan against the simulated devices.

   **Verify:** The status panel displays the generated SCPI command transcript
   without errors.

7. Click **Start Capture**, review the pre-capture summary, and confirm.

   **Verify:** Progress advances to ``5/5`` samples and the run finalizes.

8. Expand ``images/`` in the project tree, open the newest
   ``run_yymmdd_hhmmss/`` folder, and click ``cam0_img_000001_a.tif``.

   **Verify:** The synthetic jet particle image loads in the Image Viewer.

Option B: run from the CLI
--------------------------

1. Validate ``experiment.yaml`` without creating any output files:

   .. code-block:: console

      opencapture validate path/to/jet-demo/experiment.yaml --projects path/to/output

   **Verify:** The command prints the resolved acquisition plan as JSON and
   exits with status ``0``.

2. Execute the plan against simulated devices:

   .. code-block:: console

      opencapture run path/to/jet-demo/experiment.yaml --simulate --projects path/to/output

   **Verify:** The terminal prints state transitions through
   ``Finalized success 100/100`` and reports the created
   ``run_yymmdd_hhmmss/`` directory.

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
