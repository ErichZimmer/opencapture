from datetime import datetime, timezone
from pathlib import Path

from ..dataset import RunDataset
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

    def prepare(self, image_layout):
        run = self.run
        try:
            self.dataset = RunDataset(
                run.plan,
                run.controller.roots,
                image_layout,
                initialize_images=False,
            )
        except Exception as error:
            parent = Path(run.document['destination']['path'])
            msg = f'Could not allocate run folder in {parent}: {error}'
            raise RuntimeError(msg) from error

        run.controller._publish(run.snapshot())

        self.dataset.initialize_images()
        self.dataset.write_yaml('experiment.yaml', run.document)
        if run.stop_requested.is_set():
            return False

        self.dataset.write_yaml('run.yaml', run.report())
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

    def save_buffered(self):
        run = self.run
        buffer = self.buffer

        for camera in run.cameras:
            frames = buffer.frames[camera.slot]
            aligned = self._confirm_buffered_camera(camera, frames)

            for order, frame in frames.items():
                sample_index, phase = divmod(order - 1, len(run.roles))
                sample = sample_index + 1
                if order <= camera.saved_through:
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

        buffer.clear()

    def close_dataset(self):
        if self.dataset is not None and not self.dataset_closed:
            self.dataset.close()
            self.dataset_closed = True

    def persist_report(self):
        if self.dataset is None:
            return

        self.dataset.write_yaml('run.yaml', self.run.report())
