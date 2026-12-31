import csv
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from functools import cache, partial
from pathlib import Path

from filelock import Timeout
from flask import Blueprint, jsonify

from ..adapters.registry import AdapterRegistry, selected_synchronizer
from ..adapters.synchronizer import SynchronizerOpenError
from ..experiment import (
    load_project_plan,
    project_experiment,
    resolve_acquisition,
)
from ..host import capture_host_lock
from ..projects._records import write_record
from ..projects.assignments import project_catalog
from ..projects.folders import project_capture_lock, safe_child
from ..validation import ProjectError, object_fields
from .controller import AcquisitionController, RunSnapshot
from .hardware import HardwareDevices


__all__ = [
    'ProjectRun',
    'acquisition_routes',
    'frame_index',
    'indexed_frame',
]


@contextmanager
def frame_index(folder: Path) -> Iterator[csv.DictReader]:
    path = safe_child(folder, 'frames.csv')
    with path.open(encoding='utf-8', newline='') as index:
        yield csv.DictReader(index)


def indexed_frame(
    folder: Path,
    *,
    latest: bool = False,
    slot: str | None = None,
    order: str | None = None,
    relative: str | None = None,
) -> tuple[Path, dict[str, str]]:
    with frame_index(folder) as rows:
        selected = None
        for row in rows:
            if not row.get('path') or not row.get('acquisition_order'):
                continue
            if relative is not None and row['path'] != relative:
                continue

            identity = (row['camera_slot'], row['acquisition_order'])
            if slot is not None and (slot, order) != identity:
                continue

            selected = row
            if not latest:
                break

    if selected is None:
        msg = 'The frame index has no matching saved image.'
        raise ProjectError(msg, 404)

    parts = selected['path'].split('/')
    suffix = Path(parts[-1]).suffix.lower()
    if parts[0] != 'images' or suffix not in ('.tif', '.tiff'):
        raise ProjectError('Invalid image path in the frame index.')

    image = folder
    for part in parts:
        image = safe_child(image, part)

    return image, selected


class ProjectRun:
    def __init__(
        self,
        controller: AcquisitionController,
        project_folder: Path,
        project_id: str,
        run_id: str,
    ) -> None:
        self.controller = controller
        self.project_folder = project_folder
        self.project_id = project_id
        self.run_id = run_id

    def snapshot(self) -> RunSnapshot:
        return self.controller.snapshot(self.run_id)

    def response(self, snapshot: RunSnapshot | None = None) -> dict:
        if snapshot is None:
            snapshot = self.snapshot()

        result = asdict(snapshot)
        first_image = result.pop('first_image')
        saved = any(camera.saved for camera in snapshot.cameras)

        if saved:
            folder = Path(snapshot.output_directory)
            result['image_folder'] = (
                folder.relative_to(self.project_folder).as_posix()
            )
            if first_image and Path(first_image).is_relative_to(folder):
                relative = Path(first_image).relative_to(self.project_folder)
                result['image'] = relative.as_posix()

        return result


def _estimate_camera_bytes(camera):
    bytes_per_pixel = 1 if camera['pixel_format'] == 'Mono8' else 2
    expected = camera['expected_frames']
    roi = camera.get('roi')

    if roi is not None:
        width = roi['xEnd'] - roi['xStart']
        height = roi['yEnd'] - roi['yStart']
        return width * height * bytes_per_pixel * expected

    profile = camera['profile']
    width = profile.get('resolutionX')
    height = profile.get('resolutionY')
    if width is None or height is None:
        return None

    if camera.get('sensor_binning'):
        width = max(1, width // 2)
        height = max(1, height // 2)

    return width * height * bytes_per_pixel * expected


def _load_project_acquisition(projects, project):
    with projects.read_acquisition_context(project) as (
        folder,
        saved,
        library,
    ):
        catalog = project_catalog(saved)
        document = project_experiment(
            folder,
            destination=None,
            synchronizer_profiles=library['profiles'],
            camera_profiles=library['cameraProfiles'],
            laser_profiles=library['laserProfiles'],
        )
    plan = resolve_acquisition(document)

    return saved, catalog, plan


def _illumination_summary(plan):
    if plan['synchronizer']['laser_profile']['kind'] == 'diode':
        for event in plan['sequence']['events_per_sample']:
            if event['illumination_output']:
                width = event['illumination_duration_us']
                return f'Pulse length: {width:g} µs.'
        return None

    energy = plan['capture'].get('pulse_energy_percent')
    if energy is not None:
        return f'Pulse energy: {energy:g}%.'
    return None


class _CaptureSessions:
    def __init__(
        self,
        projects,
        lock_path,
        registry,
        device_factory=None,
    ):
        self.projects = projects
        self.lock_path = lock_path
        self.registry = registry
        self.device_factory = device_factory
        self.source = 'hardware'

        self.lock = threading.Lock()
        self.active_run: ProjectRun | None = None
        self.latest_by_project: dict[str, dict] = {}
        self.project_lock = cache(project_capture_lock)

    def _device_factory(self, plan):
        if self.device_factory is not None:
            return self.device_factory

        sync = plan['synchronizer']
        adapter = selected_synchronizer(
            sync['profile']['adapter'],
            self.registry,
        )
        adapter.validate_selector(sync['device'])

        return partial(
            HardwareDevices,
            adapter_class=adapter,
            registry=self.registry,
        )

    def summary(self, project):
        _, _, plan = _load_project_acquisition(self.projects, project)
        capture = plan['capture']
        cameras = plan['cameras']
        frames_per_sample = len(plan['sequence']['frame_roles'])
        estimates = [_estimate_camera_bytes(camera) for camera in cameras]
        total_bytes = (
            None if any(size is None for size in estimates) else sum(estimates)
        )
        total_images = sum(camera['expected_frames'] for camera in cameras)

        return {
            'mode': capture['mode'],
            'camera_count': len(cameras),
            'samples': capture['samples'],
            'frames_per_sample': frames_per_sample,
            'total_images': total_images,
            'expected_ram_bytes': total_bytes,
        }

    def timing(self, project):
        _, catalog, plan = _load_project_acquisition(self.projects, project)
        sequence = plan['sequence']

        return {
            'outputs': plan['synchronizer']['outputs'],
            'functions': catalog['outputFunctions'],
            'clock_params': sequence['clock_params'],
            'pulse_params': sequence['pulse_params'],
            'warm_up_triggers': plan['capture']['warm_up_triggers'] or 0,
            'trigger_skips': plan['capture']['trigger_skips'] or 0,
        }

    def apply_settings(self, project, body):
        with self.projects.capture_project(project) as folder:
            library = self.projects.library.read()
            plan = load_project_plan(
                folder,
                {'projects': folder},
                {'root': 'projects', 'folder': 'images'},
                start=body.get('start', 'software'),
                synchronizer_profiles=library['profiles'],
                camera_profiles=library['cameraProfiles'],
                laser_profiles=library['laserProfiles'],
            ).as_dict()

            sync = plan['synchronizer']
            timing = {
                'adapter': sync['profile']['adapter'],
                'device': sync['device'],
                'clock_params': plan['sequence']['clock_params'],
                'pulse_params': plan['sequence']['pulse_params'],
            }
            timing_path = safe_child(folder, 'synchronizer-timing.json')
            write_record(timing_path, timing)

        result = {'source': self.source, 'ready': False, 'commands': []}
        illumination = _illumination_summary(plan)
        if illumination:
            result['illumination'] = illumination

        host = capture_host_lock(self.lock_path)
        try:
            host.acquire()
        except Timeout as error:
            raise ProjectError('The capture host is busy.', 409) from error

        commands = []
        devices = None
        try:
            factory = self._device_factory(plan)
            devices = factory(
                plan['synchronizer']['device'],
                transcript=commands,
            )
            devices.send(plan)
            result['ready'] = True
        except SynchronizerOpenError as error:
            devices = error.adapter
            result['error'] = str(error)
        except Exception as error:
            result['error'] = str(error) or type(error).__name__
        finally:
            if devices is not None:
                try:
                    devices.close()
                except Exception as close_error:
                    if 'error' not in result:
                        result['ready'] = False
                        result['error'] = str(close_error)
            host.release()
            result['commands'] = [
                {**record, 'raw': list(record.get('raw', []))}
                for record in commands
            ]

        return result

    def current(self, project):
        with self.lock:
            active = self.active_run
            cached = self.latest_by_project.get(project)

        if active is not None and active.project_id == project:
            return {'run': active.response()}
        if cached is not None:
            return {'run': cached}
        return {}

    def start(self, project, token, body):
        with self.lock:
            active = self.active_run
            if active is not None:
                if active.project_id == project and active.run_id == token:
                    return active.response(), 200
                if active.snapshot().state != 'Finalized':
                    raise ProjectError('The capture host is busy.', 409)
                self.latest_by_project[active.project_id] = active.response()
                self.active_run = None

            with self.projects.capture_project(project) as folder:
                library = self.projects.library.read()
                roots = {'projects': folder}
                destination = {'root': 'projects', 'folder': 'images'}
                plan = load_project_plan(
                    folder,
                    roots,
                    destination,
                    start=body.get('start', 'software'),
                    synchronizer_profiles=library['profiles'],
                    camera_profiles=library['cameraProfiles'],
                    laser_profiles=library['laserProfiles'],
                )

                resolved = plan.as_dict()
                controller = AcquisitionController(
                    roots,
                    self._device_factory(resolved),
                    self.lock_path,
                    capture_source=self.source,
                )
                snapshot = controller.start(
                    token,
                    plan,
                    project_lock=self.project_lock(folder),
                )
                run = ProjectRun(controller, folder, project, token)
                self.active_run = run
                response = run.response(snapshot)
                self.latest_by_project[project] = response

            return response, 201

    def status(self, project, token):
        with self.lock:
            active = self.active_run
            cached = self.latest_by_project.get(project)

        if (
            active is not None
            and active.project_id == project
            and active.run_id == token
        ):
            response = active.response()
            if response['state'] == 'Finalized':
                with self.lock:
                    self.latest_by_project[project] = response
            return response

        if cached is not None and cached.get('run_id') == token:
            return cached

        raise ProjectError('Unknown project capture.', 404)

    def stop(self, project, token):
        with self.lock:
            active = self.active_run

        if (
            active is None
            or active.project_id != project
            or active.run_id != token
        ):
            raise ProjectError('Unknown project capture.', 404)

        snapshot = active.controller.stop(token)
        response = active.response(snapshot)
        with self.lock:
            self.latest_by_project[project] = response
        return response

    def busy_projects(self):
        with self.lock:
            active = self.active_run
        if active is not None and active.snapshot().uses_project:
            return {active.project_id}
        return set()


class _CaptureAPI:
    def __init__(self, service, payload):
        self.service = service
        self.payload = payload

    def capture_summary(self, project):
        return jsonify(self.service.summary(project))

    def requested_timing(self, project):
        return jsonify(self.service.timing(project))

    def apply_settings(self, project):
        body = self.payload()
        object_fields(body, ('start',), ())
        return jsonify(self.service.apply_settings(project, body))

    def current(self, project):
        return jsonify(self.service.current(project))

    def start(self, project, run_id):
        body = self.payload()
        object_fields(body, ('start',), ())
        data, code = self.service.start(project, str(run_id), body)
        return jsonify(data), code

    def status(self, project, run_id):
        return jsonify(self.service.status(project, str(run_id)))

    def stop(self, project, run_id):
        object_fields(self.payload(), ())
        return jsonify(self.service.stop(project, str(run_id)))


def acquisition_routes(
    projects,
    lock_path: Path | str | None,
    payload: Callable[[], dict],
    registry: AdapterRegistry | None = None,
    *,
    device_factory: Callable | None = None,
) -> tuple[Blueprint, Callable[[], set[str]]]:
    api = Blueprint(
        'capture',
        __name__,
        url_prefix='/api/projects/<project>/capture',
    )
    service = _CaptureSessions(projects, lock_path, registry, device_factory)
    handlers = _CaptureAPI(service, payload)

    api.add_url_rule(
        '/summary',
        view_func=handlers.capture_summary,
        methods=['GET'],
    )
    api.add_url_rule(
        '/timing',
        view_func=handlers.requested_timing,
        methods=['GET'],
    )
    api.add_url_rule(
        '/apply',
        view_func=handlers.apply_settings,
        methods=['POST'],
    )
    api.add_url_rule(
        '/current',
        view_func=handlers.current,
        methods=['GET'],
    )
    api.add_url_rule(
        '/<uuid:run_id>',
        view_func=handlers.start,
        methods=['POST'],
    )
    api.add_url_rule(
        '/<uuid:run_id>',
        view_func=handlers.status,
        methods=['GET'],
    )
    api.add_url_rule(
        '/<uuid:run_id>/stop',
        view_func=handlers.stop,
        methods=['POST'],
    )

    return api, service.busy_projects
