"""Local Windows prerequisites for report generation."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, wait
from importlib.util import find_spec
import os
import shutil
import subprocess

from .bundled_ai import source_backend
from .local_ai import LocalAI, LocalConnectionError
from .local_embeddings import model_folder
from .news import Cancelled, check_cancel


def _storage(settings):
    lines = []
    folder = Path(settings.output_dir).resolve()
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    try:
        free = shutil.disk_usage(folder).free / 1024**3
        lines.append(f'결과 드라이브 여유 공간 {free:.1f} GB' + (' · 공간 확보 권장' if free < 1 else ''))
    except OSError:
        lines.append('저장 폴더 접근 확인 필요')
    return '\n'.join(lines)


def _hardware():
    lines = []
    if os.name == 'nt':
        import ctypes
        # MEMORYSTATUSEX starts with two DWORDs followed by seven DWORDLONGs.
        memory = (ctypes.c_ulonglong * 8)()
        memory[0] = ctypes.sizeof(memory)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
            lines.append(f'메모리 {memory[1]/1024**3:.1f} GB · 사용 가능 {memory[2]/1024**3:.1f} GB')
        nvidia = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32' / 'nvidia-smi.exe'
        if nvidia.is_file():
            try:
                result = subprocess.run([str(nvidia), '--query-gpu=name,memory.total', '--format=csv,noheader'],
                                        capture_output=True, text=True, timeout=1, creationflags=subprocess.CREATE_NO_WINDOW)
                if result.returncode == 0:
                    lines.append('GPU · ' + result.stdout.strip())
            except (OSError, subprocess.TimeoutExpired):
                lines.append('GPU 정보 확인 불가')
    return '\n'.join(lines)


def _embeddings():
    folder = model_folder()
    installed = (all((folder / file).is_file() and (folder / file).stat().st_size
                     for file in ('model.onnx', 'tokenizer.json'))
                 and all(find_spec(name) for name in ('numpy', 'onnxruntime', 'tokenizers')))
    return '문장 의미 비교 모델 · ' + ('설치 파일 확인' if installed else '설치 확인 필요')


def _ollama(settings, cancel):
    try:
        client = LocalAI(settings.local_model, settings.local_port, cancel, lambda _: None)
        client.validate(timeout=1, start_backend=False)
        return f'Ollama · 포트 {client.port} · {settings.local_model} 설치 확인'
    except Cancelled:
        raise
    except RuntimeError as error:
        if isinstance(error, LocalConnectionError) and source_backend(settings.local_model):
            return (f'Ollama · 포트 {settings.local_port} 응답 없음 · 내장 모델 파일 확인. '
                    '‘연결 확인’을 누르면 연결을 다시 시도하고 서버가 꺼져 있으면 자동으로 시작합니다.')
        return f'{error} 로컬 AI의 ‘연결 확인’으로 다시 점검하세요.'


def check_environment(settings, cancel, log):
    check_cancel(cancel)
    log('저장 경로, 하드웨어, 모델 파일과 로컬 AI 연결 확인 중')
    # Slow network drives must not block the UI or the remaining checks.
    pool = ThreadPoolExecutor(max_workers=4)
    try:
        tasks = {pool.submit(_storage, settings): '저장 경로',
                 pool.submit(_hardware): '하드웨어',
                 pool.submit(_embeddings): '문장 의미 비교 모델',
                 pool.submit(_ollama, settings, cancel): '로컬 AI'}
        complete, _ = wait(tasks, timeout=1.5)
        check_cancel(cancel)
        lines = []
        for task, label in tasks.items():
            if task not in complete:
                lines.append(f'{label} · 응답 지연으로 확인하지 못했습니다.')
            elif task.exception():
                lines.append(f'{label} · 확인 실패 ({type(task.exception()).__name__})')
            elif task.result():
                lines.append(task.result())
        return '\n'.join(lines)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
