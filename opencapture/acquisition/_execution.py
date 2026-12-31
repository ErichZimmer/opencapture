import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from functools import partial

from ..adapters.camera import (
    CameraAdapter,
    CameraStream,
    Frame,
    StreamEvent,
    sensor_requested,
)
from ..host import start_device_operation
from ._storage import check_buffer_capacity, stage_frame
from ._waveform import finite_waveform
from .camera import ResolvedCamera


__all__ = [
    '_Camera',
    'close_capture_devices',
    'drain_streams',
    'execute_capture',
    'monitor_capture',
    'open_devices',
    'prepare_devices',
]


@dataclass
class _Camera:
    assignment: ResolvedCamera
    stream: CameraStream | None = None
    adapter: CameraAdapter | None = None
    received: int = 0
    saved: int = 0
    saved_through: int = 0
    overtriggers: int = 0
    frame_fault: bool = False
    drained: bool = True
    frames_ended: bool = False
    arming: Future | None = None
    cutoff: Future | None = None
    reader: ThreadPoolExecutor | None = None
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
                sensor_requested(record)
                self.adapter.connect(record)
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
        if self.reader is not None:
            self.reader.shutdown()
            self.reader = None

        if self.stream is not None:
            self.stream.close()
            self.stream = None

        if self.adapter is not None:
            self.adapter.close()
            self.adapter = None

    def poll_frame(self, timeout):
        if self.reading is None:
            if self.reader is None:
                self.reader = ThreadPoolExecutor(
                    max_workers=1,
                    thread_name_prefix=self.slot,
                )
            self.reading = self.reader.submit(self.stream.read)
            self.read_deadline = time.monotonic() + timeout

        done, _ = wait([self.reading], timeout=0.001)
        if not done:
            if time.monotonic() >= self.read_deadline:
                raise TimeoutError('Camera frame read is still pending.')

            return None

        result = self.reading
        self.reading = None

        return result.result()


def _observe_status(run) -> str:
    status = run.devices.status()
    if not isinstance(status, str) or not status:
        raise ValueError('Missing synchronizer status.')

    run.device_status = status
    if run.first_status is None:
        run.first_status = status

    return status


def _check_start_status(run) -> bool:
    status = _observe_status(run)
    if status != 'IDLE':
        raise RuntimeError(f'Unexpected status before start: {status}')

    return True


def _pending_exposure_seconds(run) -> float:
    pending = (
        camera.assignment.exposure_us
        for camera in run.cameras
        if camera.received < camera.expected
    )
    return max(pending, default=0) / 1_000_000


def _remaining_illumination_seconds(run) -> float:
    waveform = finite_waveform(run.document)
    events = run.document['sequence']['events_per_sample']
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


def _prepare_camera(run, camera, operation, stage, start_timeout) -> None:
    camera.arming = start_device_operation(
        operation,
        f'capture-prepare-{camera.slot}',
    )

    done, _ = wait([camera.arming], timeout=start_timeout)
    if not done:
        run.cancel_preparation.set()
        msg = f'Camera {stage} deadline expired for {camera.slot}.'
        raise RuntimeError(msg)

    prepared = camera.arming
    camera.arming = None
    prepared.result()


def _verify_cameras(run, start_timeout) -> bool:
    for camera in run.cameras:
        if run.stop_requested.is_set():
            return False

        _prepare_camera(
            run,
            camera,
            camera.stream.verify_ready,
            'readiness check',
            start_timeout,
        )

    return not run.stop_requested.is_set()


def open_devices(run, device_factory, start_timeout) -> None:
    selector = run.document['synchronizer']['device']
    connect = partial(
        device_factory,
        selector,
        transcript=run.apply_log,
    )
    run.opening = start_device_operation(
        connect,
        'capture-open-synchronizer',
    )
    deadline = time.monotonic() + start_timeout

    while not run.opening.done():
        if run.stop_requested.is_set():
            return

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            msg = 'Synchronizer discovery or connection timed out.'
            raise RuntimeError(msg)

        wait([run.opening], timeout=min(remaining, 0.05))

    opening = run.opening
    run.opening = None
    run.devices = opening.result()
    run.apply_log = run.devices.transcript
    run.diagnostics = run.devices.diagnostics


def prepare_devices(run, start_timeout, condition) -> None:
    if run.stop_requested.is_set():
        return

    run.devices.program_until_stopped(
        run.plan.as_dict(),
        run.cancel_preparation,
    )
    if run.stop_requested.is_set():
        return

    if not _check_start_status(run):
        return

    for camera in run.cameras:
        if run.stop_requested.is_set():
            return

        camera.adapter = run.devices.camera_adapters.get(camera.slot)

        # A lost arm acknowledgement can leave an active camera.
        camera.drained = False
        arm = partial(camera.arm, run.devices, run.cancel_preparation)
        _prepare_camera(run, camera, arm, 'arming', start_timeout)

        if run.stop_requested.is_set():
            return

        if camera.stream.requires_complete_sequence:
            run.requires_complete_sequence = True

    check_buffer_capacity(run)

    if not _verify_cameras(run, start_timeout):
        return

    run.devices.arm_sequence()

    software = run.capture['start'] == 'software'
    with condition:
        if run.stop_requested.is_set():
            return

        run.start_ready = not software
        run.transition('Armed')

    if software and _check_start_status(run):
        if not _verify_cameras(run, start_timeout):
            return

        # Order start against stop while letting a later stop intent
        # remain observable throughout the adapter's acknowledgement.
        with condition:
            if run.stop_requested.is_set():
                return

            run.start_ready = True

        run.devices.start()
        run.software_start_sent = True


def close_capture_devices(run, drain_timeout) -> None:
    if run.opening is not None:
        done, _ = wait([run.opening], timeout=drain_timeout)
        if done:
            opening = run.opening
            run.opening = None
            try:
                run.devices = opening.result()
            except Exception as error:
                run.fault(f'Synchronizer connection failed: {error}')

    futures = []
    for camera in run.cameras:
        if camera.stream is not None or camera.adapter is not None:
            future = start_device_operation(
                camera.close,
                'capture-device-cleanup',
            )
            futures.append((camera.slot, False, future))

    if run.devices is not None:
        future = start_device_operation(
            run.devices.close,
            'capture-device-cleanup',
        )
        futures.append(('synchronizer', True, future))

    if not futures:
        return

    wait([future for _, _, future in futures], timeout=drain_timeout)

    for name, is_sync, future in futures:
        if not future.done():
            run.fault(f'Device cleanup timed out for {name}.')
            continue

        try:
            status = future.result()
            if is_sync and status == 'IDLE':
                run.device_status = status
                run.terminal = True
        except Exception as error:
            run.fault(f'Device cleanup failed: {error}')


def _observe_execution(run, drain_timeout, frames_received=False) -> None:
    try:
        status = _observe_status(run)
    except Exception as error:
        run.fault(f'Cannot confirm synchronizer status: {error}')
        status = None

    start_requested = (
        run.software_start_sent or run.capture['start'] == 'physical'
    )
    short_run = run.start_ready and start_requested and frames_received

    if not run.started and (status == 'RUNNING' or short_run):
        run.started = True
        if run.state == 'Armed':
            run.transition('Acquiring')

    execution_ended = run.started or run.stop_sent
    if status == 'IDLE' and execution_ended:
        if run.terminal_drain_deadline is None:
            grace = drain_timeout
            if not run.stop_sent:
                # Synchronizer can finish while the last shutter is open.
                grace += _pending_exposure_seconds(run)
            run.terminal_drain_deadline = time.monotonic() + grace
        run.terminal = True
    elif status not in (None, 'IDLE', 'RUNNING'):
        run.fault(f'Unexpected synchronizer status: {status}')


def _request_stop(run, drain_timeout) -> float:
    deadline = time.monotonic() + drain_timeout
    run.stop_sent = True
    try:
        run.devices.stop()
    except Exception as error:
        run.fault(f'Cannot confirm stop command: {error}')

    return deadline


def _receive_frame(run, camera, frame) -> None:
    camera.received += 1
    try:
        stage_frame(run, camera, frame)
    except ValueError as error:
        msg = f'{camera.slot} invalid frame {camera.received}: {error}'
        run.fault(msg)
        prefix = (camera.received - 1) // len(run.roles)
        run.match_through = min(run.match_through, prefix)

    provisional = camera.stream.requires_complete_sequence
    if camera.received > camera.expected:
        run.fault(
            f'{camera.slot} supplied extra frames.',
            stop=run.stop_on_frame_fault,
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
        run.abort_source or run.stop_requested.is_set() or run.stop_sent
    )
    # An interrupted exposure may carry either part of its identity.
    # A supplied index or role must still agree with the stream.
    needs_identity = not stopping and sample <= run.match_through
    check_sample = needs_identity or frame.sample is not None
    check_role = needs_identity or frame.role is not None
    wrong_sample = type(frame.sample) is not int or frame.sample != sample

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
        run.capture_source == 'hardware'
        or frame.sample is None
        or frame.role is None
    ):
        run.match_through = min(run.match_through, offset)


def _record_camera_fault(run, camera, event, *, ordered) -> None:
    camera.frame_fault = True

    if event is StreamEvent.OVERTRIGGER:
        camera.overtriggers += 1
        run.fault(
            f'{camera.slot} reported an overtrigger.',
            stop=run.stop_on_frame_fault,
        )
    elif event is StreamEvent.INPUT_GAP:
        run.fault(
            f'{camera.slot} counted input edges without a frame.',
            stop=run.stop_on_frame_fault,
        )
    elif event is StreamEvent.OVERFLOW:
        run.fault(
            f'{camera.slot} reported buffer overflow.',
            stop=run.stop_on_frame_fault,
        )
    elif event is StreamEvent.DISCONNECTED:
        run.fault(f'Camera {camera.assignment.serial} disconnected.')
    else:
        raise ValueError('Unknown camera stream event.')

    # Only an in-stream event establishes which frames preceded it.
    prefix = camera.received // len(run.roles) if ordered else run.matched
    run.match_through = min(run.match_through, prefix)


def _record_stream_failure(run, camera, error) -> None:
    camera.frame_fault = True
    run.fault(f'{camera.slot} stream failed: {error}')

    # A failed poll does not seal the camera queue. Keep draining
    # until the stream confirms its end or the drain deadline expires.
    complete = camera.received // len(run.roles)
    run.match_through = min(run.match_through, complete)


def _read_camera_batch(run, camera, reads, drain_timeout) -> list:
    packets = []
    # Amortize serial status latency across ready grab results. During
    # drain, charge each read against the individual stream deadline.
    deadline = time.monotonic() + 0.01 / len(run.cameras)

    for _ in range(reads):
        packet = None
        try:
            if not camera.frames_ended:
                packet = camera.poll_frame(drain_timeout)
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


def _check_terminal_drain(run, camera, drain_timeout) -> None:
    if camera.buffered_through is not None:
        if camera.received <= camera.buffered_through:
            return
        prefix = camera.buffered_through // len(run.roles)
        run.match_through = min(run.match_through, prefix)

    # A camera cutoff leaves a finite queue of accepted exposures.
    if camera.cutoff_failed_at is None:
        return
    deadline = camera.cutoff_failed_at + drain_timeout

    if time.monotonic() >= deadline:
        camera.frame_fault = True
        msg = (
            f'{camera.slot} supplied frames past the terminal drain '
            'deadline.'
        )
        run.fault(msg)
        camera.drained = True


def _poll_cameras(run, drain_timeout, *, observe_device=False) -> bool:
    packets = []
    reads = 16 if observe_device else 1

    for camera in run.cameras:
        if camera.drained or camera.stream is None:
            continue
        if camera.arming is not None or camera.cutoff is not None:
            continue

        packets.extend(_read_camera_batch(run, camera, reads, drain_timeout))

    frames = [
        packet for _, packet, _ in packets if isinstance(packet, Frame)
    ]
    if observe_device:
        _observe_execution(run, drain_timeout, bool(frames))

    for camera, packet, event in packets:
        if packet is StreamEvent.DRAINED:
            camera.frames_ended = True
            if not (run.terminal or run.stop_sent or run.abort_source):
                camera.frame_fault = True
                msg = (
                    f'{camera.slot} ended before the synchronizer stopped.'
                )
                run.fault(msg)
            complete = camera.received // len(run.roles)
            run.match_through = min(run.match_through, complete)
        elif isinstance(packet, Frame):
            _receive_frame(run, camera, packet)
            if run.terminal_drain_deadline is not None:
                _check_terminal_drain(run, camera, drain_timeout)
        elif packet is not None:
            _record_camera_fault(run, camera, packet, ordered=True)

        if isinstance(event, Exception):
            _record_stream_failure(run, camera, event)
        elif event is not None:
            _record_camera_fault(run, camera, event, ordered=False)
        elif camera.frames_ended:
            camera.drained = True

    return bool(frames)


def _finish_poll(run, received) -> None:
    run.update_matched()
    if run.state != 'Finalized':
        run.publish()

    if not received:
        time.sleep(0.005)


def _finish_streams(run, transfer_deadline) -> None:
    for camera in run.cameras:
        if (
            camera.drained
            or camera.stream is None
            or camera.arming is not None
            or camera.reading is not None
        ):
            continue

        grace_elapsed = (
            run.terminal_drain_deadline is not None
            and time.monotonic() >= run.terminal_drain_deadline
        )
        stop_input = (
            run.stop_requested.is_set()
            or not run.source_quiet
            or grace_elapsed
        )

        if stop_input and not camera.cutoff_started:
            camera.cutoff_started = True
            camera.cutoff = start_device_operation(
                camera.stream.stop_accepting_triggers,
                f'capture-cutoff-{camera.slot}',
            )

        if camera.cutoff is not None:
            if not camera.cutoff.done():
                continue
            completed = camera.cutoff
            camera.cutoff = None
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
            camera.buffered_through = camera.stream.finish_by(
                transfer_deadline
            )
        except Exception as error:
            run.fault(f'{camera.slot} drain failed: {error}')
            run.match_through = run.matched


def drain_streams(run, drain_timeout) -> None:
    if run.state not in ('Draining', 'Finalized'):
        run.transition('Draining')

    transfer_deadline = time.monotonic() + drain_timeout
    if run.terminal_drain_deadline is not None:
        transfer_deadline = max(
            transfer_deadline,
            run.terminal_drain_deadline,
        )

    # FrameStart has no live edge counter. Give the SDK a bounded
    # polling interval after its exposure and transfer grace.
    deadline = transfer_deadline + drain_timeout

    recovering = not run.terminal
    if recovering:
        run.match_through = run.matched

    run.source_quiet = run.terminal

    while not run.terminal or not all(
        camera.drained for camera in run.cameras
    ):
        _finish_streams(run, transfer_deadline)
        if not run.terminal:
            _observe_execution(run, drain_timeout)
            if run.terminal:
                deadline = time.monotonic() + drain_timeout

        received = _poll_cameras(run, drain_timeout)
        now = time.monotonic()

        unread = [camera for camera in run.cameras if not camera.drained]
        if now > deadline and (unread or not run.terminal):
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
            deadline = now + drain_timeout

        _finish_poll(run, received)

    run.update_matched()


def monitor_capture(run, start_timeout, drain_timeout) -> None:
    # Software starts expect timely execution evidence; physical starts
    # wait indefinitely for OpenSync or an operator stop.
    software_start = run.capture['start'] == 'software'
    start_deadline = (
        time.monotonic() + start_timeout + _pending_exposure_seconds(run)
        if software_start
        else None
    )
    completion_deadline = None
    terminal_deadline = None

    while not run.terminal:
        waiting_for_start = run.state == 'Armed' and not run.started

        if run.stop_requested.is_set():
            run.abort_source = run.abort_source or 'operator'
        stop_requested = run.stop_needed or run.stop_requested.is_set()
        if stop_requested and not run.stop_sent:
            terminal_deadline = _request_stop(run, drain_timeout)

        received = _poll_cameras(run, drain_timeout, observe_device=True)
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

        if run.started and run.capture['timing'] == 'free_run':
            if completion_deadline is None:
                periods = (
                    run.capture['samples']
                    + (run.capture['warm_up_triggers'] or 0)
                )
                duration = periods / run.capture['repetition_frequency_hz']
                completion_deadline = now + duration + drain_timeout
            elif now > completion_deadline and terminal_deadline is None:
                run.fault('Free-run completion deadline expired.')
        elif (
            run.started
            and run.capture['timing'] == 'hardware'
            and terminal_deadline is None
            and all(
                camera.received >= camera.expected
                for camera in run.cameras
            )
        ):
            terminal_deadline = (
                now
                + _remaining_illumination_seconds(run)
                + drain_timeout
            )

        if run.terminal:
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
            if run.stop_sent:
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

        if stopping and not run.stop_sent:
            terminal_deadline = _request_stop(run, drain_timeout)
        elif run.abort_source:
            disarm_deadline = now + drain_timeout
            if terminal_deadline is None:
                terminal_deadline = disarm_deadline
            else:
                terminal_deadline = min(terminal_deadline, disarm_deadline)

        if terminal_deadline is not None and run.state != 'Draining':
            run.transition('Draining')

        _finish_poll(run, received)


def execute_capture(
    run,
    *,
    device_factory,
    start_timeout,
    drain_timeout,
    condition,
) -> None:
    open_devices(run, device_factory, start_timeout)
    if run.stop_requested.is_set():
        return

    if _observe_status(run) != 'IDLE':
        msg = f'Synchronizer is not idle: {run.device_status}'
        raise RuntimeError(msg)

    try:
        prepare_devices(run, start_timeout, condition)
    except Exception as error:
        run.fault(f'Could not prepare or start devices: {error}')
        run.match_through = run.matched

    try:
        monitor_capture(run, start_timeout, drain_timeout)
        drain_streams(run, drain_timeout)
    finally:
        if not (run.terminal or run.stop_sent):
            _request_stop(run, drain_timeout)
