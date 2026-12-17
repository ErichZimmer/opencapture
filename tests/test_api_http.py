import csv
import io
import os
import shutil
import tempfile
import time
import unittest
import uuid
from pathlib import Path

import numpy as np
from PIL import Image
from ruamel.yaml import YAML

import opencapture
from opencapture.app import create_app
from opencapture.dataset import read_frame
from opencapture.user_state import UserState


__all__ = [
    'TestAcquisitionLifecycle',
    'TestCalibrationLifecycle',
    'TestProfilesAndAdapters',
    'TestProjectsLifecycle',
    'TestWorkspaceBasics',
]

_ENV_KEYS = (
    'OPENCAPTURE_HOST_LOCK',
    'OPENCAPTURE_PROJECT_ROOT',
    'OPENCAPTURE_PROFILE_ROOT',
)
_SAMPLES_ROOT = Path(opencapture.__file__).resolve().parent / 'samples'


class _HttpApiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        root = Path(self.temp_dir.name)
        self.projects_dir = root / 'projects'
        self.state_dir = root / 'state'
        self.lock_path = root / 'host.lock'

        saved_env = {key: os.environ.get(key) for key in _ENV_KEYS}
        self.addCleanup(self._restore_env, saved_env)

        os.environ['OPENCAPTURE_HOST_LOCK'] = str(self.lock_path)
        os.environ.pop('OPENCAPTURE_PROJECT_ROOT', None)
        os.environ.pop('OPENCAPTURE_PROFILE_ROOT', None)

        self.state = UserState(self.state_dir)
        self.app = create_app(
            self.projects_dir,
            demo=True,
            user_state=self.state,
        )
        self.client = self.app.test_client()

    @staticmethod
    def _restore_env(saved_env: dict[str, str | None]) -> None:
        for key, value in saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def copy_sample(self, name: str) -> Path:
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        destination = self.projects_dir / name
        shutil.copytree(_SAMPLES_ROOT / name, destination)
        return destination

    def open_sample(self, name: str) -> dict:
        folder = self.copy_sample(name)
        response = self.client.post(
            '/api/projects/open',
            json={'path': str(folder)},
        )
        self.assertEqual(
            response.status_code,
            200,
            response.get_data(as_text=True),
        )
        return response.get_json()

    def assert_png(self, response) -> tuple[int, int]:
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, 'image/png')
        with Image.open(io.BytesIO(response.data)) as image:
            self.assertEqual(image.format, 'PNG')
            return image.size

    def poll_json(
        self,
        url: str,
        predicate,
        *,
        timeout: float = 10.0,
        interval: float = 0.02,
    ) -> dict:
        deadline = time.monotonic() + timeout
        last_payload = None

        while time.monotonic() < deadline:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            last_payload = response.get_json()
            if predicate(last_payload):
                return last_payload
            time.sleep(interval)

        self.fail(
            f'Timed out polling {url}; last payload: {last_payload!r}'
        )


class TestWorkspaceBasics(_HttpApiTestCase):
    def test_workspace_html_static_js_and_api_cache_headers(self) -> None:
        root_response = self.client.get('/')
        self.assertEqual(root_response.status_code, 200)
        self.assertTrue(
            root_response.content_type.startswith('text/html')
        )
        body = root_response.get_data(as_text=True)
        self.assertIn('<!doctype html>', body.lower())
        self.assertIn('<title>OpenCapture</title>', body)

        script_response = self.client.get('/static/src/app.js')
        self.assertEqual(script_response.status_code, 200)
        self.assertEqual(script_response.mimetype, 'text/javascript')

        api_response = self.client.get('/api/projects')
        self.assertEqual(api_response.status_code, 200)
        self.assertIn(
            'no-store',
            api_response.headers.get('Cache-Control', ''),
        )

    def test_removed_legacy_folder_routes_return_404(self) -> None:
        legacy_get = self.client.get('/api/folders')
        self.assertEqual(legacy_get.status_code, 404)
        self.assertEqual(legacy_get.mimetype, 'application/json')
        self.assertIn('error', legacy_get.get_json())
        self.assertIn(
            'no-store',
            legacy_get.headers.get('Cache-Control', ''),
        )

        legacy_post = self.client.post('/api/folders/browse', json={})
        self.assertEqual(legacy_post.status_code, 404)
        self.assertEqual(legacy_post.mimetype, 'application/json')
        self.assertIn('error', legacy_post.get_json())

    def test_folder_picker_rejects_legacy_and_invalid_fields(self) -> None:
        legacy_initial = self.client.post(
            '/api/folders/pick',
            json={'initial': str(self.projects_dir)},
        )
        self.assertEqual(legacy_initial.status_code, 422)
        self.assertIn('error', legacy_initial.get_json())

        bad_purpose = self.client.post(
            '/api/folders/pick',
            json={'purpose': 'export'},
        )
        self.assertEqual(bad_purpose.status_code, 422)
        self.assertIn('error', bad_purpose.get_json())

        bad_id = self.client.post(
            '/api/folders/pick',
            json={'purpose': 'parent', 'id': 'not-a-uuid'},
        )
        self.assertEqual(bad_id.status_code, 422)
        self.assertIn('error', bad_id.get_json())

        missing = self.client.get(f'/api/folders/pick/{uuid.uuid4()}')
        self.assertEqual(missing.status_code, 410)
        self.assertIn('error', missing.get_json())

        cancel = self.client.delete(f'/api/folders/pick/{uuid.uuid4()}')
        self.assertEqual(cancel.status_code, 204)

    def test_malformed_json_and_unknown_project_return_clean_errors(
        self,
    ) -> None:
        malformed = self.client.post(
            '/api/projects',
            data='{not valid json',
            content_type='application/json',
        )
        self.assertEqual(malformed.status_code, 400)
        self.assertEqual(malformed.mimetype, 'application/json')
        self.assertIn('error', malformed.get_json())

        wrong_type = self.client.post(
            '/api/projects',
            data='plain text body',
            content_type='text/plain',
        )
        self.assertEqual(wrong_type.status_code, 415)
        self.assertEqual(wrong_type.mimetype, 'application/json')
        self.assertIn('error', wrong_type.get_json())

        missing_project = self.client.get('/api/projects/no-such-project')
        self.assertEqual(missing_project.status_code, 404)
        self.assertEqual(missing_project.mimetype, 'application/json')
        self.assertIn('error', missing_project.get_json())

        missing_update = self.client.put(
            '/api/projects/no-such-project/settings',
            json={'revision': 1, 'settings': {'notes': 'test'}},
        )
        self.assertEqual(missing_update.status_code, 404)
        self.assertIn('error', missing_update.get_json())

        missing_summary = self.client.get(
            '/api/projects/no-such-project/capture/summary',
        )
        self.assertEqual(missing_summary.status_code, 404)
        self.assertIn('error', missing_summary.get_json())


class TestProjectsLifecycle(_HttpApiTestCase):
    def test_open_and_list_bundled_examples(self) -> None:
        jet = self.open_sample('jet-experiment')
        wake = self.open_sample('wake-experiment')

        self.assertEqual(jet['project']['id'], 'jet-experiment')
        self.assertEqual(wake['project']['id'], 'wake-experiment')
        self.assertTrue(jet['demo'])
        self.assertTrue(wake['demo'])

        listed = self.client.get('/api/projects')
        self.assertEqual(listed.status_code, 200)
        index = listed.get_json()
        self.assertTrue(index['demo'])
        self.assertEqual(index['defaultId'], 'jet-experiment')
        self.assertEqual(
            [row['id'] for row in index['projects']],
            ['jet-experiment', 'wake-experiment'],
        )

        registry = self.client.get('/api/projects/registry/entries')
        self.assertEqual(registry.status_code, 200)
        self.assertEqual(
            [row['id'] for row in registry.get_json()['projects']],
            ['jet-experiment', 'wake-experiment'],
        )

        for project_id, mode in (
            ('jet-experiment', 'double_exposure_ab'),
            ('wake-experiment', 'single_exposure'),
        ):
            loaded = self.client.get(f'/api/projects/{project_id}')
            self.assertEqual(loaded.status_code, 200)
            payload = loaded.get_json()
            self.assertEqual(payload['project']['id'], project_id)
            self.assertEqual(payload['project']['acquisition']['mode'], mode)

        bad_open = self.client.post(
            '/api/projects/open',
            json={'path': 'relative/not/allowed'},
        )
        self.assertEqual(bad_open.status_code, 422)
        self.assertIn('error', bad_open.get_json())

    def test_create_projects_with_layouts_and_validation(self) -> None:
        single_resp = self.client.post(
            '/api/projects',
            json={
                'name': 'Single Layout Run',
                'projectType': 'Planar',
                'imageLayout': 'Single folder',
            },
        )
        self.assertEqual(single_resp.status_code, 201)
        single = single_resp.get_json()
        self.assertEqual(single['project']['imageLayout'], 'Single folder')
        manifest = Path(single['projectPath']) / 'project.json'
        self.assertTrue(manifest.is_file())

        creation_id = str(uuid.uuid4())
        per_cam_payload = {
            'name': 'Per Camera Run',
            'projectType': 'Stereo',
            'imageLayout': 'Per camera',
            'creationId': creation_id,
        }
        per_cam_resp = self.client.post('/api/projects', json=per_cam_payload)
        self.assertEqual(per_cam_resp.status_code, 201)
        per_cam = per_cam_resp.get_json()
        self.assertEqual(per_cam['project']['imageLayout'], 'Per camera')
        self.assertEqual(per_cam['project']['projectType'], 'Stereo')

        idempotent = self.client.post('/api/projects', json=per_cam_payload)
        self.assertEqual(idempotent.status_code, 200)
        self.assertEqual(
            idempotent.get_json()['project']['id'],
            per_cam['project']['id'],
        )

        diverged = self.client.post(
            '/api/projects',
            json={**per_cam_payload, 'projectType': 'Planar'},
        )
        self.assertEqual(diverged.status_code, 409)

        duplicate_name = self.client.post(
            '/api/projects',
            json={'name': 'single layout run'},
        )
        self.assertEqual(duplicate_name.status_code, 409)

        invalid_layout = self.client.post(
            '/api/projects',
            json={'name': 'Bad Layout', 'imageLayout': 'Flat folders'},
        )
        self.assertEqual(invalid_layout.status_code, 422)

        blank_name = self.client.post('/api/projects', json={'name': '   '})
        self.assertEqual(blank_name.status_code, 422)

    def test_update_project_sections_and_error_guards(self) -> None:
        workspace = self.open_sample('jet-experiment')
        project_id = workspace['project']['id']
        rev = workspace['project']['revision']
        profile_rev = workspace['profileRevision']

        layout_reject = self.client.put(
            f'/api/projects/{project_id}/settings',
            json={
                'revision': rev,
                'settings': {'imageLayout': 'Per camera'},
            },
        )
        self.assertEqual(layout_reject.status_code, 422)

        settings_resp = self.client.put(
            f'/api/projects/{project_id}/settings',
            json={
                'revision': rev,
                'settings': {
                    'operator': 'Dr. Researcher',
                    'experimentId': 'EXP-42',
                    'notes': 'Updated via HTTP API.',
                },
            },
        )
        self.assertEqual(settings_resp.status_code, 200)
        workspace = settings_resp.get_json()
        self.assertEqual(workspace['project']['revision'], rev + 1)
        self.assertEqual(workspace['project']['operator'], 'Dr. Researcher')
        stale_rev = rev
        rev = workspace['project']['revision']

        stale_resp = self.client.put(
            f'/api/projects/{project_id}/settings',
            json={'revision': stale_rev, 'settings': {'notes': 'stale'}},
        )
        self.assertEqual(stale_resp.status_code, 409)

        acquisition = {
            **workspace['project']['acquisition'],
            'sampleCount': 12,
            'repetitionFrequencyHz': 5,
            'sendLive': False,
        }
        acq_resp = self.client.put(
            f'/api/projects/{project_id}/acquisition',
            json={'revision': rev, 'acquisition': acquisition},
        )
        self.assertEqual(acq_resp.status_code, 200)
        workspace = acq_resp.get_json()
        self.assertEqual(workspace['project']['revision'], rev + 1)
        self.assertEqual(
            workspace['project']['acquisition']['sampleCount'],
            12,
        )
        self.assertFalse(workspace['project']['acquisition']['sendLive'])
        rev = workspace['project']['revision']

        bad_prefs = self.client.put(
            f'/api/projects/{project_id}/preferences',
            json={'revision': rev, 'preferences': ['not-a-dict']},
        )
        self.assertEqual(bad_prefs.status_code, 422)

        prefs_resp = self.client.put(
            f'/api/projects/{project_id}/preferences',
            json={
                'revision': rev,
                'preferences': {
                    'showFrameFilename': True,
                    'autoscaleImages': True,
                },
            },
        )
        self.assertEqual(prefs_resp.status_code, 200)
        workspace = prefs_resp.get_json()
        self.assertEqual(workspace['project']['revision'], rev + 1)
        self.assertTrue(
            workspace['project']['preferences']['autoscaleImages']
        )
        rev = workspace['project']['revision']

        bad_cal = self.client.put(
            f'/api/projects/{project_id}/calibration',
            json={'revision': rev, 'calibration': 'invalid'},
        )
        self.assertEqual(bad_cal.status_code, 422)

        cal_resp = self.client.put(
            f'/api/projects/{project_id}/calibration',
            json={
                'revision': rev,
                'calibration': {
                    'timing': 'triggered',
                    'retain': False,
                    'rateHz': 4,
                    'z': 12.5,
                    'units': 'mm',
                    'camera': 'cam0',
                },
            },
        )
        self.assertEqual(cal_resp.status_code, 200)
        workspace = cal_resp.get_json()
        self.assertEqual(workspace['project']['revision'], rev + 1)
        self.assertEqual(workspace['project']['calibration']['z'], 12.5)
        rev = workspace['project']['revision']

        camera = workspace['project']['cameras'][0]
        roi_payload = {
            'slot': camera['slot'],
            'deviceId': camera['deviceId'],
            'bounds': {'xStart': 0, 'yStart': 0, 'xEnd': 640, 'yEnd': 480},
            'exposureUs': 450,
            'bitDepth': 'Mono8',
            'gainDb': 6,
            'sensorBinning': False,
        }
        roi_no_profile = self.client.put(
            f'/api/projects/{project_id}/roi',
            json={'revision': rev, 'roi': roi_payload},
        )
        self.assertEqual(roi_no_profile.status_code, 422)

        roi_resp = self.client.put(
            f'/api/projects/{project_id}/roi',
            json={
                'revision': rev,
                'profileRevision': profile_rev,
                'roi': roi_payload,
            },
        )
        self.assertEqual(roi_resp.status_code, 200)
        workspace = roi_resp.get_json()
        self.assertEqual(workspace['project']['revision'], rev + 1)
        self.assertEqual(workspace['cameraFiles']['cam0']['exposureUs'], 450)
        self.assertEqual(
            workspace['cameraFiles']['cam0']['roi'],
            roi_payload['bounds'],
        )
        rev = workspace['project']['revision']

        updated_cameras = [
            {
                'deviceId': camera['deviceId'],
                'profileId': 'camera-aca2500-60um',
                'slot': 'cam0',
            },
        ]
        cams_no_profile = self.client.put(
            f'/api/projects/{project_id}/cameras',
            json={'revision': rev, 'cameras': updated_cameras},
        )
        self.assertEqual(cams_no_profile.status_code, 422)

        cams_resp = self.client.put(
            f'/api/projects/{project_id}/cameras',
            json={
                'revision': rev,
                'profileRevision': profile_rev,
                'cameras': updated_cameras,
            },
        )
        self.assertEqual(cams_resp.status_code, 200)
        workspace = cams_resp.get_json()
        self.assertEqual(workspace['project']['revision'], rev + 1)
        self.assertEqual(
            workspace['project']['cameras'][0]['profileId'],
            'camera-aca2500-60um',
        )
        rev = workspace['project']['revision']

        updated_sync = {
            **workspace['project']['synchronizer'],
            'laserProfileId': 'laser-openlds',
            'outputs': [
                'diode-1',
                'unassigned',
                'unassigned',
                'unassigned',
                'camera-0',
                'unassigned',
                'unassigned',
                'unassigned',
            ],
            'trigger': 'rising',
        }
        sync_no_profile = self.client.put(
            f'/api/projects/{project_id}/synchronizer',
            json={'revision': rev, 'synchronizer': updated_sync},
        )
        self.assertEqual(sync_no_profile.status_code, 422)

        sync_resp = self.client.put(
            f'/api/projects/{project_id}/synchronizer',
            json={
                'revision': rev,
                'profileRevision': profile_rev,
                'synchronizer': updated_sync,
            },
        )
        self.assertEqual(sync_resp.status_code, 200)
        workspace = sync_resp.get_json()
        self.assertEqual(workspace['project']['revision'], rev + 1)
        self.assertEqual(workspace['assignedLaser']['id'], 'laser-openlds')
        self.assertEqual(
            workspace['project']['synchronizer']['trigger'],
            'rising',
        )

        unknown_section = self.client.put(
            f'/api/projects/{project_id}/nonexistent',
            json={'revision': workspace['project']['revision']},
        )
        self.assertEqual(unknown_section.status_code, 404)

    def test_remove_projects_preserving_and_deleting_data(self) -> None:
        keep_resp = self.client.post(
            '/api/projects',
            json={'name': 'Keep On Disk'},
        )
        delete_resp = self.client.post(
            '/api/projects',
            json={'name': 'Delete From Disk'},
        )
        self.assertEqual(keep_resp.status_code, 201)
        self.assertEqual(delete_resp.status_code, 201)

        keep = keep_resp.get_json()
        delete = delete_resp.get_json()
        keep_id = keep['project']['id']
        delete_id = delete['project']['id']
        keep_path = Path(keep['projectPath'])
        delete_path = Path(delete['projectPath'])

        missing_paths = self.client.post(
            '/api/projects/remove',
            json={'ids': [delete_id], 'removeData': True},
        )
        self.assertEqual(missing_paths.status_code, 422)

        unregister = self.client.post(
            '/api/projects/remove',
            json={'ids': [keep_id], 'removeData': False},
        )
        self.assertEqual(unregister.status_code, 200)
        self.assertEqual(
            unregister.get_json(),
            {'removed': [keep_id], 'errors': []},
        )
        self.assertTrue((keep_path / 'project.json').is_file())

        remove_data = self.client.post(
            '/api/projects/remove',
            json={
                'ids': [delete_id],
                'removeData': True,
                'paths': {delete_id: str(delete_path)},
            },
        )
        self.assertEqual(remove_data.status_code, 200)
        self.assertEqual(
            remove_data.get_json(),
            {'removed': [delete_id], 'errors': []},
        )
        self.assertFalse(delete_path.exists())

        listed = self.client.get('/api/projects').get_json()
        self.assertEqual(listed['projects'], [])


class TestProfilesAndAdapters(_HttpApiTestCase):
    def test_seeded_profiles_and_crud_lifecycle(self) -> None:
        initial = self.client.get('/api/profiles')
        self.assertEqual(initial.status_code, 200)
        library = initial.get_json()
        rev = library['revision']

        cam_ids = {row['id'] for row in library['cameraProfiles']}
        sync_ids = {row['id'] for row in library['profiles']}
        laser_ids = {row['id'] for row in library['laserProfiles']}
        self.assertIn('camera-a2a1920-160umbas', cam_ids)
        self.assertIn('camera-aca2500-60um', cam_ids)
        self.assertIn('sync-standard', sync_ids)
        self.assertIn('laser-evergreen', laser_ids)
        self.assertIn('laser-openlds', laser_ids)

        custom_cam = {
            'name': 'Bench Camera 1000',
            'adapter': 'genicam',
            'resolutionX': 1280,
            'resolutionY': 1024,
            'bitDepths': ['Mono8', 'Mono12'],
            'minGainDb': 0,
            'maxGainDb': 24,
            'sensorBinning': True,
            'minExposureUs': 50,
            'maxExposureUs': 500000,
            'defaultExposureUs': 250,
            'timingByDepth': {
                'Mono8': {'minInterframeUs': 80, 'maxFrameRateHz': 120},
                'Mono12': {'minInterframeUs': 140, 'maxFrameRateHz': 60},
            },
        }
        create_cam = self.client.put(
            '/api/profiles/cameraProfiles/custom-bench-cam',
            json={'revision': rev, 'profile': custom_cam},
        )
        self.assertEqual(create_cam.status_code, 200)
        library = create_cam.get_json()
        self.assertEqual(library['revision'], rev + 1)
        stale_rev = rev
        rev = library['revision']

        stale_cam = self.client.put(
            '/api/profiles/cameraProfiles/custom-bench-cam',
            json={
                'revision': stale_rev,
                'profile': {**custom_cam, 'resolutionX': 640},
            },
        )
        self.assertEqual(stale_cam.status_code, 409)

        update_cam = self.client.put(
            '/api/profiles/cameraProfiles/custom-bench-cam',
            json={
                'revision': rev,
                'profile': {**custom_cam, 'name': 'Bench Camera 1000 v2'},
            },
        )
        self.assertEqual(update_cam.status_code, 200)
        library = update_cam.get_json()
        self.assertEqual(library['revision'], rev + 1)
        rev = library['revision']

        bad_adapter = self.client.put(
            '/api/profiles/cameraProfiles/invalid-adapter-cam',
            json={
                'revision': rev,
                'profile': {**custom_cam, 'adapter': 'missing-driver'},
            },
        )
        self.assertEqual(bad_adapter.status_code, 422)

        custom_sync = {
            'name': 'Lab Sync 4ch',
            'adapter': 'opensync',
            'outputChannels': 4,
            'externalTrigger': True,
            'externalGate': False,
            'minInternalRateHz': 1,
            'maxInternalRateHz': 5000,
        }
        create_sync = self.client.put(
            '/api/profiles/profiles/custom-lab-sync',
            json={'revision': rev, 'profile': custom_sync},
        )
        self.assertEqual(create_sync.status_code, 200)
        rev = create_sync.get_json()['revision']

        bad_sync = self.client.put(
            '/api/profiles/profiles/bad-sync',
            json={
                'revision': rev,
                'profile': {**custom_sync, 'outputChannels': 0},
            },
        )
        self.assertEqual(bad_sync.status_code, 422)

        custom_laser = {
            'name': 'Lab Diode 532',
            'kind': 'diode',
            'minSeparationUs': 2,
            'maxSeparationUs': 10000,
            'minDurationUs': 1,
            'maxDurationUs': 500,
            'minFrequencyHz': 1,
            'maxFrequencyHz': 200,
        }
        create_laser = self.client.put(
            '/api/profiles/laserProfiles/custom-diode-laser',
            json={'revision': rev, 'profile': custom_laser},
        )
        self.assertEqual(create_laser.status_code, 200)
        rev = create_laser.get_json()['revision']

        bad_laser = self.client.put(
            '/api/profiles/laserProfiles/bad-laser',
            json={
                'revision': rev,
                'profile': {'name': 'Bad', 'kind': 'unsupported'},
            },
        )
        self.assertEqual(bad_laser.status_code, 422)

        stale_delete = self.client.delete(
            '/api/profiles/laserProfiles/custom-diode-laser',
            json={'revision': stale_rev},
        )
        self.assertEqual(stale_delete.status_code, 409)

        for category, identifier in (
            ('cameraProfiles', 'custom-bench-cam'),
            ('profiles', 'custom-lab-sync'),
            ('laserProfiles', 'custom-diode-laser'),
        ):
            deleted = self.client.delete(
                f'/api/profiles/{category}/{identifier}',
                json={'revision': rev},
            )
            self.assertEqual(deleted.status_code, 200)
            library = deleted.get_json()
            self.assertEqual(library['revision'], rev + 1)
            self.assertNotIn(
                identifier,
                {row['id'] for row in library[category]},
            )
            rev = library['revision']

        unknown_category = self.client.put(
            '/api/profiles/unknownCategory/item',
            json={'revision': rev, 'profile': {}},
        )
        self.assertEqual(unknown_category.status_code, 404)

    def test_adapters_library_and_project_devices_endpoints(self) -> None:
        adapters_resp = self.client.get('/api/adapters')
        self.assertEqual(adapters_resp.status_code, 200)
        adapters_data = adapters_resp.get_json()
        for key in ('devices', 'cameraDevices', 'issues', 'producers'):
            self.assertIn(key, adapters_data)
            self.assertIsInstance(adapters_data[key], list)

        library_resp = self.client.get('/api/adapters/library')
        self.assertEqual(library_resp.status_code, 200)
        library_data = library_resp.get_json()
        self.assertIn('revision', library_data)
        self.assertIn('adapters', library_data)
        adapter_ids = {row['id'] for row in library_data['adapters']}
        self.assertIn('genicam', adapter_ids)
        self.assertIn('opensync', adapter_ids)

        workspace = self.open_sample('jet-experiment')
        project_id = workspace['project']['id']
        devices_resp = self.client.get(f'/api/projects/{project_id}/devices')
        self.assertEqual(devices_resp.status_code, 200)
        devices_data = devices_resp.get_json()
        opensync = devices_data['opensync']
        self.assertIn('devices', opensync)
        self.assertIn('cameraDevices', opensync)
        self.assertTrue(len(opensync['devices']) >= 1)
        self.assertTrue(len(opensync['cameraDevices']) >= 1)


class TestAcquisitionLifecycle(_HttpApiTestCase):
    def test_capture_summary_updates_for_depth_binning_and_roi(self) -> None:
        workspace = self.open_sample('jet-experiment')
        project_id = workspace['project']['id']
        camera = workspace['project']['cameras'][0]
        rev = workspace['project']['revision']
        profile_rev = workspace['profileRevision']

        summary_resp = self.client.get(
            f'/api/projects/{project_id}/capture/summary',
        )
        self.assertEqual(summary_resp.status_code, 200)
        summary = summary_resp.get_json()
        self.assertEqual(summary['mode'], 'double_exposure_ab')
        self.assertEqual(summary['camera_count'], 1)
        self.assertEqual(summary['samples'], 100)
        self.assertEqual(summary['frames_per_sample'], 2)
        self.assertEqual(summary['total_images'], 200)
        self.assertEqual(
            summary['expected_ram_bytes'],
            1920 * 1200 * 1 * 200,
        )

        mono12 = self.client.put(
            f'/api/projects/{project_id}/roi',
            json={
                'revision': rev,
                'profileRevision': profile_rev,
                'roi': {
                    'slot': camera['slot'],
                    'deviceId': camera['deviceId'],
                    'bounds': None,
                    'exposureUs': 300,
                    'bitDepth': 'Mono12',
                    'gainDb': 0,
                    'sensorBinning': False,
                },
            },
        )
        self.assertEqual(mono12.status_code, 200)
        rev = mono12.get_json()['project']['revision']

        summary_12 = self.client.get(
            f'/api/projects/{project_id}/capture/summary',
        ).get_json()
        self.assertEqual(
            summary_12['expected_ram_bytes'],
            1920 * 1200 * 2 * 200,
        )

        binned = self.client.put(
            f'/api/projects/{project_id}/roi',
            json={
                'revision': rev,
                'profileRevision': profile_rev,
                'roi': {
                    'slot': camera['slot'],
                    'deviceId': camera['deviceId'],
                    'bounds': None,
                    'exposureUs': 300,
                    'bitDepth': 'Mono12',
                    'gainDb': 0,
                    'sensorBinning': True,
                },
            },
        )
        self.assertEqual(binned.status_code, 200)
        rev = binned.get_json()['project']['revision']

        summary_binned = self.client.get(
            f'/api/projects/{project_id}/capture/summary',
        ).get_json()
        self.assertEqual(
            summary_binned['expected_ram_bytes'],
            960 * 600 * 2 * 200,
        )

        cropped = self.client.put(
            f'/api/projects/{project_id}/roi',
            json={
                'revision': rev,
                'profileRevision': profile_rev,
                'roi': {
                    'slot': camera['slot'],
                    'deviceId': camera['deviceId'],
                    'bounds': {
                        'xStart': 0,
                        'yStart': 0,
                        'xEnd': 640,
                        'yEnd': 480,
                    },
                    'exposureUs': 300,
                    'bitDepth': 'Mono8',
                    'gainDb': 0,
                    'sensorBinning': False,
                },
            },
        )
        self.assertEqual(cropped.status_code, 200)

        summary_cropped = self.client.get(
            f'/api/projects/{project_id}/capture/summary',
        ).get_json()
        self.assertEqual(
            summary_cropped['expected_ram_bytes'],
            640 * 480 * 1 * 200,
        )

    def test_capture_timing_and_idle_apply(self) -> None:
        workspace = self.open_sample('jet-experiment')
        project_id = workspace['project']['id']
        rev = workspace['project']['revision']
        project_dir = Path(workspace['projectPath'])

        timing_resp = self.client.get(
            f'/api/projects/{project_id}/capture/timing',
        )
        self.assertEqual(timing_resp.status_code, 200)
        timing = timing_resp.get_json()
        self.assertEqual(timing['revision'], rev)
        self.assertIn('outputs', timing)
        self.assertIn('functions', timing)
        self.assertIn('clock_params', timing)
        self.assertIn('pulse_params', timing)

        active_channels = [
            channel
            for channel in timing['pulse_params'].values()
            if channel.get('state')
        ]
        self.assertGreaterEqual(len(active_channels), 5)
        for channel in active_channels:
            self.assertTrue(channel['data'])

        stale_apply = self.client.post(
            f'/api/projects/{project_id}/capture/apply',
            json={'revision': rev + 99, 'start': 'software'},
        )
        self.assertEqual(stale_apply.status_code, 409)

        apply_resp = self.client.post(
            f'/api/projects/{project_id}/capture/apply',
            json={'revision': rev, 'start': 'software'},
        )
        self.assertEqual(apply_resp.status_code, 200)
        applied = apply_resp.get_json()
        self.assertEqual(applied['source'], 'simulated')
        self.assertTrue(applied['ready'])
        self.assertIsInstance(applied['commands'], list)
        self.assertTrue((project_dir / 'synchronizer-timing.json').is_file())

    def test_recorded_capture_review_save_and_image_serving(self) -> None:
        workspace = self.open_sample('jet-experiment')
        project_id = workspace['project']['id']
        rev = workspace['project']['revision']

        acquisition = {
            **workspace['project']['acquisition'],
            'sampleCount': 4,
            'repetitionFrequencyHz': 15,
            'saveTiffs': True,
            'sendLive': False,
        }
        updated = self.client.put(
            f'/api/projects/{project_id}/acquisition',
            json={'revision': rev, 'acquisition': acquisition},
        )
        self.assertEqual(updated.status_code, 200)
        rev = updated.get_json()['project']['revision']

        run_id = str(uuid.uuid4())
        start_resp = self.client.post(
            f'/api/projects/{project_id}/capture/{run_id}',
            json={'revision': rev, 'start': 'software'},
        )
        self.assertEqual(start_resp.status_code, 201)
        self.assertEqual(start_resp.get_json()['run_id'], run_id)

        current_resp = self.client.get(
            f'/api/projects/{project_id}/capture/current',
        )
        self.assertEqual(current_resp.status_code, 200)
        self.assertEqual(current_resp.get_json()['run']['run_id'], run_id)

        finalized = self.poll_json(
            f'/api/projects/{project_id}/capture/{run_id}',
            lambda data: data.get('state') == 'Finalized',
        )
        self.assertEqual(finalized['outcome'], 'success')
        self.assertTrue(finalized['review_pending'])
        self.assertEqual(finalized['buffered_frames'], 8)
        self.assertEqual(finalized['completed_samples'], 4)
        self.assertFalse(finalized['cleanup_required'])

        review_resp = self.client.get(
            f'/api/projects/{project_id}/capture/{run_id}/review',
        )
        self.assertEqual(review_resp.status_code, 200)
        review = review_resp.get_json()
        self.assertEqual(review['samples'], 4)
        self.assertEqual(review['roles'], ['A', 'B'])
        self.assertTrue(review['aligned'])
        self.assertEqual(
            review['cameras'],
            [{'slot': 'cam0', 'last_frame': 8}],
        )

        frame_resp = self.client.get(
            f'/api/projects/{project_id}/capture/{run_id}/review/cam0/1',
        )
        self.assert_png(frame_resp)
        self.assertIn(
            'no-store',
            frame_resp.headers.get('Cache-Control', ''),
        )

        save_resp = self.client.post(
            f'/api/projects/{project_id}/capture/{run_id}/review/save',
            json={'removed_samples': [2]},
        )
        self.assertEqual(save_resp.status_code, 200)
        saved = save_resp.get_json()
        self.assertFalse(saved['review_pending'])
        self.assertEqual(saved['buffered_frames'], 0)
        self.assertEqual(saved['cameras'][0]['saved'], 6)
        self.assertIn('image_folder', saved)
        self.assertIn('image', saved)

        run_dir = Path(saved['output_directory'])
        experiment_path = run_dir / 'experiment.yaml'
        report_path = run_dir / 'run.yaml'
        index_path = run_dir / 'frames.csv'
        self.assertTrue(experiment_path.is_file())
        self.assertTrue(report_path.is_file())
        self.assertTrue(index_path.is_file())

        loader = YAML(typ='safe', pure=True)
        experiment_doc = loader.load(
            experiment_path.read_text(encoding='utf-8'),
        )
        self.assertEqual(experiment_doc['capture']['samples'], 4)

        report_doc = loader.load(report_path.read_text(encoding='utf-8'))
        self.assertEqual(report_doc['outcome'], 'success')
        self.assertEqual(report_doc['removed_samples'], [2])

        with index_path.open(encoding='utf-8', newline='') as handle:
            rows = list(csv.DictReader(handle))

        self.assertEqual(len(rows), 6)
        saved_samples = {int(row['sample']) for row in rows}
        self.assertEqual(saved_samples, {1, 3, 4})

        for row in rows:
            tiff_path = run_dir / row['path']
            self.assertTrue(tiff_path.is_file())
            frame = read_frame(tiff_path)
            self.assertEqual(frame.ndim, 2)

        image_folder = saved['image_folder']
        files_resp = self.client.get(
            f'/api/projects/{project_id}/files',
            query_string={'path': f'{image_folder}/images'},
        )
        self.assertEqual(files_resp.status_code, 200)
        file_entries = files_resp.get_json()['entries']
        self.assertEqual(len(file_entries), 6)

        first_row = rows[0]
        first_disk_tiff = run_dir / first_row['path']
        image_rel = saved['image']

        preview_by_path = self.client.get(
            f'/api/projects/{project_id}/file',
            query_string={'path': image_rel, 'preview': '1'},
        )
        self.assert_png(preview_by_path)

        preview_by_index = self.client.get(
            f'/api/projects/{project_id}/file',
            query_string={
                'folder': image_folder,
                'camera': first_row['camera_slot'],
                'order': first_row['acquisition_order'],
                'preview': '1',
            },
        )
        self.assert_png(preview_by_index)

        viewer_html = self.client.get(
            f'/api/projects/{project_id}/file',
            query_string={'path': image_rel, 'view': '1'},
        )
        self.assertEqual(viewer_html.status_code, 200)
        self.assertTrue(viewer_html.content_type.startswith('text/html'))

        download_resp = self.client.get(
            f'/api/projects/{project_id}/file',
            query_string={'path': image_rel},
        )
        self.assertEqual(download_resp.status_code, 200)
        self.assertIn(
            'attachment',
            download_resp.headers.get('Content-Disposition', ''),
        )

        downloaded_path = Path(self.temp_dir.name) / 'downloaded.tif'
        downloaded_path.write_bytes(download_resp.data)
        self.assertTrue(
            np.array_equal(
                read_frame(downloaded_path),
                read_frame(first_disk_tiff),
            )
        )

    def test_stop_during_capture_finalizes_as_operator_abort(self) -> None:
        workspace = self.open_sample('wake-experiment')
        project_id = workspace['project']['id']
        rev = workspace['project']['revision']

        acquisition = {
            **workspace['project']['acquisition'],
            'sampleCount': 50,
            'repetitionFrequencyHz': 1,
            'keepIncompleteCapture': False,
            'saveTiffs': True,
            'sendLive': False,
        }
        updated = self.client.put(
            f'/api/projects/{project_id}/acquisition',
            json={'revision': rev, 'acquisition': acquisition},
        )
        self.assertEqual(updated.status_code, 200)
        rev = updated.get_json()['project']['revision']

        run_id = str(uuid.uuid4())
        started = self.client.post(
            f'/api/projects/{project_id}/capture/{run_id}',
            json={'revision': rev, 'start': 'software'},
        )
        self.assertEqual(started.status_code, 201)

        self.poll_json(
            f'/api/projects/{project_id}/capture/{run_id}',
            lambda data: data.get('state') in ('Armed', 'Acquiring'),
        )

        stop_resp = self.client.post(
            f'/api/projects/{project_id}/capture/{run_id}/stop',
            json={},
        )
        self.assertEqual(stop_resp.status_code, 200)
        self.assertTrue(stop_resp.get_json()['stop_requested'])

        finalized = self.poll_json(
            f'/api/projects/{project_id}/capture/{run_id}',
            lambda data: data.get('state') == 'Finalized',
        )
        self.assertEqual(finalized['outcome'], 'abort')
        self.assertEqual(finalized['abort_source'], 'operator')
        self.assertTrue(finalized['stop_requested'])
        self.assertFalse(finalized['cleanup_required'])
        self.assertFalse(finalized['review_pending'])


class TestCalibrationLifecycle(_HttpApiTestCase):
    def _close_session(self, project_id: str, token: str) -> None:
        self.client.post(
            f'/api/projects/{project_id}/calibration/{token}/close',
            json={},
        )

    def test_calibration_preview_timed_capture_remove_save_and_archive(
        self,
    ) -> None:
        workspace = self.open_sample('jet-experiment')
        project_id = workspace['project']['id']
        project_dir = Path(workspace['projectPath'])
        token = str(uuid.uuid4())
        base = f'/api/projects/{project_id}/calibration/{token}'

        initial_saved = self.client.get(
            f'/api/projects/{project_id}/calibration/saved',
        )
        self.assertEqual(initial_saved.status_code, 200)
        self.assertEqual(len(initial_saved.get_json()['groups']), 1)

        opened = self.client.post(base, json={'retain': True})
        self.assertEqual(opened.status_code, 200)
        self.addCleanup(self._close_session, project_id, token)

        session = opened.get_json()
        self.assertEqual(session['state'], 'idle')
        self.assertEqual(session['source'], 'Fixture cameras')
        self.assertTrue(session['canAcquire'])
        self.assertTrue(session['supportsTrigger'])
        self.assertEqual(session['groups'], [])
        self.assertEqual(len(session['savedGroups']), 1)

        conflict = self.client.post(
            f'/api/projects/{project_id}/calibration/{uuid.uuid4()}',
            json={'retain': True},
        )
        self.assertEqual(conflict.status_code, 409)

        preview_resp = self.client.post(f'{base}/preview/cam0', json={})
        width, height = self.assert_png(preview_resp)
        self.assertGreater(width, 0)
        self.assertGreater(height, 0)
        self.assertIn(
            'no-store',
            preview_resp.headers.get('Cache-Control', ''),
        )

        after_preview = self.client.get(base).get_json()
        self.assertEqual(after_preview['groups'], [])

        settings_resp = self.client.post(
            f'{base}/settings',
            json={'z': 2.5, 'units': 'mm'},
        )
        self.assertEqual(settings_resp.status_code, 200)

        started = self.client.post(
            f'{base}/start',
            json={'mode': 'timed', 'rate': 25},
        )
        self.assertEqual(started.status_code, 200)
        self.assertEqual(started.get_json()['state'], 'timed')

        captured = self.poll_json(
            base,
            lambda data: len(data.get('groups', [])) >= 2,
        )
        self.assertGreaterEqual(len(captured['groups']), 2)

        stopped_resp = self.client.post(f'{base}/stop', json={})
        self.assertEqual(stopped_resp.status_code, 200)
        stopped = stopped_resp.get_json()
        self.assertEqual(stopped['state'], 'idle')
        captured_count = len(stopped['groups'])
        self.assertGreaterEqual(captured_count, 2)

        unsaved_group = stopped['groups'][0]['number']
        pending_frame = self.client.get(
            f'{base}/frame/cam0',
            query_string={'group': str(unsaved_group)},
        )
        self.assert_png(pending_frame)

        removed_resp = self.client.post(
            f'{base}/remove',
            json={'number': unsaved_group},
        )
        self.assertEqual(removed_resp.status_code, 200)
        remaining = removed_resp.get_json()['groups']
        expected_saved_count = captured_count - 1
        self.assertEqual(len(remaining), expected_saved_count)
        self.assertNotIn(
            unsaved_group,
            {group['number'] for group in remaining},
        )

        saved_resp = self.client.post(f'{base}/save', json={})
        self.assertEqual(saved_resp.status_code, 200)
        after_save = saved_resp.get_json()
        self.assertEqual(after_save['groups'], [])
        self.assertEqual(len(after_save['savedGroups']), expected_saved_count)

        calibration_dir = project_dir / 'calibration'
        saved_tiffs = sorted(calibration_dir.glob('*.tiff'))
        self.assertEqual(len(saved_tiffs), expected_saved_count)
        for tiff_path in saved_tiffs:
            self.assertIn('_z2.5mm.tiff', tiff_path.name)
            self.assertEqual(read_frame(tiff_path).ndim, 2)

        archived_tiff = (
            project_dir
            / 'calibration_history'
            / 'calibration_0'
            / 'cam0_cal_00001.tiff'
        )
        self.assertTrue(archived_tiff.is_file())

        saved_list = self.client.get(
            f'/api/projects/{project_id}/calibration/saved',
        )
        self.assertEqual(saved_list.status_code, 200)
        saved_groups = saved_list.get_json()['groups']
        self.assertEqual(len(saved_groups), expected_saved_count)

        first_saved = saved_groups[0]
        first_frame = first_saved['frames'][0]
        saved_preview = self.client.get(
            f'/api/projects/{project_id}/calibration/saved/frame/cam0',
            query_string={
                'group': str(first_saved['number']),
                'setId': first_saved['setId'],
                'path': first_frame['path'],
            },
        )
        self.assert_png(saved_preview)

        closed = self.client.post(f'{base}/close', json={})
        self.assertEqual(closed.status_code, 200)
        self.assertEqual(closed.get_json(), {'state': 'closed'})

        after_close = self.client.get(base)
        self.assertEqual(after_close.status_code, 409)

    def test_calibration_triggered_mode_software_trigger_and_clear(
        self,
    ) -> None:
        workspace = self.open_sample('wake-experiment')
        project_id = workspace['project']['id']
        token = str(uuid.uuid4())
        base = f'/api/projects/{project_id}/calibration/{token}'

        opened = self.client.post(base, json={'retain': False})
        self.assertEqual(opened.status_code, 200)
        self.addCleanup(self._close_session, project_id, token)
        self.assertFalse(opened.get_json()['retain'])

        started = self.client.post(
            f'{base}/start',
            json={'mode': 'triggered', 'rate': None},
        )
        self.assertEqual(started.status_code, 200)
        self.assertEqual(started.get_json()['state'], 'triggered')

        before_trigger = self.client.get(f'{base}/frame/cam0')
        self.assertEqual(before_trigger.status_code, 204)

        unretained = self.client.post(f'{base}/trigger', json={})
        self.assertEqual(unretained.status_code, 200)

        deadline = time.monotonic() + 10.0
        live_response = None
        while time.monotonic() < deadline:
            live_response = self.client.get(f'{base}/frame/cam0')
            if live_response.status_code == 200:
                break
            self.assertEqual(live_response.status_code, 204)
            time.sleep(0.02)

        self.assertIsNotNone(live_response)
        self.assert_png(live_response)

        after_unretained = self.client.get(base).get_json()
        self.assertEqual(after_unretained['groups'], [])

        enable_retain = self.client.post(
            f'{base}/retain',
            json={'retain': True},
        )
        self.assertEqual(enable_retain.status_code, 200)
        self.assertTrue(enable_retain.get_json()['retain'])

        trigger_resp = self.client.post(f'{base}/trigger', json={})
        self.assertEqual(trigger_resp.status_code, 200)

        retained = self.poll_json(
            base,
            lambda data: len(data.get('groups', [])) >= 1,
        )
        self.assertEqual(len(retained['groups']), 1)

        stopped = self.client.post(f'{base}/stop', json={})
        self.assertEqual(stopped.status_code, 200)

        cleared = self.client.post(f'{base}/clear', json={})
        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(cleared.get_json()['groups'], [])

        closed = self.client.post(f'{base}/close', json={})
        self.assertEqual(closed.status_code, 200)
        self.assertEqual(closed.get_json(), {'state': 'closed'})
