import csv
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import wait
from contextlib import contextmanager
from dataclasses import asdict
from functools import cache, partial
from pathlib import Path
from time import monotonic

from filelock import Timeout
from flask import Blueprint, jsonify, request, send_file

from ..adapters.registry import AdapterRegistry, selected_synchronizer
from ..adapters.synchronizer import SynchronizerOpenError
from ..experiment import (
    load_project_plan,
    project_experiment,
    resolve_acquisition,
)
from ..host import capture_host_lock, start_device_operation
from ..preview import autoscale_flag, encode_preview_png, pixel_format_bits
from ..projects._records import write_record
from ..projects.assignments import project_catalog
from ..projects.folders import project_capture_lock, safe_child
from ..validation import ProjectError, object_fields
from .controller import AcquisitionController, RunSnapshot
from .hardware import HardwareDevices
from .simulated import SimulatedDevices


__all__ = [
    'APPLY_CLEANUP_TIMEOUT',
    'APPLY_CONNECT_TIMEOUT',
    'APPLY_PROGRAM_TIMEOUT',
    'IdleApply',
    'ProjectRun',
    'acquisition_routes',
    'frame_index',
    'indexed_frame',
]

APPLY_CONNECT_TIMEOUT = 5.0
APPLY_PROGRAM_TIMEOUT = 60.0
APPLY_CLEANUP_TIMEOUT = 5.0


class IdleApply:
    def __init__(self, project: str, lock_path: Path | str | None) -> None:
        self.project = project
        self.owner = capture_host_lock(lock_path)
        self.connected = threading.Event()
        self.cancelled = threading.Event()
        self.devices = None
        self.operation = None
        self.error = None
        self.commands = []

    def _program(self, factory, plan, connect_deadline):
        selector = plan['synchronizer']['device']
        try:
            self.devices = factory(selector, transcript=self.commands)
            self.connected.set()

            if monotonic() >= connect_deadline:
                msg = 'Synchronizer discovery or connection timed out.'
                raise RuntimeError(msg)

            if self.cancelled.is_set():
                return

            self.devices.send(plan, self.cancelled)
        except SynchronizerOpenError as error:
            self.devices = error.adapter
            self.error = str(error)
        except Exception as error:
            self.error = str(error) or type(error).__name__
        finally:
            self.connected.set()
            self._close()

    def _close(self) -> None:
        if self.devices is not None:
            self.devices.close()
            self.devices = None

        self.owner.release()

    def apply(self, factory: Callable, plan: dict) -> None:
        try:
            self.owner.acquire()
        except Timeout as error:
            raise ProjectError('The capture host is busy.', 409) from error

        deadline = monotonic() + APPLY_CONNECT_TIMEOUT
        self.operation = start_device_operation(
            partial(self._program, factory, plan, deadline),
            'synchronizer-idle-apply',
        )

        if not self.connected.wait(max(0.0, deadline - monotonic())):
            self.cancelled.set()
            if self.operation.done():
                self.operation.result()

            msg = 'Synchronizer discovery or connection timed out.'
            raise RuntimeError(msg)

        done, _ = wait([self.operation], timeout=APPLY_PROGRAM_TIMEOUT)
        if not done:
            self.cancelled.set()
            msg = 'Synchronizer settings or cleanup timed out.'
            raise RuntimeError(msg)

        self.operation.result()

    def finish(self) -> None:
        if self.operation.done() and self.owner.is_locked:
            self.operation = start_device_operation(
                self._close,
                'synchronizer-apply-cleanup',
            )

        done, _ = wait([self.operation], timeout=APPLY_CLEANUP_TIMEOUT)
        if not done:
            msg = 'Waiting for the outstanding synchronizer operation.'
            raise RuntimeError(msg)

        self.operation.result()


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
    ) -> None:
        self.controller = controller
        self.project_folder = project_folder

    def response(self, snapshot: RunSnapshot) -> dict:
        result = asdict(snapshot)
        first_image = result.pop('first_image')
        saved = any(camera.saved for camera in snapshot.cameras)

        if saved and not snapshot.review_pending:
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


class _CaptureSessions:
    def __init__(self, projects, lock_path, demo, registry):
        self.projects = projects
        self.lock_path = lock_path
        self.demo = demo
        self.registry = registry
        self.source = 'simulated' if demo else 'hardware'

        self.sessions = {}
        self.latest = {}
        self.pending_reports = set()
        self.preparing = {}
        self.finished = {}
        self.pending_apply = None

        self.guard = threading.Lock()
        self.admission = threading.Lock()
        self.handoff = threading.Lock()
        self.apply_guard = threading.Lock()
        # One server may still owe a report when it starts another run here.
        self.project_lock = cache(project_capture_lock)

    def _device_factory(self, plan):
        if self.demo:
            return SimulatedDevices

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

    def _session(self, project, token):
        key = (project, token)
        if key not in self.sessions:
            raise ProjectError('Unknown project capture.', 404)
        return self.sessions[key]

    def _finish_apply(self, project):
        if self.pending_apply is None:
            return

        if self.pending_apply.owner.is_locked:
            if self.pending_apply.project != project:
                msg = 'The capture host is reserved by another project.'
                raise ProjectError(msg, 409)
            self.pending_apply.finish()

        self.pending_apply = None

    def summary(self, project):
        saved, _, plan = _load_project_acquisition(self.projects, project)
        capture = plan['capture']
        cameras = plan['cameras']
        frames_per_sample = len(plan['sequence']['frame_roles'])
        estimates = [_estimate_camera_bytes(camera) for camera in cameras]
        total_bytes = (
            None if any(size is None for size in estimates) else sum(estimates)
        )

        total_images = sum(camera['expected_frames'] for camera in cameras)

        return {
            'revision': saved['revision'],
            'mode': capture['mode'],
            'camera_count': len(cameras),
            'samples': capture['samples'],
            'frames_per_sample': frames_per_sample,
            'total_images': total_images,
            'expected_ram_bytes': total_bytes,
        }

    def timing(self, project):
        saved, catalog, plan = _load_project_acquisition(
            self.projects,
            project,
        )
        sequence = plan['sequence']

        return {
            'revision': saved['revision'],
            'outputs': plan['synchronizer']['outputs'],
            'functions': catalog['outputFunctions'],
            'clock_params': sequence['clock_params'],
            'pulse_params': sequence['pulse_params'],
            'warm_up_triggers': plan['capture']['warm_up_triggers'] or 0,
            'trigger_skips': plan['capture']['trigger_skips'] or 0,
        }

    def cleanup_apply(self, project):
        if not self.apply_guard.acquire(blocking=False):
            raise ProjectError('The capture host is busy.', 409)

        try:
            self._finish_apply(project)
        except Exception as error:
            msg = f'Synchronizer cleanup remains pending: {error}'
            raise ProjectError(msg, 409) from error
        finally:
            self.apply_guard.release()

    def apply_settings(self, project, body):
        revision = body['revision']
        with self.projects.capture_project(project, revision) as folder:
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
                'revision': revision,
                'adapter': sync['profile']['adapter'],
                'device': sync['device'],
                'clock_params': plan['sequence']['clock_params'],
                'pulse_params': plan['sequence']['pulse_params'],
            }
            timing_path = safe_child(folder, 'synchronizer-timing.json')
            write_record(timing_path, timing)

        result = {'source': self.source, 'ready': False, 'commands': []}
        if plan['synchronizer']['laser_profile']['kind'] == 'diode':
            events = plan['sequence']['events_per_sample']
            width = next(
                event['illumination_duration_us']
                for event in events
                if event['illumination_output']
            )
            result['illumination'] = (
                f'Diode pulse width: {width:g} µs. '
                'Pulse energy control is unsupported.'
            )

        if not self.apply_guard.acquire(blocking=False):
            raise ProjectError('The capture host is busy.', 409)

        try:
            self._finish_apply(project)
            applying = IdleApply(project, self.lock_path)

            try:
                applying.apply(self._device_factory(plan), plan)
            finally:
                result['commands'] = [
                    {**record, 'raw': list(record.get('raw', []))}
                    for record in applying.commands.copy()
                ]
                if applying.owner.is_locked:
                    self.pending_apply = applying
                if applying.error:
                    result['error'] = applying.error

            result['ready'] = 'error' not in result
        except ProjectError:
            raise
        except Exception as error:
            cause = result.get('error', '')
            result['error'] = f'{cause} {error}'.strip()
            if self.pending_apply is not None:
                result['error'] += ' Host reserved until cleanup succeeds.'
                result['cleanup_required'] = True
        finally:
            self.apply_guard.release()

        return result

    def current(self, project):
        selected = {}
        captures = {}
        reservation = self.pending_apply

        if (
            reservation
            and reservation.project == project
            and reservation.owner.is_locked
        ):
            captures['apply_cleanup_required'] = True

        with self.guard:
            reports = [
                (token, self._session(project, token))
                for owner, token in self.pending_reports
                if owner == project
            ]

            key = (project, 'run')
            if key in self.preparing:
                captures['run'] = self.preparing[key]
            else:
                token = self.latest.get(key)
                if token is not None:
                    selected['run'] = (self._session(project, token), token)

        for kind, (active, token) in selected.items():
            captures[kind] = active.response(active.controller.snapshot(token))

        if reports:
            captures['pending_reports'] = [
                active.response(active.controller.snapshot(token))
                for token, active in reports
            ]

        return captures

    def _prepare_run(self, project, token, body):
        revision = body['revision']
        with self.projects.capture_project(project, revision) as folder:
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
            active = ProjectRun(controller, folder)

            # Project reads can block. Order just the hardware handoff
            # against cancellation of the submitted UUID.
            with self.handoff:
                key = (project, token)
                if key in self.finished:
                    return self.finished[key], 200

                snapshot = controller.start(
                    token,
                    plan,
                    project_lock=self.project_lock(folder),
                )

                with self.guard:
                    previous = self.latest.get((project, 'run'))
                    if previous is not None:
                        earlier = self._session(project, previous)
                        earlier_snapshot = earlier.controller.snapshot(
                            previous,
                        )
                        if earlier_snapshot.report_pending:
                            self.pending_reports.add((project, previous))

                    self.sessions[key] = active
                    self.latest[project, 'run'] = token

        return active.response(snapshot), 201

    def start(self, project, token, body):
        key = (project, token)
        project_key = (project, 'run')

        with self.admission:
            with self.guard:
                if key in self.finished:
                    return self.finished[key], 200
                if key in self.sessions:
                    active = self.sessions[key]
                    snapshot = active.controller.snapshot(token)
                    return active.response(snapshot), 200

            previous = self.latest.get(project_key)
            try:
                if previous is not None:
                    active = self._session(project, previous)
                    snapshot = active.controller.snapshot(previous)
                    if (
                        snapshot.state != 'Finalized'
                        or snapshot.cleanup_required
                    ):
                        raise ProjectError('The capture host is busy.', 409)
                    if snapshot.review_pending:
                        msg = 'Close and save the buffered capture first.'
                        raise ProjectError(msg, 409)

                with self.guard:
                    if key in self.finished:
                        return self.finished[key], 200
                    self.preparing[project_key] = {
                        'run_id': token,
                        'state': 'Preparing',
                        'cameras': [],
                    }

                return self._prepare_run(project, token, body)
            except Exception as error:
                with self.guard:
                    if key not in self.sessions and key not in self.finished:
                        self.finished[key] = {
                            'run_id': token,
                            'state': 'Finalized',
                            'outcome': 'failure',
                            'faults': [str(error)],
                            'cameras': [],
                        }
                raise
            finally:
                with self.guard:
                    self.preparing.pop(project_key, None)

    def status(self, project, token):
        with self.guard:
            if (project, token) in self.finished:
                return self.finished[project, token]

            pending = self.preparing.get((project, 'run'))
            if pending and pending['run_id'] == token:
                return pending

            active = self._session(project, token)

        return active.response(active.controller.snapshot(token))

    def stop(self, project, token):
        key = (project, token)

        with self.handoff:
            with self.guard:
                if key not in self.sessions:
                    if key not in self.finished:
                        self.finished[key] = {
                            'run_id': token,
                            'state': 'Finalized',
                            'outcome': 'abort',
                            'stop_requested': True,
                            'cleanup_required': False,
                            'cameras': [],
                        }

                    project_key = (project, 'run')
                    pending = self.preparing.get(project_key)
                    if pending and pending['run_id'] == token:
                        del self.preparing[project_key]
                    return self.finished[key]

                active = self._session(project, token)

        snapshot = active.controller.stop(token)
        if snapshot.cleanup_required or snapshot.report_pending:
            active.controller.retry_cleanup(token)
            snapshot = active.controller.snapshot(token)
            if not snapshot.report_pending:
                with self.guard:
                    self.pending_reports.discard(key)

        return active.response(snapshot)

    def review(self, project, token):
        with self.guard:
            active = self._session(project, token)
        return active.controller.review(token)

    def review_frame(self, project, token, slot, order):
        with self.guard:
            active = self._session(project, token)

        pixels = active.controller.review_frame(token, slot, order)
        bits = pixel_format_bits(
            active.controller.review_pixel_format(token, slot)
        )
        return pixels, bits

    def save_review(self, project, token, removed_samples):
        with self.guard:
            active = self._session(project, token)

        snapshot = active.controller.save_review(token, removed_samples)
        return active.response(snapshot)

    def busy_projects(self):
        with self.guard:
            busy = {project for project, _ in self.preparing}
            for (project, token), session_run in self.sessions.items():
                snapshot = session_run.controller.snapshot(token)
                if snapshot.uses_project:
                    busy.add(project)

        return busy


class _CaptureAPI:
    def __init__(self, service, payload):
        self.service = service
        self.payload = payload

    def capture_summary(self, project):
        return jsonify(self.service.summary(project))

    def requested_timing(self, project):
        return jsonify(self.service.timing(project))

    def cleanup_apply(self, project):
        object_fields(self.payload(), ())
        self.service.cleanup_apply(project)
        return '', 204

    def apply_settings(self, project):
        body = self.payload()
        object_fields(body, ('revision', 'start'), ('revision',))
        return jsonify(self.service.apply_settings(project, body))

    def current(self, project):
        return jsonify(self.service.current(project))

    def start(self, project, run_id):
        body = self.payload()
        object_fields(body, ('revision', 'start'), ('revision',))
        data, code = self.service.start(project, str(run_id), body)
        return jsonify(data), code

    def status(self, project, run_id):
        return jsonify(self.service.status(project, str(run_id)))

    def stop(self, project, run_id):
        object_fields(self.payload(), ())
        return jsonify(self.service.stop(project, str(run_id)))

    def review(self, project, run_id):
        return jsonify(self.service.review(project, str(run_id)))

    def review_frame(self, project, run_id, slot, order):
        pixels, bits = self.service.review_frame(
            project,
            str(run_id),
            slot,
            order,
        )
        stream = encode_preview_png(
            pixels,
            sensor_bits=bits,
            autoscale=autoscale_flag(request.args),
            max_size=(1280, 960),
        )
        response = send_file(stream, mimetype='image/png', max_age=0)
        response.cache_control.no_store = True
        return response

    def save_review(self, project, run_id):
        body = self.payload()
        object_fields(body, ('removed_samples',), ('removed_samples',))
        result = self.service.save_review(
            project,
            str(run_id),
            body['removed_samples'],
        )
        return jsonify(result)


def acquisition_routes(
    projects,
    lock_path: Path | str | None,
    demo: bool,
    payload: Callable[[], dict],
    registry: AdapterRegistry | None = None,
) -> tuple[Blueprint, Callable[[], set[str]]]:
    api = Blueprint(
        'capture',
        __name__,
        url_prefix='/api/projects/<project>/capture',
    )
    service = _CaptureSessions(projects, lock_path, demo, registry)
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
        '/apply/cleanup',
        view_func=handlers.cleanup_apply,
        methods=['POST'],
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
    api.add_url_rule(
        '/<uuid:run_id>/review',
        view_func=handlers.review,
        methods=['GET'],
    )
    api.add_url_rule(
        '/<uuid:run_id>/review/<slot>/<int:order>',
        view_func=handlers.review_frame,
        methods=['GET'],
    )
    api.add_url_rule(
        '/<uuid:run_id>/review/save',
        view_func=handlers.save_review,
        methods=['POST'],
    )

    return api, service.busy_projects
