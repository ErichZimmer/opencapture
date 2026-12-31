import json
import os
import subprocess
import sys
import tempfile
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from ..validation import ProjectError


__all__ = [
    'DesktopPicker',
]

_MAX_CANCELLED_TOKENS = 256
_PICKER_TIMEOUT_SECONDS = 600
_SW_SHOWNORMAL = 1


@dataclass(slots=True)
class _PickerJob:
    process: subprocess.Popen
    output: object
    timer: threading.Timer
    purpose: str


@dataclass(slots=True)
class _SelectedFile:
    path: str
    timer: threading.Timer


class DesktopPicker:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.jobs: dict[str, _PickerJob] = {}
        self.files: dict[str, _SelectedFile] = {}
        # A tab may send cancellation before a slow initial path resolves.
        self.cancelled: deque[str] = deque(maxlen=_MAX_CANCELLED_TOKENS)

    @staticmethod
    def _launch_picker(initial, output, title, *, select_file=False):
        executable = Path(sys.executable)
        startup = None

        if os.name == 'nt':
            gui_python = Path(sys.base_prefix) / 'pythonw.exe'
            if gui_python.is_file():
                executable = gui_python

            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            # Show the dialog even when Flask runs with a hidden console.
            startup.wShowWindow = _SW_SHOWNORMAL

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
            startupinfo=startup,
        )

    def start(self, initial, token: str, purpose: str = 'parent') -> str:
        with self.lock:
            if token in self.cancelled:
                msg = 'The desktop folder picker has closed.'
                raise ProjectError(msg, 410)

            if token in self.jobs or token in self.files:
                return token

            if any(job.process.poll() is None for job in self.jobs.values()):
                msg = 'A picker is already open on the capture host.'
                raise ProjectError(msg, 409)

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

            timer = threading.Timer(
                _PICKER_TIMEOUT_SECONDS,
                self.cancel,
                args=(token,),
            )
            timer.daemon = True
            self.jobs[token] = _PickerJob(
                process=process,
                output=output,
                timer=timer,
                purpose=purpose,
            )
            timer.start()

            return token

    def result(self, token: str) -> dict:
        with self.lock:
            if token in self.files:
                selection = self.files[token]
                return {
                    'pending': False,
                    'path': selection.path,
                    'purpose': 'adapter',
                }

            job = self.jobs.get(token)
            if job is None:
                raise ProjectError('The desktop picker has closed.', 410)

            code = job.process.poll()
            if code is None:
                return {'pending': True}

            del self.jobs[token]

            try:
                with job.output:
                    if code:
                        msg = 'The desktop picker exited without a result.'
                        raise OSError(msg)

                    job.output.seek(0)
                    selected = json.load(job.output)

                if job.purpose == 'adapter' and selected:
                    self.files[token] = _SelectedFile(selected, job.timer)

                return {
                    'pending': False,
                    'path': selected,
                    'purpose': job.purpose,
                }
            finally:
                if token not in self.files:
                    job.timer.cancel()

    def selected_file(self, token: str) -> str:
        with self.lock:
            selection = (
                self.files.get(token) if isinstance(token, str) else None
            )
            if selection is None:
                raise ProjectError('Choose an adapter file with Browse.', 410)

            return selection.path

    def cancel(self, token: str) -> None:
        with self.lock:
            self.cancelled.append(token)
            selection = self.files.pop(token, None)
            if selection is not None:
                selection.timer.cancel()

            job = self.jobs.pop(token, None)
            if job is None:
                return

            job.timer.cancel()
            with job.output:
                if job.process.poll() is None:
                    job.process.kill()
                    
                job.process.wait()
