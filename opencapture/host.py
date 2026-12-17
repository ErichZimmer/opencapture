import os
import tempfile
import threading
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path
from typing import TypeVar

from filelock import FileLock

from .projects.folders import app_data_root, outside_state


__all__ = [
    'capture_host_lock',
    'capture_lock_path',
    'start_device_operation',
]

_T = TypeVar('_T')


def capture_lock_path(
    path: Path | str | None = None,
    state_root: Path | str | None = None,
) -> Path:
    selected = (
        path
        or os.environ.get('OPENCAPTURE_HOST_LOCK')
        or Path(tempfile.gettempdir()) / 'opencapture-acquisition.lock'
    )
    return outside_state(selected, state_root or app_data_root())


def capture_host_lock(path: Path | str | None = None) -> FileLock:
    return FileLock(
        capture_lock_path(path),
        thread_local=False,
        timeout=0,
        preserve_lock_file=os.name == 'nt',
    )


def _run_operation(operation, future):
    try:
        result = operation()
    except Exception as error:
        future.set_exception(error)
    else:
        future.set_result(result)


def start_device_operation(
    operation: Callable[[], _T],
    name: str,
) -> Future[_T]:
    future: Future[_T] = Future()
    worker = threading.Thread(
        target=_run_operation,
        args=(operation, future),
        name=name,
    )
    try:
        worker.start()
    except RuntimeError as error:
        future.set_exception(error)

    return future
