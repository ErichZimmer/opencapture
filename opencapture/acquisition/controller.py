import threading
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Protocol

from filelock import Timeout

from ..adapters.camera import (
    DEFAULT_DRAIN_TIMEOUT,
    CameraStream,
    Frame,
    StreamEvent,
)
from ..adapters.synchronizer import SynchronizerOpenError
from ..host import capture_host_lock
from ..projects.folders import reserve_capture_project
from ..validation import ProjectError, settings_changes
from ._execution import QUIESCENT, _Camera, _RunExecution
from ._storage import _RunStorage, _timestamp
from .camera import ResolvedCamera


__all__ = [
    'AcquisitionController',
    'CameraCounts',
    'CameraStream',
    'CaptureDevices',
    'Frame',
    'QUIESCENT',
    'RunSnapshot',
    'StreamEvent',
]


class CaptureDevices(Protocol):
    """
    Own the synchronizer connection and open a stream for each assignment.

    The device factory opens the requested selector and exposes command
    ``transcript``, camera ``diagnostics``, and ``camera_adapters``.
    ``program_until_stopped`` loads the resolved plan while quiescent,
    ``arm_sequence`` enables the loaded sequence after cameras are ready,
    ``status`` returns an observed firmware state, ``start`` and ``stop``
    issue single commands without assuming their outcome, and ``close`` is
    idempotent and safe to retry after worker exit.

    Attributes
    ----------
    transcript : list of dict
        Mutable log of synchronizer commands issued during the session.
    diagnostics : dict
        Per-camera diagnostic metadata recorded when opening streams.
    camera_adapters : dict of str to CameraAdapter
        Optional camera adapters keyed by slot alias opened prior to
        stream creation.
    """

    transcript: list
    diagnostics: dict
    camera_adapters: dict

    def status(self) -> str:
        """
        Query and return the current synchronizer firmware state.

        Returns
        -------
        str
            Observed firmware state string (for example ``'IDLE'``,
            ``'RUNNING'``, or ``'ABORTED'``).
        """
        ...

    def program_until_stopped(
        self,
        plan: dict,
        stop_requested: threading.Event | None = None,
    ) -> None:
        """
        Prepare camera adapters and load sequence timing while quiescent.

        Parameters
        ----------
        plan : dict
            Resolved capture plan dictionary.
        stop_requested : threading.Event or None, optional
            Cancellation event polled between programming steps.
        """
        ...

    def arm_sequence(self) -> None:
        """
        Arm the loaded timing sequence on the synchronizer.
        """
        ...

    def open_camera(self, camera: dict) -> CameraStream:
        """
        Create an unarmed ``CameraStream`` for one assigned camera.

        Parameters
        ----------
        camera : dict
            Serialized camera assignment from the resolved plan.

        Returns
        -------
        CameraStream
            Unarmed stream bound to ``camera``.
        """
        ...

    def start(self) -> None:
        """
        Issue a software start command to the armed synchronizer.
        """
        ...

    def stop(self) -> str | None:
        """
        Issue a stop command and return any observed terminal status.

        Returns
        -------
        str or None
            Confirmed terminal synchronizer state if immediately observed,
            or ``None`` when termination settles via ``status()``.
        """
        ...

    def close(self) -> str | None:
        """
        Release device connections; must be idempotent and safe to retry.

        Returns
        -------
        str or None
            Last observed quiescent synchronizer state, if available.
        """
        ...


@dataclass(frozen=True)
class CameraCounts:
    """
    Per-camera progress and fault counters for a capture snapshot.

    Attributes
    ----------
    slot : str
        Camera slot alias such as ``'cam0'``.
    serial : str
        Physical camera serial number.
    expected : int
        Total frames expected from this camera by the resolved plan.
    received : int
        Frames delivered by the camera stream so far.
    saved : int
        Frames confirmed written to disk and indexed in ``frames.csv``.
    overtriggers : int
        Count of overtrigger events reported by this camera stream.
    """

    slot: str
    serial: str
    expected: int
    received: int
    saved: int
    overtriggers: int


@dataclass(frozen=True)
class RunSnapshot:
    """
    Point-in-time status snapshot published by ``AcquisitionController``.

    Attributes
    ----------
    run_id : str
        Caller-supplied unique capture run identifier.
    state : {'Preparing', 'Armed', 'Acquiring', 'Draining', 'Finalized'}
        Current lifecycle state of the run.
    outcome : {'success', 'abort', 'failure'} or None
        Terminal outcome once finalized, otherwise ``None``.
    completed_samples : int
        Number of complete matched samples across all cameras.
    samples : int
        Total planned samples.
    output_directory : str or None
        Allocated run directory path once created.
    device_status : str or None
        Most recently observed synchronizer firmware state.
    stop_requested : bool
        Whether an operator stop has been requested.
    abort_source : {'operator', 'synchronizer'} or None
        Origin of an abort, if aborted.
    cameras : tuple of CameraCounts
        Per-camera counts in slot order.
    faults : tuple of str
        Ordered diagnostic messages for faults observed during the run.
    terminal_confirmed : bool
        Whether the synchronizer reached a confirmed quiescent state.
    cleanup_required : bool
        Whether the host lock stays held awaiting ``retry_cleanup``.
    report_pending : bool
        Whether final report publication remains pending.
    first_image : str or None
        Path to the first confirmed saved TIFF image, if any.
    buffered_frames : int, optional
        Frames currently held in RAM for operator review.
    review_pending : bool, optional
        Whether the finalized run awaits operator review and save.
    discarded_frames : int, optional
        Count of incomplete RAM-buffered frames discarded at finalization.
    """

    run_id: str
    state: str
    outcome: str | None
    completed_samples: int
    samples: int
    output_directory: str | None
    device_status: str | None
    stop_requested: bool
    abort_source: str | None
    cameras: tuple[CameraCounts, ...]
    faults: tuple[str, ...]
    terminal_confirmed: bool
    cleanup_required: bool
    report_pending: bool
    first_image: str | None
    buffered_frames: int = 0
    review_pending: bool = False
    discarded_frames: int = 0

    @property
    def uses_project(self) -> bool:
        """
        Return whether this run still needs exclusive project access.

        Returns
        -------
        bool
            ``True`` while the run is active or still has pending cleanup,
            report publication, or RAM review.
        """
        return (
            self.state != 'Finalized'
            or self.cleanup_required
            or self.report_pending
            or self.review_pending
        )


def _camera_counts(camera):
    return CameraCounts(
        camera.slot,
        camera.assignment.serial,
        camera.expected,
        camera.received,
        camera.saved,
        camera.overtriggers,
    )


class _Run:
    def __init__(self, run_id, plan, controller):
        self.run_id = run_id
        self.plan = plan
        self.controller = controller
        self.document = plan.as_dict()
        self.capture = self.document['capture']
        self.roles = self.document['sequence']['frame_roles']

        self.cameras = [
            _Camera(ResolvedCamera.from_record(row))
            for row in self.document['cameras']
        ]
        self.stop_requested = threading.Event()
        self.cancel_preparation = threading.Event()

        self.state = 'Preparing'
        self.timestamps = {'Preparing': _timestamp()}
        self.outcome = None
        self.faults = []
        self.abort_source = None
        self.stop_needed = False

        self.match_through = self.capture['samples']
        self.matched = 0
        self.completed = 0

        self.execution = _RunExecution(self)
        self.storage = _RunStorage(self)

    def update_matched(self):
        received = min((camera.received for camera in self.cameras), default=0)
        self.matched = min(self.match_through, received // len(self.roles))

    def acquire(self, image_layout):
        if not self.storage.prepare(image_layout):
            return

        self.execution.execute()

    def snapshot(self):
        storage = self.storage
        execution = self.execution
        folder = str(storage.dataset.folder) if storage.dataset else None
        owns_host = (
            self.controller._active is self and self.controller.host.is_locked
        )

        completed = self.completed
        if (
            self.state != 'Finalized'
            and not execution.requires_complete_sequence
        ):
            completed = self.matched

        finalized = self.state == 'Finalized'
        return RunSnapshot(
            self.run_id,
            self.state,
            self.outcome,
            completed,
            self.capture['samples'],
            folder,
            execution.status,
            self.stop_requested.is_set(),
            self.abort_source,
            tuple(_camera_counts(camera) for camera in self.cameras),
            tuple(self.faults),
            execution.terminal,
            finalized and owns_host,
            finalized and storage.report_pending,
            storage.first_image,
            storage.buffer.count,
            finalized and storage.review_pending,
            storage.discarded_frames,
        )

    def report(self):
        snapshot = self.snapshot()
        execution = self.execution
        storage = self.storage
        return {
            'schema_version': 1,
            'run_id': self.run_id,
            'capture_source': self.controller.capture_source,
            'synchronizer_apply': execution.apply_log,
            'camera_diagnostics': execution.diagnostics,
            'state': self.state,
            'outcome': self.outcome,
            'completed_samples': self.completed,
            'samples': snapshot.samples,
            'cameras': {item.slot: asdict(item) for item in snapshot.cameras},
            'timestamps': self.timestamps.copy(),
            'started': execution.started,
            'first_device_status': execution.first_status,
            'last_device_status': execution.status,
            'terminal_confirmed': execution.terminal,
            'stop_requested': self.stop_requested.is_set(),
            'abort_source': self.abort_source,
            'faults': self.faults.copy(),
            'experiment': 'experiment.yaml',
            'frame_index': 'frames.csv',
            'buffer_in_ram': True,
            'review_pending': snapshot.review_pending,
            'discarded_frames': storage.discarded_frames,
            'removed_samples': sorted(storage.buffer.removed or ()),
        }

    def transition(self, state):
        self.state = state
        self.timestamps[state] = _timestamp()
        self.controller._publish(self.snapshot())

    def fault(self, message, *, stop=True):
        if message not in self.faults:
            self.faults.append(message)
        self.stop_needed |= stop

    def finalize(self):
        storage = self.storage
        execution = self.execution
        self.update_matched()

        if self.stop_requested.is_set():
            self.abort_source = self.abort_source or 'operator'

        if not self.abort_source:
            for camera in self.cameras:
                stored = len(storage.buffer.frames[camera.slot])
                mismatch = (
                    camera.received != camera.expected
                    or stored != camera.expected
                )
                if mismatch:
                    msg = (
                        f'{camera.slot} frame counts differ from the plan. '
                        f'Received {camera.received} of {camera.expected}.'
                    )
                    self.fault(msg)

            if not self.faults:
                self.completed = self.matched
            if self.completed != self.capture['samples']:
                self.fault('Missing valid samples at the end of acquisition.')

        if self.faults:
            self.outcome = 'failure'
        elif self.abort_source:
            self.outcome = 'abort'
        elif (
            execution.started
            and execution.terminal
            and execution.status == 'IDLE'
        ):
            self.outcome = 'success'
        else:
            self.fault('Synchronizer completion was not confirmed.')
            self.outcome = 'failure'

        storage.buffer.complete = self.outcome == 'success'
        self.state = 'Finalized'
        self.timestamps[self.state] = _timestamp()


def _retry_pending_report(controller, run_id, pending):
    storage = pending.storage
    try:
        storage.close_writer(terminate=True)
        if not storage.review_pending:
            storage.close_dataset()
        storage.persist_report()
    except Exception as error:
        msg = f'Could not publish the final report: {error}'
        controller._publish(pending.snapshot())
        raise ProjectError(msg, 409) from error

    with controller.condition:
        storage.report_pending = False
        del controller._pending_reports[run_id]
        controller._publish(pending.snapshot())


def _finish_deferred_cleanup(run):
    storage = run.storage
    execution = run.execution

    if execution.drain_deferred:
        execution.drain_streams()
        if execution.drain_deferred:
            msg = 'Camera streams have not finished draining.'
            raise RuntimeError(msg)

        errors = execution.close_capture_devices()
        storage.report_pending = True
        if errors:
            raise RuntimeError(' '.join(errors))

    storage.close_writer(terminate=True)
    storage.discard_incomplete_buffer()
    if not storage.review_pending:
        storage.close_dataset()
    if storage.report_pending:
        storage.persist_report()
        storage.report_pending = False


class AcquisitionController:
    """
    Start one worker per new run ID using a validated plan and trusted roots.

    Concurrent and repeated intents for an existing ID return its snapshot.
    ``stop`` signals the worker and ``wait`` returns the published final
    outcome. ``retry_cleanup`` releases a reservation held after a cleanup
    fault. Recorded captures buffer eligible frames in RAM until
    ``save_review`` writes the selected TIFFs.

    Parameters
    ----------
    roots : mapping of str to Path or str
        Authorized destination roots keyed by root ID.
    device_factory : callable
        Factory accepting a synchronizer selector and ``transcript`` keyword
        and returning a ``CaptureDevices`` implementation.
    lock_path : Path or str or None, optional
        Path to the cross-process capture-host lock file.
    capture_source : str, optional
        Source label written to ``run.yaml`` (for example ``'hardware'`` or
        ``'simulated'``).
    start_timeout : float, optional
        Seconds allowed for device open, camera arming, and software-start
        evidence.
    drain_timeout : float, optional
        Seconds allowed for stream drain, trigger cutoff, and device close.
    write_timeout : float, optional
        Seconds allowed for each bounded metadata storage request.
    """

    def __init__(
        self,
        roots: Mapping[str, Path | str],
        device_factory: Callable,
        lock_path: Path | str | None = None,
        *,
        capture_source: str = 'unspecified',
        start_timeout: float = 5.0,
        drain_timeout: float = DEFAULT_DRAIN_TIMEOUT,
        write_timeout: float = 5.0,
    ) -> None:
        self.roots = dict(roots)
        self.device_factory = device_factory
        self.capture_source = capture_source
        self.host = capture_host_lock(lock_path)
        self.start_timeout = start_timeout
        self.drain_timeout = drain_timeout
        self.write_timeout = write_timeout

        self.condition = threading.Condition()
        self._active = None
        self._pending_reports = {}
        self._reviews = {}
        self._snapshots = {}
        self._project_locks = {}
        self._cleanup_lock = threading.Lock()

    def _publish(self, snapshot):
        with self.condition:
            if (
                self._active is not None
                and self._active.run_id == snapshot.run_id
                and self._active.stop_requested.is_set()
            ):
                snapshot = replace(snapshot, stop_requested=True)

            stale_lock = (
                not snapshot.uses_project
                and snapshot.run_id in self._project_locks
            )
            if stale_lock:
                self._project_locks.pop(snapshot.run_id).release()

            if self._snapshots.get(snapshot.run_id) != snapshot:
                self._snapshots[snapshot.run_id] = snapshot
                self.condition.notify_all()

    def start(
        self,
        run_id: str,
        plan,
        *,
        image_layout: str | None = None,
        project_lock=None,
    ) -> RunSnapshot:
        """
        Start a finite acquisition run or return the existing snapshot.

        Parameters
        ----------
        run_id : str
            Non-empty unique identifier for this capture run.
        plan : CapturePlan
            Validated, frozen experiment capture plan.
        image_layout : {'Per camera', 'Single folder'} or None, optional
            Override the TIFF output directory layout from ``plan``.
        project_lock : FileLock or None, optional
            Per-project lock held until the run stops using project files.

        Returns
        -------
        RunSnapshot
            Initial snapshot for a new run, or the latest snapshot if
            ``run_id`` already exists.

        Raises
        ------
        ProjectError
            If ``run_id`` is empty, ``save_tiffs`` is disabled,
            ``image_layout`` is invalid, or the capture host is already
            busy (status 409).
        """
        if not isinstance(run_id, str) or not run_id:
            raise ProjectError('Supply a capture run ID.')

        with self.condition:
            if run_id in self._snapshots:
                return self._snapshots[run_id]
            if self._active is not None:
                raise ProjectError('The capture host is busy.', 409)

            run = _Run(run_id, plan, self)
            if not run.capture['save_tiffs']:
                msg = 'Enable Save TIFFs to run a recorded capture.'
                raise ProjectError(msg)

            if image_layout is None:
                image_layout = run.document.get('image_layout', 'Per camera')
            image_layout = settings_changes(
                {'imageLayout': image_layout},
            )['imageLayout']
            run.document['image_layout'] = image_layout

            initial = run.snapshot()
            worker = threading.Thread(
                target=self._work,
                args=(run, image_layout),
                name='capture-acquisition',
            )

            try:
                self.host.acquire()
                if project_lock is not None:
                    reserve_capture_project(project_lock)
                    self._project_locks[run_id] = project_lock

                self._active = run
                self._publish(initial)
                worker.start()
            except Timeout as error:
                msg = 'The capture host is busy.'
                raise ProjectError(msg, 409) from error
            except BaseException:
                if worker.ident is None:
                    self._active = None
                    self._snapshots.pop(run_id, None)
                    if run_id in self._project_locks:
                        self._project_locks.pop(run_id).release()
                    self.host.release()
                else:
                    run.cancel_preparation.set()
                    run.stop_requested.set()
                    self._publish(initial)
                raise

            return initial

    def _work(self, run, image_layout):
        # An interrupt may revoke this reservation before the native
        # thread publishes its ident. Only the admitted worker owns cleanup.
        with self.condition:
            if self._active is not run:
                return

        try:
            run.acquire(image_layout)
        except SynchronizerOpenError as error:
            run.execution.unclosed_devices.append(error.adapter)
            run.fault(str(error))
        except Exception as error:
            run.fault(str(error) or type(error).__name__)
        finally:
            self._finalize_worker(run)

    def _finalize_worker(self, run):
        execution = run.execution
        storage = run.storage

        if run.state != 'Draining':
            run.transition('Draining')

        if not execution.drain_deferred and not execution.unclosed_devices:
            execution.close_capture_devices()
        elif execution.has_pending_camera_ops():
            execution.close_drained_cameras()

        devices_closed = execution.devices_closed
        with self.condition:
            run.finalize()
            if devices_closed:
                storage.discard_incomplete_buffer()

        held_for_review = storage.review_pending
        can_close_dataset = not (
            storage.writer_closing
            or execution.drain_deferred
            or held_for_review
        )
        if can_close_dataset:
            storage.close_dataset()

        self._save_final_report(run)

        released = False
        if devices_closed and storage.writer is None:
            try:
                self.host.release()
                released = True
            except Exception as error:
                run.fault(f'Capture host release failed: {error}')
                run.outcome = 'failure'
                self._save_final_report(run)

        with self.condition:
            if held_for_review:
                self._reviews[run.run_id] = run
            if released:
                self._active = None
                if storage.report_pending:
                    self._pending_reports[run.run_id] = run
            self._publish(run.snapshot())

    def _save_final_report(self, run):
        try:
            run.storage.persist_report()
            run.storage.report_pending = False
        except Exception as error:
            run.fault(f'Could not finalize dataset: {error}')
            run.outcome = 'failure'
            run.storage.report_pending = True

    def retry_cleanup(self, run_id: str) -> None:
        """
        Retry idempotent close and release after a finalized cleanup fault.

        A successful return confirms host release and report publication.

        Parameters
        ----------
        run_id : str
            Identifier of the finalized run awaiting cleanup.

        Raises
        ------
        ProjectError
            With status 404 if ``run_id`` is unknown, or status 409 if the
            run has not finalized yet or if hardware or storage cleanup
            remains pending.
        """
        with self._cleanup_lock:
            with self.condition:
                snapshot = self.snapshot(run_id)
                if snapshot.state != 'Finalized':
                    msg = 'Wait for the run to finalize before cleanup.'
                    raise ProjectError(msg, 409)

                pending = self._pending_reports.get(run_id)
                run = self._active
                if pending is None and (run is None or run.run_id != run_id):
                    return

            if pending is not None:
                _retry_pending_report(self, run_id, pending)
                return

            execution = run.execution
            execution.wait_pending_camera_ops()
            if execution.wait_pending_synchronizer_open():
                run.storage.report_pending = True

            if execution.unclosed_devices:
                run.storage.report_pending = True
            errors = execution.close_devices(execution.unclosed_devices)
            if errors:
                raise ProjectError(' '.join(errors), 409)

            try:
                _finish_deferred_cleanup(run)
                self.host.release()
            except Exception as error:
                msg = f'Capture host cleanup failed: {error}'
                raise ProjectError(msg, 409) from error

            with self.condition:
                if run.storage.review_pending:
                    self._reviews[run.run_id] = run
                else:
                    self._reviews.pop(run.run_id, None)
                self._active = None
                self._publish(run.snapshot())

    def _review_run(self, run_id):
        with self.condition:
            snapshot = self.snapshot(run_id)
            run = self._reviews.get(run_id)
            if run is None:
                msg = 'This run has no frames waiting for review.'
                raise ProjectError(msg, 404)
            if snapshot.cleanup_required or snapshot.report_pending:
                msg = 'Finish capture cleanup before reviewing frames.'
                raise ProjectError(msg, 409)
            return run

    def review(self, run_id: str) -> dict:
        """
        Return RAM-buffered capture metadata for operator review.

        Parameters
        ----------
        run_id : str
            Identifier of a finalized run with buffered frames.

        Returns
        -------
        dict
            Sample count, roles, per-camera last frame order, alignment
            status, and any previously submitted sample removals.

        Raises
        ------
        ProjectError
            With status 404 if ``run_id`` is unknown or has no frames
            waiting for review, or status 409 if cleanup is still pending.
        """
        with self._cleanup_lock:
            run = self._review_run(run_id)
            buffer = run.storage.buffer
            return {
                'samples': run.capture['samples'],
                'roles': list(run.roles),
                'cameras': [
                    {
                        'slot': camera.slot,
                        'last_frame': max(
                            buffer.frames[camera.slot],
                            default=0,
                        ),
                    }
                    for camera in run.cameras
                ],
                'aligned': buffer.complete,
                'removed_samples': sorted(buffer.removed or ()),
                'saving_started': buffer.removed is not None,
            }

    def review_frame(self, run_id: str, slot: str, order: int):
        """
        Return the pixel array for one buffered review frame.

        Parameters
        ----------
        run_id : str
            Finalized run identifier.
        slot : str
            Camera slot alias.
        order : int
            One-based acquisition order of the frame.

        Returns
        -------
        numpy.ndarray
            Uncompressed grayscale frame held in the RAM buffer.

        Raises
        ------
        ProjectError
            With status 404 if the run or frame is not in the review
            buffer, or status 409 if capture cleanup is still pending.
        """
        with self._cleanup_lock:
            run = self._review_run(run_id)
            frame = run.storage.buffer.frames.get(slot, {}).get(order)
            if frame is None:
                msg = 'This frame is missing from the RAM buffer.'
                raise ProjectError(msg, 404)
            return frame.pixels

    def review_pixel_format(self, run_id: str, slot: str) -> str | None:
        """
        Return the planned pixel format for one camera in a buffered review.

        Parameters
        ----------
        run_id : str
            Finalized run identifier.
        slot : str
            Camera slot alias.

        Returns
        -------
        str or None
            Pixel format declared for ``slot`` in the run plan, or ``None``
            if ``slot`` is not part of the run.

        Raises
        ------
        ProjectError
            With status 404 if the run has no buffered review, or status 409
            if capture cleanup or report publication is still pending.
        """
        with self._cleanup_lock:
            run = self._review_run(run_id)
            for camera in run.cameras:
                if camera.assignment.alias == slot:
                    return camera.assignment.pixel_format

            return None

    def save_review(self, run_id: str, samples: list[int]) -> RunSnapshot:
        """
        Persist buffered frames to TIFF files while excluding ``samples``.

        Parameters
        ----------
        run_id : str
            Finalized run identifier.
        samples : list of int
            One-based sample numbers to omit across all cameras. Must be
            empty when saving an incomplete capture.

        Returns
        -------
        RunSnapshot
            Updated finalized snapshot after saving and clearing the buffer.

        Raises
        ------
        ProjectError
            With status 404 if ``run_id`` is unknown or has no buffered
            review; if ``samples`` is invalid or removals are requested on
            an incomplete capture; or with status 409 if cleanup or report
            publication is pending, a retry passes mismatched ``samples``,
            or disk writes fail.
        """
        with self._cleanup_lock:
            snapshot = self.snapshot(run_id)
            if snapshot.state == 'Finalized' and snapshot.buffered_frames == 0:
                return snapshot

            run = self._review_run(run_id)
            invalid_samples = not isinstance(samples, list) or any(
                type(sample) is not int or not 1 <= sample <= snapshot.samples
                for sample in samples
            )
            if invalid_samples:
                raise ProjectError('Choose valid sample numbers to remove.')
            if samples and not run.storage.buffer.complete:
                msg = 'Only a complete capture can be edited by sample.'
                raise ProjectError(msg)

            try:
                run.storage.save_buffered(frozenset(samples))
            except ProjectError:
                raise
            except Exception as error:
                msg = f'Could not save the buffered TIFFs: {error}'
                raise ProjectError(msg, 409) from error
            finally:
                self._publish(run.snapshot())

            with self.condition:
                del self._reviews[run_id]
                return self.snapshot(run_id)

    def snapshot(self, run_id: str) -> RunSnapshot:
        """
        Return the latest published status snapshot for ``run_id``.

        Parameters
        ----------
        run_id : str
            Capture run identifier.

        Returns
        -------
        RunSnapshot
            Most recently published snapshot for the run.

        Raises
        ------
        ProjectError
            With status 404 if ``run_id`` is unknown.
        """
        with self.condition:
            if run_id not in self._snapshots:
                raise ProjectError('Unknown capture run.', 404)
            return self._snapshots[run_id]

    def stop(self, run_id: str) -> RunSnapshot:
        """
        Signal an active capture run to cancel preparation or stop acquiring.

        Parameters
        ----------
        run_id : str
            Capture run identifier.

        Returns
        -------
        RunSnapshot
            Latest snapshot for ``run_id`` after recording the stop request.

        Raises
        ------
        ProjectError
            With status 404 if ``run_id`` is unknown.
        """
        with self.condition:
            snapshot = self.snapshot(run_id)
            run = self._active
            if (
                run is not None
                and run.run_id == run_id
                and run.state != 'Finalized'
            ):
                run.cancel_preparation.set()
                run.stop_requested.set()
                self._publish(snapshot)
            return self._snapshots[run_id]

    def wait(self, run_id: str) -> RunSnapshot:
        """
        Block until ``run_id`` reaches the ``'Finalized'`` state.

        Parameters
        ----------
        run_id : str
            Capture run identifier.

        Returns
        -------
        RunSnapshot
            Finalized status snapshot for ``run_id``.

        Raises
        ------
        ProjectError
            With status 404 if ``run_id`` is unknown.
        """
        with self.condition:
            self.condition.wait_for(
                lambda: self.snapshot(run_id).state == 'Finalized'
            )
            return self.snapshot(run_id)

    def wait_for_change(
        self,
        snapshot: RunSnapshot,
        timeout: float | None = None,
    ) -> RunSnapshot:
        """
        Block until a snapshot newer than ``snapshot`` is published.

        Parameters
        ----------
        snapshot : RunSnapshot
            Previously observed snapshot for the run.
        timeout : float or None, optional
            Maximum seconds to wait before returning the current snapshot.

        Returns
        -------
        RunSnapshot
            Latest snapshot for ``snapshot.run_id``.

        Raises
        ------
        ProjectError
            With status 404 if ``snapshot.run_id`` is unknown.
        """
        with self.condition:
            if snapshot.state != 'Finalized':
                self.condition.wait_for(
                    lambda: self.snapshot(snapshot.run_id) != snapshot,
                    timeout=timeout,
                )
            return self.snapshot(snapshot.run_id)
