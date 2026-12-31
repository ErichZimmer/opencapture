import math
from threading import Event

from ..adapters.camera import CameraStream
from ..adapters.registry import AdapterRegistry, selected_camera
from ..adapters.synchronizer import SynchronizerOpenError
from ..validation import check_device_exposure


__all__ = [
    'HardwareDevices',
]


def _apply_idle_camera_settings(
    adapter,
    camera,
    mode=None,
    interframe_us=None,
):
    adapter.configure_output(camera)

    if camera.get('shutter_mode') != 'piv_fixed':
        value = camera['exposure_us']
        check_device_exposure(camera['alias'], value, adapter.exposure_limits)
        adapter.set_exposure(value)

        if not math.isclose(adapter.exposure_us, value, abs_tol=1e-3):
            slot = camera['alias']
            raise ValueError(f'{slot} did not accept {value} µs.')

    if mode is not None:
        adapter.check_capture_timing(camera, mode, interframe_us)


class HardwareDevices:
    """
    Physical synchronizer connection and camera adapter session owner.

    Implements the ``CaptureDevices`` protocol for finite physical runs by
    managing the synchronizer connection and assigned camera adapters.

    Parameters
    ----------
    selector : str
        Synchronizer device selector passed to ``adapter_class.connect``.
    transcript : list of dict or None, optional
        Mutable command log populated by the synchronizer adapter.
    adapter_class : type
        Concrete ``SynchronizerAdapter`` subclass for this device.
    registry : AdapterRegistry or None, optional
        Managed adapter registry used to resolve camera drivers.

    Attributes
    ----------
    synchronizer : SynchronizerAdapter
        Instantiated synchronizer adapter.
    transcript : list of dict
        Recorded synchronizer command transcript.
    diagnostics : dict
        Per-camera diagnostic metadata collected when opening streams.
    camera_adapters : dict of str to CameraAdapter
        Instantiated camera adapters keyed by slot alias.
    stopped : bool
        Whether a stop command was acknowledged for the current sequence.
    closed : bool
        Whether the synchronizer connection has been closed.
    """

    def __init__(
        self,
        selector: str,
        transcript: list | None = None,
        *,
        adapter_class: type,
        registry: AdapterRegistry | None = None,
    ) -> None:
        self.registry = registry
        self.idle_camera = None
        self.synchronizer = adapter_class(transcript=transcript)
        self.transcript = self.synchronizer.transcript
        try:
            self.synchronizer.connect(selector)
        except BaseException as error:
            try:
                self.synchronizer.closed_status = self.synchronizer.close()
            except Exception as cleanup:
                raise SynchronizerOpenError(
                    self.synchronizer,
                    error,
                    cleanup,
                ) from cleanup
            raise
        self.camera_adapters = {}
        self.cancel_preparation = None
        self.roles = ()
        self.capture_mode = None
        self.interframe_us = None
        self.diagnostics = {}
        self.stop_status = None
        self.stopped = False
        self.closed = False

    def program_until_stopped(
        self,
        plan: dict,
        stop_requested: Event | None = None,
    ) -> None:
        """
        Prepare camera adapters and load timing while watching cancellation.

        Parameters
        ----------
        plan : dict
            Resolved capture plan dictionary.
        stop_requested : threading.Event or None, optional
            Cancellation event checked during synchronizer programming.

        Raises
        ------
        ValueError
            If the synchronizer does not support the plan's start mode.
        """
        capture = plan['capture']
        start_modes = self.synchronizer.capabilities().start_modes
        if capture['start'] not in start_modes:
            msg = (
                'The synchronizer does not support the selected start mode.'
            )
            raise ValueError(msg)

        self.camera_adapters = {}
        for camera in plan['cameras']:
            identifier = camera['profile']['adapter']
            driver = selected_camera(identifier, self.registry)
            self.camera_adapters[camera['alias']] = driver()

        self.cancel_preparation = stop_requested
        self.roles = plan['sequence']['frame_roles']
        self.capture_mode = capture['mode']
        self.interframe_us = capture.get('interframe_us')
        self.load_timing(plan['sequence'], stop_requested)

    def load_timing(
        self,
        sequence: dict,
        stop_requested: Event | None = None,
    ) -> None:
        self.stopped = False
        self.synchronizer.cancelled = stop_requested
        self.synchronizer.load(
            sequence['clock_params'],
            sequence['pulse_params'],
        )

    def send(
        self,
        plan: dict,
        cancelled: Event | None = None,
    ) -> None:
        for camera in plan['cameras']:
            if cancelled is not None and cancelled.is_set():
                return

            identifier = camera['profile']['adapter']
            driver = selected_camera(identifier, self.registry)
            self.idle_camera = driver()
            rejected = None

            try:
                with self.idle_camera.open(camera):
                    try:
                        _apply_idle_camera_settings(
                            self.idle_camera,
                            camera,
                            plan['capture']['mode'],
                            plan['capture'].get('interframe_us'),
                        )
                    except Exception as error:
                        rejected = error
            except Exception as error:
                slot = camera['alias']
                msg = f'{slot} camera session: {error}'
                if rejected is not None:
                    msg = f'{rejected}. {msg}'
                raise RuntimeError(msg) from error

            # Only retry cleanup if the camera session failed to exit.
            self.idle_camera = None
            if rejected is not None:
                raise rejected

        if cancelled is None or not cancelled.is_set():
            self.load_timing(plan['sequence'], cancelled)

    def open_camera(self, assignment: dict) -> CameraStream:
        """
        Create an unarmed capture stream for an opened camera adapter.

        Parameters
        ----------
        assignment : dict
            Serialized camera record from the resolved plan.

        Returns
        -------
        CameraStream
            Unarmed hardware stream bound to ``assignment``.

        Raises
        ------
        ProjectError
            If the requested exposure lies outside live device limits.
        """
        adapter = self.camera_adapters[assignment['alias']]
        if assignment.get('shutter_mode') != 'piv_fixed':
            check_device_exposure(
                assignment['alias'],
                assignment['exposure_us'],
                adapter.exposure_limits,
            )

        stream_assignment = (
            {**assignment, 'interframe_us': self.interframe_us}
            if self.interframe_us is not None
            else assignment
        )
        stream = adapter.create_stream(
            stream_assignment,
            self.roles,
            self.cancel_preparation,
        )
        self.diagnostics[stream.slot] = getattr(stream, 'diagnostics', {})

        return stream

    def arm_sequence(self) -> None:
        """
        Arm the loaded timing sequence on the physical synchronizer.
        """
        self.stopped = False
        self.synchronizer.arm()

    def status(self) -> str:
        """
        Query and return the normalized synchronizer state.

        Returns
        -------
        str
            Normalized synchronizer status (``'IDLE'`` or ``'RUNNING'``).
        """
        return self.synchronizer.get_status()

    def start(self) -> None:
        """
        Issue a software start command to the armed synchronizer.
        """
        self.synchronizer.start()

    def stop(self) -> str | None:
        """
        Issue a stop command once and return any observed terminal status.

        Returns
        -------
        str or None
            Terminal synchronizer state if observed.
        """
        if self.closed:
            return self.synchronizer.closed_status

        if not self.stopped:
            self.stop_status = self.synchronizer.stop()
            self.stopped = True

        return self.stop_status

    def close(self) -> str | None:
        """
        Close the synchronizer connection and any pending idle camera.

        Returns
        -------
        str or None
            Terminal synchronizer status observed while closing.
        """
        try:
            return self._close_synchronizer()
        finally:
            if self.idle_camera is not None:
                self.idle_camera.close()
                self.idle_camera = None

    def _close_synchronizer(self):
        if self.closed:
            return self.synchronizer.closed_status

        self.synchronizer.closed_status = self.synchronizer.close()
        self.closed = True
        return self.synchronizer.closed_status
