Install OpenCapture
===================

OpenCapture runs on Python 3.11 or newer on Windows, Linux, and macOS. Prebuilt
``genicam`` wheels cover Python 3.11 through 3.14.

Install from PyPI
-----------------

Create and activate a virtual environment, then install ``opencapture``:

.. code-block:: console

   python -m pip install opencapture

Verify that the console script is on your ``PATH``:

.. code-block:: console

   opencapture --help

The output lists the ``serve``, ``validate``, ``run``, ``devices``, and
``install-cti`` subcommands.

Core packages installed automatically:

* ``Flask`` (local browser workspace server)
* ``filelock`` (host, project, and registry lock files)
* ``imageio``, ``numpy``, and ``Pillow`` (lossless grayscale TIFF I/O)
* ``pyserial`` (OpenSync USB serial communication)
* ``ruamel.yaml`` (Experiment YAML v2 parser and writer)
* ``harvesters==1.4.3`` and ``genicam`` (GenICam/GenTL camera transport)

Install with locked hashes (optional)
-------------------------------------

For audited laboratory hosts, install pinned third-party dependencies with
``uv`` before installing the OpenCapture wheel without build scripts:

.. code-block:: console

   uv pip install --require-hashes --no-build -r requirements.lock
   uv pip install --no-deps --no-build dist/opencapture-*.whl
   uv pip check

If you work from a source checkout inside a dedicated virtual environment, sync
from ``uv.lock`` instead:

.. code-block:: console

   uv sync --locked --no-install-project --no-build
   uv pip install --no-deps .
   uv pip check

.. note::

   In shared environments such as Conda, run ``uv pip install`` rather than
   ``uv pip sync`` so unrelated packages stay installed.

If you build a wheel from source and need reproducible timestamps, set
``SOURCE_DATE_EPOCH`` to a fixed Unix timestamp before running
``python -m build``.

Install vendor GenTL drivers
----------------------------

The OpenCapture wheel does not bundle vendor camera drivers. Before capturing
from physical cameras, install a 64-bit GenICam/GenTL SDK from your camera
manufacturer (for example, Basler pylon for USB3 Vision or GigE Vision).

At runtime, the GenICam and Basler adapters search two locations for ``.cti``
producer files:

1. Directories or ``.cti`` files listed in ``GENICAM_GENTL64_PATH``. Most
   vendor installers set this variable automatically.
2. Managed bundles stored under ``~/.opencapture/adapters/cti/<vendor>/``.

If your vendor SDK does not populate ``GENICAM_GENTL64_PATH``, or if you need
to pin a specific producer bundle, import the ``.cti`` file along with its
required runtime libraries and licenses:

.. code-block:: console

   opencapture install-cti <vendor> path/to/producer.cti [sibling_libs ...]

Verify that OpenCapture detects the producer and any attached hardware:

.. code-block:: console

   opencapture devices

Check the ``producers`` and ``issues`` fields in the JSON output.

Start OpenCapture
-----------------

Run OpenCapture without arguments to launch the browser workspace at
``http://127.0.0.1:5000``:

.. code-block:: console

   opencapture

Pass ``--demo`` to practice workflows with simulated cameras and a simulated
OpenSync synchronizer:

.. code-block:: console

   opencapture serve --demo --port 5107

Pass ``--verify-state`` to check every file under ``~/.opencapture/`` against
its SHA-256 manifest:

.. code-block:: console

   opencapture serve --verify-state

.. note::

   On Windows and Linux, OpenCapture inspects free host RAM before every
   RAM-buffered capture and rejects runs that exceed 80% of available memory.
   Automatic free-memory inspection is not available on macOS; monitor host
   memory usage manually during large captures.
