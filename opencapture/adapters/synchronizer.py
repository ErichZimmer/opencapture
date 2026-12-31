from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Self


__all__ = [
    'SYNCHRONIZER_STATES',
    'SynchronizerAdapter',
    'SynchronizerCapabilities',
    'SynchronizerOpenError',
]

SYNCHRONIZER_STATES = ('IDLE', 'RUNNING')


@dataclass(frozen=True)
class SynchronizerCapabilities:
    """
    Immutable descriptor of trigger and rate features supported by a device.

    Attributes
    ----------
    software_trigger : bool, optional
        Whether the device supports on-demand software triggering during
        calibration.
    start_modes : tuple of str, optional
        Supported sequence start modes (for example ``('software',)`` or
        ``('software', 'physical')``).
    min_rate_hz : float or None, optional
        Optional lower repetition-rate bound in hertz.
    max_rate_hz : float or None, optional
        Optional upper repetition-rate bound in hertz.
    """

    software_trigger: bool = False
    start_modes: tuple[str, ...] = ('software',)
    min_rate_hz: float | None = None
    max_rate_hz: float | None = None


class SynchronizerOpenError(RuntimeError):
    """
    Retain a partially connected adapter when open and cleanup both fail.

    Parameters
    ----------
    adapter : SynchronizerAdapter
        Partially connected adapter instance retained for cleanup retry.
    cause : BaseException
        Initial failure raised while connecting to the synchronizer.
    cleanup : Exception
        Secondary failure raised while attempting to close the adapter.

    Attributes
    ----------
    adapter : SynchronizerAdapter
        Adapter instance requiring retryable cleanup.
    """

    def __init__(
        self,
        adapter: 'SynchronizerAdapter',
        cause: BaseException,
        cleanup: Exception,
    ) -> None:
        super().__init__(f'{cause}. Synchronizer cleanup failed: {cleanup}')
        self.adapter = adapter


class SynchronizerAdapter(ABC):
    """
    Implement one vendor's synchronizer session.

    Export the concrete class as ``synchronizer_adapter`` in the registered
    Python file. Discovery returns ``(devices, issues)`` where each device
    has a stable ``id``, a display ``name``, a ``serial`` number, and a
    ``port`` or address.

    Open one session per operation with ``open(device_id)``. ``load()``
    accepts the clock and per-channel pulse dictionaries and leaves the
    device idle. Report an unsupported optional setting as unapplied in the
    transcript and raise on other device rejections. Append exchanges as
    they occur so a failure preserves preceding commands and replies.

    Parameters
    ----------
    transcript : list of dict or None, optional
        Optional mutable list receiving command and reply records.

    Attributes
    ----------
    transcript : list of dict
        Ordered protocol exchanges recorded during the session.
    cancelled : threading.Event or None
        Optional cancellation event polled during programming.
    closed_status : str or None
        Terminal device status returned by ``close()``.
    identity : str or None
        Hardware identity string reported during ``connect()``, or ``None``
        when not reported by the adapter.
    """

    def __init__(self, transcript: list | None = None) -> None:
        self.transcript = [] if transcript is None else transcript
        self.cancelled = None
        self.closed_status = None
        self.identity: str | None = None

    @classmethod
    @abstractmethod
    def scan(cls) -> tuple[list[dict], list[str]]:
        """
        Discover available synchronizer devices for this adapter.

        Returns
        -------
        devices : list of dict
            Discovered device records containing stable ``'id'`` fields.
        issues : list of str
            Human-readable warnings or errors encountered during discovery.
        """
        pass

    @classmethod
    def validate_selector(cls, device_id: str) -> None:
        """
        Check that a device selector string is syntactically valid.

        Parameters
        ----------
        device_id : str
            Device selector produced by discovery.

        Raises
        ------
        ValueError
            If ``device_id`` is not a nonempty string.
        """
        if not isinstance(device_id, str) or not device_id.strip():
            msg = 'Select a synchronizer identified during discovery.'
            raise ValueError(msg)

    @contextmanager
    def open(self, device_id: str) -> Iterator[Self]:
        """
        Connect to ``device_id`` and guarantee cleanup when exiting.

        Parameters
        ----------
        device_id : str
            Device selector passed to ``connect()``.

        Yields
        ------
        SynchronizerAdapter
            Connected synchronizer adapter instance.

        Raises
        ------
        SynchronizerOpenError
            If both ``connect()`` and the fallback ``close()`` fail.
        """
        try:
            self.connect(device_id)
        except BaseException as error:
            try:
                self.closed_status = self.close()
            except Exception as cleanup:
                raise SynchronizerOpenError(
                    self,
                    error,
                    cleanup,
                ) from cleanup
            raise

        try:
            yield self
        finally:
            self.closed_status = self.close()

    @abstractmethod
    def connect(self, device_id: str) -> None:
        """
        Open and verify the hardware connection for ``device_id``.

        Parameters
        ----------
        device_id : str
            Device selector produced by discovery.
        """
        pass

    @abstractmethod
    def load(self, clock_params: dict, pulse_params: dict) -> None:
        """
        Program clock and pulse timing while leaving the device idle.

        Parameters
        ----------
        clock_params : dict
            Master clock timing, burst, trigger, and gate settings.
        pulse_params : dict
            Per-channel pulse definitions keyed by channel name.
        """
        pass

    @abstractmethod
    def arm(self) -> None:
        """
        Arm the loaded sequence so it is ready to start.
        """
        pass

    @abstractmethod
    def start(self) -> None:
        """
        Start execution of the armed timing sequence.
        """
        pass

    @abstractmethod
    def _get_status(self) -> str:
        """
        Query the device and return ``'IDLE'`` or ``'RUNNING'``.
        """
        pass

    def get_status(self) -> str:
        """
        Query and return the normalized synchronizer state.

        Returns
        -------
        str
            Normalized state: ``'IDLE'`` or ``'RUNNING'``.

        Raises
        ------
        ValueError
            If the adapter returns a state outside ``SYNCHRONIZER_STATES``.
        """
        state = self._get_status()
        if state not in SYNCHRONIZER_STATES:
            msg = (
                f'Invalid synchronizer status {state!r}; '
                f'expected one of {SYNCHRONIZER_STATES}.'
            )
            raise ValueError(msg)
        return state

    @abstractmethod
    def stop(self) -> str | None:
        """
        Stop an active or armed sequence and confirm an ``'IDLE'`` state.

        Returns
        -------
        str or None
            Normalized terminal state (``'IDLE'``) if observed during stop.
        """
        pass

    @abstractmethod
    def close(self) -> str | None:
        """
        Disarm any active sequence and release the hardware connection.

        Returns
        -------
        str or None
            Normalized terminal state (``'IDLE'``) if observed during cleanup.
        """
        pass

    def capabilities(
        self,
        wiring: dict | None = None,
    ) -> SynchronizerCapabilities:
        """
        Report trigger, start-mode, and rate capabilities for this device.

        Parameters
        ----------
        wiring : dict or None, optional
            Optional host calibration wiring configuration.

        Returns
        -------
        SynchronizerCapabilities
            Capability descriptor for the connected synchronizer.
        """
        return SynchronizerCapabilities()

    def trigger(self) -> None:
        """
        Issue one software trigger pulse to the armed synchronizer.

        Raises
        ------
        RuntimeError
            If software triggering is unsupported by this adapter.
        """
        msg = 'Software trigger is unavailable on this device.'
        raise RuntimeError(msg)
