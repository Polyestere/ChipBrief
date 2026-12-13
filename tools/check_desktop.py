"""Install into a clean test directory, launch the real GUI, and uninstall."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import winreg
import socket
import sys
from queue import Queue
from threading import Thread

import win32api
import win32con
import win32gui
import win32process
from win32com.shell import shell, shellcon

TITLE = 'ChipBrief · 반도체 뉴스 분석'
KEY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\ChipBriefDesktop_is1'
DESKTOP = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0)) / (TITLE + '.exe')
MENU = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_PROGRAMS, None, 0)) / TITLE
QUIET = ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART']


def location():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY) as key:
            return Path(winreg.QueryValueEx(key, 'InstallLocation')[0])
    except FileNotFoundError:
        return None


def app_window(exe):
    found = []

    def visit(hwnd, _):
        if win32gui.GetWindowText(hwnd) != TITLE or not win32gui.IsWindowVisible(hwnd):
            return
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        process = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ, False, pid)
        try:
            if Path(win32process.GetModuleFileNameEx(process, 0)) == exe:
                found.append(hwnd)
        finally:
            process.Close()
    win32gui.EnumWindows(visit, None)
    return next(iter(found), None)


def check_worker(target, environment):
    """Smoke-test the installed engine via the same pipes as WPF."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from news_report.local_ai import LocalAI
    from news_report.models import DEFAULT_LOCAL_MODEL
    for relative in ('ChipBrief.dll', 'coreclr.dll', 'PresentationFramework.dll',
                     '_internal/local_model/model.onnx', '_internal/news_report/manual/index.html'):
        if not (target / relative).is_file():
            raise RuntimeError('Missing installed file: ' + relative)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    with subprocess.Popen([str(target / 'NewsWorker.exe')], cwd=target, env=environment,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          creationflags=subprocess.CREATE_NO_WINDOW) as proc:
        frames = Queue()
        def read():
            for line in proc.stdout:
                frames.put(json.loads(line))
            frames.put(None)
        reader = Thread(target=read, daemon=True)
        reader.start()
        try:
            for index, method in enumerate(('hello', 'connect', 'diagnose'), 1):
                request = dict(id=index, method=method, params=dict(settings={
                    'local_port': port, 'local_model': DEFAULT_LOCAL_MODEL, 'summary_mode': 'local'}))
                proc.stdin.write((json.dumps(request) + '\n').encode())
                proc.stdin.flush()
                while True:
                    frame = frames.get(timeout=45)
                    if not frame or frame['id'] != index or frame['type'] not in ('progress', 'result'):
                        raise RuntimeError(str(frame))
                    if frame['type'] == 'result':
                        break
            if DEFAULT_LOCAL_MODEL not in frame['data']['message']:
                raise RuntimeError(frame['data']['message'])
            client = LocalAI(DEFAULT_LOCAL_MODEL, port, None, print)
            client.validate(start_backend=False)
            result = client.generate('상태 값에 OK를 입력하세요.',
                                     {'type': 'object', 'properties': {'상태': {'type': 'string', 'enum': ['OK']}},
                                      'required': ['상태']}, 48)
            if result.get('상태') != 'OK':
                raise RuntimeError('Bundled model inference failed.')
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
            reader.join(3)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('setup', type=Path)
    setup = parser.parse_args().setup.resolve(strict=True)
    if location() or DESKTOP.exists() or MENU.exists():
        parser.error('Use an account with no previous 2.x installation or conflicting launcher.')
    work = Path(tempfile.mkdtemp(prefix='verify2-', dir=Path(__file__).resolve().parents[1] / '.build'))
    print('Test folder:', work, flush=True)
    target = work / '테스트 설치'
    report = target / '보존 확인.pptx'
    exe = target / 'ChipBrief.exe'
    environment = os.environ.copy()
    for key in ('LOCALAPPDATA', 'APPDATA', 'USERPROFILE'):
        path = work / key
        path.mkdir()
        environment[key] = str(path)
    environment['PATH'] = ''
    for key in ('PYTHONPATH', 'PYTHONHOME'):
        environment.pop(key, None)
    try:
        subprocess.run([str(setup), *QUIET, '/DIR=' + str(target), '/LOG=' + str(work / 'install.log')],
                       timeout=420, check=True)
        if location() != target or not exe.exists() or not DESKTOP.is_file() or len(list(MENU.glob('*.lnk'))) != 3:
            raise RuntimeError('Install, registry, or shortcuts check failed.')
        report.write_bytes(b'User document')
        print('Installed, desktop launcher and Start menu registered', flush=True)
        # A silent request without an explicit repair flag must not write a second copy.
        stamp = exe.stat().st_mtime_ns
        repeat = subprocess.run([str(setup), *QUIET, '/DIR=' + str(target),
                                 '/LOG=' + str(work / 'duplicate.log')], timeout=240)
        if (repeat.returncode != 1 or exe.stat().st_mtime_ns != stamp or location() != target
                or len(list(target.glob('unins*.exe'))) != 1):
            raise RuntimeError('Duplicate installation was not refused.')
        print('Same-version duplicate blocked', flush=True)
        check_worker(target, environment)
        print('Bundled engine, WPF runtime, guide, model files and Qwen inference OK', flush=True)
        launch = subprocess.Popen([str(DESKTOP)], cwd=work, env=environment)
        launch.wait(timeout=15)
        deadline = time.monotonic() + 35
        while not app_window(exe) and time.monotonic() < deadline:
            time.sleep(.3)
        if not app_window(exe):
            raise RuntimeError('Desktop launcher did not open the installed window.')
        time.sleep(4)
        if not app_window(exe):
            raise RuntimeError('Desktop window closed unexpectedly.')
        print('Desktop EXE opened installed application', flush=True)
    finally:
        if location() == target:
            window = app_window(exe)
            if window:
                win32gui.PostMessage(window, win32con.WM_CLOSE, 0, 0)
                deadline = time.monotonic() + 30
                while app_window(exe) and time.monotonic() < deadline:
                    time.sleep(.3)
                time.sleep(2)
            subprocess.run([str(target / 'unins000.exe'), *QUIET, '/LOG=' + str(work / 'uninstall.log')],
                           timeout=120, check=True)
            time.sleep(2)
    if location() or DESKTOP.exists() or MENU.exists() or not report.is_file() or list(target.iterdir()) != [report]:
        raise RuntimeError('Uninstall or report preservation failed.')
    report.unlink()
    target.rmdir()
    print('Uninstall and user report preservation OK', flush=True)


if __name__ == '__main__':
    main()
