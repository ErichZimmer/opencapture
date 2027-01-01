import logging
from collections import deque
from time import monotonic

from PIL import Image

from ..validation import (
    ProjectError,
    camera_exposure,
    check_device_exposure,
)


__all__ = [
    'HardwareCaptureRig',
    'SynchronizationLost',
    'camera_records',
    'project_exposures',
]

LOG = logging.getLogger(__name__)


class SynchronizationLost(Exception):
    pass


def project_exposures(workspace: dict) -> dict:
    profiles = {
        row['id']: row for row in workspace['opensync']['cameraProfiles']
    }
    files = workspace['cameraFiles']
    exposures = {}

    for camera in workspace['project']['cameras']:
        slot = camera['slot']
        profile = profiles[camera['profileId']]
        value = files[slot]['exposureUs']
        exposures[camera['deviceId']] = camera_exposure(
            value,
            f'{slot} exposure',
            profile,
        )

    return exposures


def camera_records(workspace: dict) -> list[dict]:
    devices = {
        device['id']: device
        for device in workspace['opensync']['cameraDevices']
    }
    records = []

    for assignment in workspace['project']['cameras']:
        device_id = assignment['deviceId']
        records.append({
            'deviceId': device_id,
            'slot': assignment['slot'],
            'serial': devices[device_id]['serial'],
        })

    return records


class HardwareCaptureRig:
    source = 'Hardware'

    def __init__(
        self,
        workspace: dict,
        camera_devices,
        synchronizer,
    ) -> None:
        self.cameras = camera_records(workspace)
        self.exposures = project_exposures(workspace)
        self.camera_devices = camera_devices
        self.synchronizer = synchronizer
        self.workspace = workspace

        self.supports_trigger = False
        self.min_rate = 0
        self.max_rate = None
        self.limits = {}
        self.sync_open = False
        self.sync_available = False
        self.cameras_open = False
        self.sequence_pending = False
        self.software_wait = deque()
        self.transfer_timeout = 0.0
        self.period = None
        self.timed_deadline = None

    def _open_sync(self):
        self.supports_trigger = False
        self.min_rate, self.max_rate = 0, None

        assignment = self.workspace['project']['synchronizer']
        if assignment['deviceId'] is not None:
            self.sync_open = True
            self.synchronizer.open(assignment)
            self.supports_trigger = self.synchronizer.supports_trigger
            self.min_rate, self.max_rate = self.synchronizer.rate_limits()

    def _open_cameras(self, cameras):
        self.cameras_open = True
        self.camera_devices.open(cameras)
        limits = self.camera_devices.exposure_limits()

        for camera in cameras:
            device = camera['deviceId']
            check_device_exposure(
                camera['slot'],
                self.exposures[device],
                limits[device],
            )

        return limits

    def open(self) -> None:
        try:
            self._open_sync()
            self.sync_available = self.sync_open
        except Exception as error:
            LOG.warning('Calibration synchronizer unavailable: %s', error)
            self.sync_available = False
            if self.sync_open:
                self.synchronizer.close()
                self.sync_open = False

        self.limits = self._open_cameras(self.cameras)
        self.stop()

    def _apply_exposures(self, values):
        self.camera_devices.set_exposures(values)
        measured = self.camera_devices.exposures()
        for device, value in values.items():
            if measured[device] != value:
                msg = f'{device} did not accept {value} µs.'
                raise ProjectError(msg)

    def preview(self, device_id: str) -> Image.Image:
        camera = None
        for item in self.cameras:
            if item['deviceId'] == device_id:
                camera = item
                break
        if camera is None:
            raise KeyError(device_id)
        try:
            self._open_cameras([camera])
            value = self.exposures[device_id]
            self._apply_exposures({device_id: value})
            return self.camera_devices.preview(device_id)
        finally:
            self._close_cameras()

    def start(self, mode: str, rate: float | None) -> None:
        self._open_sync()
        self._open_cameras(self.cameras)
        self._apply_exposures(self.exposures)

        # The adapter owns cleanup of a partially loaded sequence.
        self.synchronizer.prepare_camera_triggers(self.cameras, mode, rate)
        self.sequence_pending = True
        self.camera_devices.arm(self.cameras)
        self.synchronizer.start()

        self.software_wait = deque()
        max_exposure_us = max(self.exposures.values())
        self.transfer_timeout = 1 + max_exposure_us / 1_000_000
        self.period = 1 / rate if mode == 'timed' else None
        self.timed_deadline = self._timed_deadline(monotonic())

    def _timed_deadline(self, now):
        if self.period is None:
            return None

        return now + self.period + self.transfer_timeout

    def software_trigger(self) -> None:
        if not self.supports_trigger:
            msg = 'The synchronizer does not support a software trigger.'
            raise RuntimeError(msg)

        self.synchronizer.trigger()
        self.software_wait.append(monotonic() + self.transfer_timeout)

    def _observe(self, packet):
        now = monotonic()
        if packet:
            self.timed_deadline = self._timed_deadline(now)
            if self.software_wait:
                self.software_wait.popleft()
        elif self.software_wait and now >= self.software_wait[0]:
            msg = 'An acknowledged software trigger produced no group.'
            raise SynchronizationLost(msg)
        elif self.timed_deadline is not None and now >= self.timed_deadline:
            msg = 'Cameras missed a timed synchronizer trigger.'
            raise SynchronizationLost(msg)

        return packet

    def next_group(self):
        self.synchronizer.check_running()
        packet = self.camera_devices.poll_trigger_group()
        return self._observe(packet)

    def _stop_sequence(self):
        if self.sequence_pending:
            self.synchronizer.stop_and_verify()
            self.sequence_pending = False

    def stop(self) -> None:
        try:
            self._stop_sequence()
        finally:
            try:
                self._close_cameras()
            finally:
                if self.sync_open and not self.sequence_pending:
                    self.synchronizer.close()
                    self.sync_open = False

    def finish_groups(self):
        self._stop_sequence()
        self.timed_deadline = None

        for packet in self.camera_devices.drain_trigger_groups():
            yield self._observe(packet)

        if self.software_wait:
            msg = 'An acknowledged software trigger produced no group.'
            raise SynchronizationLost(msg)

    def _close_cameras(self):
        if not self.cameras_open:
            return

        self.camera_devices.close()
        self.cameras_open = False

    def close(self) -> None:
        self.stop()
