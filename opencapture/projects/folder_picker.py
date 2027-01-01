import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from ..validation import ProjectError


__all__ = [
    'DesktopPicker',
]

_PICKER_TIMEOUT_SECONDS = 600


@dataclass(slots=True)
class _PickerJob:
    token: str
    process: subprocess.Popen
    output: object
    purpose: str
    started_at: float


@dataclass(slots=True)
class _SelectedFile:
    token: str
    path: str
    saved_at: float


class DesktopPicker:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.active: _PickerJob | None = None
        self.selected: _SelectedFile | None = None

    @staticmethod
    def _launch_picker(initial, output, title, *, select_file=False):
        executable = Path(sys.executable)
        if os.name == 'nt':
            gui_python = Path(sys.base_prefix) / 'pythonw.exe'
            if gui_python.is_file():
                executable = gui_python

        script = Path(__file__).with_name('native_directory.py').resolve()
        command = [
            str(executable),
            '-I',
            str(script),
            str(initial),
            title,
        ]
        if select_file:
            command.append('file')

        return subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.DEVNULL,
        )

    @staticmethod
    def _close_job(job: _PickerJob) -> None:
        with job.output:
            if job.process.poll() is None:
                job.process.kill()

            job.process.wait()

    def _expire(self) -> None:
        now = time.monotonic()
        if (
            self.active is not None
            and now - self.active.started_at >= _PICKER_TIMEOUT_SECONDS
        ):
            self._close_job(self.active)
            self.active = None

        if (
            self.selected is not None
            and now - self.selected.saved_at >= _PICKER_TIMEOUT_SECONDS
        ):
            self.selected = None

    def start(self, initial, token: str, purpose: str = 'parent') -> str:
        with self.lock:
            self._expire()

            if self.active is not None and self.active.token == token:
                return token
            if self.selected is not None and self.selected.token == token:
                return token

            if self.active is not None:
                if self.active.process.poll() is None:
                    msg = 'A picker is already open on the capture host.'
                    raise ProjectError(msg, 409)
                self._close_job(self.active)
                self.active = None

            # A long Unicode path can exceed a Windows anonymous pipe buffer.
            output = tempfile.TemporaryFile()
            try:
                if purpose == 'adapter':
                    process = self._launch_picker(
                        initial,
                        output,
                        'Choose Adapter File',
                        select_file=True,
                    )
                else:
                    title = (
                        'Load Project'
                        if purpose == 'load'
                        else 'Choose Parent Folder'
                    )
                    process = self._launch_picker(initial, output, title)
            except OSError:
                output.close()
                raise

            self.active = _PickerJob(
                token=token,
                process=process,
                output=output,
                purpose=purpose,
                started_at=time.monotonic(),
            )
            return token

    def result(self, token: str) -> dict:
        with self.lock:
            self._expire()

            if self.selected is not None and self.selected.token == token:
                return {
                    'pending': False,
                    'path': self.selected.path,
                    'purpose': 'adapter',
                }

            job = self.active
            if job is None or job.token != token:
                raise ProjectError('The desktop picker has closed.', 410)

            code = job.process.poll()
            if code is None:
                return {'pending': True}

            self.active = None
            with job.output:
                if code:
                    msg = 'The desktop picker exited without a result.'
                    raise OSError(msg)

                job.output.seek(0)
                selected = json.load(job.output)

            if job.purpose == 'adapter' and selected:
                self.selected = _SelectedFile(
                    token=token,
                    path=selected,
                    saved_at=time.monotonic(),
                )

            return {
                'pending': False,
                'path': selected,
                'purpose': job.purpose,
            }

    def selected_file(self, token: str) -> str:
        with self.lock:
            self._expire()

            if (
                not isinstance(token, str)
                or self.selected is None
                or self.selected.token != token
            ):
                raise ProjectError('Choose an adapter file with Browse.', 410)

            return self.selected.path

    def cancel(self, token: str) -> None:
        with self.lock:
            if self.selected is not None and self.selected.token == token:
                self.selected = None

            if self.active is not None and self.active.token == token:
                self._close_job(self.active)
                self.active = None
