from contextlib import ExitStack
from time import monotonic, sleep

from PIL import Image

from ..adapters.camera import StreamEvent, validate_frame_pixels
from ..adapters.registry import selected_camera
from ..validation import ProjectError
from .rig import SynchronizationLost


__all__ = [
    'CalibrationCameras',
    'camera_wiring',
]


def camera_wiring(wiring: dict, record: dict) -> dict:
    wires = wiring['cameras']
    device = record['deviceId']
    if device not in wires:
        serial = record['serial']
        msg = f'No calibration wiring for camera {serial}.'
        raise ProjectError(msg)

    return wires[device]


class CalibrationCameras:
    def __init__(self, wiring: dict, assignments: dict, registry) -> None:
        self.wiring = wiring
        self.assignments = assignments
        self.registry = registry
        self.adapters = {}
        self.sessions = {}
        self.streams = {}
        self.pending = {}
        self.drained = set()
        self.epoch = 0
        self.expected = 0
        self.transfer_timeout = 0.0
        self.next_counter_check = 0.0
        self.deadline = None
        self.finishing = False

    def open(self, cameras: list[dict]) -> None:
        for record in cameras:
            device = record['deviceId']
            assignment = self.assignments[device]
            adapter_id = assignment['profile']['adapter']
            adapter = selected_camera(adapter_id, self.registry)()
            self.adapters[device] = adapter
            session = adapter.open(assignment)
            session.__enter__()
            self.sessions[device] = session
            adapter.configure_output(assignment)

    def exposures(self) -> dict:
        return {
            key: adapter.exposure_us
            for key, adapter in self.adapters.items()
        }

    def exposure_limits(self) -> dict:
        return {
            key: adapter.exposure_limits
            for key, adapter in self.adapters.items()
        }

    def set_exposures(self, values: dict) -> None:
        with ExitStack() as rollback:
            for device, value in values.items():
                adapter = self.adapters[device]
                rollback.callback(adapter.set_exposure, adapter.exposure_us)
                adapter.set_exposure(value)

            rollback.pop_all()

    def preview(self, device: str):
        return self.adapters[device].preview()

    def arm(self, cameras: list[dict]) -> None:
        self.epoch += 1
        self.expected = 1
        self.finishing = False
        max_exposure_us = max(self.exposures().values())
        self.transfer_timeout = 1 + max_exposure_us / 1_000_000

        for record in cameras:
            device = record['deviceId']
            line = camera_wiring(self.wiring, record)['input']
            if line is None:
                serial = record['serial']
                msg = (
                    'Choose Trigger input in the camera profile for '
                    f'{serial}.'
                )
                raise ProjectError(msg)

            adapter = self.adapters[device]
            assignment = {
                **self.assignments[device],
                'trigger_input': line,
                'trigger_edge': 'rising',
            }
            self.assignments[device] = assignment
            stream = adapter.create_stream(assignment, ('single_exposure',))
            self.streams[device] = stream

            expected_identity = (record['slot'], record['serial'])
            if (stream.slot, stream.serial) != expected_identity:
                msg = 'The calibration stream has the wrong camera identity.'
                raise ProjectError(msg)

            stream.arm()
            identifies_edges = getattr(
                stream,
                'identifies_trigger_edges',
                False,
            )
            if len(cameras) > 1 and not identifies_edges:
                msg = (
                    f'{stream.serial} cannot identify common triggers on '
                    f'{line} for multi-camera calibration.'
                )
                raise ProjectError(msg)

        for stream in self.streams.values():
            verify = getattr(stream, 'verify_ready', None)
            if verify is not None:
                verify()

        self.next_counter_check = monotonic()

    def _check_event(self, stream, event):
        if event is StreamEvent.DISCONNECTED:
            msg = f'Camera {stream.serial} disconnected.'
            raise RuntimeError(msg)
        
        if event is not None:
            label = event.value.replace('_', ' ')

            msg = f'{stream.slot} reported {label}.'
            raise SynchronizationLost(msg)

    def _poll_stream(self, device, stream):
        self._check_event(stream, stream.read_event())
        if device in self.pending or device in self.drained:
            return

        packet = stream.read()
        self._check_event(stream, stream.read_event())
        if packet is None:
            return

        if packet is StreamEvent.DRAINED:
            if not self.finishing:
                msg = f'{stream.slot} stopped grabbing.'
                raise RuntimeError(msg)
            
            self.drained.add(device)
            return

        if isinstance(packet, StreamEvent):
            self._check_event(stream, packet)

        if packet.sample != self.expected or packet.role != 'single_exposure':
            msg = 'A camera skipped or repeated a trigger.'
            raise SynchronizationLost(msg)

        assignment = self.assignments[device]
        try:
            validate_frame_pixels(
                packet.pixels,
                assignment['pixel_format'],
                assignment.get('roi'),
            )
        except ValueError as error:
            msg = f'{stream.slot}: {error}'
            raise ValueError(msg) from error

        image = Image.fromarray(packet.pixels)
        bits = assignment['pixel_format'].removeprefix('Mono')
        image.info['sensorBits'] = int(bits)
        self.pending[device] = {
            'triggerId': f'{self.epoch}/{self.expected}',
            'exposureUs': assignment['exposure_us'],
            'image': image,
        }

    def poll_trigger_group(self):
        for device, stream in self.streams.items():
            self._poll_stream(device, stream)

        if len(self.pending) == len(self.streams) and self.pending:
            frames, self.pending = self.pending, {}
            identity = f'{self.epoch}/{self.expected}'
            self.expected += 1
            self.deadline = None

            return identity, frames

        if self.pending and self.drained:
            msg = 'A final trigger has an incomplete camera group.'
            raise SynchronizationLost(msg)

        now = monotonic()
        should_check = self.pending or now >= self.next_counter_check
        if self.deadline is None and should_check:
            self.next_counter_check = now + 0.1
            if self.pending or self._camera_counted_edge():
                self.deadline = now + self.transfer_timeout

        if self.deadline is not None and now >= self.deadline:
            msg = (
                'The common trigger did not produce a frame from every '
                'camera.'
            )
            raise SynchronizationLost(msg)

        return None

    def _camera_counted_edge(self):
        for device, stream in self.streams.items():
            if device in self.drained:
                continue

            count = getattr(stream, 'counted_input_edges', None)
            edges = count() if count is not None else None
            if edges is not None and edges >= self.expected:
                return True

        return False

    def _close_stream(self, device):
        self.streams[device].close()
        del self.streams[device]

    def disarm_and_drain(self) -> None:
        with ExitStack() as cleanup:
            for device in self.streams:
                cleanup.callback(self._close_stream, device)

        self.pending.clear()
        self.drained.clear()
        self.deadline = None

    def drain_trigger_groups(self):
        deadline = monotonic() + self.transfer_timeout
        self.finishing = True

        for stream in self.streams.values():
            cutoff = getattr(stream, 'stop_accepting_triggers', None)
            if cutoff is not None:
                cutoff()

        for stream in self.streams.values():
            finish_by = getattr(stream, 'finish_by', None)
            if finish_by is None:
                stream.finish()
            else:
                finish_by(deadline)

        while len(self.drained) < len(self.streams):
            expired = monotonic() >= deadline
            packet = self.poll_trigger_group()
            if packet is not None:
                yield packet
            elif len(self.drained) < len(self.streams):
                if expired:
                    msg = 'Timed out draining the calibration cameras.'
                    raise SynchronizationLost(msg)

                polling_tim_s = 0.002
                sleep(polling_tim_s)

    def _close_session(self, device):
        session = self.sessions.pop(device, None)
        if session is None:
            self.adapters[device].close()
        else:
            session.__exit__(None, None, None)

        del self.adapters[device]

    def close(self) -> None:
        try:
            self.disarm_and_drain()
        finally:
            # A failed stream may still own callbacks on its borrowed camera.
            with ExitStack() as cleanup:
                for device in self.adapters:
                    if device not in self.streams:
                        cleanup.callback(self._close_session, device)
