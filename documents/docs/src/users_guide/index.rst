User Guide
==========

OpenCapture is the open-source image acquisition software for particle image
velocimetry (PIV) in the OpenPIV suite. It coordinates camera exposures,
synchronizer timing, and laser illumination so a laboratory operator can
configure, verify, and record synchronized image sets from either a local
browser workspace or a repeatable YAML command-line workflow.

This guide follows the natural progression of a laboratory PIV experiment:
installing drivers and OpenCapture on the capture host, creating a project and
wiring devices, defining reusable equipment profiles and hardware adapters,
configuring PIV timing and acquisition runs, recording multi-camera
calibration targets, and qualifying physical hardware on the bench.

Core architecture
-----------------

Both the browser workspace and the CLI execute captures through a single
Python acquisition service:

* **Project workspace** -- Stores project metadata (``project.json``,
  ``setupVersion: 2``), project notes (``notes.md``), per-device settings
  (``devices/camN.json``, ``devices/opensync.json``), calibration sets, and
  recorded TIFF runs inside self-contained project folders.
* **Shared equipment library** -- Stores reusable camera, synchronizer, and
  laser profiles under ``~/.opencapture/profiles/`` alongside pluggable
  Python adapters (``~/.opencapture/adapters/``) and optional managed GenTL
  CTI bundles verified against a SHA-256 manifest.
* **Acquisition controller** -- Coordinates host locking, device arming,
  synchronizer programming, RAM-buffered image collection, fault detection,
  and automatic lossless TIFF and CSV dataset writing.
* **Simulation mode** -- Lets you validate plans, practice workflows, and
  generate complete datasets using deterministic fixture devices without
  connected hardware.

Supported hardware out of the box
---------------------------------

.. list-table::
   :widths: 28 72
   :header-rows: 1

   * - Equipment
     - Default models and notes
   * - Cameras
     - Basler ``acA2500-60um`` (PIV sequencer), Basler ``a2A1920-160umPRO``
       (PIV sequencer), and Basler ``a2A1920-160umBAS`` (single-shutter
       double pulse) via GenICam (Harvester 1.4.3 with 64-bit vendor GenTL
       producers)
   * - Synchronizer
     - OpenSync (8 independent outputs, external trigger and gate inputs,
       SCPI over USB serial)
   * - Lasers
     - OpenLDS (diode) and EverGreen 200 (flashlamp); configured through
       laser profiles and driven by synchronizer outputs

Guide contents
--------------

.. toctree::
   :maxdepth: 2

   installation
   workspace
   profiles_and_adapters
   acquisition
   calibration
   bench_qualification
