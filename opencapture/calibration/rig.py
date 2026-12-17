import math
from collections import deque
from time import monotonic

import numpy as np
from PIL import Image, ImageDraw

from ..validation import (
    ProjectError,
    camera_exposure,
    check_camera_output,
    check_device_exposure,
    saved_camera_output,
)


__all__ = [
    'FixtureRig',
    'HardwareCaptureRig',
    'SynchronizationLost',
    'camera_records',
    'project_exposures',
]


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


def _fixture_output(slot, record, profile):
    output = saved_camera_output(record)
    check_camera_output(slot, output, profile)

    bits = int(output['bitDepth'][4:])
    factor = 2 if output['sensorBinning'] else 1
    width, height = 640 // factor, 384 // factor
    roi = record.get('roi') or {
        'xStart': 0,
        'yStart': 0,
        'xEnd': width,
        'yEnd': height,
    }
    if roi['xEnd'] > width:
        raise ProjectError(f'{slot}: X end exceeds {width}.')
    if roi['yEnd'] > height:
        raise ProjectError(f'{slot}: Y end exceeds {height}.')

    gain_db = max(-120, min(120, output['gainDb']))
    return roi, bits, factor, gain_db


def _project_target(x, y, dx, dy, factor):
    projected_x = 78 + x * (1 - y * 0.00024) + y * 0.12 + dx
    projected_y = 36 + y - x * 0.032 + dy
    return projected_x / factor, projected_y / factor


class FixtureRig:
    source = 'Fixture cameras'
    sync_available = True
    supports_trigger = True
    min_rate = 0
    max_rate = 30.0

    def __init__(self, workspace: dict) -> None:
        self.cameras = camera_records(workspace)
        self.exposures = project_exposures(workspace)
        self.limits = {}
        self.outputs = {}

        profiles = {
            row['id']: row for row in workspace['opensync']['cameraProfiles']
        }
        for camera in workspace['project']['cameras']:
            slot = camera['slot']
            device_id = camera['deviceId']
            profile = profiles[camera['profileId']]
            self.limits[device_id] = (
                max(1, math.ceil(profile.get('minExposureUs') or 1)),
                profile.get('maxExposureUs'),
            )
            record = workspace['cameraFiles'][slot]
            self.outputs[device_id] = _fixture_output(slot, record, profile)

        self.trigger_count = 0
        self.pending = deque()
        self.mode = None
        self.period = None
        self.due = 0.0

    def open(self) -> None:
        pass

    def preview(self, device_id: str) -> Image.Image:
        return self._image(device_id, int(monotonic() * 3))

    def _image(self, device_id, pose):
        index = next(
            i
            for i, camera in enumerate(self.cameras)
            if camera['deviceId'] == device_id
        )
        phase = (pose % 60) * math.tau / 60
        dx = 7 * math.sin(phase) + index * 12
        dy = 5 * math.cos(phase) - index * 3

        exposure_ratio = self.exposures[device_id] / 300
        gain = min(2.1, max(0.08, math.sqrt(exposure_ratio)))
        roi, bits, factor, gain_db = self.outputs[device_id]
        gain *= 10 ** (gain_db / 20)

        width = roi['xEnd'] - roi['xStart']
        height = roi['yEnd'] - roi['yStart']
        dx -= roi['xStart'] * factor
        dy -= roi['yStart'] * factor

        image = Image.new('L', (width, height), 34)
        drawing = ImageDraw.Draw(image)
        corners = [
            _project_target(0, 0, dx, dy, factor),
            _project_target(490, 0, dx, dy, factor),
            _project_target(490, 318, dx, dy, factor),
            _project_target(0, 318, dx, dy, factor),
        ]
        drawing.polygon(corners, fill=191)

        for row in range(9):
            for col in range(14):
                x, y = _project_target(
                    24 + 34 * col,
                    23 + 34 * row,
                    dx,
                    dy,
                    factor,
                )
                r = (7.3 - 0.09 * row) / factor
                drawing.ellipse((x - r, y - r, x + r, y + r), fill=26)
                if row == 4 and col == 6:
                    span = r * 1.8
                    drawing.line((x - span, y, x + span, y), fill=26, width=3)
                    drawing.line((x, y - span, x, y + span), fill=26, width=3)

        levels = [min(255, round(value * gain)) for value in range(256)]
        image = image.point(levels)
        if bits > 8:
            pixels = np.asarray(image, dtype=np.uint16) << (bits - 8)
            image = Image.fromarray(pixels)
            image.info['sensorBits'] = bits

        return image

    def start(self, mode: str, rate: float | None) -> None:
        self.pending.clear()
        self.mode = mode
        self.period = None
        if mode == 'timed':
            self.period = 1 / rate
            self.due = monotonic() + self.period

    def software_trigger(self) -> None:
        if self.mode == 'triggered':
            self.trigger_count += 1
            self.pending.append(self.trigger_count)

    def next_group(self):
        if self.mode == 'timed' and monotonic() >= self.due:
            self.trigger_count += 1
            self.pending.append(self.trigger_count)
            self.due += self.period

        if not self.pending:
            return None

        trigger = self.pending.popleft()
        frames = {
            device: {
                'triggerId': trigger,
                'exposureUs': exposure,
                'image': self._image(device, trigger),
            }
            for device, exposure in self.exposures.items()
        }

        return trigger, frames

    def stop(self) -> None:
        self.mode = None
        self.pending.clear()

    def finish_groups(self):
        stopped = monotonic()
        while self.mode == 'timed' and self.due <= stopped:
            self.trigger_count += 1
            self.pending.append(self.trigger_count)
            self.due += self.period

        self.mode = None
        while self.pending:
            yield self.next_group()

    def close(self) -> None:
        self.stop()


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
        except Exception:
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
        camera = next(c for c in self.cameras if c['deviceId'] == device_id)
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
