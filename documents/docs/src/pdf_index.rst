:orphan:

OpenCapture Documentation
=========================

OpenCapture coordinates camera exposures and illumination for particle image
velocimetry (PIV) and related laboratory imaging experiments. Through a local
browser workspace or a repeatable YAML command-line interface, operators can
inspect focus, configure interframe timing, and acquire synchronized image
sequences from one or more cameras.

Each OpenCapture project keeps equipment assignments, acquisition settings,
calibration sets, and recorded TIFF datasets together. A shared library of
camera, synchronizer, and laser profiles lets laboratories reuse verified
hardware definitions across projects while reviewing saved images offline.

.. list-table:: OpenCapture at a glance
   :widths: 32 68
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

.. figure:: _static/opencapture_utilities_timing.png
   :alt: OpenCapture workspace showing the timing plot utility alongside the project tree, acquisition controls, and device summary.
   :width: 88%
   :align: center

   The OpenCapture browser workspace showing the top menu bar, project tree,
   assigned hardware, and the timing plot utility for camera exposure and laser
   pulse synchronization.

.. toctree::
   :maxdepth: 3

   User Guide <users_guide/index>
   API Reference <api_reference/index>
   Examples (experiments) <examples/index>
