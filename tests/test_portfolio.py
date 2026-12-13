"""End-to-end checks for the offline walkthrough and generated presentation."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from pptx import Presentation

from desktop.worker import Commands
from news_report.demo import sample_batch
from news_report.models import CATEGORIES
from news_report.news import relevant
from news_report.service import open_job


class PortfolioTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)
        self.commands = Commands(self.output / 'config')
        self.stop = Event()

    def request(self, command, **params):
        params['settings'] = {'output_dir': str(self.output), 'summary_mode': 'local'}
        return self.commands.execute(command, params, lambda _: None, self.stop)

    def test_walkthrough_needs_no_network_or_local_ai(self):
        with patch('news_report.local_ai.open_loopback', side_effect=AssertionError), \
                patch('news_report.news.download', side_effect=AssertionError):
            batch = self.request('demo')
            self.assertEqual(len(batch['rows']), 10)
            report = self.request('generate', batch_id=batch['batch_id'], indices=[8, 0, 6])
        job = open_job(Path(report['path']))
        self.assertEqual(job.categories()[:3], list(CATEGORIES))
        self.assertTrue(all(a.mode == 'extract' for a in job.slots if a))
        self.assertEqual(self.commands.settings.summary_mode, 'local')
        with ZipFile(report['report']) as archive:
            self.assertFalse(any(p.startswith(('ppt/media/', 'ppt/notesSlides/')) for p in archive.namelist()))
        ppt = Presentation(report['report'])
        self.assertEqual(len(ppt.slides), 10)
        self.assertTrue(all(len(ppt.slides[i].shapes) == 0 for i in range(5, 10)))
        for i, article in enumerate(job.slots[:3], 2):
            fields = {s.name: s.text for s in ppt.slides[i].shapes if s.has_text_frame}
            self.assertEqual(fields['headline'], article.title)
            self.assertEqual(fields['link'], '시연용 가상 기사')

    def test_new_search_invalidates_previous_selection(self):
        stale = self.request('demo')
        self.request('demo')
        with self.assertRaisesRegex(ValueError, '후보 목록'):
            self.request('generate', batch_id=stale['batch_id'], indices=[0])
        self.assertFalse(list(self.output.glob('*.pptx')))

    def test_process_topic_requires_semiconductor_context(self):
        example = sample_batch().articles[0]
        example.title = '반도체 식각 공정 개선'
        self.assertTrue(relevant(example, expanded=True))
        example.title, example.body = '식품 공정 개선', '수율 개선을 위한 실험 결과다.'
        self.assertFalse(relevant(example, expanded=True))
