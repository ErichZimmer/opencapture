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
from opencapture.acquisition.simulated import SimulatedDevices
from opencapture.adapters import (
    CameraAdapter,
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
            'Mono8': {'minInterframeUs': 65, 'maxFrameRateHz': 160},
            'Mono12': {'minInterframeUs': 65, 'maxFrameRateHz': 80},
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
                lambda d: d['capture'].update(interframe_us=700),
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
            Path('images', 'cam0', 'pair_000001_a.tif'),
        )
        self.assertEqual(
            p1.relative_to(dataset.folder),
            Path('images', 'cam1', 'pair_000001_a.tif'),
        )

        loaded_u8 = read_frame(p0)
        loaded_u16 = read_frame(p1)
        self.assertEqual(loaded_u8.dtype, np.uint8)
        self.assertEqual(loaded_u16.dtype, np.uint16)
        self.assertTrue(np.array_equal(loaded_u8, pixels_u8))
        self.assertTrue(np.array_equal(loaded_u16, pixels_u16))

        meta0 = _read_tiff_metadata(p0)
        meta1 = _read_tiff_metadata(p1)
        self.assertEqual(meta0['path'], 'images/cam0/pair_000001_a.tif')
        self.assertEqual(meta0['camera_slot'], 'cam0')
        self.assertEqual(meta0['pixel_format'], 'Mono8')
        self.assertEqual(meta0['device_frame_id'], 101)
        self.assertEqual(meta0['device_timestamp_ticks'], 10_000)
        self.assertEqual(meta1['pixel_format'], 'Mono12')
        self.assertEqual(meta1['exposure_role'], 'A')

        columns, rows = _read_csv_rows(dataset.folder / 'frames.csv')
        self.assertEqual(columns, EXPECTED_INDEX_COLUMNS)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['path'], 'images/cam0/pair_000001_a.tif')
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
        updated_report = {**report, 'review_pending': False}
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
            SimulatedDevices,
            lock_path=self.tmp / 'controller.lock',
            capture_source='simulated',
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
                self.assertTrue(final.review_pending)
                self.assertTrue(final.uses_project)
                self.assertEqual(final.completed_samples, 3)
                self.assertEqual(final.samples, 3)
                self.assertFalse(final.cleanup_required)
                self.assertFalse(final.report_pending)
                self.assertTrue(final.terminal_confirmed)
                self.assertEqual(final.faults, ())
                self.assertEqual(final.buffered_frames, expected_frames)

                counts = final.cameras[0]
                self.assertIsInstance(counts, CameraCounts)
                self.assertEqual(counts.expected, expected_frames)
                self.assertEqual(counts.received, expected_frames)
                self.assertEqual(counts.saved, 0)
                self.assertEqual(counts.overtriggers, 0)

                review = controller.review(run_id)
                self.assertEqual(review['samples'], 3)
                self.assertEqual(review['roles'], roles)
                self.assertTrue(review['aligned'])
                self.assertEqual(
                    review['cameras'],
                    [{'slot': 'cam0', 'last_frame': expected_frames}],
                )

                frame_one = controller.review_frame(run_id, 'cam0', 1)
                self.assertIsInstance(frame_one, np.ndarray)
                self.assertEqual(
                    controller.review_pixel_format(run_id, 'cam0'),
                    'Mono8',
                )
                with self.assertRaises(ProjectError) as missing:
                    controller.review_frame(run_id, 'cam0', 999)
                self.assertEqual(missing.exception.status, 404)

                saved_snap = controller.save_review(run_id, [2])
                retained_frames = expected_frames - len(roles)
                self.assertFalse(saved_snap.review_pending)
                self.assertFalse(saved_snap.uses_project)
                self.assertEqual(saved_snap.buffered_frames, 0)
                self.assertEqual(saved_snap.cameras[0].saved, retained_frames)
                self.assertIsNotNone(saved_snap.first_image)

                run_dir = Path(saved_snap.output_directory)
                reloaded = load_experiment(
                    run_dir / 'experiment.yaml',
                    self.roots,
                )
                self.assertEqual(reloaded, plan)

                report = _load_yaml(
                    (run_dir / 'run.yaml').read_text(encoding='utf-8')
                )
                self.assertEqual(report['outcome'], 'success')
                self.assertEqual(report['capture_source'], 'simulated')
                self.assertFalse(report['review_pending'])
                self.assertEqual(report['removed_samples'], [2])

                columns, rows = _read_csv_rows(run_dir / 'frames.csv')
                self.assertEqual(columns, EXPECTED_INDEX_COLUMNS)
                self.assertEqual(len(rows), retained_frames)
                self.assertEqual(
                    {row['sample'] for row in rows},
                    {'1', '3'},
                )
                for row in rows:
                    self.assertTrue((run_dir / row['path']).is_file())

                first_disk = read_frame(run_dir / rows[0]['path'])
                self.assertTrue(np.array_equal(first_disk, frame_one))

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
        self.assertFalse(aborted.review_pending)
        self.assertEqual(aborted.buffered_frames, 0)
        self.assertGreaterEqual(aborted.discarded_frames, 1)
        with self.assertRaises(ProjectError) as no_review:
            controller.review('abort-discard')
        self.assertEqual(no_review.exception.status, 404)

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
        self.assertTrue(retained.review_pending)
        self.assertGreaterEqual(retained.buffered_frames, 1)
        self.assertEqual(retained.discarded_frames, 0)

        review = controller.review('abort-retain')
        self.assertFalse(review['aligned'])
        with self.assertRaises(ProjectError):
            controller.save_review('abort-retain', [1])

        saved = controller.save_review('abort-retain', [])
        self.assertFalse(saved.review_pending)
        self.assertEqual(saved.buffered_frames, 0)
        run_dir = Path(saved.output_directory)
        _, rows = _read_csv_rows(run_dir / 'frames.csv')
        self.assertEqual(len(rows), retained.buffered_frames)
        self.assertIn('unpaired_000001.tif', rows[0]['path'])

    def test_physical_start_ignores_short_software_start_timeout(self) -> None:
        # SimulatedDevices waits 0.2 s before physical start; start_timeout of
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
        self.assertTrue(final.review_pending)

        saved = controller.save_review('physical-run', [])
        self.assertEqual(saved.cameras[0].saved, 2)

    def test_hardware_timing_capture_and_save_review(self) -> None:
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
        self.assertTrue(final.review_pending)
        self.assertEqual(final.buffered_frames, 6)

        saved = controller.save_review('hardware-timing-run', [2])
        self.assertFalse(saved.review_pending)
        self.assertEqual(saved.buffered_frames, 0)
        self.assertEqual(saved.cameras[0].saved, 4)

        run_dir = Path(saved.output_directory)
        report = _load_yaml(
            (run_dir / 'run.yaml').read_text(encoding='utf-8')
        )
        self.assertEqual(report['outcome'], 'success')
        self.assertEqual(report['removed_samples'], [2])
        _, rows = _read_csv_rows(run_dir / 'frames.csv')
        self.assertEqual(len(rows), 4)
        self.assertEqual({row['sample'] for row in rows}, {'1', '3'})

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
            review_pending=False,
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
        self.assertIn('genicam', manifest['adapters'])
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
        self.assertTrue({'genicam', 'opensync'}.issubset(ids))

        genicam_cls = registry.camera('genicam')
        opensync_cls = registry.synchronizer('opensync')
        self.assertTrue(issubclass(genicam_cls, CameraAdapter))
        self.assertTrue(issubclass(opensync_cls, SynchronizerAdapter))
        self.assertIsInstance(
            selected_camera('genicam', registry)(),
            genicam_cls,
        )
        self.assertIs(
            selected_synchronizer('opensync', registry),
            opensync_cls,
        )
        self.assertIsInstance(genicam_cls.producer_paths(state), list)
        opensync_cls.validate_selector('opensync:SYNC001')

        with self.assertRaises(ProjectError):
            registry.camera('opensync')
        with self.assertRaises(ProjectError):
            registry.synchronizer('genicam')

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
            '        self.active_format = pixel_format\n\n'
            '    def _check_roi(self, roi, resolution):\n'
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
            '        self.state = "ARMED"\n\n'
            '    def start(self):\n'
            '        self.state = "RUNNING"\n\n'
            '    def status(self):\n'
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
            self.assertFalse(hasattr(connected, 'disarm_sequence'))
            self.assertEqual(connected.stop(), 'IDLE')
            self.assertEqual(connected.stop_calls, 1)
        self.assertEqual(sync.closed_status, 'IDLE')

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

    def test_cli_run_simulate_creates_finalized_dataset(self) -> None:
        yaml_path = self._write_fast_experiment()
        stdout = io.StringIO()
        stderr = io.StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(
                [
                    'run',
                    str(yaml_path),
                    '--simulate',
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
        self.assertFalse(report['review_pending'])
        self.assertEqual(report['capture_source'], 'simulated')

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


if __name__ == '__main__':
    unittest.main()
