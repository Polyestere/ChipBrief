"""Offline checks for the transport, cancellation, and reuse of the PPT service."""
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
import tempfile
from threading import Event, Thread
from news_report.local_embeddings import model_folder
import unittest
from unittest.mock import patch

from desktop.worker import Commands, ROOT, Session
from news_report.models import Article, Settings, execution_date
from news_report.news import check_cancel
from news_report.service import CandidateBatch, ReportService, open_job


class BridgeTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.folder = Path(work.name)
        self.commands = Commands(self.folder)

    def request(self, method, **params):
        return self.commands.execute(method, params, lambda _: None, Event())

    def test_transport_unicode_isolation_and_recoverable_errors(self):
        folder = self.folder / 'ChipBrief'
        folder.mkdir()
        original = folder / 'settings.json'
        Settings(output_dir='한글 경로', local_port=21434).save(original)
        before = original.read_bytes()
        with subprocess.Popen([sys.executable, '-X', 'utf8', '-u', '-m', 'desktop.worker'],
                              cwd=ROOT, env={**os.environ, 'LOCALAPPDATA': str(self.folder)},
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            def send(line):
                proc.stdin.write(line + b'\n')
                proc.stdin.flush()
                return json.loads(proc.stdout.readline())
            self.assertEqual(send(b'bad json')['type'], 'error')
            reply = send(b'{"id":1,"method":"hello"}')
            self.assertEqual(reply['data']['protocol'], 1)
            self.assertEqual(reply['data']['settings']['output_dir'], '한글 경로')
            self.assertEqual(reply['data']['settings']['summary_mode'], 'local')
            self.assertEqual(send(b'{"id":2,"method":"save","params":{"settings":{"local_port":0}}}')['type'], 'error')
            self.assertEqual(send(b'{"id":3,"method":"save","params":{"settings":{"local_port":12345}}}')['id'], 3)
            proc.stdin.close()
            self.assertEqual(proc.wait(timeout=8), 0)
        self.assertEqual(original.read_bytes(), before)
        self.assertEqual(Settings.load(folder / 'settings-wpf.json').local_port, 12345)

    def test_progress_cancel_and_no_overlapping_writes(self):
        messages = Queue()
        def slow(method, params, log, cancel):
            log('진행 중')
            cancel.wait(timeout=4)
            check_cancel(cancel)
        with patch.object(self.commands, 'execute', side_effect=slow):
            session = Session(self.commands, messages.put)
            session.receive(dict(id=1, method='search'))
            self.assertEqual(messages.get(timeout=2)['message'], '진행 중')
            session.receive(dict(id=2, method='save'))
            self.assertEqual(messages.get(timeout=2)['type'], 'error')
            session.receive(dict(id=1, method='cancel'))
            self.assertEqual(messages.get(timeout=2)['type'], 'cancelled')
            session.stop()
        session.receive(dict(id=3, method='hello'))
        self.assertEqual(messages.get(timeout=3)['type'], 'result')

    @unittest.skipUnless((model_folder() / 'model.onnx').is_file(), 'Local embedding model required')
    def test_first_inference_completes_with_idle_input_pipe(self):
        # No second request or EOF may be needed to release the native import.
        program = """
from desktop.worker import Commands, main
from news_report.local_embeddings import load_local_model
from time import sleep
def probe(self, method, params, log, cancel):
    sleep(.15)
    return {'rows': len(load_local_model().encode_batch(['반도체 공정 장비']))}
Commands.execute = probe
main()
"""
        with subprocess.Popen([sys.executable, '-X', 'utf8', '-u', '-c', program],
                              cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            replies = Queue()
            reader = Thread(target=lambda: replies.put(proc.stdout.readline()), daemon=True)
            reader.start()
            try:
                proc.stdin.write(b'{"id":1,"method":"probe"}\n')
                proc.stdin.flush()
                frame = json.loads(replies.get(timeout=12))
                self.assertEqual(frame, dict(id=1, type='result', data=dict(rows=1)))
            finally:
                proc.stdin.close()
                proc.wait(timeout=8)
                reader.join(timeout=1)

    def test_restore_after_disconnect_requires_unchanged_job_and_fresh_id(self):
        from news_report.models import Job
        settings = Settings(output_dir=str(self.folder))
        path = self.folder / '기존 작업.job.json'
        Job(execution_date().isoformat(), settings, [None]*8, report_path='report.pptx').save(path)
        first = self.request('open', path=str(path))
        before = path.read_bytes()
        self.commands = Commands(self.folder)
        restored = self.request('restore', path=str(path), digest=first['digest'])
        self.assertNotEqual(first['job_id'], restored['job_id'])
        self.assertEqual(self.commands.job_id, restored['job_id'])
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(list(self.folder.glob('*.pptx')))
        with self.assertRaisesRegex(ValueError, '현재 보고서'):
            self.request('confirm', job_id=first['job_id'], index=0)
        path.write_bytes(before + b'\n')
        self.commands = Commands(self.folder)
        with self.assertRaisesRegex(ValueError, '바뀌었습니다'):
            self.request('restore', path=str(path), digest=first['digest'])
        self.assertIsNone(self.commands.job)

    def test_partial_selection_ppt_reopen_and_version_guard(self):
        s = dict(output_dir=str(self.folder), summary_mode='extract')
        day = execution_date()
        batch = CandidateBatch(day, tuple(Article(f'후보 {i}',f'https://example.org/{i}',
            '반도체 시장',day.isoformat(),body='테스트 본문입니다. ' * 60) for i in range(10)))
        with patch.object(ReportService, 'search_candidates', return_value=batch):
            found = self.request('search',settings=s)
        self.assertEqual(len(found['rows']),10)
        with self.assertRaises(ValueError):
            self.request('generate',settings=s, batch_id='old',indices=[1])
        report = self.request('generate',settings=s,batch_id=found['batch_id'],indices=[5,1])
        self.assertTrue(Path(report['report']).is_file())
        self.assertEqual([a.title for a in open_job(Path(report['path'])).slots if a], ['후보 5','후보 1'])
        reopened = self.request('open',path=report['path'])
        values=dict(summary='가'*300, implication='나'*200, key_point='검토 후 저장')
        with self.assertRaises(ValueError):
            self.request('edit',job_id=report['job_id'],index=0,values=values)
        changed=self.request('edit',job_id=reopened['job_id'],index=0,values=values)
        self.assertGreater(changed['version'],report['version'])
        self.assertEqual(changed['slots'][0]['key_point'], values['key_point'])
        self.assertTrue(Path(changed['report']).is_file())
        self.assertTrue(Path(report['report']).is_file())


if __name__ == '__main__':
    unittest.main()
