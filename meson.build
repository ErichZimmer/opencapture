project('opencapture', version: files('opencapture/VERSION'), meson_version: '>=1.3')

python = import('python').find_installation(pure: true)
package_dir = python.get_install_dir() / 'opencapture'
checks = run_command(
  python, files('opencapture/assets.py'),
  check: false,
)
if checks.returncode() != 0
  error(checks.stderr().strip())
endif

python.install_sources(
  'opencapture/__init__.py',
  'opencapture/__main__.py',
  'opencapture/VERSION',
  'opencapture/acquisition/__init__.py',
  'opencapture/acquisition/_execution.py',
  'opencapture/acquisition/_storage.py',
  'opencapture/acquisition/_waveform.py',
  'opencapture/acquisition/_writer.py',
  'opencapture/acquisition/api.py',
  'opencapture/acquisition/buffer.py',
  'opencapture/acquisition/camera.py',
  'opencapture/acquisition/controller.py',
  'opencapture/acquisition/hardware.py',
  'opencapture/acquisition/sequence.py',
  'opencapture/acquisition/simulated.py',
  'opencapture/adapters/__init__.py',
  'opencapture/adapters/camera.py',
  'opencapture/adapters/cti.py',
  'opencapture/adapters/discovery.py',
  'opencapture/adapters/opensync.py',
  'opencapture/adapters/registry.py',
  'opencapture/adapters/synchronizer.py',
  'opencapture/app.py',
  'opencapture/assets.py',
  'opencapture/calibration/__init__.py',
  'opencapture/calibration/api.py',
  'opencapture/calibration/cameras.py',
  'opencapture/calibration/dataset.py',
  'opencapture/calibration/hardware.py',
  'opencapture/calibration/rig.py',
  'opencapture/calibration/service.py',
  'opencapture/calibration/synchronizer.py',
  'opencapture/dataset.py',
  'opencapture/experiment.py',
  'opencapture/host.py',
  'opencapture/preview.py',
  'opencapture/profiles/__init__.py',
  'opencapture/profiles/definitions.py',
  'opencapture/profiles/library.py',
  'opencapture/profiles/records.py',
  'opencapture/projects/__init__.py',
  'opencapture/projects/_records.py',
  'opencapture/projects/assignments.py',
  'opencapture/projects/folder_picker.py',
  'opencapture/projects/folders.py',
  'opencapture/projects/native_directory.py',
  'opencapture/projects/settings.py',
  'opencapture/projects/store.py',
  'opencapture/user_state.py',
  'opencapture/validation.py',
  preserve_path: true,
)

foreach directory : ['samples', 'static', 'templates']
  install_subdir('opencapture/' + directory, install_dir: package_dir)
endforeach

install_subdir(
  'opencapture/defaults',
  install_dir: package_dir,
  exclude_directories: ['adapters/__pycache__'],
)
