Installation
============

OpenCapture requires Python 3.11 or newer and uses ``meson-python`` for
packaging. Prebuilt ``genicam`` binary wheels currently cover Python
3.11--3.14 on Windows, Linux, and macOS.

Installing from source or a wheel
---------------------------------

OpenCapture is not yet published on PyPI. Install directly from a local
checkout or build a wheel first:

.. code-block:: console

   pip install .

Or build and install a release wheel:

.. code-block:: console

   python -m build
   python -m pip install dist/opencapture-*.whl

For reproducible wheel timestamps during packaging, set
``SOURCE_DATE_EPOCH`` to a fixed Unix timestamp before running
``python -m build``.

Optional SHA-256 locked dependency install (``uv``)
---------------------------------------------------

For high-assurance or audited capture hosts, the repository ships an optional
``uv.lock`` file alongside a hash-pinned ``requirements.lock`` exported from
it (``uv export --locked --no-emit-project --no-dev -o requirements.lock``).
This enables a two-step install that verifies every third-party wheel's
SHA-256 digest without running third-party build scripts:

.. code-block:: console

   uv pip install --require-hashes --no-build -r requirements.lock
   uv pip install --no-deps --no-build dist/opencapture-*.whl
   uv pip check

When installing from a git checkout into a dedicated virtual environment,
you can lock dependencies directly from ``uv.lock``:

.. code-block:: console

   uv sync --locked --no-install-project --no-build
   uv pip install --no-deps .
   uv pip check

.. note::

   Use ``uv pip install`` (not ``uv pip sync``) when targeting a shared
   environment such as a Conda environment so unrelated packages are not
   removed.

Runtime dependencies
--------------------

The package installs the core capture-host dependencies automatically:

* ``Flask`` (local browser workspace server)
* ``filelock`` (host acquisition, project, and registry locks)
* ``imageio``, ``numpy``, and ``Pillow`` (lossless grayscale TIFF I/O)
* ``pyserial`` (OpenSync USB serial communication)
* ``ruamel.yaml`` (pure-Python Experiment YAML v2 parsing and export)
* ``harvesters==1.4.3`` and ``genicam`` (GenICam/GenTL camera acquisition)

GenTL producers and vendor camera drivers
-----------------------------------------

OpenCapture does not bundle vendor GenTL binaries in its wheel. For physical
camera acquisition, install a 64-bit vendor GenICam/GenTL SDK and transport
drivers (for example, Basler pylon for USB3 Vision or GigE Vision cameras).

At runtime, the default GenICam adapter discovers ``.cti`` producer binaries
from two sources:

1. Directories or ``.cti`` paths listed in the standard
   ``GENICAM_GENTL64_PATH`` environment variable (configured automatically by
   most vendor SDK installers).
2. Vendor bundles imported into OpenCapture's SHA-256-verified app-data state
   under ``~/.opencapture/adapters/cti/<vendor>/``.

To register a local or custom vendor producer bundle (including its ``.cti``
producer and any required sibling runtime libraries or licenses) and verify
discovery, run:

.. code-block:: console

   opencapture install-cti <vendor> path/to/producer.cti [sibling_libs ...]
   opencapture devices

.. note::

   On Windows and Linux, RAM-buffered captures check available host memory
   and enforce an 80% memory budget before recording. On macOS, automatic
   available-RAM inspection is unavailable, so monitor host memory usage
   manually on large runs.

Starting OpenCapture
--------------------

Launch the local browser workspace on ``http://127.0.0.1:5000``:

.. code-block:: console

   opencapture

To explore the workspace without physical cameras or an OpenSync device,
start in simulated demo mode:

.. code-block:: console

   opencapture serve --demo --port 5107

To verify the integrity of the local ``~/.opencapture`` app-data manifest:

.. code-block:: console

   opencapture serve --verify-state
