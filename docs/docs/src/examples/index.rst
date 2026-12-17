:html_theme.sidebar_secondary.remove:

Examples (experiments)
======================

OpenCapture ships with two self-contained sample projects that you can open
immediately in simulated demo mode, and reserves the gallery below for
documented laboratory experiments.

Bundled sample projects
-----------------------

The installed ``opencapture`` package includes two ready-to-load project
folders under ``opencapture/samples/``:

* ``jet-experiment`` -- A double-exposure (A/B pair) flashlamp PIV project
  configured for 100 samples at 1 Hz with a 500 us interframe time,
  ``Single folder`` TIFF layout, synthetic A/B jet images, a calibration
  frame, and a matching ``experiment.yaml``.
* ``wake-experiment`` -- A single-camera single-exposure wake project
  (5 samples at 1 Hz, ``Single folder`` layout) with saved camera settings,
  a synthetic wake image, and a calibration frame.

Locate the bundled samples in your active Python environment:

.. code-block:: console

   python -c "from pathlib import Path; import opencapture; print(Path(opencapture.__file__).parent / 'samples')"

Copy either folder into a writable directory on the capture host, start
``opencapture serve --demo``, and open the copy using
**Projects -> Load Project...**. You can also validate or simulate
``jet-experiment/experiment.yaml`` directly from the CLI:

.. code-block:: console

   opencapture validate path/to/jet-experiment/experiment.yaml --projects path/to/output
   opencapture run path/to/jet-experiment/experiment.yaml --simulate --projects path/to/output

Laboratory experiment gallery
-----------------------------

.. note::

   **Placeholder:** published laboratory case studies will be added here.
   The card below reserves the gallery layout for future OpenCapture
   experiments.

.. only:: html

   .. grid:: 1 1 2 2
      :gutter: 3
      :class-container: opencapture-tiles experiment-tiles

      .. grid-item-card:: Experiment title -- placeholder
         :img-top: ../_static/experiment-placeholder.svg
         :class-img-top: experiment-image

         An experiment photograph and a brief summary of the flow measurement,
         camera and laser hardware, and OpenCapture configuration will be
         added here.

         +++
         Placeholder -- experiment details to come

For step-by-step workspace instructions, see the
:doc:`User Guide <../users_guide/index>`.
