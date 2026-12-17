# OpenCapture

OpenCapture is open-source laboratory acquisition software for Particle Image Velocimetry (PIV) and fluid velocimetry experiments. Part of the OpenPIV ecosystem, it coordinates hardware-triggered camera exposures, pulse synchronization, and laser illumination through a local browser workspace and a reproducible YAML command-line interface.

![OpenCapture Visualize Timing dialog showing synchronizer flashlamp, Q-switch, and camera trigger channels with interactive A and B cursors](./assets/opencapture-timing.png)

## Overview

OpenCapture provides a unified capture host for preparing, validating, and executing finite multi-camera image acquisitions. Experiments can be configured interactively in the browser workspace or executed reproducibly from versioned experiment YAML files; both entry points share the same Python acquisition service, validation rules, and dataset writer.

Each project stores equipment assignments, per-camera settings (`devices/<slot>.json`), calibration sets, and acquired image runs together, while a shared profile library enables reuse of camera, synchronizer, and laser definitions across projects. A built-in simulation mode (`--demo` / `--simulate`) allows full workflow testing without connected laboratory hardware.

## Capabilities

- **PIV acquisition modes:** Single exposure, double-exposure A/B image pairs, and single-exposure double-pulse autocorrelation.
- **Synchronized multi-camera control:** Coordinates one or more GenICam/GenTL cameras with hardware triggers, external trigger/gate inputs, and pulse timing visualization.
- **Calibration capture:** Collects synchronized multi-camera calibration groups with optional calibration-plate Z-position metadata and versioned history.
- **Pre-capture verification and buffering:** Displays a pre-capture summary (frame counts, timing, and estimated memory usage), buffers runs in RAM, and writes lossless uncompressed 8-bit (`Mono8`) and 16-bit (`Mono10`/`Mono12`/`Mono16`) grayscale TIFFs with frame indices (`frames.csv`) and run reports (`run.yaml`).
- **Offline inspection:** Browse saved project TIFFs when hardware is disconnected, with optional display contrast scaling (**Preferences → Autoscale images**) that leaves saved pixel data unchanged.

## Supported hardware

OpenCapture (`0.4.0`) includes bundled equipment profiles for the following laboratory hardware:

| Equipment | Bundled profiles |
| --- | --- |
| Cameras | Basler `acA2500-60um`, Basler `a2A1920-160umBAS` |
| Synchronizer | [OpenSync](https://github.com/ErichZimmer/OpenSync) |
| Lasers | `EverGreen 200` (flashlamp), `OpenLDS` (diode) |

Camera acquisition uses the GenICam/GenTL standard via Harvester 1.4.3, supporting additional USB3 Vision and GigE Vision cameras through vendor GenTL producers (`.cti`). Additional camera and synchronizer hardware can be integrated through custom Python adapters managed in the workspace (**Adapters → Manage Adapters…**).

## Installation

### Requirements

- Python `>= 3.11`
- A 64-bit vendor GenTL SDK (e.g., Basler pylon) for physical camera acquisition (not required for `--demo` / `--simulate` mode)

### Install from source

OpenCapture `0.4.0` is not yet published on PyPI. Install from a local checkout:

```sh
git clone https://github.com/ErichZimmer/opencapture.git
cd opencapture
pip install .
```

### Optional SHA-256 locked install (`uv`)

For audited capture hosts, install the SHA-256-verified dependency set from `requirements.lock` (exported from `uv.lock`) before installing OpenCapture with `--no-deps`:

```sh
uv pip install --require-hashes --no-build -r requirements.lock
uv pip install --no-deps .
uv pip check
```

### Camera GenTL runtime setup

OpenCapture discovers installed 64-bit vendor GenTL producers (`.cti`) automatically via the `GENICAM_GENTL64_PATH` environment variable set by standard vendor SDKs (such as Basler pylon). Install the vendor's transport drivers and runtime libraries for your operating system.

To register a local or custom vendor producer bundle into OpenCapture's managed state (`~/.opencapture/adapters/cti/<vendor>/`), run:

```sh
opencapture install-cti <vendor> path/to/producer.cti
```

*Platform note:* On macOS, automatic available-RAM capacity checks are not enforced during RAM-buffered captures; monitor host memory usage manually on large runs.

## Quick start

Launch the local browser workspace:

```sh
opencapture                 # hardware mode
opencapture serve --demo    # simulated equipment mode
```

Verify connected devices and run reproducible YAML captures from the CLI:

```sh
opencapture devices
opencapture validate experiment.yaml --projects /path/to/projects
opencapture run experiment.yaml --projects /path/to/projects
opencapture run experiment.yaml --simulate --projects /path/to/projects
```

To try a bundled sample project (`jet-experiment` or `wake-experiment`), locate `opencapture/samples/` in your Python environment, copy a sample folder to a writable directory, start `opencapture serve --demo`, and open it via **Projects → Load Project…**.

```sh
python -c "from pathlib import Path; import opencapture; print(Path(opencapture.__file__).parent / 'samples')"
```

## Documentation

Full documentation is hosted at [erichz.net/opencapture](https://erichz.net/opencapture/):

- [User Guide](https://erichz.net/opencapture/users_guide/index.html) — installation, workspace menus, profiles, adapters, and timing visualization
- [PIV Acquisition and Datasets](https://erichz.net/opencapture/users_guide/acquisition.html) — acquisition modes, run lifecycle, and RAM review
- [Calibration Images](https://erichz.net/opencapture/users_guide/calibration.html) — multi-camera calibration workflow, Z-position tagging, and history archiving
- [Bench Qualification](https://erichz.net/opencapture/users_guide/bench_qualification.html) — hardware verification procedures and evidence checklist
- [API Reference](https://erichz.net/opencapture/api_reference/index.html) — CLI commands, [Experiment YAML v2](https://erichz.net/opencapture/api_reference/experiment_yaml.html), [dataset format](https://erichz.net/opencapture/api_reference/dataset_format.html), and Python modules
- [Reference Manual (PDF)](https://erichz.net/opencapture/OpenCapture.pdf) — complete single-file PDF reference manual
- [OpenSync](https://github.com/ErichZimmer/OpenSync) — companion open-source PIV pulse synchronizer

## Development and testing

OpenCapture uses `meson-python` for packaging. From a development checkout:

```sh
python opencapture/assets.py   # verify vendored browser and starter asset SHA-256 manifests
pytest                         # run the test suite
python -m build                # build source distribution and wheel
```

## Contributing

Bug reports, hardware compatibility notes, and pull requests are welcome through the [GitHub issue tracker](https://github.com/ErichZimmer/opencapture/issues). When reporting hardware issues, include the camera model, GenTL producer/SDK version, synchronizer firmware version, and operating system.

## License and acknowledgments

OpenCapture is free software distributed under the terms of the GNU Affero General Public License v3.0 (AGPL-3.0). See [`LICENSE`](./LICENSE) for the full license text.

Developed as part of the open-source [OpenPIV](https://github.com/OpenPIV) ecosystem.
