Dataset and Frame Index Format
==============================

Each recorded capture creates a uniquely named ``run_yymmdd_hhmmss/``
directory under the validated destination (appending ``_1``, ``_2``, ... on
same-second collisions) containing four components:

.. code-block:: text

   run_yymmdd_hhmmss/
     experiment.yaml
     run.yaml
     frames.csv
     images/

TIFF filename conventions
-------------------------

Uncompressed 8-bit (``uint8`` for ``Mono8``) or 16-bit (``uint16`` for
unpacked ``Mono10``, ``Mono12``, and ``Mono16``) grayscale TIFFs preserve
original sample values without software scaling or binning.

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

Each TIFF embeds JSON metadata in TIFF tag 270 (``ImageDescription``)
recording the frame identity, device frame ID, raw device timestamp ticks,
and requested pixel format.

``frames.csv`` schema
---------------------

``frames.csv`` is a UTF-8 CSV file with forward-slash relative paths and one
row per committed TIFF:

.. list-table::
   :widths: 28 72
   :header-rows: 1

   * - Column
     - Description
   * - ``path``
     - Relative path from the run directory to the TIFF file.
   * - ``camera_slot``
     - Assigned camera alias (``cam0``--``cam7``).
   * - ``acquisition_order``
     - One-based acquisition order within the camera stream.
   * - ``sample``
     - One-based sample index, or empty when unresolved.
   * - ``exposure_role``
     - Exposure role (``single_exposure``, ``autocorrelation``, ``A``,
       ``B``), or empty when unresolved.
   * - ``device_frame_id``
     - Camera-reported frame identifier, or empty when unavailable.
   * - ``device_timestamp_ticks``
     - Raw device timestamp ticks, or empty when unavailable.
   * - ``interframe_us``
     - Programmed interframe separation in microseconds (empty for
       ``single_exposure`` runs).

``experiment.yaml`` and ``run.yaml``
------------------------------------

* ``experiment.yaml`` stores the complete, frozen ``CapturePlan`` including
  resolved equipment profiles, programmed synchronizer sequence, camera
  serials, and expected frame counts. It can be replayed directly with
  ``opencapture run``.
* ``run.yaml`` (``schema_version: 1``) is created initially in the
  ``Preparing`` state and replaced atomically after device drain, TIFF flush,
  and cleanup complete. It records ``run_id``, ``capture_source``
  (``hardware``, ``simulated``, or ``unspecified``), ``state``, ``outcome``,
  UTC ``timestamps``, ``completed_samples`` and planned ``samples``,
  per-camera expected/received/saved/overtrigger counts,
  ``synchronizer_apply`` transcripts, ``camera_diagnostics``,
  ``terminal_confirmed``, ``stop_requested``, ``abort_source``, ``faults``,
  ``buffer_in_ram``, and ``discarded_frames``.
