from abc import ABC, abstractmethod
from collections.abc import Iterator, Sequence
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from threading import Event
from typing import Self

import numpy as np
from PIL import Image

from ..validation import check_sensor_binning


__all__ = [
    'CameraAdapter',
    'CameraStream',
    'DEFAULT_DRAIN_TIMEOUT',
    'Frame',
    'StreamEvent',
    'sensor_requested',
    'validate_frame_pixels',
]

DEFAULT_DRAIN_TIMEOUT = 5.0


def sensor_requested(assignment: dict) -> bool:
    enabled = assignment.get('sensor_binning', False)
    if enabled is False:
        return False

    profile = assignment.get('profile') or {}
    check_sensor_binning(assignment['alias'], enabled, profile)
    return enabled


@dataclass(frozen=True)
class Frame:
    """
    Immutable captured frame array with optional sample and device metadata.

    Attributes
    ----------
    sample : int or None
        One-based sample index, or ``None`` when frame identity is unknown.
    role : str or None
        Frame role name from the capture sequence (for example ``'A'`` or
        ``'B'``), or ``None`` when unknown.
    pixels : numpy.ndarray
        Owned two-dimensional grayscale pixel array.
    device_frame_id : int or None, optional
        Transport-level frame or block identifier reported by the camera.
    device_timestamp_ticks : int or None, optional
        Raw device timestamp ticks reported by the camera or transport.
    """

    sample: int | None
    role: str | None
    pixels: np.ndarray
    device_frame_id: int | None = None
    device_timestamp_ticks: int | None = None


def validate_frame_pixels(
    pixels: np.ndarray,
    pixel_format: str,
    roi: dict | None,
) -> None:
    if not isinstance(pixels, np.ndarray):
        raise ValueError('Supply pixels as a NumPy array.')
    if pixels.ndim != 2 or pixels.size == 0:
        raise ValueError('Supply a nonempty two-dimensional frame.')

    sample_type = np.uint8 if pixel_format == 'Mono8' else np.uint16
    if pixels.dtype.type is not sample_type:
        msg = f'{pixel_format} requires {sample_type.__name__} pixels.'
        raise ValueError(msg)

    if roi is not None:
        width = roi['xEnd'] - roi['xStart']
        height = roi['yEnd'] - roi['yStart']
        if pixels.shape != (height, width):
            msg = f'Region of interest requires {width} × {height} pixels.'
            raise ValueError(msg)


class StreamEvent(Enum):
    """
    Ordered or out-of-band fault and drain markers for a camera stream.

    Attributes
    ----------
    OVERTRIGGER : StreamEvent
        Camera reported a trigger edge while still busy exposing or reading.
    OVERFLOW : StreamEvent
        Transport or buffer queue dropped, truncated, or lost frame order.
    INPUT_GAP : StreamEvent
        Hardware trigger-edge counter skipped one or more expected inputs.
    DISCONNECTED : StreamEvent
        Camera disconnected from the host during acquisition.
    DRAINED : StreamEvent
        Stream completed draining after ``finish()`` sealed the input.
    """

    OVERTRIGGER = 'overtrigger'
    OVERFLOW = 'overflow'
    INPUT_GAP = 'input_gap'
    DISCONNECTED = 'disconnected'
    DRAINED = 'drained'


class CameraStream(ABC):
    """
    Abstract base class owning one camera's frames from arm through close.

    Attributes
    ----------
    slot : str
        Project camera slot alias (for example ``'cam0'``).
    serial : str
        Physical camera serial number.
    requires_complete_sequence : bool
        ``True`` when frame identity is confirmed only after comparing final
        sequence counts.
    identifies_trigger_edges : bool
        ``True`` when the stream can identify each common hardware trigger
        edge for multi-camera calibration.
    diagnostics : dict or None
        Optional per-stream diagnostics dictionary recorded in the run report.
    """

    slot: str
    serial: str
    requires_complete_sequence: bool = False
    identifies_trigger_edges: bool = False
    diagnostics: dict | None = None

    @abstractmethod
    def arm(self) -> None:
        """
        Configure the camera for triggered capture and wait until ready.
        """
        pass

    @abstractmethod
    def frame_size_bytes(self) -> int:
        """
        Return the size of one unpacked frame in host RAM, in bytes.

        Returns
        -------
        int
            Unpacked frame payload size in bytes.
        """
        pass

    @abstractmethod
    def read_event(self) -> StreamEvent | None:
        """
        Return the next pending fault event without reading frame data.

        Returns
        -------
        StreamEvent or None
            Pending out-of-band stream event, or ``None`` if none is queued.
        """
        pass

    @abstractmethod
    def read(self) -> Frame | StreamEvent | None:
        """
        Return the next owned frame, an ordered stream event, or ``None``.

        Returns
        -------
        Frame, StreamEvent, or None
            An owned ``Frame`` (with one-based ``sample`` and sequence
            ``role``, or ``None`` when unknown), a ``StreamEvent``, or
            ``None`` while waiting for data.
        """
        pass

    @abstractmethod
    def finish(self) -> int | None:
        """
        Seal acquisition so ``read()`` drains frames and emits ``DRAINED``.

        Returns
        -------
        int or None
            Optional final hardware exposure count reported by the camera.
        """
        pass

    @abstractmethod
    def close(self) -> None:
        """
        Release device resources; must support retry after partial failure.
        """
        pass

    def verify_ready(self) -> None:
        """
        Verify the armed camera is idle and ready just before trigger arm.
        """
        pass

    def counted_input_edges(self) -> int | None:
        """
        Return hardware trigger edges counted since arm, or ``None``.

        Returns
        -------
        int or None
            Observed hardware input trigger edge count, or ``None`` when
            unsupported.
        """
        return None

    def begin_read(self) -> Future:
        """
        Start one asynchronous frame read and return its ``Future``.

        Subclasses whose SDK read calls can block should override this to
        execute ``read()`` on a worker thread.

        Returns
        -------
        concurrent.futures.Future
            Future resolving to the next ``Frame``, ``StreamEvent``, or
            ``None``.
        """
        future: Future = Future()
        try:
            future.set_result(self.read())
        except Exception as error:
            future.set_exception(error)

        return future

    def stop_accepting_triggers(self) -> None:
        """
        Halt new exposures without discarding already queued frames.
        """
        pass

    def finish_by(self, deadline: float) -> int | None:
        """
        Seal acquisition with a monotonic drain deadline.

        Parameters
        ----------
        deadline : float
            Monotonic timestamp after which draining completes.

        Returns
        -------
        int or None
            Optional final hardware exposure count reported by the camera.
        """
        return self.finish()


class CameraAdapter(ABC):
    """
    Provide one assigned camera's capture stream and calibration session.

    Export the concrete class as ``camera_adapter`` from the registered
    Python file. Each slot receives its own instance, and constructing an
    adapter or stream must leave the physical camera idle. The controller
    owns the stream before calling ``arm()`` and closes it even after a
    partially completed arm.

    While open, ``configure_output()`` applies shutter mode, binning, pixel
    format, effective resolution, ROI, and gain. Streams borrow that open
    device until closed. Exiting the session restores temporary settings,
    and ``close()`` must support retry after incomplete cleanup.

    Notes
    -----
    ``configure_output()`` delegates device-specific output steps to
    protected ``_check_*`` and ``_set_*`` hooks. Subclasses must implement
    the abstract hooks ``_check_bit_depth(pixel_format)``,
    ``_set_bit_depth(pixel_format)``, ``_check_resolution()`` (return the
    full sensor ``(width, height)`` in pixels for the active pixel format),
    ``_check_roi(roi, resolution)``, and ``_set_roi(roi, resolution)``.
    ``roi`` is ``None`` or a dict with ``'xStart'``, ``'yStart'``,
    ``'xEnd'``, and ``'yEnd'`` keys, and ``resolution`` is
    ``(width, height)`` from ``_check_resolution()``.

    Subclasses may also override optional hooks when supported by hardware:
    ``_check_binning(enabled)`` / ``_set_binning(enabled)`` /
    ``_verify_binning()`` for sensor binning, ``_check_gain(gain_db)`` /
    ``_set_gain(gain_db)`` for manual gain in dB (defaults reject nonzero
    gain), ``_check_exposure(exposure_us)`` / ``_set_exposure(exposure_us)``
    for exposure updates, and ``check_capture_timing(...)`` for live
    readout-dependent timing checks.
    """

    @classmethod
    @abstractmethod
    def scan(cls) -> tuple[list[dict], list[str]]:
        """
        Discover available cameras managed by this adapter.

        Returns
        -------
        devices : list of dict
            Discovered camera records with stable ``'id'`` and identity
            fields.
        issues : list of str
            Human-readable warnings or errors encountered during discovery.
        """
        pass

    @abstractmethod
    def create_stream(
        self,
        assignment: dict,
        roles: Sequence[str],
        cancelled: Event | None = None,
    ) -> CameraStream:
        """
        Build an unarmed capture stream for an assigned camera.

        Parameters
        ----------
        assignment : dict
            Resolved camera assignment dictionary.
        roles : sequence of str
            Ordered frame roles per sample (for example ``('A', 'B')``).
        cancelled : threading.Event or None, optional
            Optional cancellation flag polled during setup.

        Returns
        -------
        CameraStream
            Unarmed stream bound to ``assignment`` and ``roles``.
        """
        pass

    @abstractmethod
    def _check_bit_depth(self, pixel_format: str) -> None:
        pass

    @abstractmethod
    def _set_bit_depth(self, pixel_format: str) -> None:
        pass

    @abstractmethod
    def _check_resolution(self) -> tuple[int, int]:
        pass

    @abstractmethod
    def _check_roi(
        self,
        roi: dict | None,
        resolution: tuple[int, int],
    ) -> None:
        pass

    @abstractmethod
    def _set_roi(
        self,
        roi: dict | None,
        resolution: tuple[int, int],
    ) -> None:
        pass

    def _check_binning(self, enabled: bool) -> None:
        if enabled:
            msg = 'Sensor Binning is unavailable on this adapter.'
            raise ValueError(msg)

    def _set_binning(self, enabled: bool) -> None:
        if enabled:
            msg = 'Sensor Binning is unavailable on this adapter.'
            raise ValueError(msg)

    def _check_gain(self, gain_db: float) -> None:
        if gain_db != 0:
            raise ValueError('This adapter does not support manual gain.')

    def _set_gain(self, gain_db: float) -> None:
        if gain_db != 0:
            raise ValueError('This adapter does not support manual gain.')

    def _check_exposure(self, exposure_us: float) -> None:
        low, high = self.exposure_limits
        if not low <= exposure_us <= high:
            msg = f'Exposure {exposure_us} µs outside {low} to {high} µs.'
            raise ValueError(msg)

    def _set_exposure(self, exposure_us: float) -> None:
        raise NotImplementedError

    def _verify_binning(self) -> None:
        pass

    def check_capture_timing(
        self,
        assignment: dict,
        mode: str,
        interframe_us: int | float | None = None,
    ) -> None:
        """
        Validate live device timing limits for the configured capture mode.

        Parameters
        ----------
        assignment : dict
            Resolved camera assignment dictionary.
        mode : str
            Acquisition mode name (for example ``'double_exposure_ab'``).
        interframe_us : int, float, or None, optional
            Requested interframe pulse separation in microseconds.
        """
        pass

    def configure_shutter(self, mode: str) -> None:
        """
        Select ``'single'``, ``'piv_fixed'``, or ``'piv_adjustable'`` mode.

        Native-capable adapters implement all supported modes and skip the
        stream exposure override when ``mode == 'piv_fixed'``.

        Parameters
        ----------
        mode : str
            Shutter mode name from the resolved assignment.

        Raises
        ------
        ValueError
            If the adapter does not support the requested shutter mode.
        """
        if mode != 'single':
            msg = 'This adapter does not support native PIV shutter.'
            raise ValueError(msg)

    def configure_output(self, assignment: dict) -> None:
        """
        Apply and verify shutter, binning, bit depth, ROI, and gain settings.

        Parameters
        ----------
        assignment : dict
            Resolved camera assignment dictionary containing output settings.

        Raises
        ------
        ProjectError
            If ``sensor_binning`` is unsupported by the profile (raised
            before device calls).
        RuntimeError
            If any configuration step or readback verification fails on the
            camera.
        """
        slot = assignment['alias']
        sensor = sensor_requested(assignment)
        field = 'Shutter'

        try:
            self.configure_shutter(assignment.get('shutter_mode', 'single'))

            if sensor:
                field = 'Sensor Binning'
                self._check_binning(True)
                self._set_binning(True)

            field = 'Bit depth'
            self._check_bit_depth(assignment['pixel_format'])
            self._set_bit_depth(assignment['pixel_format'])

            field = 'Region of interest'
            resolution = self._check_resolution()
            self._check_roi(assignment.get('roi'), resolution)
            self._set_roi(assignment.get('roi'), resolution)

            field = 'Gain'
            gain_db = assignment.get('gain_db', 0)
            self._check_gain(gain_db)
            self._set_gain(gain_db)

            if sensor:
                field = 'Sensor Binning'
                self._verify_binning()

            field = 'Bit depth'
            if self.pixel_format != assignment['pixel_format']:
                msg = f'PixelFormat read back {self.pixel_format}.'
                raise ValueError(msg)
        except Exception as error:
            serial = assignment['serial']
            msg = f'{slot} ({serial}) {field}: {error}'
            raise RuntimeError(msg) from error

    @contextmanager
    def open(self, assignment: dict) -> Iterator[Self]:
        """
        Open a camera session for ``assignment`` and close it on exit.

        Parameters
        ----------
        assignment : dict
            Resolved camera assignment dictionary.

        Yields
        ------
        CameraAdapter
            Connected adapter instance.

        Raises
        ------
        ProjectError
            If ``sensor_binning`` is unsupported by the profile.
        """
        sensor_requested(assignment)
        try:
            self.connect(assignment)
            yield self
        finally:
            self.close()

    def connect(self, assignment: dict) -> None:
        """
        Connect to the assigned physical camera in an idle state.

        Parameters
        ----------
        assignment : dict
            Resolved camera assignment dictionary.
        """
        raise NotImplementedError('Camera sessions are unsupported.')

    def close(self) -> None:
        """
        Restore temporary device settings and release the camera connection.
        """
        pass

    @property
    def exposure_us(self) -> float:
        """
        Current camera exposure duration in microseconds.

        Returns
        -------
        float
            Active exposure time in microseconds.
        """
        raise NotImplementedError

    @property
    def exposure_limits(self) -> tuple[float, float]:
        """
        Minimum and maximum supported exposure durations in microseconds.

        Returns
        -------
        tuple of (float, float)
            ``(min_us, max_us)`` exposure bounds reported by the device.
        """
        raise NotImplementedError

    @property
    def pixel_format(self) -> str:
        """
        Active camera monochrome pixel format name.

        Returns
        -------
        str
            Current pixel format (for example ``'Mono8'`` or ``'Mono12'``).
        """
        raise NotImplementedError

    def set_exposure(self, exposure_us: float) -> None:
        """
        Update the camera exposure time in microseconds.

        Parameters
        ----------
        exposure_us : float
            Requested exposure duration in microseconds.
        """
        self._check_exposure(exposure_us)
        self._set_exposure(exposure_us)

    def preview(self) -> Image.Image:
        """
        Acquire one software-triggered preview image from the open camera.

        Returns
        -------
        PIL.Image.Image
            Preview image with ``info['sensorBits']`` populated.
        """
        raise NotImplementedError
