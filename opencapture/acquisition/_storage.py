from datetime import datetime, timezone
from pathlib import Path

from ..dataset import RunDataset


__all__ = [
    'check_buffer_capacity',
    'close_dataset',
    'discard_incomplete_buffer',
    'persist_report',
    'prepare_dataset',
    'save_buffered_frames',
    'stage_frame',
    'timestamp',
]


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def prepare_dataset(run, roots, image_layout) -> bool:
    try:
        run.dataset = RunDataset(
            run.plan,
            roots,
            image_layout,
            initialize_images=False,
        )
    except Exception as error:
        parent = Path(run.document['destination']['path'])
        msg = f'Could not allocate run folder in {parent}: {error}'
        raise RuntimeError(msg) from error

    run.publish()

    run.dataset.initialize_images()
    run.dataset.write_yaml('experiment.yaml', run.document)
    if run.stop_requested.is_set():
        return False

    run.dataset.write_yaml('run.yaml', run.report())
    if run.stop_requested.is_set():
        return False

    return True


def check_buffer_capacity(run) -> None:
    required = sum(
        camera.stream.frame_size_bytes() * camera.expected
        for camera in run.cameras
    )
    run.buffer.check_capacity(required)


def stage_frame(run, camera, frame) -> None:
    run.dataset.validate_pixels(camera.slot, frame.pixels)
    run.buffer.append(camera.slot, camera.received, frame)


def discard_incomplete_buffer(run) -> None:
    if run.buffer.complete:
        return
    if run.capture['keep_incomplete_capture']:
        return

    run.discarded_frames += run.buffer.count
    run.buffer.clear()


def _confirm_buffered_camera(run, camera, frames) -> bool:
    if run.buffer.complete:
        return True

    aligned = (
        run.started
        and run.terminal
        and run.device_status == 'IDLE'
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


def save_buffered_frames(run) -> None:
    for camera in run.cameras:
        frames = run.buffer.frames[camera.slot]
        aligned = _confirm_buffered_camera(run, camera, frames)

        for order, frame in frames.items():
            if order <= camera.saved_through:
                continue

            sample_index, phase = divmod(order - 1, len(run.roles))
            sample = sample_index + 1
            run.dataset.save_frame(
                frame.pixels,
                camera_slot=camera.slot,
                acquisition_order=order,
                sample=sample if aligned else None,
                exposure_role=run.roles[phase] if aligned else None,
                device_frame_id=frame.device_frame_id,
                device_timestamp_ticks=frame.device_timestamp_ticks,
            )
            camera.saved_through = order
            camera.saved += 1

    run.buffer.clear()


def close_dataset(run) -> None:
    if run.dataset is not None and not run.dataset_closed:
        run.dataset.close()
        run.dataset_closed = True


def persist_report(run) -> None:
    if run.dataset is None:
        return

    run.dataset.write_yaml('run.yaml', run.report())
