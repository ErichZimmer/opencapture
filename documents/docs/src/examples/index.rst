:html_theme.sidebar_secondary.remove:

Examples
========

OpenCapture includes two sample projects for immediate testing in simulated
demo mode.

Bundled sample projects
-----------------------

Both sample folders ship inside ``opencapture/samples/``:

.. list-table::
   :widths: 24 76
   :header-rows: 1

   * - Project
     - Contents
   * - ``jet-experiment``
     - Double-exposure (A/B) flashlamp PIV project (100 samples, 1 Hz, 500 µs
       interframe time, ``Single folder`` layout), synthetic jet image pair,
       dot-grid calibration frame, and matching ``experiment.yaml``.
   * - ``wake-experiment``
     - Single-exposure wake project (5 samples, 1 Hz, ``Single folder`` layout)
       with saved camera settings, synthetic wake image, and dot-grid
       calibration frame.

Print the path to the bundled samples in your active Python environment:

.. code-block:: console

   python -c "from pathlib import Path; import opencapture; print(Path(opencapture.__file__).parent / 'samples')"

Copy either folder into a writable directory outside ``~/.opencapture/``, start
``opencapture serve --demo``, and load the copy through **Projects → Load
Project...**. To validate or simulate ``jet-experiment/experiment.yaml`` from
the CLI:

.. code-block:: console

   opencapture validate path/to/jet-experiment/experiment.yaml --projects path/to/output
   opencapture run path/to/jet-experiment/experiment.yaml --simulate --projects path/to/output

Laboratory experiment gallery
-----------------------------

.. note::

   Published laboratory case studies are planned for this section.

.. only:: html

   .. grid:: 1 1 2 2
      :gutter: 3
      :class-container: opencapture-tiles experiment-tiles

      .. grid-item-card:: Experiment placeholder
         :img-top: ../_static/experiment-placeholder.svg
         :class-img-top: experiment-image

         Flow configuration, camera and laser hardware, and OpenCapture setup
         details will appear here.

         +++
         Coming soon

For a step-by-step simulated walkthrough, see :doc:`../users_guide/quickstart`.
