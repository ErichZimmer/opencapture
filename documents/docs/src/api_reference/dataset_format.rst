Dataset and frame index format
==============================

Each recorded capture creates ``run_yymmdd_hhmmss/`` under the validated
destination (appending ``_1``, ``_2``, and so on for same-second collisions):

.. code-block:: text

   run_yymmdd_hhmmss/
     experiment.yaml
     run.yaml
     frames.csv
     images/

TIFF filename conventions
-------------------------

Uncompressed 8-bit (``uint8`` for ``Mono8``) or 16-bit (``uint16`` for unpacked
``Mono10``, ``Mono12``, and ``Mono16``) grayscale TIFFs preserve raw sensor
values without scaling or software binning.

.. list-table::
   :widths: 30 35 35
   :header-rows: 1

   * - Exposure role
     - ``Per camera`` layout
     - ``Single folder`` layout
   * - ``single_exposure`` or ``autocorrelation``
     - ``images/cam2/frame_000003.tif``
     - ``images/cam2_frame_000003.tif``
   * - ``A`` (Double Exposure)
     - ``images/cam2/img_000003_a.tif``
     - ``images/cam2_img_000003_a.tif``
   * - ``B`` (Double Exposure)
     - ``images/cam2/img_000003_b.tif``
     - ``images/cam2_img_000003_b.tif``
   * - Unresolved role (order 5)
     - ``images/cam2/unpaired_000005.tif``
     - ``images/cam2_unpaired_000005.tif``

TIFF tag 270 (``ImageDescription``) embeds JSON metadata with frame identity,
device frame ID, raw device timestamp ticks, and requested pixel format.

``frames.csv`` schema
---------------------

UTF-8 CSV using forward-slash relative paths with one row per committed TIFF:

.. list-table::
   :widths: 28 72
   :header-rows: 1

   * - Column
     - Description
   * - ``path``
     - Path to the TIFF relative to the run directory.
   * - ``camera_slot``
     - Assigned camera alias (``cam0`` through ``cam7``).
   * - ``acquisition_order``
     - One-based acquisition order within the camera stream.
   * - ``sample``
     - One-based sample index, or empty if unresolved.
   * - ``exposure_role``
     - ``single_exposure``, ``autocorrelation``, ``A``, ``B``, or empty if
       unresolved.
   * - ``device_frame_id``
     - Camera-reported frame identifier, or empty if unavailable.
   * - ``device_timestamp_ticks``
     - Raw device timestamp ticks, or empty if unavailable.
   * - ``interframe_us``
     - Programmed interframe separation in µs (empty for ``single_exposure``).

``experiment.yaml`` and ``run.yaml``
------------------------------------

``experiment.yaml``
   Frozen ``CapturePlan`` containing resolved equipment profiles, synchronizer
   sequence, camera serials, and expected frame counts. Replay directly with
   ``opencapture run``.

``run.yaml`` (``schema_version: 1``)
   Written in ``Preparing`` state and atomically replaced after drain, TIFF
   flush, and cleanup complete. Records ``run_id``, ``capture_source``
   (``hardware``, ``simulated``, or ``unspecified``), ``state``, ``outcome``,
   UTC ``timestamps``, ``completed_samples``, planned ``samples``, per-camera
   expected/received/saved/overtrigger counts, ``synchronizer_apply``
   transcripts, ``camera_diagnostics``, ``terminal_confirmed``,
   ``stop_requested``, ``abort_source``, ``faults``, ``buffer_in_ram``, and
   ``discarded_frames``.
