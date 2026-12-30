User guide
==========

This guide covers installing OpenCapture, running a simulated capture,
understanding how timing and profiles work, operating cameras and lasers on a
laboratory bench, and diagnosing common faults.

.. warning::

   PIV systems typically use Class 3B or Class 4 pulsed lasers. Follow your
   facility laser safety plan, wear rated eye protection for the active
   wavelength, and verify beam containment and interlocks before energizing a
   laser or sending live triggers from OpenCapture.

How to read this guide
----------------------

.. list-table::
   :widths: 26 74
   :header-rows: 1

   * - Section
     - Purpose
   * - :doc:`installation`
     - Install OpenCapture, configure 64-bit GenTL drivers, and start the
       capture host.
   * - :doc:`quickstart`
     - Run an end-to-end simulated capture with the bundled ``jet-experiment``
       project.
   * - :doc:`concepts`
     - Read the core model: workspace vs. hardware, profiles vs. adapters,
       acquisition modes, end-anchored pulse math, and RAM buffering.
   * - :doc:`workspace`
     - Create, open, edit, and remove projects, and set viewer and fault
       preferences.
   * - :doc:`profiles_and_adapters`
     - Configure camera, synchronizer, and laser profiles; assign hardware;
       wire output channels; and install adapters.
   * - :doc:`acquisition`
     - Step-by-step procedure to verify timing and run a synchronized PIV
       capture.
   * - :doc:`calibration`
     - Focus lenses and capture single- or multi-camera calibration sets with
       optional Z-position tags.
   * - :doc:`bench_qualification`
     - Qualify physical cameras, OpenSync firmware, and wiring before a
       measurement campaign.
   * - :doc:`troubleshooting`
     - Resolve discovery, timing, memory, lock, and capture-fault issues.
   * - :doc:`glossary`
     - Definitions of PIV and OpenCapture terms.

Shipped hardware support
------------------------

OpenCapture includes starter profiles and adapters for these devices:

.. list-table::
   :widths: 22 78
   :header-rows: 1

   * - Category
     - Included profiles and drivers
   * - Cameras
     - Basler ``acA2500-60um`` (PIV sequencer), ``a2A1920-160umPRO`` (PIV
       sequencer), and ``a2A1920-160umBAS`` (single-shutter double pulse) via
       GenICam (Harvester 1.4.3 and 64-bit vendor GenTL producers).
   * - Synchronizer
     - OpenSync (8 independent outputs, external trigger and gate inputs, SCPI
       over USB serial).
   * - Lasers
     - EverGreen 200 (dual-cavity flashlamp Nd:YAG) and OpenLDS (pulsed diode);
       driven through synchronizer outputs.

If you need to write a custom Python hardware adapter, see
:doc:`../modules/adapters`. For Experiment YAML v2 keys, CLI flags, and TIFF
output schemas, see the :doc:`../api_reference/index`.

.. toctree::
   :maxdepth: 2

   installation
   quickstart
   concepts
   workspace
   profiles_and_adapters
   acquisition
   calibration
   bench_qualification
   troubleshooting
   glossary
