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
        self.owner = None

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
            if self.owner:
                self._check(project_id, token)
                return self.snapshot()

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
                self.dataset = self.dataset_for(project_id)
                self.saved_groups = self.dataset.groups()
                self.rig = self.rig_factory(workspace)
            except Exception:
                self.host.release()
                raise

            self.workspace = workspace
            self.owner = (project_id, token)
            self.state = 'idle'
            self.ready = False
            self.error = None
            self.error_id = 0
            self.last_trigger = None
            self.last_frames = {}
            self.z, self.units = None, 'mm'
            self.retain = retain
            self.pending = {}
            self.next_id = 1
            sync = workspace['project']['synchronizer']
            self.sync_assigned = sync['deviceId'] is not None
            self.profile = next(
                (
                    row
                    for row in workspace['opensync']['profiles']
                    if row['id'] == sync['profileId']
                ),
                None,
            )
            self.heartbeat = monotonic()

            try:
                self.rig.open()
                self.ready = True
            except Exception:
                try:
                    self.rig.close()
                except Exception as cleanup_error:
                    self.state = 'fault'
                    self._report(cleanup_error)
                    self._watch(self.owner)
                    msg = (
                        'Opening failed and cleanup requires another Exit '
                        f'attempt: {cleanup_error}'
                    )
                    raise ProjectError(msg, 503) from cleanup_error
                self._release()
                raise

            self._watch(self.owner)
            return self.snapshot()

    def _watch(self, owner):
        threading.Thread(
            target=self._run,
            args=(owner,),
            daemon=True,
            name='calibration-acquisition',
        ).start()

    def _check(self, project_id, token):
        if self.owner != (project_id, token):
            msg = (
                'Another utility owns the capture host.'
                if self.owner
                else 'This calibration session has ended.'
            )
            raise ProjectError(msg, 409)

        self.heartbeat = monotonic()

    def snapshot(self) -> dict:
        if not self.ready:
            msg = (
                'Opening the cameras failed. Choose Exit to retry cleanup.'
            )
            raise ProjectError(msg, 503)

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

    def status(self, project_id: str, token: str) -> dict:
        with self.guard:
            self._check(project_id, token)
            return self.snapshot()

    def _report(self, error):
        self.error = str(error) or type(error).__name__
        self.error_id += 1
        LOG.warning('Calibration acquisition: %s', self.error)

    def _run(self, owner):
        wait = 0.005
        while True:
            sleep(wait)
            wait = 0.005

            with self.guard:
                if self.owner is not owner:
                    return

                if monotonic() - self.heartbeat > 150:
                    try:
                        self._close()
                        return
                    except Exception as error:
                        self.state = 'fault'
                        self._report(error)
                        self.heartbeat = monotonic()

                if self.state not in ('timed', 'triggered'):
                    wait = 0.05
                    continue

                try:
                    packet = self.rig.next_group()
                    if packet is None:
                        continue

                    self._accept(packet)
                    # Yield the lock, then drain queued frames immediately.
                    wait = 0
                except SynchronizationLost as error:
                    try:
                        self.rig.stop()
                        self.rig.start(self.state, self.rate)
                        self.last_trigger = None
                        self.last_frames = {}
                        msg = (
                            f'{error} Group discarded. Cameras are '
                            'synchronized again.'
                        )
                        self._report(msg)
                    except Exception as recovery_error:
                        self._fault(recovery_error)
                except Exception as error:
                    self._fault(error)

    def _accept(self, packet):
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

    def _fault(self, error):
        self.state = 'fault'

        try:
            self.rig.stop()
        except Exception as stop_error:
            msg = f'{error} Stop could not be confirmed: {stop_error}'
            self._report(msg)
        else:
            self._report(error)

    def _release(self):
        self.pending.clear()
        self.last_frames = {}
        self.host.release()
        self.owner = None

    def _close(self):
        if self.ready and self.state in ('timed', 'triggered'):
            self._finish()

        self.rig.close()
        self._release()

    def _finish(self):
        try:
            if self.state in ('timed', 'triggered'):
                for packet in self.rig.finish_groups():
                    self._accept(packet)
        finally:
            self.rig.stop()

        self.state = 'idle'
        self.last_frames = {}

    def action(
        self,
        project_id: str,
        token: str,
        action: str,
        data: dict,
    ) -> dict:
        with self.guard:
            if action == 'close' and self.owner != (project_id, token):
                return {'state': 'closed'}

            self._check(project_id, token)
            if not self.ready and action != 'close':
                msg = (
                    'Exit the incomplete camera session before starting '
                    'another.'
                )
                raise ProjectError(msg, 409)

            if action in ('close', 'stop'):
                object_fields(data, ())
                try:
                    if action == 'close':
                        self._close()
                        return {'state': 'closed'}
                    self._finish()
                except Exception as error:
                    self.state = 'fault'
                    self._report(error)
                    raise ProjectError(self.error, 503) from error

            elif action == 'retain':
                object_fields(data, ('retain',), ('retain',))
                self.retain = retain_flag(data['retain'])

            elif action == 'settings':
                self._apply_settings(data)

            elif action == 'start':
                self._start_acquisition(data)

            elif action == 'trigger':
                object_fields(data, ())
                if self.state != 'triggered' or not self.rig.supports_trigger:
                    msg = (
                        'On-screen triggering is unavailable for this '
                        'acquisition.'
                    )
                    raise ProjectError(msg, 409)
                self.rig.software_trigger()

            elif action in ('remove', 'clear', 'save'):
                self._edit_set(action, data)

            else:
                raise ProjectError('Unknown calibration action.', 404)

            return self.snapshot()

    def _edit_set(self, action, data):
        if self.state != 'idle':
            raise ProjectError('Stop acquisition to edit or save.', 409)

        if action == 'remove':
            object_fields(data, ('number',), ('number',))
            selected = data['number']
            if type(selected) is not int or selected not in self.pending:
                raise ProjectError('Select an unsaved capture group.')

            del self.pending[selected]
            return

        object_fields(data, ())
        if action == 'save':
            try:
                self.saved_groups = self.dataset.save(self.pending.values())
            finally:
                self.heartbeat = monotonic()

        self.pending.clear()

    def _apply_settings(self, data):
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

        self.z = z
        self.units = units

    def _refresh_rig_settings(self, current, profile):
        previous = self.workspace
        cameras = previous['project']['cameras']
        if current['project']['cameras'] != cameras:
            msg = 'Camera assignments changed. Reopen Calibration Images.'
            raise ProjectError(msg, 409)

        used = {row['profileId'] for row in cameras}
        same_inputs = profile is None or all(
            profile[key] == self.profile[key]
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
        self.rig.close()
        try:
            rig.open()
        except Exception as error:
            try:
                rig.close()
            except Exception as cleanup:
                self.rig = rig
                self.ready = False
                msg = f'{error}. Camera cleanup failed: {cleanup}'
                raise ProjectError(msg, 503) from cleanup
            raise

        self.rig = rig
        self.workspace = updated
        self.profile = profile

    def _start_acquisition(self, data):
        object_fields(data, ('mode', 'rate'), ('mode', 'rate'))

        mode = data['mode']
        if mode not in ('timed', 'triggered') or self.state != 'idle':
            msg = 'Stop the current acquisition before starting another.'
            raise ProjectError(msg, 409)

        if not self.rig.cameras or not self.sync_assigned:
            msg = 'Assign cameras and a synchronizer before acquisition.'
            raise ProjectError(msg, 409)

        if not self.rig.sync_available:
            msg = (
                'Connect the assigned synchronizer before starting '
                'calibration acquisition.'
            )
            raise ProjectError(msg, 409)

        current = self.projects.load(self.owner[0])
        profile = current_synchronizer_profile(
            self.profile,
            current['opensync']['profiles'],
        )
        if mode == 'triggered' and not profile['externalTrigger']:
            msg = 'On trigger requires an external trigger input.'
            raise ProjectError(msg)

        self.rate = None
        if mode == 'timed':
            rate = _check_number(
                data['rate'],
                'Rate (Hz)',
                self.rig.min_rate,
                self.rig.max_rate,
            )
            if rate <= 0 or not math.isfinite(1_000_000_000 / rate):
                msg = 'Choose a positive, usable timed rate.'
                raise ProjectError(msg)

            check_internal_rate(profile, rate)
            check_timed_cameras(current, rate)
            self.rate = rate

        try:
            self._refresh_rig_settings(current, profile)
            self.rig.start(mode, self.rate)
        except Exception as error:
            self._fault(error)
            if isinstance(error, ProjectError):
                raise
            raise ProjectError(self.error, 503) from error

        self.state = mode
        self.last_trigger = None

    def _device_for(self, slot):
        for camera in self.rig.cameras:
            if camera['slot'] == slot:
                return camera['deviceId']

        raise ProjectError('Choose a participating camera.', 404)

    def preview(self, project_id: str, token: str, slot: str):
        with self.guard:
            self._check(project_id, token)
            if not self.ready or self.state != 'idle':
                raise ProjectError('Stop acquisition before previewing.', 409)

            device = self._device_for(slot)
            try:
                current = self.projects.load(project_id)
                self._refresh_rig_settings(current, self.profile)
                return self.rig.preview(device)
            except Exception as error:
                self.state = 'fault'
                self._report(error)
                if isinstance(error, ProjectError):
                    raise
                raise ProjectError(self.error, 503) from error
            finally:
                self.heartbeat = monotonic()

    def image(
        self,
        project_id: str,
        token: str,
        slot: str,
        group: int | None,
    ):
        with self.guard:
            self._check(project_id, token)
            if group is not None:
                if group in self.pending:
                    _, images = self.pending[group]
                    if slot in images:
                        return images[slot]
                raise ProjectError('This unsaved frame is unavailable.', 404)

            device = self._device_for(slot)
            frame = self.last_frames.get(device)
            return frame['image'] if frame else None
