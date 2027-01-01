import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from filelock import Timeout

from ..adapters.camera import (
    DEFAULT_DRAIN_TIMEOUT,
    CameraStream,
    Frame,
    StreamEvent,
)
from ..adapters.synchronizer import SynchronizerOpenError
from ..host import capture_host_lock
from ..validation import ProjectError, settings_changes
from ._execution import _Camera, close_capture_devices, execute_capture
from ._storage import (
    close_dataset,
    discard_incomplete_buffer,
    persist_report,
    prepare_dataset,
    save_buffered_frames,
    timestamp,
)
from .buffer import CaptureBuffer
from .camera import ResolvedCamera


__all__ = [
    'AcquisitionController',
    'CameraCounts',
    'CameraStream',
    'CaptureDevices',
    'Frame',
    'RunSnapshot',
    'StreamEvent',
]


class CaptureDevices(ABC):
    """
    Abstract base class owning a synchronizer connection and camera streams.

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

    def __init__(self, transcript: list | None = None) -> None:
        self.transcript = [] if transcript is None else transcript
        self.diagnostics = {}
        self.camera_adapters = {}

    @abstractmethod
    def status(self) -> str:
        """
        Query and return the current synchronizer firmware state.

        Returns
        -------
        str
            Normalized synchronizer state (``'IDLE'`` or ``'RUNNING'``).
        """
        pass

    @abstractmethod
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
        pass

    @abstractmethod
    def arm_sequence(self) -> None:
        """
        Arm the loaded timing sequence on the synchronizer.
        """
        pass

    @abstractmethod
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
        pass

    @abstractmethod
    def start(self) -> None:
        """
        Issue a software start command to the armed synchronizer.
        """
        pass

    @abstractmethod
    def stop(self) -> str | None:
        """
        Issue a stop command and return any observed terminal status.

        Returns
        -------
        str or None
            Confirmed terminal synchronizer state if immediately observed,
            or ``None`` when termination settles via ``status()``.
        """
        pass

    @abstractmethod
    def close(self) -> str | None:
        """
        Release device connections; must be idempotent and safe to retry.

        Returns
        -------
        str or None
            Last observed quiescent synchronizer state, if available.
        """
        pass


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
    abort_source : {'operator'} or None
        Origin of an abort, if aborted.
    cameras : tuple of CameraCounts
        Per-camera counts in slot order.
    faults : tuple of str
        Ordered diagnostic messages for faults observed during the run.
    terminal_confirmed : bool
        Whether the synchronizer reached a confirmed idle state.
    buffered_frames : int, optional
        Frames currently held in RAM before flushing to disk.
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
    buffered_frames: int = 0
    discarded_frames: int = 0

    @property
    def uses_project(self) -> bool:
        """
        Return whether this run still needs exclusive project access.

        Returns
        -------
        bool
            ``True`` while the run is not yet finalized.
        """
        return self.state != 'Finalized'


def _camera_counts(camera):
    return CameraCounts(
        camera.slot,
        camera.assignment.serial,
        camera.expected,
        camera.received,
        camera.saved,
        camera.overtriggers,
    )


class _CaptureRun:
    def __init__(self, run_id, plan, *, capture_source, on_publish):
        self.run_id = run_id
        self.plan = plan
        self.capture_source = capture_source
        self.on_publish = on_publish
        self.document = plan.as_dict()
        self.capture = self.document['capture']
        self.roles = self.document['sequence']['frame_roles']
        self.stop_on_frame_fault = self.capture['on_overtrigger'] == 'stop'

        self.cameras = [
            _Camera(ResolvedCamera.from_record(row))
            for row in self.document['cameras']
        ]
        self.stop_requested = threading.Event()
        self.cancel_preparation = threading.Event()

        self.state = 'Preparing'
        self.timestamps = {'Preparing': timestamp()}
        self.outcome = None
        self.faults = []
        self.abort_source = None
        self.stop_needed = False

        self.match_through = self.capture['samples']
        self.matched = 0
        self.completed = 0

        self.devices = None
        self.opening = None
        self.source_quiet = False
        self.apply_log = []
        self.diagnostics = {}
        self.first_status = None
        self.device_status = None
        self.start_ready = False
        self.started = False
        self.stop_sent = False
        self.terminal = False
        self.requires_complete_sequence = False
        self.software_start_sent = False
        self.terminal_drain_deadline = None

        self.buffer = CaptureBuffer(camera.slot for camera in self.cameras)
        self.discarded_frames = 0
        self.dataset = None
        self.dataset_closed = False

    def publish(self):
        self.on_publish(self.snapshot())

    def update_matched(self):
        received = min((camera.received for camera in self.cameras), default=0)
        self.matched = min(self.match_through, received // len(self.roles))

    def snapshot(self):
        folder = str(self.dataset.folder) if self.dataset else None
        completed = self.completed
        if (
            self.state != 'Finalized'
            and not self.requires_complete_sequence
        ):
            completed = self.matched

        return RunSnapshot(
            self.run_id,
            self.state,
            self.outcome,
            completed,
            self.capture['samples'],
            folder,
            self.device_status,
            self.stop_requested.is_set(),
            self.abort_source,
            tuple(_camera_counts(camera) for camera in self.cameras),
            tuple(self.faults),
            self.terminal,
            self.buffer.count,
            self.discarded_frames,
        )

    def report(self):
        snapshot = self.snapshot()
        return {
            'schema_version': 1,
            'run_id': self.run_id,
            'capture_source': self.capture_source,
            'synchronizer_apply': self.apply_log,
            'camera_diagnostics': self.diagnostics,
            'state': self.state,
            'outcome': self.outcome,
            'completed_samples': self.completed,
            'samples': snapshot.samples,
            'cameras': {item.slot: asdict(item) for item in snapshot.cameras},
            'timestamps': self.timestamps.copy(),
            'started': self.started,
            'first_device_status': self.first_status,
            'last_device_status': self.device_status,
            'terminal_confirmed': self.terminal,
            'stop_requested': self.stop_requested.is_set(),
            'abort_source': self.abort_source,
            'faults': self.faults.copy(),
            'experiment': 'experiment.yaml',
            'frame_index': 'frames.csv',
            'buffer_in_ram': True,
            'discarded_frames': self.discarded_frames,
        }

    def transition(self, state):
        self.state = state
        self.timestamps[state] = timestamp()
        self.publish()

    def fault(self, message, *, stop=True):
        if message not in self.faults:
            self.faults.append(message)
        self.stop_needed |= stop

    def finalize(self):
        self.update_matched()

        if self.stop_requested.is_set():
            self.abort_source = self.abort_source or 'operator'

        if not self.abort_source:
            for camera in self.cameras:
                stored = len(self.buffer.frames[camera.slot])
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
        elif self.started and self.terminal and self.device_status == 'IDLE':
            self.outcome = 'success'
        else:
            self.fault('Synchronizer completion was not confirmed.')
            self.outcome = 'failure'

        self.buffer.complete = self.outcome == 'success'
        self.state = 'Finalized'
        self.timestamps[self.state] = timestamp()


class AcquisitionController:
    """
    Start one worker per new run ID using a validated plan and trusted roots.

    Concurrent and repeated intents for an existing ID return its snapshot.
    ``stop`` signals the worker and ``wait`` returns the published final
    outcome. Recorded captures buffer eligible frames in RAM during
    acquisition and automatically flush them to TIFF files when finalizing.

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
        Source label written to ``run.yaml`` (for example ``'hardware'``).
    start_timeout : float, optional
        Seconds allowed for device open, camera arming, and software-start
        evidence.
    drain_timeout : float, optional
        Seconds allowed for stream drain, trigger cutoff, and device close.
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
    ) -> None:
        self.roots = dict(roots)
        self.device_factory = device_factory
        self.capture_source = capture_source
        self.host = capture_host_lock(lock_path)
        self.start_timeout = start_timeout
        self.drain_timeout = drain_timeout

        self.condition = threading.Condition()
        self._active = None
        self._snapshots = {}

    def _publish(self, snapshot):
        with self.condition:
            if (
                self._active is not None
                and self._active.run_id == snapshot.run_id
                and self._active.stop_requested.is_set()
            ):
                snapshot = replace(snapshot, stop_requested=True)

            if self._snapshots.get(snapshot.run_id) != snapshot:
                self._snapshots[snapshot.run_id] = snapshot
                self.condition.notify_all()

    def start(
        self,
        run_id: str,
        plan,
        *,
        image_layout: str | None = None,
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

            run = _CaptureRun(
                run_id,
                plan,
                capture_source=self.capture_source,
                on_publish=self._publish,
            )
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
            if prepare_dataset(run, self.roots, image_layout):
                execute_capture(
                    run,
                    device_factory=self.device_factory,
                    start_timeout=self.start_timeout,
                    drain_timeout=self.drain_timeout,
                    condition=self.condition,
                )
        except SynchronizerOpenError as error:
            run.fault(str(error))
            try:
                error.adapter.close()
            except Exception:
                pass
        except Exception as error:
            run.fault(str(error) or type(error).__name__)
        finally:
            self._finalize_worker(run)

    def _finalize_worker(self, run):
        try:
            if run.state != 'Draining':
                run.transition('Draining')

            close_capture_devices(run, self.drain_timeout)

            with self.condition:
                run.finalize()
                discard_incomplete_buffer(run)

            if run.buffer.count > 0:
                try:
                    save_buffered_frames(run)
                except Exception as error:
                    run.fault(f'Could not save buffered TIFFs: {error}')
                    run.outcome = 'failure'
                    run.buffer.clear()

            close_dataset(run)
            self._save_final_report(run)
        except Exception as error:
            run.fault(str(error) or type(error).__name__)
            if run.state != 'Finalized':
                with self.condition:
                    run.finalize()
            run.buffer.clear()
            close_dataset(run)
            self._save_final_report(run)
        finally:
            try:
                self.host.release()
            except Exception as error:
                run.fault(f'Capture host release failed: {error}')
                run.outcome = 'failure'
                self._save_final_report(run)

            with self.condition:
                self._active = None
                self._publish(run.snapshot())

    def _save_final_report(self, run):
        try:
            persist_report(run)
        except Exception as error:
            run.fault(f'Could not finalize dataset: {error}')
            run.outcome = 'failure'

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
