:html_theme.sidebar_secondary.remove:

OpenCapture - Open Source PIV Image Acquisition Software
========================================================

OpenCapture coordinates camera exposures and illumination for particle image
velocimetry (PIV) and related laboratory imaging experiments. Through a local
browser workspace or a repeatable YAML command-line interface, you can inspect
focus, configure interframe timing, and acquire synchronized image sequences
from one or more cameras.

Each OpenCapture project keeps equipment assignments, acquisition settings,
calibration sets, and recorded TIFF datasets together. A shared library of
camera, synchronizer, and laser profiles lets laboratories reuse verified
hardware definitions across projects while reviewing saved images offline.

.. only:: html

   .. grid:: 1 1 2 2
      :gutter: 3
      :class-container: opencapture-tiles

      .. grid-item-card:: 🕮 User Guide
         :link: users_guide/index
         :link-type: doc

         Install OpenCapture, configure equipment profiles, and run PIV and
         calibration captures.

         +++
         Read the guide ->

      .. grid-item-card:: </> API Reference
         :link: api_reference/index
         :link-type: doc

         Look up CLI commands, Experiment YAML v2 fields, dataset schemas, and
         Python modules.

         +++
         Browse the reference ->

      .. grid-item-card:: [--✴] Examples (experiments)
         :link: examples/index
         :link-type: doc

         Try the bundled demo projects and explore laboratory acquisition
         examples.

         +++
         View the examples ->

      .. grid-item-card:: [PDF] Reference PDF
         :link: OpenCapture.pdf

         Open or download this complete reference documentation as a single
         table-of-contents PDF.

         +++
         Open reference PDF ->

OpenCapture at a glance
-----------------------

.. list-table::
   :widths: 35 65
   :header-rows: 0

   * - Acquisition modes
     - Single exposure, Double Exposure (A/B pairs), Autocorrelation, and
       multi-camera Calibration
   * - Operator interfaces
     - Local browser workspace (``opencapture serve``) and scriptable YAML CLI
       (``opencapture validate`` / ``opencapture run``)
   * - Default hardware
     - Basler USB3/GigE cameras (GenICam via Harvester 1.4.3 and 64-bit vendor
       GenTL producers) and the
       `OpenSync <https://github.com/ErichZimmer/OpenSync>`_ synchronizer
   * - Dataset output
     - Uncompressed 8-bit or 16-bit grayscale TIFFs, ``frames.csv`` index,
       frozen ``experiment.yaml``, and ``run.yaml`` report
   * - Extensibility
     - Shared camera/synchronizer/laser profiles, automatic
       ``GENICAM_GENTL64_PATH`` and managed CTI producer discovery, and
       pluggable Python hardware adapters

Both the browser workspace and the CLI execute captures through the same
Python acquisition controller. Every recorded run freezes its effective
equipment and timing configuration into ``experiment.yaml`` so acquisitions can
be validated, simulated, or replayed consistently on the capture host.

.. figure:: _static/opencapture_utilities_timing.png
   :alt: OpenCapture workspace showing the timing plot utility alongside the project tree, acquisition controls, and device summary.
   :class: opencapture-hero
   :width: 88%
   :align: center

   The OpenCapture browser workspace showing the top menu bar, project tree,
   assigned hardware, and the timing plot utility for camera exposure and laser
   pulse synchronization.

Acknowledgments
---------------

OpenCapture is part of the open-source `OpenPIV <https://github.com/OpenPIV>`_
laboratory instrumentation ecosystem alongside
`OpenSync <https://github.com/ErichZimmer/OpenSync>`_. Source code, issue
tracking, and release archives are hosted on the
`OpenCapture GitHub repository <https://github.com/ErichZimmer/opencapture>`_.

.. toctree::
   :hidden:
   :maxdepth: 2

   User Guide <users_guide/index>
   API Reference <api_reference/index>
   Examples (experiments) <examples/index>
