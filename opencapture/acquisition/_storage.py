from concurrent.futures import wait
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from ..validation import ProjectError
from ._writer import (
    _DatasetWriter,
    _WriterDisconnected,
    _allocate_dataset,
    _initialize_images,
    _report_matches,
    _write_metadata,
)
from .buffer import CaptureBuffer


__all__ = [
    '_RunStorage',
    '_timestamp',
]


def _timestamp():
    return datetime.now(timezone.utc).isoformat()


class _RunStorage:
    def __init__(self, run):
        self.run = run
        self.buffer = CaptureBuffer(camera.slot for camera in run.cameras)
        self.discarded_frames = 0

        self.dataset = None
        self.dataset_closed = False
        self.report_pending = False
        self.first_image = None

        self.writer = None
        self.writer_closing = False

    @property
    def review_pending(self):
        return self.buffer.count > 0

    def open_writer(self):
        self.writer = _DatasetWriter(self.dataset)
        try:
            self.writer.wait_ready()
        except Exception:
            self.close_writer(terminate=True)
            raise

    def close_writer(self, *, terminate):
        if self.writer is None:
            return

        self.writer_closing = True
        self.writer.close(terminate, self.run.controller.write_timeout)
        self.writer = None
        self.writer_closing = False

    def prepare(self, image_layout):
        run = self.run

        # A console interrupt can terminate a spawning child before it
        # installs its signal handler. No dataset request has been sent.
        for attempt in range(2):
            try:
                self.open_writer()
                break
            except _WriterDisconnected:
                if run.stop_requested.is_set():
                    return False
                if attempt:
                    raise

        allocation_id = uuid4()
        try:
            self.dataset = self.run_metadata_io(
                _allocate_dataset,
                run.plan,
                run.controller.roots,
                image_layout,
                allocation_id,
            )
        except Exception as error:
            parent = Path(run.document['destination']['path'])
            intended = parent / f'run_{allocation_id.hex}'
            msg = f'Could not allocate {intended}: {error}'
            raise RuntimeError(msg) from error

        run.controller._publish(run.snapshot())

        self.run_metadata_io(_initialize_images)
        self.run_metadata_io(_write_metadata, 'experiment.yaml', run.document)
        if run.stop_requested.is_set():
            return False

        self.run_metadata_io(_write_metadata, 'run.yaml', run.report())
        if run.stop_requested.is_set():
            return False

        return True

    def check_buffer_capacity(self, cameras):
        required = sum(
            camera.stream.frame_size_bytes() * camera.expected
            for camera in cameras
        )
        self.buffer.check_capacity(required)

    def stage_frame(self, camera, frame):
        self.dataset.validate_pixels(camera.slot, frame.pixels)
        self.buffer.append(camera.slot, camera.received, frame)

    def run_metadata_io(self, operation, *args):
        if self.writer_closing:
            raise RuntimeError('Dataset writer exit could not be confirmed.')
        if self.writer is None:
            self.open_writer()

        timeout = self.run.controller.write_timeout
        result = self.writer.submit(operation, *args)

        try:
            done, _ = wait([result], timeout=timeout)
            if not done:
                raise RuntimeError('Dataset I/O deadline expired.')
            return result.result()
        except Exception as error:
            try:
                self.close_writer(terminate=True)
            except Exception as close_error:
                msg = f'{error}. Dataset writer cleanup failed: {close_error}'
                raise RuntimeError(msg) from close_error
            raise

    def discard_incomplete_buffer(self):
        if self.buffer.complete:
            return
        if self.run.capture['keep_incomplete_capture']:
            return

        self.discarded_frames += self.buffer.count
        self.buffer.clear()

    def _confirm_buffered_camera(self, camera, frames):
        if self.buffer.complete:
            return True

        run = self.run
        execution = run.execution
        aligned = (
            execution.started
            and execution.terminal
            and execution.status == 'IDLE'
            and camera.drained
            and not camera.frame_fault
            and camera.received == len(frames) == camera.expected
        )
        if not aligned:
            return False

        for order, frame in frames.items():
            offset, phase = divmod(order - 1, len(run.roles))
            if frame.sample != offset + 1 or frame.role != run.roles[phase]:
                return False

        return True

    def save_buffered(self, removed):
        run = self.run
        buffer = self.buffer
        if buffer.removed is None:
            buffer.removed = removed
        elif buffer.removed != removed:
            msg = 'Retry the save using the original sample selection.'
            raise ProjectError(msg, 409)

        for camera in run.cameras:
            frames = buffer.frames[camera.slot]
            aligned = self._confirm_buffered_camera(camera, frames)

            for order, frame in frames.items():
                sample_index, phase = divmod(order - 1, len(run.roles))
                sample = sample_index + 1
                if order <= camera.saved_through or sample in removed:
                    continue

                identity = {
                    'camera_slot': camera.slot,
                    'acquisition_order': order,
                    'sample': sample if aligned else None,
                    'exposure_role': run.roles[phase] if aligned else None,
                    'device_frame_id': frame.device_frame_id,
                    'device_timestamp_ticks': frame.device_timestamp_ticks,
                }

                path = None
                unpublished = True
                if buffer.pending_write == identity:
                    _, _, missing = self.dataset.reconcile_writes([identity])
                    unpublished = (camera.slot, order) in missing
                    path = self.dataset.first_image

                if unpublished:
                    buffer.pending_write = identity
                    path = self.dataset.save_frame(frame.pixels, **identity)

                buffer.pending_write = None
                camera.saved_through = order
                camera.saved += 1
                if self.first_image is None:
                    self.first_image = str(path)

        report = run.report()
        report['review_pending'] = False
        try:
            self.dataset.write_yaml('run.yaml', report)
        except OSError:
            if not self.dataset.report_matches(report):
                raise

        self.close_dataset()
        buffer.clear()

    def close_dataset(self):
        if self.dataset is not None and not self.dataset_closed:
            self.dataset.close()
            self.dataset_closed = True

    def verify_report(self, report):
        try:
            return self.run_metadata_io(_report_matches, report)
        except Exception:
            if self.writer_closing:
                raise

        # Read once more on a fresh connection after a transient I/O error.
        return self.run_metadata_io(_report_matches, report)

    def persist_report(self):
        run = self.run
        try:
            if self.dataset is None:
                return

            # A rename can succeed even if its acknowledgement is lost.
            # Only publish a revised failure after observing a mismatch.
            for attempt in range(2):
                report = run.report()
                try:
                    self.run_metadata_io(_write_metadata, 'run.yaml', report)
                    return
                except Exception as error:
                    if self.writer_closing:
                        raise
                    write_error = error

                try:
                    if self.verify_report(report):
                        return
                except Exception as read_error:
                    msg = (
                        f'{write_error}. Could not verify run.yaml: '
                        f'{read_error}'
                    )
                    raise RuntimeError(msg) from read_error

                if attempt:
                    raise write_error

                run.fault(f'Could not finalize dataset: {write_error}')
                run.outcome = 'failure'
        finally:
            if not self.writer_closing:
                self.close_writer(terminate=False)
