Command-line interface
======================

Run OpenCapture using the ``opencapture`` console script or
``python -m opencapture``. Running ``opencapture`` with no arguments is
equivalent to ``opencapture serve``.

Commands
--------

``opencapture serve``
^^^^^^^^^^^^^^^^^^^^^

Starts the local Flask workspace server on loopback ``127.0.0.1``.

.. code-block:: console

   opencapture serve [--projects DIRECTORY] [--demo] [--port PORT]
                     [--calibration-hardware WIRING.json |
                      --calibration-adapters MODULE:FACTORY |
                      --install-adapter ID FILE.py |
                      --verify-state]

.. list-table::
   :widths: 34 66
   :header-rows: 1

   * - Option
     - Description
   * - ``--projects DIRECTORY``
     - Capture-host parent directory for project folders. Overrides
       ``OPENCAPTURE_PROJECT_ROOT``.
   * - ``--demo``
     - Use deterministic simulated cameras and synchronizer fixtures.
   * - ``--port PORT``
     - Loopback HTTP port (default ``5000``).
   * - ``--calibration-hardware WIRING.json``
     - Override camera trigger wiring, logic level, pulse width, or qualified
       ``*TRG`` firmware builds for physical calibration.
   * - ``--calibration-adapters MODULE:FACTORY``
     - Callable factory returning camera and synchronizer adapter objects for
       calibration.
   * - ``--install-adapter ID FILE.py``
     - Validate and install a local Python adapter into
       ``~/.opencapture/adapters/``, update its SHA-256 manifest entry, and
       exit.
   * - ``--verify-state``
     - Verify all managed files in ``~/.opencapture/`` against the SHA-256
       manifest and exit.

``opencapture validate``
^^^^^^^^^^^^^^^^^^^^^^^^

Validates an Experiment YAML v2 file and prints the resolved acquisition plan
as JSON without creating output files or contacting hardware.

.. code-block:: console

   opencapture validate experiment.yaml --projects DIRECTORY

``opencapture run``
^^^^^^^^^^^^^^^^^^^

Validates an Experiment YAML v2 file and runs a finite capture on physical
hardware or simulated fixtures.

.. code-block:: console

   opencapture run experiment.yaml [--simulate] --projects DIRECTORY

* Pass ``--simulate`` to run against deterministic simulated devices and write
  a complete dataset.
* Press ``Ctrl+C`` to request a controlled stop and drain buffered frames.

``opencapture devices``
^^^^^^^^^^^^^^^^^^^^^^^

Runs discovery across registered camera and synchronizer adapters under the
host acquisition lock and prints JSON with ``devices``, ``cameraDevices``,
``producers``, and ``issues``. GenICam adapters search
``GENICAM_GENTL64_PATH`` and managed bundles installed via ``install-cti``.

.. code-block:: console

   opencapture devices

``opencapture install-cti``
^^^^^^^^^^^^^^^^^^^^^^^^^^^

Imports a vendor GenTL producer bundle (``.cti`` files, runtime libraries, and
licenses) into ``~/.opencapture/adapters/cti/<vendor>/`` and updates the
SHA-256 manifest.

.. code-block:: console

   opencapture install-cti VENDOR FILE [FILE ...]

Exit codes and environment variables
------------------------------------

.. list-table::
   :widths: 28 72
   :header-rows: 1

   * - Item
     - Meaning
   * - Exit code ``0``
     - Command succeeded. For ``run``, outcome is ``success`` and all eligible
       frames were saved.
   * - Exit code ``1``
     - Capture run aborted, failed, or was interrupted before completion.
   * - Exit code ``2``
     - Invalid CLI arguments, rejected experiment YAML, missing capture root,
       or busy host lock.
   * - ``OPENCAPTURE_PROJECT_ROOT``
     - Default capture root when ``--projects`` is omitted.
   * - ``OPENCAPTURE_PROFILE_ROOT``
     - Standalone profile directory outside ``~/.opencapture/`` used by
       ``opencapture serve``.
   * - ``OPENCAPTURE_HOST_LOCK``
     - Custom path for the shared host acquisition lock (defaults to
       ``opencapture-acquisition.lock`` in the OS temp directory).
   * - ``GENICAM_GENTL64_PATH``
     - 64-bit GenTL producer search path scanned by ``generic_genicam`` and
       ``basler`` in addition to managed ``install-cti`` bundles.

Python entry point
------------------

.. currentmodule:: opencapture.__main__

.. autofunction:: main
