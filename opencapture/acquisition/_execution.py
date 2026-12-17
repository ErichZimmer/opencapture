import time
from concurrent.futures import Future, wait
from dataclasses import dataclass
from functools import partial

from ..adapters.camera import CameraAdapter, CameraStream, Frame, StreamEvent
from ..adapters.synchronizer import SynchronizerOpenError
from ..host import start_device_operation
from ..validation import ProjectError
from ._waveform import finite_waveform
from .camera import ResolvedCamera


__all__ = [
    'QUIESCENT',
    '_Camera',
    '_RunExecution',
]

QUIESCENT = ('IDLE', 'ABORTED')


@dataclass
class _Camera:
    assignment: ResolvedCamera
    stream: CameraStream | None = None
    adapter: CameraAdapter | None = None
    session: object = None
    received: int = 0
    saved: int = 0
    saved_through: int = 0
    overtriggers: int = 0
    frame_fault: bool = False
    drained: bool = True
    frames_ended: bool = False
    arming: Future | None = None
    cutoff: Future | None = None
    reading: Future | None = None
    read_deadline: float | None = None
    finish_requested: bool = False
    buffered_through: int | None = None
    cutoff_started: bool = False
    cutoff_failed_at: float | None = None

    @property
    def slot(self):
        return self.assignment.alias

    @property
    def expected(self):
        return self.assignment.expected_frames

    def arm(self, devices, cancelled):
        record = self.assignment.as_record()
        arm_attempted = False

        try:
            if self.adapter is not None:
                session = self.adapter.open(record)
                session.__enter__()
                self.session = session
                self.adapter.configure_output(record)

            if cancelled.is_set():
                return

            stream = devices.open_camera(record)
            self.stream = stream
            identity = (self.slot, self.assignment.serial)
            if (stream.slot, stream.serial) != identity:
                msg = f'Camera identity does not match {identity}.'
                raise RuntimeError(msg)

            if not cancelled.is_set():
                arm_attempted = True
                stream.arm()
        finally:
            if not arm_attempted:
                self.drained = True

    def close(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = None

        if self.adapter is not None:
            session, self.session = self.session, None
            if session is None:
                self.adapter.close()
            else:
                session.__exit__(None, None, None)
            self.adapter = None

    def poll_frame(self, timeout):
        begin = getattr(self.stream, 'begin_read', None)
        if begin is None:
            return self.stream.read()

        if self.reading is None:
            self.reading = begin()
            self.read_deadline = time.monotonic() + timeout

        done, _ = wait([self.reading], timeout=0.001)
        if not done:
            if time.monotonic() >= self.read_deadline:
                raise TimeoutError('Camera frame read is still pending.')
            return None

        result, self.reading = self.reading, None
        return result.result()


class _RunExecution:
    def __init__(self, run):
        self.run = run
        self.stop_on_frame_fault = run.capture['on_overtrigger'] == 'stop'

        self.devices = None
        self.opening = None
        self.unclosed_devices = []
        self.close_futures = {}
        self.drain_deferred = False
        self.source_quiet = False

        self.apply_log = []
        self.diagnostics = {}
        self.first_status = None
        self.status = None
        self.start_ready = False
        self.started = False
        self.stop_sent = False
        self.terminal = False

        self.requires_complete_sequence = False
        self.software_start_sent = False
        self.terminal_drain_deadline = None

    @property
    def devices_closed(self):
        return not (
            self.opening or self.unclosed_devices or self.drain_deferred
        )

    def has_pending_camera_ops(self):
        return any(
            camera.arming or camera.cutoff or camera.reading
            for camera in self.run.cameras
        )

    def open_devices(self):
        run = self.run
        controller = run.controller
        selector = run.document['synchronizer']['device']
        connect = partial(
            controller.device_factory,
            selector,
            transcript=self.apply_log,
        )
        self.opening = start_device_operation(
            connect,
            'capture-open-synchronizer',
        )
        deadline = time.monotonic() + controller.start_timeout

        while not self.opening.done():
            if run.stop_requested.is_set():
                return

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                msg = 'Synchronizer discovery or connection timed out.'
                raise RuntimeError(msg)
            wait([self.opening], timeout=min(remaining, 0.05))

        opening, self.opening = self.opening, None
        self.devices = opening.result()
        self.apply_log = self.devices.transcript
        self.diagnostics = self.devices.diagnostics

    def prepare_camera(self, camera, operation, stage):
        run = self.run
        camera.arming = start_device_operation(
            operation,
            f'capture-prepare-{camera.slot}',
        )

        done, _ = wait([camera.arming], timeout=run.controller.start_timeout)
        if not done:
            run.cancel_preparation.set()
            msg = f'Camera {stage} deadline expired for {camera.slot}.'
            raise RuntimeError(msg)

        prepared, camera.arming = camera.arming, None
        prepared.result()

    def verify_cameras(self):
        run = self.run
        for camera in run.cameras:
            if run.stop_requested.is_set():
                return False

            verify = getattr(camera.stream, 'verify_ready', None)
            if verify is not None:
                self.prepare_camera(camera, verify, 'readiness check')

        return not run.stop_requested.is_set()

    def check_start_status(self):
        run = self.run
        controller = run.controller
        previous = self.status
        status = self.observe()
        aborting = status in ('ABORT_REQUESTED', 'ABORTING')
        new_abort = status == 'ABORTED' and previous != 'ABORTED'

        if aborting or new_abort:
            run.abort_source = 'synchronizer'
            self.terminal = new_abort
            if new_abort:
                self.terminal_drain_deadline = (
                    time.monotonic() + controller.drain_timeout
                )
            return False

        if status not in QUIESCENT:
            raise RuntimeError(f'Unexpected status before start: {status}')

        return True

    def prepare_devices(self):
        run = self.run
        if run.stop_requested.is_set():
            return

        self.devices.program_until_stopped(
            run.plan.as_dict(),
            run.cancel_preparation,
        )
        if run.stop_requested.is_set():
            return

        if not self.check_start_status():
            return

        for camera in run.cameras:
            if run.stop_requested.is_set():
                return

            camera.adapter = self.devices.camera_adapters.get(camera.slot)

            # A lost arm acknowledgement can leave an active camera.
            camera.drained = False
            arm = partial(camera.arm, self.devices, run.cancel_preparation)
            self.prepare_camera(camera, arm, 'arming')
            if run.stop_requested.is_set():
                return
            if getattr(camera.stream, 'requires_complete_sequence', False):
                self.requires_complete_sequence = True

        run.storage.check_buffer_capacity(run.cameras)

        if not self.verify_cameras():
            return

        self.devices.arm_sequence()

        software = run.capture['start'] == 'software'
        with run.controller.condition:
            if run.stop_requested.is_set():
                return
            self.start_ready = not software
            run.transition('Armed')

        if software and self.check_start_status():
            if not self.verify_cameras():
                return

            # Order start against stop while letting a later stop intent
            # remain observable throughout the adapter's acknowledgement.
            with run.controller.condition:
                if run.stop_requested.is_set():
                    return
                self.start_ready = True

            self.devices.start()
            self.software_start_sent = True

    def close_devices(self, devices):
        owned = [device for device in devices if device is not None]
        self.unclosed_devices = []
        if not owned:
            return []

        # Keep each in-flight close across retries. A stalled settings
        # restore must not prevent the synchronizer or other cameras closing.
        for device in owned:
            if id(device) in self.close_futures:
                continue
            self.close_futures[id(device)] = start_device_operation(
                device.close,
                'capture-device-cleanup',
            )

        wait(
            self.close_futures.values(),
            timeout=self.run.controller.drain_timeout,
        )
        errors = []

        for device in owned:
            future = self.close_futures[id(device)]
            if not future.done():
                self.unclosed_devices.append(device)
                name = getattr(device, 'slot', 'synchronizer')
                errors.append(f'Device cleanup still pending for {name}.')
                continue

            del self.close_futures[id(device)]
            try:
                status = future.result()
                if device is self.devices and status in QUIESCENT:
                    self.status = status
                    self.terminal = True
            except Exception as error:
                self.unclosed_devices.append(device)
                errors.append(f'Device cleanup failed: {error}')

        return errors

    def close_capture_devices(self):
        cameras = [
            camera
            for camera in self.run.cameras
            if camera.stream is not None or camera.adapter is not None
        ]
        errors = self.close_devices([*cameras, self.devices])
        for message in errors:
            self.run.fault(message)

        return errors

    def close_drained_cameras(self):
        drained = [
            camera
            for camera in self.run.cameras
            if camera.drained
            and not camera.arming
            and (camera.stream is not None or camera.adapter is not None)
        ]
        for error in self.close_devices(drained):
            self.run.fault(error)

    def wait_pending_camera_ops(self):
        run = self.run
        timeout = run.controller.drain_timeout

        for camera in run.cameras:
            if camera.reading is not None:
                done, _ = wait([camera.reading], timeout=timeout)
                if not done:
                    msg = f'Camera read still pending for {camera.slot}.'
                    raise ProjectError(msg, 409)

            if camera.cutoff is not None:
                done, _ = wait([camera.cutoff], timeout=timeout)
                if not done:
                    msg = (
                        f'Camera trigger cutoff still pending for '
                        f'{camera.slot}.'
                    )
                    raise ProjectError(msg, 409)

            if camera.arming is None:
                continue
            done, _ = wait([camera.arming], timeout=timeout)
            if not done:
                msg = f'Camera setup still pending for {camera.slot}.'
                raise ProjectError(msg, 409)

            try:
                camera.arming.result()
            except Exception as error:
                run.fault(f'{camera.slot} arm failed: {error}')
            camera.arming = None

    def wait_pending_synchronizer_open(self):
        if self.opening is None:
            return False

        run = self.run
        done, _ = wait([self.opening], timeout=run.controller.drain_timeout)
        if not done:
            msg = 'Synchronizer connection is still pending.'
            raise ProjectError(msg, 409)

        opening, self.opening = self.opening, None
        try:
            self.devices = opening.result()
        except Exception as error:
            if isinstance(error, SynchronizerOpenError):
                self.unclosed_devices.append(error.adapter)
            run.fault(f'Synchronizer connection failed: {error}')
            run.outcome = 'failure'
        else:
            self.unclosed_devices.append(self.devices)
            self.apply_log = self.devices.transcript

        return True

    def observe(self):
        status = self.devices.status()
        if not isinstance(status, str) or not status:
            raise ValueError('Missing synchronizer status.')

        self.status = status
        if self.first_status is None:
            self.first_status = self.status

        return self.status

    def pending_exposure_seconds(self):
        pending = (
            camera.assignment.exposure_us
            for camera in self.run.cameras
            if camera.received < camera.expected
        )
        return max(pending, default=0) / 1_000_000

    def remaining_illumination_seconds(self):
        waveform = finite_waveform(self.run.document)
        events = self.run.document['sequence']['events_per_sample']
        camera_offsets = [
            event['offset_us']
            for event in events
            if event['camera_outputs']
        ]
        last_camera_us = waveform.event_shift_us + max(
            camera_offsets,
            default=0,
        )
        remaining_us = float(waveform.end_us) - last_camera_us
        return max(0.0, remaining_us / 1_000_000)

    def observe_execution(self, frames_received=False):
        run = self.run
        controller = run.controller
        previous = self.status
        try:
            status = self.observe()
        except Exception as error:
            run.fault(f'Cannot confirm synchronizer status: {error}')
            status = None

        active = status in ('ARMING', 'RUNNING', 'DISARMING')
        start_requested = (
            self.software_start_sent or run.capture['start'] == 'physical'
        )
        short_run = self.start_ready and start_requested and frames_received

        if not self.started and (active or short_run):
            self.started = True
            if run.state == 'Armed':
                run.transition('Acquiring')

        # An ABORTED latch can outlive the previous run.
        stale_abort = previous == status == 'ABORTED'
        if stale_abort and not (self.started or self.stop_sent):
            return

        aborting = status in ('ABORT_REQUESTED', 'ABORTING', 'ABORTED')
        if aborting and not self.stop_sent:
            run.abort_source = run.abort_source or 'synchronizer'

        stopped = self.stop_sent or run.abort_source == 'synchronizer'
        execution_ended = self.started or stopped

        if status == 'ABORTED' or (status == 'IDLE' and execution_ended):
            if self.terminal_drain_deadline is None:
                grace = controller.drain_timeout
                if status == 'IDLE' and not stopped:
                    # OpenSync can finish while the last shutter is open.
                    grace += self.pending_exposure_seconds()
                self.terminal_drain_deadline = time.monotonic() + grace
            self.terminal = True
        elif status not in (None, 'IDLE') and not (active or aborting):
            run.fault(f'Unexpected synchronizer status: {status}')

    def request_stop(self):
        controller = self.run.controller
        deadline = time.monotonic() + controller.drain_timeout
        self.stop_sent = True
        try:
            self.devices.stop()
        except Exception as error:
            self.run.fault(f'Cannot confirm stop command: {error}')

        return deadline

    def receive(self, camera, frame):
        run = self.run
        camera.received += 1
        try:
            run.storage.stage_frame(camera, frame)
        except ValueError as error:
            msg = f'{camera.slot} invalid frame {camera.received}: {error}'
            run.fault(msg)
            prefix = (camera.received - 1) // len(run.roles)
            run.match_through = min(run.match_through, prefix)

        provisional = getattr(
            camera.stream,
            'requires_complete_sequence',
            False,
        )
        if camera.received > camera.expected:
            run.fault(
                f'{camera.slot} supplied extra frames.',
                stop=self.stop_on_frame_fault,
            )
            return

        if provisional and frame.sample is None and frame.role is None:
            offset = (camera.received - 1) // len(run.roles)
            run.match_through = min(run.match_through, offset)
            return

        offset, role_index = divmod(camera.received - 1, len(run.roles))
        sample = offset + 1
        role = run.roles[role_index]

        stopping = (
            run.abort_source or run.stop_requested.is_set() or self.stop_sent
        )
        # An interrupted exposure may carry either part of its identity.
        # A supplied index or role must still agree with the stream.
        needs_identity = not stopping and sample <= run.match_through
        check_sample = needs_identity or frame.sample is not None
        check_role = needs_identity or frame.role is not None
        wrong_sample = (
            type(frame.sample) is not int or frame.sample != sample
        )

        if (check_sample and wrong_sample) or (
            check_role and frame.role != role
        ):
            msg = (
                f'{camera.slot} frame {camera.received} supplied sample '
                f'{frame.sample} role {frame.role}, expected sample {sample} '
                f'role {role}.'
            )
            run.fault(msg)
            run.match_through = min(run.match_through, offset)
        elif stopping and (
            run.controller.capture_source == 'hardware'
            or frame.sample is None
            or frame.role is None
        ):
            run.match_through = min(run.match_through, offset)

    def camera_fault(self, camera, event, *, ordered):
        run = self.run
        camera.frame_fault = True

        if event is StreamEvent.OVERTRIGGER:
            camera.overtriggers += 1
            run.fault(
                f'{camera.slot} reported an overtrigger.',
                stop=self.stop_on_frame_fault,
            )
        elif event is StreamEvent.INPUT_GAP:
            run.fault(
                f'{camera.slot} counted input edges without a frame.',
                stop=self.stop_on_frame_fault,
            )
        elif event is StreamEvent.OVERFLOW:
            run.fault(
                f'{camera.slot} reported buffer overflow.',
                stop=self.stop_on_frame_fault,
            )
        elif event is StreamEvent.DISCONNECTED:
            run.fault(f'Camera {camera.assignment.serial} disconnected.')
        else:
            raise ValueError('Unknown camera stream event.')

        # Only an in-stream event establishes which frames preceded it.
        prefix = camera.received // len(run.roles) if ordered else run.matched
        run.match_through = min(run.match_through, prefix)

    def stream_failed(self, camera, error):
        run = self.run
        camera.frame_fault = True
        run.fault(f'{camera.slot} stream failed: {error}')

        # A failed poll does not seal the camera queue. Keep draining
        # until the stream confirms its end or the drain deadline expires.
        complete = camera.received // len(run.roles)
        run.match_through = min(run.match_through, complete)

    def _read_camera_batch(self, camera, reads):
        run = self.run
        controller = run.controller
        packets = []
        # Amortize serial status latency across ready grab results. During
        # drain, charge each read against the individual stream deadline.
        deadline = time.monotonic() + 0.01 / len(run.cameras)

        for _ in range(reads):
            packet = None
            try:
                if not camera.frames_ended:
                    packet = camera.poll_frame(controller.drain_timeout)
                event = camera.stream.read_event()
            except Exception as error:
                packets.append((camera, packet, error))
                break

            packets.append((camera, packet, event))
            if not isinstance(packet, Frame) or event:
                break
            if run.stop_requested.is_set() or time.monotonic() >= deadline:
                break

        return packets

    def poll_cameras(self, *, observe_device=False):
        run = self.run
        packets = []
        reads = 16 if observe_device else 1

        for camera in run.cameras:
            if camera.drained or camera.stream is None:
                continue
            if camera.arming is not None or camera.cutoff is not None:
                continue

            packets.extend(self._read_camera_batch(camera, reads))

        frames = [
            packet for _, packet, _ in packets if isinstance(packet, Frame)
        ]
        if observe_device:
            self.observe_execution(bool(frames))

        for camera, packet, event in packets:
            if packet is StreamEvent.DRAINED:
                camera.frames_ended = True
                if not (self.terminal or self.stop_sent or run.abort_source):
                    camera.frame_fault = True
                    msg = (
                        f'{camera.slot} ended before the synchronizer stopped.'
                    )
                    run.fault(msg)
                complete = camera.received // len(run.roles)
                run.match_through = min(run.match_through, complete)
            elif isinstance(packet, Frame):
                self.receive(camera, packet)
                if self.terminal_drain_deadline is not None:
                    self.check_terminal_drain(camera)
            elif packet is not None:
                self.camera_fault(camera, packet, ordered=True)

            if isinstance(event, Exception):
                self.stream_failed(camera, event)
            elif event is not None:
                self.camera_fault(camera, event, ordered=False)
            elif camera.frames_ended:
                camera.drained = True

        return bool(frames)

    def check_terminal_drain(self, camera):
        run = self.run
        controller = run.controller
        if camera.buffered_through is not None:
            if camera.received <= camera.buffered_through:
                return
            prefix = camera.buffered_through // len(run.roles)
            run.match_through = min(run.match_through, prefix)

        # A camera cutoff leaves a finite queue of accepted exposures.
        if getattr(camera.stream, 'stop_accepting_triggers', None) is not None:
            if camera.cutoff_failed_at is None:
                return
            deadline = camera.cutoff_failed_at + controller.drain_timeout
        else:
            deadline = self.terminal_drain_deadline

        if time.monotonic() >= deadline:
            camera.frame_fault = True
            msg = (
                f'{camera.slot} supplied frames past the terminal drain '
                'deadline.'
            )
            run.fault(msg)
            camera.drained = True

    def finish_poll(self, received):
        run = self.run
        run.update_matched()
        if run.state != 'Finalized':
            run.controller._publish(run.snapshot())

        if not received:
            time.sleep(0.005)

    def finish_streams(self, transfer_deadline):
        run = self.run

        for camera in run.cameras:
            if (
                camera.drained
                or camera.arming is not None
                or camera.reading is not None
            ):
                continue

            grace_elapsed = (
                self.terminal_drain_deadline is not None
                and time.monotonic() >= self.terminal_drain_deadline
            )
            cutoff = getattr(camera.stream, 'stop_accepting_triggers', None)
            stop_input = (
                run.stop_requested.is_set()
                or not self.source_quiet
                or grace_elapsed
            )

            if cutoff is not None and stop_input and not camera.cutoff_started:
                camera.cutoff_started = True
                camera.cutoff = start_device_operation(
                    cutoff,
                    f'capture-cutoff-{camera.slot}',
                )

            if camera.cutoff is not None:
                if not camera.cutoff.done():
                    continue
                completed, camera.cutoff = camera.cutoff, None
                try:
                    completed.result()
                except Exception as error:
                    msg = (
                        f'{camera.slot} trigger cutoff failed: {error}. '
                        'Draining available grab results.'
                    )
                    run.fault(msg)
                    run.match_through = run.matched
                    camera.cutoff_failed_at = time.monotonic()

            if camera.finish_requested:
                continue

            camera.finish_requested = True
            try:
                finish_by = getattr(camera.stream, 'finish_by', None)
                if finish_by is None:
                    camera.buffered_through = camera.stream.finish()
                else:
                    camera.buffered_through = finish_by(transfer_deadline)
            except Exception as error:
                run.fault(f'{camera.slot} drain failed: {error}')
                run.match_through = run.matched

    def drain_streams(self):
        run = self.run
        controller = run.controller

        if run.state not in ('Draining', 'Finalized'):
            run.transition('Draining')

        transfer_deadline = time.monotonic() + controller.drain_timeout
        if self.terminal_drain_deadline is not None:
            transfer_deadline = max(
                transfer_deadline,
                self.terminal_drain_deadline,
            )

        deadline = transfer_deadline
        has_finish_by = any(
            getattr(camera.stream, 'finish_by', None) for camera in run.cameras
        )
        if has_finish_by:
            # FrameStart has no live edge counter. Give the SDK a bounded
            # polling interval after its exposure and transfer grace.
            deadline += controller.drain_timeout

        recovering = not self.terminal
        if recovering:
            run.match_through = run.matched

        if not self.drain_deferred:
            self.source_quiet = self.terminal

        deferred = 0
        while not self.terminal or not all(
            camera.drained for camera in run.cameras
        ):
            self.finish_streams(transfer_deadline)
            if not self.terminal:
                self.observe_execution()
                if self.terminal:
                    deadline = time.monotonic() + controller.drain_timeout

            received = self.poll_cameras()
            now = time.monotonic()

            unread = [camera for camera in run.cameras if not camera.drained]
            deferred = sum(
                camera.arming is not None
                or (camera.reading is not None and now >= deadline)
                or (camera.cutoff is not None and now >= deadline)
                for camera in unread
            )

            if now > deadline and (unread or not self.terminal):
                for camera in unread:
                    if camera.reading is not None:
                        msg = (
                            f'Camera frame read still pending for '
                            f'{camera.slot}.'
                        )
                        run.fault(msg)
                    if camera.cutoff is not None:
                        msg = (
                            f'Camera trigger cutoff still pending for '
                            f'{camera.slot}.'
                        )
                        run.fault(msg)
                msg = (
                    'Drain deadline expired before all cameras confirmed '
                    'completion.'
                )
                run.fault(msg)
                run.match_through = run.matched

                if recovering:
                    break
                recovering = True
                deadline = now + controller.drain_timeout

            if self.terminal and len(unread) == deferred:
                break

            self.finish_poll(received)

        run.update_matched()
        self.drain_deferred = deferred > 0 or any(
            camera.cutoff_started
            and camera.cutoff_failed_at is None
            and not camera.drained
            for camera in run.cameras
        )

    def monitor(self):
        run = self.run
        controller = run.controller

        # Software starts expect timely execution evidence; physical starts
        # wait indefinitely for OpenSync or an operator stop.
        software_start = run.capture['start'] == 'software'
        start_deadline = (
            time.monotonic()
            + controller.start_timeout
            + self.pending_exposure_seconds()
            if software_start
            else None
        )
        completion_deadline = None
        terminal_deadline = None

        while not self.terminal:
            waiting_for_start = run.state == 'Armed' and not self.started

            if run.stop_requested.is_set():
                run.abort_source = run.abort_source or 'operator'
            stop_requested = run.stop_needed or run.stop_requested.is_set()
            if stop_requested and not self.stop_sent:
                terminal_deadline = self.request_stop()

            received = self.poll_cameras(observe_device=True)
            now = time.monotonic()

            if (
                waiting_for_start
                and start_deadline is not None
                and now >= start_deadline
                and not run.abort_source
            ):
                msg = (
                    'Start deadline expired without timely execution '
                    'evidence.'
                )
                run.fault(msg)

            if self.started and run.capture['timing'] == 'free_run':
                if completion_deadline is None:
                    periods = (
                        run.capture['samples']
                        + (run.capture['warm_up_triggers'] or 0)
                    )
                    duration = periods / run.capture['repetition_frequency_hz']
                    completion_deadline = (
                        now + duration + controller.drain_timeout
                    )
                elif now > completion_deadline and terminal_deadline is None:
                    run.fault('Free-run completion deadline expired.')
            elif (
                self.started
                and run.capture['timing'] == 'hardware'
                and terminal_deadline is None
                and all(
                    camera.received >= camera.expected
                    for camera in run.cameras
                )
            ):
                terminal_deadline = (
                    now
                    + self.remaining_illumination_seconds()
                    + controller.drain_timeout
                )

            if self.terminal:
                if terminal_deadline is not None and now > terminal_deadline:
                    msg = (
                        'Synchronizer terminal state observed after the '
                        'deadline.'
                    )
                    run.fault(msg)
                    run.match_through = run.matched
                run.update_matched()
                break

            stopping = run.stop_needed or run.stop_requested.is_set()
            if terminal_deadline is not None and now >= terminal_deadline:
                if self.stop_sent:
                    msg = (
                        'Drain deadline expired without a confirmed '
                        'synchronizer stop.'
                    )
                    run.fault(msg)
                    break
                if not stopping:
                    msg = (
                        'Synchronizer did not reach a confirmed terminal '
                        'state.'
                    )
                    run.fault(msg)
                    stopping = True

            finishing = self.status == 'DISARMING' or run.abort_source
            if stopping and not self.stop_sent:
                terminal_deadline = self.request_stop()
            elif finishing:
                disarm_deadline = now + controller.drain_timeout
                if terminal_deadline is None:
                    terminal_deadline = disarm_deadline
                else:
                    terminal_deadline = min(terminal_deadline, disarm_deadline)

            if terminal_deadline is not None and run.state != 'Draining':
                run.transition('Draining')

            self.finish_poll(received)

        self.drain_streams()

    def execute(self):
        self.open_devices()
        if self.run.stop_requested.is_set():
            return

        if self.observe() not in QUIESCENT:
            msg = f'Synchronizer is not quiescent: {self.status}'
            raise RuntimeError(msg)

        try:
            self.prepare_devices()
        except Exception as error:
            self.run.fault(f'Could not prepare or start devices: {error}')
            self.run.match_through = self.run.matched

        try:
            self.monitor()
        finally:
            if not (self.terminal or self.stop_sent):
                self.request_stop()
