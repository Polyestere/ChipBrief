"""App-managed, loopback-only Ollama for Windows installations and local builds."""
from __future__ import annotations
import atexit
from pathlib import Path
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time

from .models import DEFAULT_LOCAL_MODEL
from .news import check_cancel

_lock = threading.Lock()
_worker = None


def installed_backend():
    if getattr(sys, 'frozen', False) and sys.platform == 'win32':
        return Path(sys.executable).resolve().parent / 'ai'
    return None


def source_backend(model):
    """Only use the known CPU bundles prepared by this project's build scripts."""
    if sys.platform != 'win32' or getattr(sys, 'frozen', False) or model != DEFAULT_LOCAL_MODEL:
        return None
    root = Path(__file__).resolve().parents[1] / '.build'
    name, tag = model.split(':', 1)
    folder = root / 'release22' / 'ai'
    manifest = folder / 'models/manifests/registry.ollama.ai/library' / name / tag
    if ((folder / 'ollama.exe').is_file() and manifest.is_file()
            and (folder / 'models/blobs').is_dir()):
        return folder
    return None


class Backend:
    def __init__(self, folder, preferred):
        try:
            import win32job
            import win32process
        except ImportError as exc:
            raise RuntimeError('내장 Ollama 실행에 필요한 pywin32가 없습니다. 프로그램의 Python 환경을 확인하세요.') from exc

        exe = folder / 'ollama.exe'
        if not exe.is_file() or not (folder / 'models' / 'blobs').is_dir():
            raise RuntimeError('내장 AI 파일이 없습니다. 설치 파일을 다시 실행하세요.')
        self.preferred = preferred
        with socket.socket() as sock:
            try:
                sock.bind(('127.0.0.1', preferred))
            except OSError:
                sock.bind(('127.0.0.1', 0))
            self.port = sock.getsockname()[1]
        self.profile = tempfile.TemporaryDirectory(prefix='chipbrief-ai-', ignore_cleanup_errors=True)
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith('OLLAMA_')}
        env.update(USERPROFILE=self.profile.name, HOME=self.profile.name,
                   OLLAMA_HOST=f'127.0.0.1:{self.port}', OLLAMA_MODELS=str(folder / 'models'),
                   OLLAMA_NO_CLOUD='1', OLLAMA_NOPRUNE='1', OLLAMA_NUM_PARALLEL='1')
        # Windows closes this job and its children even if the GUI crashes.
        self.job = win32job.CreateJobObject(None, '')
        info = win32job.JobObjectExtendedLimitInformation
        limits = win32job.QueryInformationJobObject(self.job, info)
        limits['BasicLimitInformation']['LimitFlags'] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.job, info, limits)
        self.process, thread, _, _ = win32process.CreateProcess(
            str(exe), subprocess.list2cmdline([str(exe), 'serve']), None, None, False,
            win32process.CREATE_NO_WINDOW | win32process.CREATE_SUSPENDED,
            env, str(folder), win32process.STARTUPINFO())
        try:
            win32job.AssignProcessToJobObject(self.job, self.process)
            win32process.ResumeThread(thread)
        except Exception:
            import win32api
            win32api.TerminateProcess(self.process, 1)
            self.close()
            raise
        finally:
            thread.Close()

    def running(self):
        import win32event
        return win32event.WaitForSingleObject(self.process, 0) == win32event.WAIT_TIMEOUT

    def close(self):
        import win32event
        self.job.Close()
        win32event.WaitForSingleObject(self.process, 3000)
        self.process.Close()
        self.profile.cleanup()


@atexit.register
def shutdown():
    global _worker
    if _worker is not None:
        _worker.close()
        _worker = None


def ensure_backend(model, port, cancel, log, *, folder=None):
    global _worker
    if folder is None:
        folder = installed_backend()
    if not folder or model != DEFAULT_LOCAL_MODEL:
        return port
    with _lock:
        if _worker and (not _worker.running() or port not in (_worker.port, _worker.preferred)):
            shutdown()
        if not _worker:
            log('내장 로컬 AI를 시작합니다.')
            _worker = Backend(folder, port)
        deadline = time.monotonic() + 25
        while _worker.running() and time.monotonic() < deadline:
            check_cancel(cancel)
            try:
                with socket.create_connection(('127.0.0.1', _worker.port), timeout=.25):
                    return _worker.port
            except OSError:
                time.sleep(.1)
        shutdown()
        raise RuntimeError('내장 AI가 시작되지 않았습니다. PC 환경을 점검하세요.')
