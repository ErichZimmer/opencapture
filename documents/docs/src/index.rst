:html_theme.sidebar_secondary.remove:

Welcome to OpenCapture!
=======================

OpenCapture is image acquisition software for particle image velocimetry (PIV)
and synchronized laboratory imaging. It coordinates camera exposures,
synchronizer timing, and illumination triggers. Captures can be run from a
local browser workspace or from the command line using YAML files. Every run
saves its full hardware and timing configuration alongside the images so
experiments can be reproduced and replicated.

.. only:: html

   .. grid:: 1 1 2 2
      :gutter: 3
      :class-container: opencapture-tiles

      .. grid-item-card:: User Guide
         :link: users_guide/index
         :link-type: doc

         Install OpenCapture, inspect a sample project, configure hardware, and
         acquire PIV and calibration image sets.

         +++
         Open the User Guide →

      .. grid-item-card:: API Reference
         :link: api_reference/index
         :link-type: doc

         Look up CLI commands, Experiment YAML v2 fields, TIFF dataset schemas,
         and Python module interfaces.

         +++
         Browse the API Reference →

      .. grid-item-card:: Examples
         :link: examples/index
         :link-type: doc

         Explore the bundled demo projects and sample experiment files.

         +++
         View examples →

      .. grid-item-card:: Reference PDF
         :link: OpenCapture.pdf

         Download the complete documentation as a single PDF manual with a
         table of contents.

         +++
         Open Reference PDF →

OpenCapture at a glance
-----------------------

.. list-table::
   :widths: 30 70
   :header-rows: 0

   * - Acquisition modes
     - Single exposure, Double Exposure (A/B pairs), Autocorrelation, and
       multi-camera calibration
   * - Interfaces
     - Local browser workspace (``opencapture serve``) and YAML CLI
       (``opencapture validate`` / ``opencapture run``)
   * - Shipped hardware support
     - Basler USB3/GigE cameras (GenICam via Harvester 1.4.3 and 64-bit vendor
       GenTL producers) and the
       `OpenSync <https://github.com/ErichZimmer/OpenSync>`_ synchronizer
   * - Output format
     - Uncompressed 8-bit or 16-bit grayscale TIFFs, ``frames.csv`` index,
       frozen ``experiment.yaml``, and ``run.yaml`` report
   * - Hardware extensibility
     - Declarative JSON profiles, ``GENICAM_GENTL64_PATH`` and managed CTI
       producer discovery, and pluggable Python adapters

.. image:: _static/opencapture_utilities_timing.png
   :alt: OpenCapture workspace showing the Visualize Timing dialog with flashlamp, Q-switch, and camera trigger waveforms and interactive A/B cursors.
   :class: opencapture-hero
   :width: 88%
   :align: center

Acknowledgments
---------------

OpenCapture is part of the `OpenPIV <https://github.com/OpenPIV>`_ suite
alongside `OpenSync <https://github.com/ErichZimmer/OpenSync>`_. Source code,
issue tracking, and releases are hosted on
`GitHub <https://github.com/ErichZimmer/opencapture>`_.

.. toctree::
   :hidden:
   :maxdepth: 2

   User Guide <users_guide/index>
   API Reference <api_reference/index>
   Examples <examples/index>
