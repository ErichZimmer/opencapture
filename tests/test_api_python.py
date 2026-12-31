import csv
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import FrozenInstanceError
from pathlib import Path

import numpy as np
from PIL import Image
from ruamel.yaml import YAML

from opencapture.__main__ import main
from opencapture.acquisition import (
    AcquisitionController,
    CameraCounts,
    Frame,
    RunSnapshot,
)
from opencapture.acquisition.buffer import CaptureBuffer, MIB
from opencapture.adapters import (
    CameraAdapter,
    StreamEvent,
    SynchronizerAdapter,
    SynchronizerCapabilities,
)
from opencapture.adapters.registry import (
    AdapterRegistry,
    selected_camera,
    selected_synchronizer,
)
from opencapture.adapters.synchronizer import SynchronizerOpenError
from opencapture.assets import verify_hashes, verify_starter, verify_vendor
from opencapture.dataset import RunDataset, read_frame
from opencapture.experiment import (
    CapturePlan,
    EXPERIMENT_SCHEMA_VERSION,
    load_experiment,
    load_project_plan,
    resolve_experiment,
)
from opencapture.profiles.library import ProfileLibrary
from opencapture.user_state import STARTER, UserState
from opencapture.validation import ProjectError
from tests.fakes import FakeDevices


PACKAGE_DIR = STARTER.parent
JET_SAMPLE_DIR = PACKAGE_DIR / 'samples' / 'jet-experiment'
JET_SAMPLE_YAML = JET_SAMPLE_DIR / 'experiment.yaml'
VENDOR_DIR = PACKAGE_DIR / 'static' / 'vendor'

EXPECTED_INDEX_COLUMNS = [
    'path',
    'camera_slot',
    'acquisition_order',
    'sample',
    'exposure_role',
    'device_frame_id',
    'device_timestamp_ticks',
    'interframe_us',
]


def _load_yaml(text: str):
    return YAML(typ='safe', pure=True).load(text)


def _dump_yaml(document) -> str:
    dumper = YAML(typ='safe', pure=True)
    dumper.default_flow_style = False
    dumper.sort_base_mapping_type_on_output = False
    dumper.allow_unicode = True

    buffer = io.StringIO()
    dumper.dump(document, buffer)
    return buffer.getvalue()


def _base_experiment_document():
    return _load_yaml(JET_SAMPLE_YAML.read_text(encoding='utf-8'))


def _second_camera_entry(base_camera):
    profile = {
        **base_camera['profile'],
        'id': 'camera-mono12-matched',
        'name': 'Matched Mono12 Camera',
        'timingByDepth': {
            'Mono8': {
                'triggerDelayUs': 18,
                'minInterframeUs': 65,
                'maxFrameRateHz': 160,
            },
            'Mono12': {
                'triggerDelayUs': 18,
                'minInterframeUs': 65,
                'maxFrameRateHz': 80,
            },
        },
    }
    return {
        **base_camera,
        'alias': 'cam1',
        'serial': '40192002',
        'device_id': (
            'gentl-cti:demo:fixture.cti:USB3:40192002:Basler:40192002'
        ),
        'profile': profile,
        'pixel_format': 'Mono12',
    }


def _make_dir_link(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        if os.name != 'nt':
            raise
        # Windows without Developer Mode still allows unprivileged junctions.
        subprocess.run(
            ['cmd', '/c', 'mklink', '/J', str(link), str(target)],
            check=True,
            capture_output=True,
        )


def _remove_dir_link(link: Path) -> None:
    if link.is_symlink():
        link.unlink()
    elif link.exists():
        link.rmdir()


def _read_csv_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open('r', encoding='utf-8', newline='') as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or ()), list(reader)


def _read_tiff_metadata(path: Path) -> dict:
    with Image.open(path) as image:
        return json.loads(image.tag_v2[270])


def _wait_until_frames_received(
    controller: AcquisitionController,
    snapshot: RunSnapshot,
    minimum: int = 1,
    timeout: float = 5.0,
) -> RunSnapshot:
    deadline = time.monotonic() + timeout
    while snapshot.state != 'Finalized':
        received = sum(camera.received for camera in snapshot.cameras)
        if received >= minimum:
            return snapshot
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        snapshot = controller.wait_for_change(
            snapshot,
            timeout=min(0.1, remaining),
        )
    return snapshot


class _IsolatedEnvTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name).resolve()
        self.dest = self.tmp / 'projects'
        self.dest.mkdir()
        self.roots = {'projects': self.dest}
        self._saved_env = {
            key: os.environ.get(key)
            for key in ('OPENCAPTURE_HOST_LOCK', 'OPENCAPTURE_PROFILE_ROOT')
        }
        os.environ['OPENCAPTURE_HOST_LOCK'] = str(self.tmp / 'host.lock')
        os.environ['OPENCAPTURE_PROFILE_ROOT'] = str(
            self.tmp / 'isolated-profiles'
        )

    def tearDown(self) -> None:
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmpdir.cleanup()


class TestExperimentPlanningAPI(_IsolatedEnvTestCase):
    def test_load_experiment_immutable_plan_and_yaml_round_trip(self) -> None:
        plan = load_experiment(JET_SAMPLE_YAML, self.roots)

        self.assertIsInstance(plan, CapturePlan)
        with self.assertRaises(FrozenInstanceError):
            plan.snapshot = '{}'

        first = plan.as_dict()
        first['name'] = 'Mutated'
        first['cameras'][0]['alias'] = 'cam7'
        first['sequence']['frame_roles'].append('EXTRA')

        second = plan.as_dict()
        self.assertEqual(second['name'], 'Jet experiment')
        self.assertEqual(second['cameras'][0]['alias'], 'cam0')
        self.assertEqual(second['sequence']['frame_roles'], ['A', 'B'])

        saved_yaml = self.tmp / 'resolved_experiment.yaml'
        saved_yaml.write_bytes(_dump_yaml(second).encode('utf-8'))
        reloaded = load_experiment(saved_yaml, self.roots)
        self.assertEqual(reloaded, plan)
        self.assertEqual(reloaded.as_dict(), second)

        dataset = RunDataset(plan, self.roots, initialize_images=False)
        dataset.write_yaml('experiment.yaml', second)
        reloaded_from_run = load_experiment(
            dataset.folder / 'experiment.yaml',
            self.roots,
        )
        self.assertEqual(reloaded_from_run, plan)

    def test_load_project_plan_from_saved_workspace(self) -> None:
        project_dir = self.tmp / 'jet-workspace'
        shutil.copytree(JET_SAMPLE_DIR, project_dir)
        destination = {'root': 'projects', 'folder': ''}

        plan = load_project_plan(project_dir, self.roots, destination)
        data = plan.as_dict()

        self.assertIsInstance(plan, CapturePlan)
        self.assertEqual(data['schema_version'], EXPERIMENT_SCHEMA_VERSION)
        self.assertEqual(data['name'], 'Jet experiment')
        self.assertEqual(data['capture']['mode'], 'double_exposure_ab')
        self.assertEqual(data['sequence']['frame_roles'], ['A', 'B'])
        self.assertEqual(data['cameras'][0]['expected_frames'], 200)

        physical = load_project_plan(
            project_dir,
            self.roots,
            destination,
            start='physical',
            on_overtrigger='continue',
        ).as_dict()
        self.assertEqual(physical['capture']['start'], 'physical')
        self.assertEqual(physical['capture']['on_overtrigger'], 'continue')

    def test_all_three_modes_and_both_timing_sources(self) -> None:
        modes = (
            ('single_exposure', ['single_exposure'], 4, 1, 1, None),
            ('double_exposure_ab', ['A', 'B'], 8, 2, 2, 500),
            ('autocorrelation', ['autocorrelation'], 4, 1, 2, 60),
        )

        for mode, roles, expected_frames, cam_edges, pulses, dt in modes:
            for timing in ('free_run', 'hardware'):
                with self.subTest(mode=mode, timing=timing):
                    doc = _base_experiment_document()
                    doc['capture']['mode'] = mode
                    doc['capture']['samples'] = 4
                    doc['capture']['timing'] = timing
                    doc['capture']['interframe_us'] = dt

                    if timing == 'free_run':
                        doc['capture']['repetition_frequency_hz'] = 10
                        doc['capture']['trigger_delay_us'] = None
                        doc['capture']['trigger_skips'] = None
                        doc['synchronizer']['trigger'] = ['disabled']
                    else:
                        doc['capture']['repetition_frequency_hz'] = None
                        doc['capture']['trigger_delay_us'] = 500
                        doc['capture']['trigger_skips'] = 1
                        doc['synchronizer']['trigger'] = ['rising']

                    plan = resolve_experiment(doc, self.roots).as_dict()
                    events = plan['sequence']['events_per_sample']
                    emitted_cam = sum(
                        1 for event in events if event['camera_outputs']
                    )
                    emitted_light = sum(
                        1
                        for event in events
                        if event['illumination_output'] is not None
                    )

                    self.assertEqual(plan['sequence']['frame_roles'], roles)
                    self.assertEqual(
                        plan['cameras'][0]['expected_frames'],
                        expected_frames,
                    )
                    self.assertEqual(emitted_cam, cam_edges)
                    self.assertEqual(emitted_light, pulses)
                    self.assertEqual(plan['capture']['timing'], timing)
                    self.assertIn('clock_params', plan['sequence'])
                    self.assertIn('pulse_params', plan['sequence'])

    def test_free_run_disables_trigger_and_hardware_floors_period(
        self,
    ) -> None:
        free_doc = _base_experiment_document()
        free_doc['capture']['timing'] = 'free_run'
        free_doc['capture']['repetition_frequency_hz'] = 10
        free_doc['synchronizer']['trigger'] = ['rising']
        free_plan = resolve_experiment(free_doc, self.roots).as_dict()
        self.assertEqual(free_plan['synchronizer']['trigger'], ['disabled'])
        self.assertEqual(
            free_plan['sequence']['clock_params']['trigger_mode'],
            'DIS',
        )

        hw_doc = _base_experiment_document()
        hw_doc['capture']['timing'] = 'hardware'
        hw_doc['capture']['repetition_frequency_hz'] = None
        hw_doc['capture']['trigger_delay_us'] = 500
        hw_doc['capture']['trigger_skips'] = 0
        hw_doc['synchronizer']['trigger'] = ['rising']
        # Jet sample uses a 15 Hz flashlamp YAG (< 80 Hz camera) -> 15 Hz.
        hw_plan = resolve_experiment(hw_doc, self.roots).as_dict()
        self.assertAlmostEqual(
            hw_plan['sequence']['clock_params']['period'],
            66_667 / 1_000_000,
            places=6,
        )

        # Raise YAG fundamental above camera (80 Hz) -> camera 80 Hz wins.
        hw_doc['synchronizer']['laser_profile']['fundamentalFrequencyHz'] = 200
        cam_plan = resolve_experiment(hw_doc, self.roots).as_dict()
        self.assertAlmostEqual(
            cam_plan['sequence']['clock_params']['period'],
            12_500 / 1_000_000,
            places=6,
        )

        hw_doc['cameras'][0]['roi'] = {
            'xStart': 0,
            'yStart': 0,
            'xEnd': 256,
            'yEnd': 256,
        }
        hw_doc['synchronizer']['laser_profile']['fundamentalFrequencyHz'] = (
            None
        )
        cropped_plan = resolve_experiment(hw_doc, self.roots).as_dict()
        self.assertLess(
            cropped_plan['sequence']['clock_params']['period'],
            0.01,
        )

    def test_double_exposure_end_anchored_pulse_placement(self) -> None:
        doc = _base_experiment_document()
        cam = doc['cameras'][0]
        cam['exposure_us'] = 200
        cam['profile']['pivShutter'] = True
        cam['profile']['fixedExposures'] = False
        cam['profile']['pivExposure'] = {
            'minExposureUs': 50,
            'maxExposureUs': 1000,
            'defaultExposureUs': 200,
        }
        cam['profile']['timingByDepth'] = {
            'Mono8': {
                'triggerDelayUs': 18,
                'minInterframeUs': 90,
                'maxFrameRateHz': 60,
                'maxPivRateHz': 30,
            },
            'Mono12': {
                'triggerDelayUs': 25,
                'minInterframeUs': 130,
                'maxFrameRateHz': 30,
                'maxPivRateHz': 15,
            },
        }
        doc['synchronizer']['laser_profile'] = {
            'id': 'test-diode',
            'name': 'Test Diode',
            'kind': 'diode',
            'minSeparationUs': 10,
            'maxSeparationUs': None,
            'minDurationUs': 1,
            'maxDurationUs': 500,
            'minFrequencyHz': 1,
            'maxFrequencyHz': 30,
        }
        doc['synchronizer']['outputs'] = [
            'diode-1',
            'camera-0',
            'unassigned',
            'unassigned',
            'unassigned',
            'unassigned',
            'unassigned',
            'unassigned',
        ]
        doc['capture']['diode_pulse_duration_us'] = 100
        doc['capture'].pop('pulse_energy_percent', None)

        for spacing in (190, 500):
            with self.subTest(interframe_us=spacing):
                case = json.loads(json.dumps(doc))
                case['capture']['interframe_us'] = spacing
                plan = resolve_experiment(case, self.roots).as_dict()
                events = plan['sequence']['events_per_sample']
                cam_events = [e for e in events if e['camera_outputs']]
                light_events = [
                    e for e in events if e['illumination_output'] is not None
                ]

                self.assertEqual(len(cam_events), 1)
                self.assertEqual(cam_events[0]['offset_us'], 0)
                self.assertEqual(len(light_events), 2)
                # Frame 1 closes at delay(18) + exp1(200) = 218; width = 100.
                self.assertEqual(light_events[0]['offset_us'], 118)
                self.assertEqual(light_events[1]['offset_us'], 118 + spacing)

        # Switching to Mono12 uses Mono12 triggerDelayUs (25 -> 125 start).
        mono12_case = json.loads(json.dumps(doc))
        mono12_case['cameras'][0]['pixel_format'] = 'Mono12'
        mono12_case['capture']['interframe_us'] = 250
        mono12_plan = resolve_experiment(mono12_case, self.roots).as_dict()
        mono12_lights = [
            e
            for e in mono12_plan['sequence']['events_per_sample']
            if e['illumination_output'] is not None
        ]
        self.assertEqual(mono12_lights[0]['offset_us'], 125)
        self.assertEqual(mono12_lights[1]['offset_us'], 375)

        # Clipping before Frame 2 opens (180 < 90 + 100) must fail.
        too_short = json.loads(json.dumps(doc))
        too_short['capture']['interframe_us'] = 180
        with self.assertRaises(ProjectError):
            resolve_experiment(too_short, self.roots)

        # Pulse wider than Frame 1 exposure (250 > 200) must fail.
        too_wide = json.loads(json.dumps(doc))
        too_wide['capture']['diode_pulse_duration_us'] = 250
        too_wide['capture']['interframe_us'] = 400
        with self.assertRaises(ProjectError):
            resolve_experiment(too_wide, self.roots)

    def test_reject_duplicate_camera_aliases_and_serials(self) -> None:
        doc = _base_experiment_document()
        cam0 = doc['cameras'][0]
        doc['cameras'].append({**cam0, 'serial': '40192002', 'device_id': (
            'gentl-cti:demo:fixture.cti:USB3:40192002:Basler:40192002'
        )})
        with self.assertRaises(ProjectError):
            resolve_experiment(doc, self.roots)

        doc = _base_experiment_document()
        doc['synchronizer']['outputs'][5] = 'camera-1'
        cam0 = {**doc['cameras'][0]}
        cam0.pop('device_id', None)
        cam1 = {**cam0, 'alias': 'cam1'}
        doc['cameras'] = [cam0, cam1]
        with self.assertRaises(ProjectError):
            resolve_experiment(doc, self.roots)

        doc = _base_experiment_document()
        doc['synchronizer']['outputs'][5] = 'camera-1'
        doc['cameras'].append({**doc['cameras'][0], 'alias': 'cam1'})
        with self.assertRaises(ProjectError):
            resolve_experiment(doc, self.roots)

    def test_reject_out_of_range_exposure_gain_roi_and_ab_spacing(
        self,
    ) -> None:
        bad_cases = [
            ('exposure_low', lambda d: d['cameras'][0].update(exposure_us=50)),
            (
                'exposure_high',
                lambda d: d['cameras'][0].update(exposure_us=2_000_000),
            ),
            ('gain_high', lambda d: d['cameras'][0].update(gain_db=60)),
            ('gain_negative', lambda d: d['cameras'][0].update(gain_db=-1)),
            (
                'roi_inverted',
                lambda d: d['cameras'][0].update(
                    roi={'xStart': 10, 'yStart': 0, 'xEnd': 10, 'yEnd': 20}
                ),
            ),
            (
                'roi_negative',
                lambda d: d['cameras'][0].update(
                    roi={'xStart': -1, 'yStart': 0, 'xEnd': 10, 'yEnd': 10}
                ),
            ),
            (
                'ab_spacing_too_short',
                lambda d: d['capture'].update(interframe_us=20),
            ),
            (
                'ab_spacing_too_wide',
                lambda d: d['capture'].update(interframe_us=7000),
            ),
        ]

        for label, mutate in bad_cases:
            with self.subTest(case=label):
                doc = _base_experiment_document()
                mutate(doc)
                with self.assertRaises(ProjectError):
                    resolve_experiment(doc, self.roots)

    def test_reject_destination_traversal_and_link_escape(self) -> None:
        for bad_dest in (
            {'root': 'projects', 'folder': '../outside'},
            {'root': 'projects', 'folder': '/abs/path'},
            {'root': 'untrusted', 'folder': ''},
        ):
            with self.subTest(destination=bad_dest):
                doc = _base_experiment_document()
                doc['destination'] = bad_dest
                with self.assertRaises(ProjectError):
                    resolve_experiment(doc, self.roots)

        outside = self.tmp / 'outside_target'
        outside.mkdir()
        escaped_link = self.dest / 'linked_out'
        _make_dir_link(escaped_link, outside)
        self.addCleanup(_remove_dir_link, escaped_link)

        doc = _base_experiment_document()
        doc['destination'] = {'root': 'projects', 'folder': 'linked_out'}
        with self.assertRaises(ProjectError):
            resolve_experiment(doc, self.roots)

    def test_reject_yaml_anchors_tags_and_duplicate_keys(self) -> None:
        raw_text = JET_SAMPLE_YAML.read_text(encoding='utf-8')
        malformed_docs = {
            'anchor': (
                'schema_version: 2\n'
                'name: &n Jet\n'
                'image_layout: *n\n'
            ),
            'explicit_tag': (
                'schema_version: 2\n'
                'name: !!str Jet\n'
            ),
            'duplicate_key': raw_text + '\nname: Duplicate name\n',
        }

        for label, content in malformed_docs.items():
            with self.subTest(case=label):
                yaml_path = self.tmp / f'bad_{label}.yaml'
                yaml_path.write_text(content, encoding='utf-8')
                with self.assertRaises(ProjectError):
                    load_experiment(yaml_path, self.roots)


class TestDatasetAPI(_IsolatedEnvTestCase):
    def _two_camera_plan(
        self,
        *,
        mode: str = 'double_exposure_ab',
        image_layout: str = 'Per camera',
    ) -> CapturePlan:
        doc = _base_experiment_document()
        doc['image_layout'] = image_layout
        doc['capture']['mode'] = mode
        doc['capture']['samples'] = 2
        doc['capture']['interframe_us'] = (
            None if mode == 'single_exposure' else 500
        )
        doc['synchronizer']['outputs'][5] = 'camera-1'
        cam1 = _second_camera_entry(doc['cameras'][0])
        doc['cameras'].append(cam1)
        return resolve_experiment(doc, self.roots)

    def test_lossless_uint8_and_uint16_round_trip_in_both_layouts(
        self,
    ) -> None:
        pixels_u8 = np.array(
            [[0, 17, 128, 255], [42, 99, 200, 254]],
            dtype=np.uint8,
        )
        pixels_u16 = np.array(
            [[0, 1024, 4095, 65535], [257, 2048, 32768, 50000]],
            dtype=np.uint16,
        )

        per_cam_plan = self._two_camera_plan(
            mode='double_exposure_ab',
            image_layout='Per camera',
        )
        dataset = RunDataset(per_cam_plan, self.roots)
        self.assertRegex(
            dataset.folder.name,
            r'^run_\d{6}_\d{6}(?:_\d+)?$',
        )

        p0 = dataset.save_frame(
            pixels_u8,
            camera_slot='cam0',
            acquisition_order=1,
            sample=1,
            exposure_role='A',
            device_frame_id=101,
            device_timestamp_ticks=10_000,
        )
        p1 = dataset.save_frame(
            pixels_u16,
            camera_slot='cam1',
            acquisition_order=1,
            sample=1,
            exposure_role='A',
            device_frame_id=201,
            device_timestamp_ticks=10_005,
        )

        self.assertEqual(
            p0.relative_to(dataset.folder),
            Path('images', 'cam0', 'img_000001_a.tif'),
        )
        self.assertEqual(
            p1.relative_to(dataset.folder),
            Path('images', 'cam1', 'img_000001_a.tif'),
        )

        loaded_u8 = read_frame(p0)
        loaded_u16 = read_frame(p1)
        self.assertEqual(loaded_u8.dtype, np.uint8)
        self.assertEqual(loaded_u16.dtype, np.uint16)
        self.assertTrue(np.array_equal(loaded_u8, pixels_u8))
        self.assertTrue(np.array_equal(loaded_u16, pixels_u16))

        meta0 = _read_tiff_metadata(p0)
        meta1 = _read_tiff_metadata(p1)
        self.assertEqual(meta0['path'], 'images/cam0/img_000001_a.tif')
        self.assertEqual(meta0['camera_slot'], 'cam0')
        self.assertEqual(meta0['pixel_format'], 'Mono8')
        self.assertEqual(meta0['device_frame_id'], 101)
        self.assertEqual(meta0['device_timestamp_ticks'], 10_000)
        self.assertEqual(meta1['pixel_format'], 'Mono12')
        self.assertEqual(meta1['exposure_role'], 'A')

        columns, rows = _read_csv_rows(dataset.folder / 'frames.csv')
        self.assertEqual(columns, EXPECTED_INDEX_COLUMNS)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['path'], 'images/cam0/img_000001_a.tif')
        self.assertEqual(rows[0]['interframe_us'], '500')
        self.assertEqual(rows[1]['device_frame_id'], '201')
        self.assertEqual(rows[1]['device_timestamp_ticks'], '10005')

        single_plan = self._two_camera_plan(
            mode='single_exposure',
            image_layout='Single folder',
        )
        flat = RunDataset(single_plan, self.roots)
        flat_u8 = flat.save_frame(
            pixels_u8,
            camera_slot='cam0',
            acquisition_order=1,
            sample=1,
            exposure_role='single_exposure',
        )
        flat_u16 = flat.save_frame(
            pixels_u16,
            camera_slot='cam1',
            acquisition_order=1,
            sample=1,
            exposure_role='single_exposure',
        )
        self.assertEqual(
            flat_u8.relative_to(flat.folder),
            Path('images', 'cam0_frame_000001.tif'),
        )
        self.assertEqual(
            flat_u16.relative_to(flat.folder),
            Path('images', 'cam1_frame_000001.tif'),
        )
        self.assertTrue(np.array_equal(read_frame(flat_u8), pixels_u8))
        self.assertTrue(np.array_equal(read_frame(flat_u16), pixels_u16))
        flat_cols, flat_rows = _read_csv_rows(flat.folder / 'frames.csv')
        self.assertEqual(flat_cols, EXPECTED_INDEX_COLUMNS)
        self.assertEqual(len(flat_rows), 2)
        self.assertEqual(flat_rows[0]['path'], 'images/cam0_frame_000001.tif')
        self.assertEqual(flat_rows[1]['path'], 'images/cam1_frame_000001.tif')
        self.assertEqual(
            _read_tiff_metadata(flat_u16)['pixel_format'],
            'Mono12',
        )

    def test_unpaired_frame_naming_and_collision_protection(self) -> None:
        doc = _base_experiment_document()
        doc['image_layout'] = 'Per camera'
        plan = resolve_experiment(doc, self.roots)
        dataset = RunDataset(plan, self.roots)
        frame = np.full((3, 3), 77, dtype=np.uint8)

        saved = dataset.save_frame(
            frame,
            camera_slot='cam0',
            acquisition_order=1,
            sample=None,
            exposure_role=None,
        )
        self.assertEqual(
            saved.relative_to(dataset.folder),
            Path('images', 'cam0', 'unpaired_000001.tif'),
        )

        with self.assertRaises(FileExistsError):
            dataset.save_frame(
                np.zeros((3, 3), dtype=np.uint8),
                camera_slot='cam0',
                acquisition_order=1,
                sample=None,
                exposure_role=None,
            )

        self.assertTrue(np.array_equal(read_frame(saved), frame))
        _, rows = _read_csv_rows(dataset.folder / 'frames.csv')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['sample'], '')
        self.assertEqual(rows[0]['exposure_role'], '')

        with self.assertRaises(ValueError):
            dataset.validate_pixels('cam0', np.zeros((3, 3), dtype=np.uint16))
        with self.assertRaises(ValueError):
            dataset.validate_pixels('cam7', frame)

    def test_write_yaml_report_matches_and_closed_guard(self) -> None:
        plan = resolve_experiment(_base_experiment_document(), self.roots)
        dataset = RunDataset(plan, self.roots)

        dataset.write_yaml('experiment.yaml', plan.as_dict())
        with self.assertRaises(FileExistsError):
            dataset.write_yaml('experiment.yaml', plan.as_dict())

        report = {'schema_version': 1, 'outcome': 'success', 'samples': 2}
        self.assertFalse(dataset.report_matches(report))
        dataset.write_yaml('run.yaml', report)
        self.assertTrue(dataset.report_matches(report))
        self.assertFalse(
            dataset.report_matches({**report, 'outcome': 'abort'})
        )

        dataset.close()
        self.assertTrue(dataset.closed)
        updated_report = {**report, 'outcome': 'success'}
        dataset.write_yaml('run.yaml', updated_report)
        self.assertTrue(dataset.report_matches(updated_report))

        with self.assertRaises(ValueError):
            dataset.write_yaml('experiment.yaml', plan.as_dict())
        with self.assertRaises(ValueError):
            dataset.write_yaml('unknown.yaml', {})
        with self.assertRaises(ValueError):
            dataset.save_frame(
                np.zeros((2, 2), dtype=np.uint8),
                camera_slot='cam0',
                acquisition_order=1,
                sample=1,
                exposure_role='A',
            )

    def test_reconcile_writes_recovery_and_idempotency(self) -> None:
        doc = _base_experiment_document()
        doc['capture']['mode'] = 'single_exposure'
        doc['capture']['samples'] = 3
        doc['capture']['interframe_us'] = None
        plan = resolve_experiment(doc, self.roots)
        dataset = RunDataset(plan, self.roots)

        pixels = np.array([[1, 2], [3, 4]], dtype=np.uint8)
        dataset.save_frame(
            pixels,
            camera_slot='cam0',
            acquisition_order=1,
            sample=1,
            exposure_role='single_exposure',
            device_frame_id=10,
            device_timestamp_ticks=100,
        )
        dataset.save_frame(
            pixels + 1,
            camera_slot='cam0',
            acquisition_order=2,
            sample=2,
            exposure_role='single_exposure',
            device_frame_id=11,
            device_timestamp_ticks=200,
        )

        # Simulate an interrupted index append: drop row 2 and leave a partial
        # line while frame 2's TIFF remains published on disk.
        index_path = dataset.folder / 'frames.csv'
        lines = index_path.read_bytes().splitlines(keepends=True)
        index_path.write_bytes(b''.join(lines[:2]) + b'images/cam0_partial')

        outstanding = [
            {
                'camera_slot': 'cam0',
                'acquisition_order': 1,
                'sample': 1,
                'exposure_role': 'single_exposure',
                'device_frame_id': 10,
                'device_timestamp_ticks': 100,
            },
            {
                'camera_slot': 'cam0',
                'acquisition_order': 2,
                'sample': 2,
                'exposure_role': 'single_exposure',
                'device_frame_id': 11,
                'device_timestamp_ticks': 200,
            },
            {
                'camera_slot': 'cam0',
                'acquisition_order': 3,
                'sample': 3,
                'exposure_role': 'single_exposure',
                'device_frame_id': 12,
                'device_timestamp_ticks': 300,
            },
        ]

        first = dataset.reconcile_writes(outstanding)
        self.assertEqual(first, ({'cam0': 2}, 2, {('cam0', 3)}))
        self.assertIsNotNone(dataset.first_image)

        _, rows_after_first = _read_csv_rows(index_path)
        self.assertEqual(len(rows_after_first), 2)

        second = dataset.reconcile_writes(outstanding)
        self.assertEqual(second, first)
        _, rows_after_second = _read_csv_rows(index_path)
        self.assertEqual(len(rows_after_second), 2)


class TestAcquisitionControllerAPI(_IsolatedEnvTestCase):
    def _controller(self, *, start_timeout: float = 5.0):
        return AcquisitionController(
            self.roots,
            FakeDevices,
            lock_path=self.tmp / 'controller.lock',
            capture_source='hardware',
            start_timeout=start_timeout,
        )

    def _plan(
        self,
        *,
        mode: str = 'single_exposure',
        samples: int = 3,
        frequency: float | None = 15,
        timing: str = 'free_run',
        start: str = 'software',
        keep_incomplete: bool = False,
        save_tiffs: bool = True,
    ) -> CapturePlan:
        doc = _base_experiment_document()
        doc['capture']['mode'] = mode
        doc['capture']['samples'] = samples
        doc['capture']['timing'] = timing
        doc['capture']['start'] = start
        doc['capture']['keep_incomplete_capture'] = keep_incomplete
        doc['capture']['save_tiffs'] = save_tiffs
        if timing == 'free_run':
            doc['capture']['repetition_frequency_hz'] = frequency
        else:
            doc['capture']['repetition_frequency_hz'] = None
            doc['capture']['trigger_delay_us'] = 500
            doc['capture']['trigger_skips'] = 1
            doc['synchronizer']['trigger'] = ['rising']
        if mode == 'single_exposure':
            doc['capture']['interframe_us'] = None
        elif mode == 'autocorrelation':
            doc['capture']['interframe_us'] = 60
        else:
            doc['capture']['interframe_us'] = 500
        return resolve_experiment(doc, self.roots)

    def test_end_to_end_all_modes_with_review_and_sample_removal(self) -> None:
        cases = (
            ('single_exposure', ['single_exposure'], 3),
            ('double_exposure_ab', ['A', 'B'], 6),
            ('autocorrelation', ['autocorrelation'], 3),
        )

        for mode, roles, expected_frames in cases:
            with self.subTest(mode=mode):
                controller = self._controller()
                plan = self._plan(mode=mode, samples=3, frequency=15)
                run_id = f'run-{mode}'

                initial = controller.start(run_id, plan)
                self.assertIsInstance(initial, RunSnapshot)
                self.assertEqual(controller.start(run_id, plan).run_id, run_id)

                final = controller.wait(run_id)
                self.assertEqual(controller.snapshot(run_id), final)
                self.assertEqual(final.state, 'Finalized')
                self.assertEqual(final.outcome, 'success')
                self.assertFalse(final.uses_project)
                self.assertEqual(final.completed_samples, 3)
                self.assertEqual(final.samples, 3)
                self.assertFalse(final.cleanup_required)
                self.assertFalse(final.report_pending)
                self.assertTrue(final.terminal_confirmed)
                self.assertEqual(final.faults, ())
                self.assertEqual(final.buffered_frames, 0)
                self.assertIsNotNone(final.first_image)

                counts = final.cameras[0]
                self.assertIsInstance(counts, CameraCounts)
                self.assertEqual(counts.expected, expected_frames)
                self.assertEqual(counts.received, expected_frames)
                self.assertEqual(counts.saved, expected_frames)
                self.assertEqual(counts.overtriggers, 0)

                run_dir = Path(final.output_directory)
                self.assertRegex(
                    run_dir.name,
                    r'^run_\d{6}_\d{6}(?:_\d+)?$',
                )
                reloaded = load_experiment(
                    run_dir / 'experiment.yaml',
                    self.roots,
                )
                self.assertEqual(reloaded, plan)

                report = _load_yaml(
                    (run_dir / 'run.yaml').read_text(encoding='utf-8')
                )
                self.assertEqual(report['outcome'], 'success')
                self.assertEqual(report['capture_source'], 'hardware')
                self.assertNotIn('review_pending', report)

                columns, rows = _read_csv_rows(run_dir / 'frames.csv')
                self.assertEqual(columns, EXPECTED_INDEX_COLUMNS)
                self.assertEqual(len(rows), expected_frames)
                self.assertEqual(
                    {row['sample'] for row in rows},
                    {'1', '2', '3'},
                )
                for row in rows:
                    self.assertTrue((run_dir / row['path']).is_file())

                first_disk = read_frame(run_dir / rows[0]['path'])
                self.assertEqual(first_disk.ndim, 2)

    def test_operator_stop_discards_and_retains_incomplete_frames(
        self,
    ) -> None:
        controller = self._controller()
        discard_plan = self._plan(
            mode='single_exposure',
            samples=20,
            frequency=10,
            keep_incomplete=False,
        )
        snap = controller.start('abort-discard', discard_plan)
        snap = _wait_until_frames_received(controller, snap, minimum=1)
        controller.stop('abort-discard')
        aborted = controller.wait('abort-discard')

        self.assertEqual(aborted.state, 'Finalized')
        self.assertEqual(aborted.outcome, 'abort')
        self.assertEqual(aborted.abort_source, 'operator')
        self.assertTrue(aborted.stop_requested)
        self.assertEqual(aborted.buffered_frames, 0)
        self.assertEqual(aborted.cameras[0].saved, 0)
        self.assertGreaterEqual(aborted.discarded_frames, 1)

        retain_plan = self._plan(
            mode='single_exposure',
            samples=20,
            frequency=10,
            keep_incomplete=True,
        )
        snap = controller.start('abort-retain', retain_plan)
        snap = _wait_until_frames_received(controller, snap, minimum=1)
        controller.stop('abort-retain')
        retained = controller.wait('abort-retain')

        self.assertEqual(retained.state, 'Finalized')
        self.assertEqual(retained.outcome, 'abort')
        self.assertEqual(retained.abort_source, 'operator')
        self.assertEqual(retained.buffered_frames, 0)
        self.assertEqual(retained.discarded_frames, 0)
        self.assertGreaterEqual(retained.cameras[0].saved, 1)

        run_dir = Path(retained.output_directory)
        _, rows = _read_csv_rows(run_dir / 'frames.csv')
        self.assertEqual(len(rows), retained.cameras[0].saved)
        self.assertIn('unpaired_000001.tif', rows[0]['path'])

    def test_physical_start_ignores_short_software_start_timeout(self) -> None:
        # FakeDevices waits 0.2 s before physical start; start_timeout of
        # 0.1 s must only govern device preparation, not physical waiting.
        controller = self._controller(start_timeout=0.1)
        plan = self._plan(
            mode='single_exposure',
            samples=2,
            frequency=15,
            start='physical',
        )

        controller.start('physical-run', plan)
        final = controller.wait('physical-run')

        self.assertEqual(final.state, 'Finalized')
        self.assertEqual(final.outcome, 'success')
        self.assertEqual(final.faults, ())
        self.assertEqual(final.completed_samples, 2)
        self.assertEqual(final.buffered_frames, 0)
        self.assertEqual(final.cameras[0].saved, 2)

    def test_hardware_timing_capture_and_auto_flush(self) -> None:
        controller = self._controller()
        plan = self._plan(
            mode='double_exposure_ab',
            samples=3,
            timing='hardware',
        )

        controller.start('hardware-timing-run', plan)
        final = controller.wait('hardware-timing-run')

        self.assertEqual(final.state, 'Finalized')
        self.assertEqual(final.outcome, 'success')
        self.assertEqual(final.faults, ())
        self.assertEqual(final.completed_samples, 3)
        self.assertTrue(final.terminal_confirmed)
        self.assertEqual(final.buffered_frames, 0)
        self.assertEqual(final.cameras[0].saved, 6)

        run_dir = Path(final.output_directory)
        report = _load_yaml(
            (run_dir / 'run.yaml').read_text(encoding='utf-8')
        )
        self.assertEqual(report['outcome'], 'success')
        _, rows = _read_csv_rows(run_dir / 'frames.csv')
        self.assertEqual(len(rows), 6)
        self.assertEqual({row['sample'] for row in rows}, {'1', '2', '3'})

    def test_capture_buffer_and_snapshot_contracts(self) -> None:
        buf = CaptureBuffer(['cam0', 'cam1'])
        self.assertEqual(buf.count, 0)
        self.assertEqual(buf.bytes, 0)
        buf.check_capacity(1024)
        if buf.limit is not None:
            with self.assertRaises(ProjectError):
                buf.check_capacity(buf.limit + MIB)

        frame_a = Frame(1, 'single_exposure', np.zeros((4, 4), dtype=np.uint8))
        frame_b = Frame(
            1,
            'single_exposure',
            np.zeros((4, 4), dtype=np.uint16),
        )
        buf.append('cam0', 1, frame_a)
        buf.append('cam1', 1, frame_b)
        self.assertEqual(buf.count, 2)
        self.assertEqual(buf.bytes, 16 + 32)
        self.assertIs(buf.frames['cam0'][1], frame_a)

        buf.clear()
        self.assertEqual(buf.count, 0)
        self.assertEqual(buf.bytes, 0)
        self.assertEqual(buf.frames, {'cam0': {}, 'cam1': {}})

        counts = CameraCounts('cam0', '40192001', 2, 2, 2, 0)
        snap = RunSnapshot(
            run_id='snap-1',
            state='Finalized',
            outcome='success',
            completed_samples=2,
            samples=2,
            output_directory=str(self.dest),
            device_status='IDLE',
            stop_requested=False,
            abort_source=None,
            cameras=(counts,),
            faults=(),
            terminal_confirmed=True,
            cleanup_required=False,
            report_pending=False,
            first_image=None,
            buffered_frames=0,
            discarded_frames=0,
        )
        self.assertFalse(snap.uses_project)
        with self.assertRaises(FrozenInstanceError):
            snap.outcome = 'failure'

        controller = self._controller()
        with self.assertRaises(ProjectError) as missing:
            controller.snapshot('nonexistent')
        self.assertEqual(missing.exception.status, 404)

        no_tiffs = self._plan(save_tiffs=False)
        with self.assertRaises(ProjectError):
            controller.start('no-tiffs', no_tiffs)


class TestAdaptersProfilesStateAndAssetsAPI(_IsolatedEnvTestCase):
    def test_user_state_initialize_and_verify_detects_tampering(self) -> None:
        state = UserState(self.tmp / 'state')
        verified = state.verify()
        self.assertGreaterEqual(verified, 7)

        manifest = state.manifest()
        self.assertEqual(manifest['schemaVersion'], 1)
        self.assertEqual(manifest['algorithm'], 'sha256')
        self.assertIn('basler', manifest['adapters'])
        self.assertIn('generic_genicam', manifest['adapters'])
        self.assertIn('opensync', manifest['adapters'])

        extra = state.root / 'unindexed.txt'
        extra.write_text('unexpected', encoding='utf-8')
        with self.assertRaises(ProjectError) as extra_error:
            state.verify()
        self.assertEqual(extra_error.exception.status, 409)
        extra.unlink()
        self.assertEqual(state.verify(), verified)

        managed_file = next(iter(manifest['files']))
        target = state.root / managed_file
        target.write_bytes(target.read_bytes() + b'\n')
        with self.assertRaises(ProjectError) as mismatch:
            state.verify()
        self.assertEqual(mismatch.exception.status, 409)

    def test_profile_library_crud_and_revision_conflict(self) -> None:
        state = UserState(self.tmp / 'state')
        library = ProfileLibrary(state=state)
        initial = library.read()

        self.assertGreaterEqual(initial['revision'], 1)
        self.assertTrue(initial['cameraProfiles'])
        self.assertTrue(initial['profiles'])
        self.assertTrue(initial['laserProfiles'])

        payload = {
            'name': 'Lab Diode 532',
            'kind': 'diode',
            'minSeparationUs': 2,
            'maxSeparationUs': 10000,
            'minDurationUs': 1,
            'maxDurationUs': 500,
            'minFrequencyHz': 1,
            'maxFrequencyHz': 1000,
        }
        created = library.change(
            'laserProfiles',
            'laser-lab-diode',
            {'revision': initial['revision'], 'profile': payload},
        )
        self.assertEqual(created['revision'], initial['revision'] + 1)
        created_ids = {row['id'] for row in created['laserProfiles']}
        self.assertIn('laser-lab-diode', created_ids)

        with self.assertRaises(ProjectError) as conflict:
            library.change(
                'laserProfiles',
                'laser-lab-diode',
                {
                    'revision': initial['revision'],
                    'profile': {**payload, 'name': 'Stale Update'},
                },
            )
        self.assertEqual(conflict.exception.status, 409)

        updated = library.change(
            'laserProfiles',
            'laser-lab-diode',
            {
                'revision': created['revision'],
                'profile': {**payload, 'name': 'Lab Diode 532 Rev B'},
            },
        )
        self.assertEqual(updated['revision'], created['revision'] + 1)
        updated_record = next(
            row
            for row in library.read()['laserProfiles']
            if row['id'] == 'laser-lab-diode'
        )
        self.assertEqual(updated_record['name'], 'Lab Diode 532 Rev B')

        deleted = library.change(
            'laserProfiles',
            'laser-lab-diode',
            {'revision': updated['revision']},
            delete=True,
        )
        self.assertEqual(deleted['revision'], updated['revision'] + 1)
        remaining_ids = {row['id'] for row in library.read()['laserProfiles']}
        self.assertNotIn('laser-lab-diode', remaining_ids)
        self.assertGreaterEqual(state.verify(), 7)

        standalone = ProfileLibrary(
            Path(os.environ['OPENCAPTURE_PROFILE_ROOT']),
            adapters=AdapterRegistry(state),
        )
        self.assertGreaterEqual(standalone.read()['revision'], 1)

    def test_adapter_registry_starter_and_custom_contracts(self) -> None:
        state = UserState(self.tmp / 'state')
        registry = AdapterRegistry(state)

        catalog = registry.catalog()
        ids = {entry['id'] for entry in catalog['adapters']}
        self.assertTrue(
            {'basler', 'generic_genicam', 'opensync'}.issubset(ids)
        )

        basler_cls = registry.camera('basler')
        generic_cls = registry.camera('generic_genicam')
        opensync_cls = registry.synchronizer('opensync')
        self.assertTrue(issubclass(generic_cls, CameraAdapter))
        self.assertTrue(issubclass(basler_cls, generic_cls))
        self.assertTrue(issubclass(opensync_cls, SynchronizerAdapter))
        self.assertIsInstance(
            selected_camera('basler', registry)(),
            basler_cls,
        )
        self.assertIsInstance(
            selected_camera('generic_genicam', registry)(),
            generic_cls,
        )
        self.assertIs(
            selected_synchronizer('opensync', registry),
            opensync_cls,
        )
        self.assertIsInstance(generic_cls.producer_paths(state), list)
        opensync_cls.validate_selector('opensync:SYNC001')

        with self.assertRaises(ProjectError):
            registry.camera('opensync')
        with self.assertRaises(ProjectError):
            registry.synchronizer('basler')
        with self.assertRaises(ProjectError):
            registry.synchronizer('generic_genicam')

        custom_cam_path = self.tmp / 'custom_cam.py'
        custom_cam_path.write_text(
            'from opencapture.adapters import CameraAdapter\n\n'
            'class CustomCamera(CameraAdapter):\n'
            '    def __init__(self):\n'
            '        self.connected = False\n'
            '        self.active_format = "Mono8"\n'
            '        self.applied_roi = None\n\n'
            '    @classmethod\n'
            '    def scan(cls):\n'
            '        record = {\n'
            '            "id": "custom:1001",\n'
            '            "name": "Custom Cam",\n'
            '            "vendor": "Custom",\n'
            '            "serial": "1001",\n'
            '            "connected": True,\n'
            '        }\n'
            '        return [record], []\n\n'
            '    def connect(self, assignment):\n'
            '        self.connected = True\n\n'
            '    def close(self):\n'
            '        self.connected = False\n\n'
            '    def _check_resolution(self):\n'
            '        return (640, 480)\n\n'
            '    def _check_bit_depth(self, pixel_format):\n'
            '        pass\n\n'
            '    def _set_bit_depth(self, pixel_format):\n'
            '        self.active_format = pixel_format\n\n'
            '    def _check_roi(self, roi, resolution):\n'
            '        pass\n\n'
            '    def _set_roi(self, roi, resolution):\n'
            '        self.applied_roi = (roi, resolution)\n\n'
            '    @property\n'
            '    def pixel_format(self):\n'
            '        return self.active_format\n\n'
            '    def create_stream(self, assignment, roles, cancelled=None):\n'
            '        return None\n\n'
            'camera_adapter = CustomCamera\n',
            encoding='utf-8',
        )

        custom_sync_path = self.tmp / 'custom_sync.py'
        custom_sync_path.write_text(
            'from opencapture.adapters import SynchronizerAdapter\n\n'
            'class CustomSync(SynchronizerAdapter):\n'
            '    def __init__(self, transcript=None):\n'
            '        super().__init__(transcript)\n'
            '        self.stop_calls = 0\n'
            '        self.state = "IDLE"\n\n'
            '    @classmethod\n'
            '    def scan(cls):\n'
            '        return [{"id": "custom:S1", "serial": "S1"}], []\n\n'
            '    def connect(self, device_id):\n'
            '        self.identity = f"CustomSync {device_id}"\n\n'
            '    def load(self, clock_params, pulse_params):\n'
            '        self.transcript.append({"load": True})\n\n'
            '    def arm(self):\n'
            '        self.state = "IDLE"\n\n'
            '    def start(self):\n'
            '        self.state = "RUNNING"\n\n'
            '    def _get_status(self):\n'
            '        return self.state\n\n'
            '    def stop(self):\n'
            '        self.stop_calls += 1\n'
            '        self.state = "IDLE"\n'
            '        return "IDLE"\n\n'
            '    def close(self):\n'
            '        return "IDLE"\n\n'
            'synchronizer_adapter = CustomSync\n',
            encoding='utf-8',
        )

        registry.install('custom-cam', custom_cam_path)
        registry.install('custom-sync', custom_sync_path)
        self.assertGreaterEqual(state.verify(), 9)

        cam_cls = registry.camera('custom-cam')
        records, issues = cam_cls.scan()
        self.assertEqual(len(records), 1)
        self.assertEqual(issues, [])
        self.assertFalse(hasattr(CameraAdapter, 'producer_paths'))

        cam = selected_camera('custom-cam', registry)()
        assignment = {
            'alias': 'cam0',
            'serial': '1001',
            'pixel_format': 'Mono12',
            'gain_db': 0,
            'sensor_binning': False,
            'roi': {'xStart': 0, 'yStart': 0, 'xEnd': 320, 'yEnd': 240},
        }
        with cam.open(assignment) as session:
            self.assertTrue(session.connected)
            session.configure_output(assignment)
            self.assertEqual(session.pixel_format, 'Mono12')
            self.assertEqual(
                session.applied_roi,
                (assignment['roi'], (640, 480)),
            )
        self.assertFalse(cam.connected)

        sync_cls = selected_synchronizer('custom-sync', registry)
        sync = sync_cls()
        self.assertIsNone(sync.identity)
        self.assertIsInstance(sync.capabilities(), SynchronizerCapabilities)
        with sync.open('custom:S1') as connected:
            self.assertEqual(connected.identity, 'CustomSync custom:S1')
            self.assertEqual(connected.get_status(), 'IDLE')
            connected.start()
            self.assertEqual(connected.get_status(), 'RUNNING')
            connected.state = 'BOGUS'
            with self.assertRaises(ValueError):
                connected.get_status()
            self.assertFalse(hasattr(connected, 'disarm_sequence'))
            self.assertEqual(connected.stop(), 'IDLE')
            self.assertEqual(connected.stop_calls, 1)
        self.assertEqual(sync.closed_status, 'IDLE')

        from unittest.mock import patch

        from opencapture.adapters.opensync import OpenSyncAdapter

        opensync = OpenSyncAdapter()
        expected_map = {
            'IDLE': 'IDLE',
            'ABORTED': 'IDLE',
            'ARMING': 'RUNNING',
            'RUNNING': 'RUNNING',
            'DISARMING': 'RUNNING',
            'ABORT_REQUESTED': 'RUNNING',
            'ABORTING': 'RUNNING',
        }
        for raw, normalized in expected_map.items():
            with patch.object(opensync, '_get_raw_status', return_value=raw):
                self.assertEqual(opensync.get_status(), normalized)
        with patch.object(opensync, '_get_raw_status', return_value='UNKNOWN'):
            with self.assertRaises(ValueError):
                opensync.get_status()

        class _FailingSync(sync_cls):
            def connect(self, device_id):
                raise RuntimeError('connect boom')

            def close(self):
                raise RuntimeError('close boom')

        failing = _FailingSync()
        with self.assertRaises(SynchronizerOpenError) as open_err:
            with failing.open('custom:S1'):
                pass
        self.assertIs(open_err.exception.adapter, failing)

        bad_cam_path = self.tmp / 'incomplete_cam.py'
        bad_cam_path.write_text(
            'from opencapture.adapters import CameraAdapter\n\n'
            'class IncompleteCamera(CameraAdapter):\n'
            '    @classmethod\n'
            '    def scan(cls, producers=None):\n'
            '        return [], []\n\n'
            '    def create_stream(self, assignment, roles, cancelled=None):\n'
            '        return None\n\n'
            'camera_adapter = IncompleteCamera\n',
            encoding='utf-8',
        )
        with self.assertRaises(ProjectError):
            registry.install('bad-cam', bad_cam_path)

    def test_assets_verify_vendor_and_starter_manifests(self) -> None:
        self.assertGreater(verify_vendor(VENDOR_DIR), 0)
        self.assertGreater(verify_starter(STARTER), 0)

        bundle = self.tmp / 'asset_bundle'
        bundle.mkdir()
        asset = bundle / 'sample.txt'
        asset.write_bytes(b'hello')
        manifest = bundle / 'manifest.json'
        manifest.write_text('{}', encoding='utf-8')
        with self.assertRaises(ValueError):
            verify_hashes(bundle, manifest, {'sample.txt': '0' * 64}, 'sample')


class TestCLIPublicAPI(_IsolatedEnvTestCase):
    def _write_fast_experiment(self) -> Path:
        doc = _base_experiment_document()
        doc['capture']['samples'] = 2
        doc['capture']['repetition_frequency_hz'] = 15
        yaml_path = self.tmp / 'fast_experiment.yaml'
        yaml_path.write_text(_dump_yaml(doc), encoding='utf-8')
        return yaml_path

    def test_cli_validate_valid_and_invalid_yaml(self) -> None:
        yaml_path = self._write_fast_experiment()
        stdout = io.StringIO()
        stderr = io.StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = main(
                ['validate', str(yaml_path), '--projects', str(self.dest)]
            )

        self.assertIn(result, (None, 0))
        plan = json.loads(stdout.getvalue())
        self.assertEqual(plan['schema_version'], EXPERIMENT_SCHEMA_VERSION)
        self.assertEqual(plan['capture']['samples'], 2)
        self.assertEqual(plan['sequence']['frame_roles'], ['A', 'B'])
        self.assertEqual(plan['destination']['path'], str(self.dest))

        bad_yaml = self.tmp / 'invalid.yaml'
        bad_yaml.write_text(
            'schema_version: 99\nname: Broken\n',
            encoding='utf-8',
        )
        err_out = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err_out):
            with self.assertRaises(SystemExit) as exit_info:
                main(
                    ['validate', str(bad_yaml), '--projects', str(self.dest)]
                )
        self.assertEqual(exit_info.exception.code, 2)

    def test_cli_run_creates_finalized_dataset(self) -> None:
        from unittest.mock import patch

        yaml_path = self._write_fast_experiment()
        stdout = io.StringIO()
        stderr = io.StringIO()

        with (
            patch(
                'opencapture.acquisition.hardware.HardwareDevices',
                FakeDevices,
            ),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = main(
                [
                    'run',
                    str(yaml_path),
                    '--projects',
                    str(self.dest),
                ]
            )

        self.assertEqual(code, 0)
        run_dirs = sorted(self.dest.glob('run_*'))
        self.assertEqual(len(run_dirs), 1)
        run_dir = run_dirs[0]

        self.assertTrue((run_dir / 'experiment.yaml').is_file())
        self.assertTrue((run_dir / 'run.yaml').is_file())
        self.assertTrue((run_dir / 'frames.csv').is_file())

        report = _load_yaml(
            (run_dir / 'run.yaml').read_text(encoding='utf-8')
        )
        self.assertEqual(report['outcome'], 'success')
        self.assertEqual(report['completed_samples'], 2)
        self.assertEqual(report['capture_source'], 'hardware')

        columns, rows = _read_csv_rows(run_dir / 'frames.csv')
        self.assertEqual(columns, EXPECTED_INDEX_COLUMNS)
        self.assertEqual(len(rows), 4)
        for row in rows:
            pixels = read_frame(run_dir / row['path'])
            self.assertEqual(pixels.dtype, np.uint8)
            self.assertEqual(pixels.ndim, 2)

    def test_cli_devices_exits_zero_and_prints_json_inventory(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = main(['devices'])

        self.assertIn(result, (None, 0))
        inventory = json.loads(stdout.getvalue())
        self.assertIsInstance(inventory, dict)
        for key in ('devices', 'cameraDevices', 'issues', 'producers'):
            self.assertIn(key, inventory)
            self.assertIsInstance(inventory[key], list)


class TestGenICamSequencerAdapter(unittest.TestCase):
    def _build_fake_camera(self, adapter_id: str = 'basler'):
        from unittest.mock import patch

        from harvesters.util.pfnc import dict_by_names

        import opencapture.adapters.genicam as genicam_mod

        mono8 = dict_by_names['Mono8']
        registry = AdapterRegistry.available(STARTER)
        module = registry.load(adapter_id)

        class _Entry:
            def __init__(self, available: bool = True) -> None:
                self.available = available

        class _EnumNode:
            def __init__(self, value, symbolics, available_fn=None) -> None:
                self._value = value
                self.symbolics = tuple(symbolics)
                self._available_fn = available_fn
                self.available = True
                self.int_map = {'Mono8': mono8}

            @property
            def value(self):
                return self._value

            @value.setter
            def value(self, new_value) -> None:
                if not self.get_entry_by_name(new_value).available:
                    raise ValueError(f'{new_value} unavailable')
                self._value = new_value

            def get_entry_by_name(self, name):
                if self._available_fn is not None:
                    return _Entry(self._available_fn(name))
                return _Entry(name in self.symbolics)

            def get_int_value(self):
                return self.int_map[self._value]

        class _NumNode:
            def __init__(self, value, low, high, inc=None) -> None:
                self.value = value
                self.min = low
                self.max = high
                self.inc = inc
                self.available = True

            def has_inc(self) -> bool:
                return self.inc is not None

        class _CmdNode:
            def __init__(self, action, available_fn=None) -> None:
                self._action = action
                self._available_fn = available_fn

            @property
            def available(self) -> bool:
                if self._available_fn is not None:
                    return self._available_fn()
                return True

            def execute(self) -> None:
                self._action()

        class _NodeMap:
            def __init__(self) -> None:
                self.saved_sets = {}
                self.saved_paths = {}
                self.resets = 0
                self.line_modes = {
                    'Line1': ('Input',),
                    'Line2': ('Output',),
                    'Line4': ('Input', 'Output'),
                }
                self.SequencerMode = _EnumNode('Off', ('Off', 'On'))
                self.SequencerConfigurationMode = _EnumNode(
                    'Off',
                    ('Off', 'On'),
                )
                self.SequencerSetSelector = _NumNode(0, 0, 1)
                self.SequencerSetStart = _NumNode(0, 0, 1)
                self.SequencerPathSelector = _NumNode(0, 0, 1)
                self.SequencerTriggerSource = _EnumNode(
                    'Off',
                    ('Off', 'SoftwareSignal1', 'FrameStart'),
                )
                self.SequencerSetNext = _NumNode(0, 0, 1)
                self.UserSetSelector = _EnumNode('Default', ('Default',))
                self.AcquisitionMode = _EnumNode(
                    'Continuous',
                    ('Continuous',),
                )
                self.AcquisitionFrameRateEnable = _NumNode(False, False, True)
                self.ResultingFrameRate = _NumNode(60.0, 1.0, 500.0)
                self.ExposureMode = _EnumNode('Timed', ('Timed',))
                self.ExposureAuto = _EnumNode('Off', ('Off', 'Continuous'))
                self.ExposureTime = _NumNode(200.0, 20.0, 1_000_000.0, 1.0)
                self.GainAuto = _EnumNode('Off', ('Off', 'Continuous'))
                self.Gain = _NumNode(0.0, 0.0, 12.0, 0.1)
                self.PixelFormat = _EnumNode('Mono8', ('Mono8', 'Mono10'))
                self.Width = _NumNode(8, 2, 8, 2)
                self.Height = _NumNode(4, 2, 4, 2)
                self.OffsetX = _NumNode(0, 0, 6, 2)
                self.OffsetY = _NumNode(0, 0, 2, 2)
                self.LineSelector = _EnumNode(
                    'Line1',
                    ('Line1', 'Line2', 'Line4'),
                )
                self.LineMode = _EnumNode(
                    'Input',
                    ('Input', 'Output'),
                    available_fn=lambda name: (
                        name in self.line_modes[self.LineSelector.value]
                    ),
                )
                self.TriggerSelector = _EnumNode(
                    'FrameStart',
                    ('FrameStart', 'FrameBurstStart'),
                )
                self.TriggerMode = _EnumNode('Off', ('Off', 'On'))
                self.TriggerSource = _EnumNode(
                    'Line1',
                    ('Line1', 'Line4', 'Software'),
                )
                self.TriggerActivation = _EnumNode(
                    'RisingEdge',
                    ('RisingEdge', 'FallingEdge'),
                )
                self.AcquisitionBurstFrameCount = _NumNode(1, 1, 255, 1)
                self.CounterSelector = _EnumNode('Counter1', ('Counter1',))
                self.CounterEventSource = _EnumNode(
                    'Line4',
                    ('Line1', 'Line4', 'FrameStart'),
                )
                self.CounterEventActivation = _EnumNode(
                    'RisingEdge',
                    ('RisingEdge', 'FallingEdge'),
                )
                self.CounterValue = _NumNode(0, 0, 65535, 1)
                self.CounterStatus = _EnumNode(
                    'CounterActive',
                    ('CounterActive',),
                )
                self.ChunkModeActive = _NumNode(False, False, True)
                self.ChunkSelector = _EnumNode(
                    'CounterValue',
                    ('CounterValue',),
                )
                self.ChunkEnable = _NumNode(False, False, True)
                self.ChunkCounterSelector = _EnumNode(
                    'Counter1',
                    ('Counter1',),
                )
                self.ChunkCounterValue = _NumNode(0, 0, 65535, 1)
                self.AcquisitionStatusSelector = _EnumNode(
                    'FrameBurstTriggerWait',
                    ('FrameTriggerWait', 'FrameBurstTriggerWait'),
                )
                self.AcquisitionStatus = _NumNode(True, False, True)
                self.EventSelector = _EnumNode(
                    'FrameBurstStartOvertrigger',
                    ('FrameBurstStartOvertrigger', 'FrameStartOvertrigger'),
                )
                self.EventNotification = _EnumNode('Off', ('Off', 'On'))
                self.SequencerSetSave = _CmdNode(
                    self._save_set,
                    available_fn=lambda: (
                        self.SequencerConfigurationMode.value == 'On'
                    ),
                )
                self.SequencerSetLoad = _CmdNode(self._load_set)
                self.UserSetLoad = _CmdNode(self._reset)
                self.AcquisitionStop = _CmdNode(lambda: None)

            def _save_set(self) -> None:
                idx = int(self.SequencerSetSelector.value)
                self.saved_sets[idx] = float(self.ExposureTime.value)
                self.saved_paths[idx] = (
                    int(self.SequencerPathSelector.value),
                    self.SequencerTriggerSource.value,
                    int(self.SequencerSetNext.value),
                )

            def _load_set(self) -> None:
                idx = int(self.SequencerSetSelector.value)
                if idx in self.saved_sets:
                    self.ExposureTime.value = self.saved_sets[idx]

            def _reset(self) -> None:
                self.resets += 1
                self.SequencerMode.value = 'Off'
                self.SequencerConfigurationMode.value = 'Off'
                self.TriggerMode.value = 'Off'
                self.AcquisitionBurstFrameCount.value = 1

        class _FakeBuffer:
            def __init__(self, frame_id, edge_count, nodes) -> None:
                self.payload_type = (
                    genicam_mod.gentl.PAYLOADTYPE_INFO_IDS.PAYLOAD_TYPE_IMAGE
                )
                self.pixel_format = mono8
                self.width = 8
                self.height = 4
                self.padding_x = 0
                self.image_offset = 0
                self.tl_type = 'U3V'
                self.frame_id = frame_id
                self.timestamp = frame_id * 100
                self._edge = edge_count
                self._nodes = nodes
                self.raw_buffer = bytes([frame_id % 256] * 32)
                self.size_filled = len(self.raw_buffer)
                self.parent = self

            def queue_buffer(self, _buf) -> None:
                pass

        class _FakeAcquirer:
            class Events:
                INCOMPLETE_BUFFER = 'incomplete'

            def __init__(self, nodes) -> None:
                self.nodes = nodes
                self.data_streams = [object()]
                self.remote_device = self
                self._module_event_monitor_thread_dict = {}
                self.armed = False
                self.queue = []

            def add_callback(self, *_args) -> None:
                pass

            def remove_callback(self, *_args) -> None:
                pass

            def start(self) -> None:
                self.armed = True

            def stop(self) -> None:
                self.armed = False

            def destroy(self) -> None:
                self.armed = False

            def is_armed(self) -> bool:
                return self.armed

            def try_fetch(self, timeout=0.001, is_raw=True):
                if not self.queue:
                    return None
                buf = self.queue.pop(0)
                self.nodes.ChunkCounterValue.value = buf._edge
                return buf

        nodes = _NodeMap()
        acquirer = _FakeAcquirer(nodes)
        adapter = module.camera_adapter()
        adapter.serial = '40192001'
        adapter.acquirer = acquirer
        adapter.nodes = nodes
        is_avail = patch.object(
            genicam_mod.genapi,
            'is_available',
            lambda node: getattr(node, 'available', True),
        )
        return module, adapter, nodes, acquirer, _FakeBuffer, is_avail

    def test_genicam_piv_sequencer_pins_checks_and_burst_stream(self) -> None:
        module, adapter, nodes, acquirer, make_buf, is_avail = (
            self._build_fake_camera()
        )
        assignment = {
            'alias': 'cam0',
            'serial': '40192001',
            'pixel_format': 'Mono8',
            'gain_db': 0,
            'sensor_binning': False,
            'roi': None,
            'exposure_us': 200.0,
            'trigger_input': 'Line4',
            'trigger_edge': 'rising',
            'shutter_mode': 'piv_adjustable',
            'interframe_us': 500,
            'profile': {
                'timingByDepth': {
                    'Mono8': {
                        'triggerDelayUs': 3.4,
                        'minInterframeUs': 90,
                        'maxFrameRateHz': 60,
                        'maxPivRateHz': 30,
                    },
                },
            },
        }

        with is_avail:
            with self.assertRaises(ValueError):
                adapter.configure_shutter('piv_fixed')
            adapter.configure_output(assignment)

            self.assertEqual(adapter._get_pin_info('Line1'), 'input')
            self.assertEqual(adapter._get_pin_info('Line2'), 'output')
            self.assertEqual(adapter._get_pin_info('Line4'), 'both')
            with self.assertRaises(ValueError):
                adapter._set_trigger_pin('Line2', 'RisingEdge', burst=True)

            # Live readout scales with ResultingFrameRate.
            self.assertAlmostEqual(
                adapter._get_second_exposure(),
                1_000_000.0 / 60.0,
                places=3,
            )
            nodes.ResultingFrameRate.value = 120.0
            self.assertAlmostEqual(
                adapter._get_second_exposure(),
                1_000_000.0 / 120.0,
                places=3,
            )
            nodes.ResultingFrameRate.value = 60.0

            # Non-PIV double exposure rejects too-short exposure at runtime.
            single_double = {**assignment, 'shutter_mode': 'single'}
            with self.assertRaises(ValueError):
                adapter.check_capture_timing(
                    single_double,
                    'double_exposure_ab',
                    500,
                )
            single_ok = {**single_double, 'exposure_us': 16600.0}
            adapter.check_capture_timing(
                single_ok,
                'double_exposure_ab',
                500,
            )

            # PIV sequencer rejects interframe_us exceeding gap + readout.
            with self.assertRaises(ValueError):
                adapter.check_capture_timing(
                    assignment,
                    'double_exposure_ab',
                    20000,
                )

            # Arm PIV burst stream and verify sequencer lock + burst pairing.
            stream = adapter.create_stream(assignment, ('A', 'B'))
            stream.arm()

            self.assertTrue(adapter._check_lock())
            self.assertEqual(nodes.AcquisitionBurstFrameCount.value, 2)
            self.assertEqual(nodes.LineMode.value, 'Input')
            self.assertAlmostEqual(nodes.saved_sets[0], 200.0, places=2)
            self.assertAlmostEqual(
                nodes.saved_sets[1],
                1_000_000.0 / 60.0,
                places=1,
            )
            self.assertEqual(nodes.saved_paths[0], (1, 'FrameStart', 1))
            self.assertEqual(nodes.saved_paths[1], (1, 'FrameStart', 0))

            # Direct writes fail while locked; _set_exposure_1 unlocks/relocks.
            with self.assertRaises(RuntimeError):
                adapter._set_exposure(250.0)
            adapter._set_exposure_1(250.0)
            self.assertTrue(adapter._check_lock())
            self.assertAlmostEqual(nodes.saved_sets[0], 250.0, places=2)

            # Two rising edges -> four frames (A/B for sample 1 and sample 2).
            acquirer.queue.extend(
                [
                    make_buf(1, 1, nodes),
                    make_buf(2, 1, nodes),
                    make_buf(3, 2, nodes),
                    make_buf(4, 2, nodes),
                ]
            )
            nodes.CounterValue.value = 2
            received = [stream.read() for _ in range(4)]
            self.assertEqual(
                [(frame.sample, frame.role) for frame in received],
                [(1, 'A'), (1, 'B'), (2, 'A'), (2, 'B')],
            )
            self.assertIsNone(stream.read_event())

            stream.finish()
            self.assertEqual(stream.read(), StreamEvent.DRAINED)

            resets_before = nodes.resets
            stream.close()
            self.assertFalse(adapter._check_lock())
            self.assertGreater(nodes.resets, resets_before)

    def test_generic_genicam_single_shutter_and_vendor_rates(self) -> None:
        _, adapter, nodes, _, _, is_avail = self._build_fake_camera(
            'generic_genicam'
        )

        class _RateNode:
            def __init__(self, value, high=None):
                self.value = value
                self.max = value if high is None else high
                self.available = True

        with is_avail:
            adapter.configure_shutter('single')
            self.assertEqual(adapter.shutter_mode, 'single')
            with self.assertRaises(ValueError):
                adapter.configure_shutter('piv_adjustable')
            with self.assertRaises(ValueError):
                adapter.configure_shutter('piv_fixed')
            with self.assertRaises(NotImplementedError):
                adapter._setup_sequencer(200.0, 16666.7)
            with self.assertRaises(NotImplementedError):
                adapter._set_exposure_1(200.0)

            # Fallback chain: ResultingFrameRate -> ResultingFrameRateAbs ->
            # AcquisitionResultingFrameRate -> AcquisitionFrameRate.max
            nodes.ResultingFrameRate.available = False
            nodes.ResultingFrameRateAbs = _RateNode(50.0)
            self.assertAlmostEqual(
                adapter._get_second_exposure(),
                20000.0,
                places=3,
            )
            nodes.ResultingFrameRateAbs.available = False
            nodes.AcquisitionResultingFrameRate = _RateNode(80.0)
            self.assertAlmostEqual(
                adapter._get_second_exposure(),
                12500.0,
                places=3,
            )
            nodes.AcquisitionResultingFrameRate.available = False
            nodes.AcquisitionFrameRate = _RateNode(10.0, high=100.0)
            self.assertAlmostEqual(
                adapter._get_second_exposure(),
                10000.0,
                places=3,
            )

    def test_discovery_deduplicates_scans_and_omits_adapter_tags(self) -> None:
        import tempfile
        from unittest.mock import patch

        import opencapture.adapters.discovery as discovery_mod

        fake_camera = {
            'id': 'gentl-cti:demo:cam.cti:U3V:0:Basler:40192001',
            'name': 'Basler acA2500-60um',
            'model': 'acA2500-60um',
            'vendor': 'Basler',
            'serial': '40192001',
            'port': 'cam.cti · U3V',
            'connected': True,
            'connection': 'USB3',
        }
        calls = []

        def fake_scan(producers=None):
            calls.append(producers)
            return [fake_camera], []

        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            state = UserState(tmp / 'state')
            registry = AdapterRegistry(state)
            inventory = discovery_mod.DeviceInventory(
                tmp / 'host.lock',
                registry,
            )
            with (
                patch.object(discovery_mod, 'scan_genicam', fake_scan),
                patch(
                    'opencapture.adapters.opensync.OpenSyncAdapter.scan',
                    return_value=([], []),
                ),
            ):
                snapshot = inventory.refresh()

        self.assertEqual(len(calls), 1)
        self.assertEqual(len(snapshot['cameraDevices']), 1)
        self.assertNotIn('adapter', snapshot['cameraDevices'][0])
        self.assertEqual(snapshot['issues'], [])


if __name__ == '__main__':
    unittest.main()
