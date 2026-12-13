"""Run two real fast searches against a temporary profile. Print counts, not news text."""
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from time import perf_counter


def request(worker, number, method, settings):
    message = dict(id=number, method=method, params={'settings': settings})
    start = perf_counter()
    worker.stdin.write((json.dumps(message) + '\n').encode())
    worker.stdin.flush()
    for line in worker.stdout:
        reply = json.loads(line)
        if reply['id'] != number:
            raise RuntimeError('Unexpected reply ID')
        if reply['type'] == 'progress':
            continue
        if reply['type'] != 'result':
            raise RuntimeError(reply['message'])
        return perf_counter() - start, reply['data']
    raise RuntimeError('Worker exited')


def main():
    with tempfile.TemporaryDirectory() as folder:
        config = dict(output_dir=folder, summary_mode='extract', deep_search=False, semantic_duplicates=True)
        with subprocess.Popen([sys.executable, '-X', 'utf8', '-u', '-m', 'desktop.worker'],
                              cwd=Path(__file__).resolve().parents[1],
                              env={**os.environ, 'LOCALAPPDATA': folder},
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as worker:
            request(worker, 1, 'hello', config)
            for i in (1, 2):
                elapsed, data = request(worker, i + 1, 'search', config)
                counts = Counter(row['category'] for row in data['rows'])
                print(f"검색 {i} · {elapsed:.2f}초 · 후보 {len(data['rows'])}건 · 중복 제외 {len(data['excluded'])}건")
                print(dict(counts))
                for warning in data['warnings']:
                    print(warning)


if __name__ == '__main__':
    main()
