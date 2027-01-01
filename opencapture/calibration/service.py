import logging
import math
import threading
from fractions import Fraction
from time import monotonic, sleep
from uuid import UUID

from filelock import Timeout

from ..acquisition.sequence import check_camera_interval
from ..host import capture_host_lock
from ..profiles.definitions import (
    current_synchronizer_profile,
    parse_profile_record,
)
from ..validation import ProjectError, check_internal_rate, object_fields
from .dataset import CalibrationDataset
from .rig import SynchronizationLost


__all__ = [
    'CalibrationService',
    'check_timed_cameras',
    'retain_flag',
]

LOG = logging.getLogger(__name__)


def check_timed_cameras(workspace: dict, rate: float) -> None:
    interval_us = Fraction(1_000_000) / Fraction(str(rate))
    profiles = {
        row['id']: row for row in workspace['opensync']['cameraProfiles']
    }

    for camera in workspace['project']['cameras']:
        record = profiles[camera['profileId']].copy()
        record.pop('archived', None)
        profile = parse_profile_record('cameraProfiles', record)
        slot = camera['slot']
        settings = workspace['cameraFiles'][slot]
        depth = settings['bitDepth']
        check_camera_interval(
            profile,
            settings['exposureUs'],
            interval_us,
            depth,
        )


def _check_number(value, label, low, high):
    is_number = type(value) in (int, float) and math.isfinite(value)
    in_range = (
        is_number
        and value >= low
        and (high is None or value <= high)
    )
    if not in_range:
        if high is not None:
            msg = f'{label} must be between {low:g} and {high:g}.'
        else:
            msg = f'{label} must be at least {low:g}.'
        raise ProjectError(msg)

    return value


def retain_flag(value) -> bool:
    if type(value) is not bool:
        raise ProjectError('Retain must be true or false.')

    return value


def _used_camera_profiles(workspace, used_ids):
    return {
        row['id']: row
        for row in workspace['opensync']['cameraProfiles']
        if row['id'] in used_ids
    }


class CalibrationSession:
    def __init__(
        self,
        project_id: str,
        token: str,
        workspace: dict,
        dataset: CalibrationDataset,
        saved_groups: list[dict],
        rig,
        retain: bool,
    ) -> None:
        self.owner = (project_id, token)
        self.workspace = workspace
        self.dataset = dataset
        self.saved_groups = saved_groups
        self.rig = rig
        self.state = 'idle'
        self.error = None
        self.error_id = 0
        self.last_trigger = None
        self.last_frames = {}
        self.z = None
        self.units = 'mm'
        self.retain = retain
        self.pending = {}
        self.next_id = 1
        self.rate = None
        self.heartbeat = monotonic()

        sync = workspace['project']['synchronizer']
        self.sync_assigned = sync['deviceId'] is not None
        self.profile = None
        for row in workspace['opensync']['profiles']:
            if row['id'] == sync['profileId']:
                self.profile = row
                break

    def snapshot(self) -> dict:
        sync_ready = self.sync_assigned and self.rig.sync_available
        groups = [group for group, _ in reversed(self.pending.values())]
        return {
            'state': self.state,
            'cameras': self.rig.cameras,
            'exposures': self.rig.exposures,
            'limits': self.rig.limits,
            'supportsTrigger': self.rig.supports_trigger,
            'rateLimits': [self.rig.min_rate, self.rig.max_rate],
            'source': self.rig.source,
            'canAcquire': bool(self.rig.cameras and sync_ready),
            'retain': self.retain,
            'groups': groups,
            'savedGroups': self.saved_groups,
            'error': self.error,
            'errorId': self.error_id,
        }

    def report(self, error) -> None:
        self.error = str(error) or type(error).__name__
        self.error_id += 1
        LOG.warning('Calibration acquisition: %s', self.error)

    def accept(self, packet) -> None:
        identity, frames = packet
        expected = {item['deviceId'] for item in self.rig.cameras}

        invalid_group = (
            identity is None
            or identity == self.last_trigger
            or set(frames) != expected
            or any(
                frame['triggerId'] != identity for frame in frames.values()
            )
        )
        if invalid_group:
            msg = 'A frame was missing or out of sequence.'
            raise SynchronizationLost(msg)

        self.last_trigger = identity
        self.last_frames = frames
        if not self.retain:
            return

        group = {
            'number': self.next_id,
            'triggerId': identity,
            'z': self.z,
            'units': self.units if self.z is not None else None,
            'frames': [],
        }
        images = {}
        for camera in self.rig.cameras:
            frame = frames[camera['deviceId']]
            image = frame['image']
            if image.mode not in ('L', 'I;16', 'I;16L'):
                raise ProjectError('Expected a monochrome calibration image.')

            images[camera['slot']] = image.copy()
            group['frames'].append({
                **camera,
                'exposureUs': frame['exposureUs'],
            })

        self.pending[self.next_id] = (group, images)
        self.next_id += 1

    def device_for(self, slot: str) -> str:
        for camera in self.rig.cameras:
            if camera['slot'] == slot:
                return camera['deviceId']

        raise ProjectError('Choose a participating camera.', 404)


class CalibrationService:
    def __init__(
        self,
        projects,
        rig_factory,
        lock_path=None,
    ) -> None:
        self.projects = projects
        self.rig_factory = rig_factory
        self.host = capture_host_lock(lock_path)
        self.guard = threading.RLock()
        self.session = None

    def dataset_for(self, project_id: str) -> CalibrationDataset:
        folder = self.projects.data_path(project_id, 'calibration')
        return CalibrationDataset(folder)

    def open(
        self,
        project_id: str,
        token: str,
        *,
        retain: bool = True,
    ) -> dict:
        retain_flag(retain)

        try:
            if str(UUID(token)) != token:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            msg = 'A valid calibration session ID is required.'
            raise ProjectError(msg) from None

        with self.guard:
            if self.session is not None:
                session = self._require_session(project_id, token)
                return session.snapshot()

            workspace = self.projects.load(project_id)

            try:
                self.host.acquire()
            except Timeout:
                msg = (
                    'Another acquisition or camera utility is using the '
                    'capture host.'
                )
                raise ProjectError(msg, 409) from None

            try:
                dataset = self.dataset_for(project_id)
                saved_groups = dataset.groups()
                rig = self.rig_factory(workspace)
                session = CalibrationSession(
                    project_id,
                    token,
                    workspace,
                    dataset,
                    saved_groups,
                    rig,
                    retain,
                )
            except Exception:
                self.host.release()
                raise

            try:
                session.rig.open()
            except Exception:
                try:
                    session.rig.close()
                finally:
                    self.host.release()
                raise

            self.session = session
            self._watch(session)
            return session.snapshot()

    def _watch(self, session: CalibrationSession) -> None:
        threading.Thread(
            target=self._run,
            args=(session,),
            daemon=True,
            name='calibration-acquisition',
        ).start()

    def _require_session(
        self,
        project_id: str,
        token: str,
    ) -> CalibrationSession:
        session = self.session
        if session is None or session.owner != (project_id, token):
            msg = (
                'Another utility owns the capture host.'
                if session is not None
                else 'This calibration session has ended.'
            )
            raise ProjectError(msg, 409)

        session.heartbeat = monotonic()
        return session

    def status(self, project_id: str, token: str) -> dict:
        with self.guard:
            session = self._require_session(project_id, token)
            return session.snapshot()

    def _run(self, session: CalibrationSession) -> None:
        wait = 0.005
        while True:
            sleep(wait)
            wait = 0.005

            with self.guard:
                if self.session is not session:
                    return

                if monotonic() - session.heartbeat > 150:
                    try:
                        self._close(session)
                        return
                    except Exception as error:
                        session.state = 'fault'
                        session.report(error)
                        session.heartbeat = monotonic()

                if session.state not in ('timed', 'triggered'):
                    wait = 0.05
                    continue

                try:
                    packet = session.rig.next_group()
                    if packet is None:
                        continue

                    session.accept(packet)
                    # Yield the lock, then drain queued frames immediately.
                    wait = 0
                except SynchronizationLost as error:
                    try:
                        session.rig.stop()
                        session.rig.start(session.state, session.rate)
                        session.last_trigger = None
                        session.last_frames = {}
                        msg = (
                            f'{error} Group discarded. Cameras are '
                            'synchronized again.'
                        )
                        session.report(msg)
                    except Exception as recovery_error:
                        self._fault(session, recovery_error)
                except Exception as error:
                    self._fault(session, error)

    def _fault(self, session: CalibrationSession, error) -> None:
        session.state = 'fault'

        try:
            session.rig.stop()
        except Exception as stop_error:
            msg = f'{error} Stop could not be confirmed: {stop_error}'
            session.report(msg)
        else:
            session.report(error)

    def _release(self, session: CalibrationSession) -> None:
        session.pending.clear()
        session.last_frames = {}
        self.session = None
        self.host.release()

    def _close(self, session: CalibrationSession) -> None:
        try:
            if session.state in ('timed', 'triggered'):
                self._finish(session)
        finally:
            try:
                session.rig.close()
            finally:
                self._release(session)

    def _finish(self, session: CalibrationSession) -> None:
        try:
            if session.state in ('timed', 'triggered'):
                for packet in session.rig.finish_groups():
                    session.accept(packet)
        finally:
            session.rig.stop()

        session.state = 'idle'
        session.last_frames = {}

    def action(
        self,
        project_id: str,
        token: str,
        action: str,
        data: dict,
    ) -> dict:
        with self.guard:
            if action == 'close' and (
                self.session is None
                or self.session.owner != (project_id, token)
            ):
                return {'state': 'closed'}

            session = self._require_session(project_id, token)

            if action in ('close', 'stop'):
                object_fields(data, ())
                try:
                    if action == 'close':
                        self._close(session)
                        return {'state': 'closed'}
                    self._finish(session)
                except Exception as error:
                    session.state = 'fault'
                    session.report(error)
                    raise ProjectError(session.error, 503) from error

            elif action == 'retain':
                object_fields(data, ('retain',), ('retain',))
                session.retain = retain_flag(data['retain'])

            elif action == 'settings':
                self._apply_settings(session, data)

            elif action == 'start':
                self._start_acquisition(session, data)

            elif action == 'trigger':
                object_fields(data, ())
                if (
                    session.state != 'triggered'
                    or not session.rig.supports_trigger
                ):
                    msg = (
                        'On-screen triggering is unavailable for this '
                        'acquisition.'
                    )
                    raise ProjectError(msg, 409)
                session.rig.software_trigger()

            elif action in ('remove', 'clear', 'save'):
                self._edit_set(session, action, data)

            else:
                raise ProjectError('Unknown calibration action.', 404)

            return session.snapshot()

    def _edit_set(self, session: CalibrationSession, action, data) -> None:
        if session.state != 'idle':
            raise ProjectError('Stop acquisition to edit or save.', 409)

        if action == 'remove':
            object_fields(data, ('number',), ('number',))
            selected = data['number']
            if type(selected) is not int or selected not in session.pending:
                raise ProjectError('Select an unsaved capture group.')

            del session.pending[selected]
            return

        object_fields(data, ())
        if action == 'save':
            try:
                session.saved_groups = session.dataset.save(
                    session.pending.values()
                )
            finally:
                session.heartbeat = monotonic()

        session.pending.clear()

    def _apply_settings(self, session: CalibrationSession, data) -> None:
        fields = ('z', 'units')
        object_fields(data, fields, fields)

        z = data['z']
        invalid_z = (
            z is not None
            and (type(z) not in (int, float) or not -1e308 <= z <= 1e308)
        )
        if invalid_z:
            raise ProjectError('Z position must be a finite number.')

        units = data['units']
        if units not in ('mm', 'µm', 'cm', 'm', 'in'):
            raise ProjectError('Choose a supported Z unit.')

        session.z = z
        session.units = units

    def _refresh_rig_settings(
        self,
        session: CalibrationSession,
        current,
        profile,
    ) -> None:
        previous = session.workspace
        cameras = previous['project']['cameras']
        if current['project']['cameras'] != cameras:
            msg = 'Camera assignments changed. Reopen Calibration Images.'
            raise ProjectError(msg, 409)

        used = {row['profileId'] for row in cameras}
        same_inputs = profile is None or all(
            profile[key] == session.profile[key]
            for key in ('externalTrigger', 'externalGate')
        )
        same_profiles = (
            _used_camera_profiles(current, used)
            == _used_camera_profiles(previous, used)
        )
        if (
            same_inputs
            and current['cameraFiles'] == previous['cameraFiles']
            and same_profiles
        ):
            return

        # Keep the session's wiring and device identities pinned.
        updated_profiles = [
            profile if profile and row['id'] == profile['id'] else row
            for row in previous['opensync']['profiles']
        ]
        updated = {
            **previous,
            'cameraFiles': current['cameraFiles'],
            'opensync': {
                **previous['opensync'],
                'cameraProfiles': current['opensync']['cameraProfiles'],
                'profiles': updated_profiles,
            },
        }
        rig = self.rig_factory(updated)
        session.rig.close()
        try:
            rig.open()
        except Exception:
            try:
                rig.close()
            except Exception:
                pass
            raise

        session.rig = rig
        session.workspace = updated
        session.profile = profile

    def _start_acquisition(self, session: CalibrationSession, data) -> None:
        object_fields(data, ('mode', 'rate'), ('mode', 'rate'))

        mode = data['mode']
        if mode not in ('timed', 'triggered') or session.state != 'idle':
            msg = 'Stop the current acquisition before starting another.'
            raise ProjectError(msg, 409)

        if not session.rig.cameras or not session.sync_assigned:
            msg = 'Assign cameras and a synchronizer before acquisition.'
            raise ProjectError(msg, 409)

        if not session.rig.sync_available:
            msg = (
                'Connect the assigned synchronizer before starting '
                'calibration acquisition.'
            )
            raise ProjectError(msg, 409)

        current = self.projects.load(session.owner[0])
        profile = current_synchronizer_profile(
            session.profile,
            current['opensync']['profiles'],
        )
        if mode == 'triggered' and not profile['externalTrigger']:
            msg = 'On trigger requires an external trigger input.'
            raise ProjectError(msg)

        session.rate = None
        if mode == 'timed':
            rate = _check_number(
                data['rate'],
                'Rate (Hz)',
                session.rig.min_rate,
                session.rig.max_rate,
            )
            if rate <= 0 or not math.isfinite(1_000_000_000 / rate):
                msg = 'Choose a positive, usable timed rate.'
                raise ProjectError(msg)

            check_internal_rate(profile, rate)
            check_timed_cameras(current, rate)
            session.rate = rate

        try:
            self._refresh_rig_settings(session, current, profile)
            session.rig.start(mode, session.rate)
        except Exception as error:
            self._fault(session, error)
            if isinstance(error, ProjectError):
                raise
            raise ProjectError(session.error, 503) from error

        session.state = mode
        session.last_trigger = None

    def preview(self, project_id: str, token: str, slot: str):
        with self.guard:
            session = self._require_session(project_id, token)
            if session.state != 'idle':
                raise ProjectError('Stop acquisition before previewing.', 409)

            device = session.device_for(slot)
            try:
                current = self.projects.load(project_id)
                self._refresh_rig_settings(session, current, session.profile)
                return session.rig.preview(device)
            except Exception as error:
                session.state = 'fault'
                session.report(error)
                if isinstance(error, ProjectError):
                    raise
                raise ProjectError(session.error, 503) from error
            finally:
                session.heartbeat = monotonic()

    def image(
        self,
        project_id: str,
        token: str,
        slot: str,
        group: int | None,
    ):
        with self.guard:
            session = self._require_session(project_id, token)
            if group is not None:
                if group in session.pending:
                    _, images = session.pending[group]
                    if slot in images:
                        return images[slot]
                raise ProjectError('This unsaved frame is unavailable.', 404)

            device = session.device_for(slot)
            frame = session.last_frames.get(device)
            return frame['image'] if frame else None
