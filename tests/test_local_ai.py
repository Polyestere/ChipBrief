import json
import threading
import unittest
from io import BytesIO
from unittest.mock import Mock, patch
from urllib.error import URLError

from news_report.bundled_ai import source_backend
from news_report.local_ai import LocalAI, LocalConnectionError, open_loopback, source_headline_point
from news_report.diagnostics import _ollama
from news_report.models import Article, DEFAULT_LOCAL_MODEL, Job, Settings
from news_report.news import Cancelled
from news_report.service import ReportService
from news_report.summary import Summarizer


def stream_result(fields):
    return BytesIO(b'\n'.join(json.dumps(part).encode() for part in (
        {'message': {'content': json.dumps(fields)}, 'done': False},
        {'message': {'content': ''}, 'done': True, 'done_reason': 'stop'},
    )))


class LocalAITests(unittest.TestCase):
    def test_local_build_starts_on_refusal_and_checks_model_again(self):
        tags = BytesIO(json.dumps({'models': [{'name': DEFAULT_LOCAL_MODEL, 'size': 1}]}).encode())
        client = LocalAI(DEFAULT_LOCAL_MODEL, 21434, None, Mock())
        with patch('news_report.local_ai.ensure_backend', side_effect=[21434, 21435]) as start, \
                patch('news_report.local_ai.source_backend', return_value='bundle') as find, \
                patch('news_report.local_ai.open_loopback',
                      side_effect=[URLError(ConnectionRefusedError()), tags]) as transport:
            client.validate()
            client.validate()
        self.assertTrue(client.ready)
        find.assert_called_once_with(DEFAULT_LOCAL_MODEL)
        self.assertEqual(start.call_args.kwargs, {'folder': 'bundle'})
        self.assertEqual([c.args[0] for c in transport.call_args_list], [21434, 21435])

    def test_external_server_or_timeout_does_not_start_private_copy(self):
        with patch('news_report.local_ai.source_backend') as find, \
                patch('news_report.local_ai.open_loopback') as transport:
            transport.return_value = BytesIO(json.dumps({'models': [
                {'name': DEFAULT_LOCAL_MODEL, 'size': 1}]}).encode())
            LocalAI(DEFAULT_LOCAL_MODEL, 21434, None, Mock()).validate()
            transport.side_effect = URLError(TimeoutError())
            with self.assertRaises(LocalConnectionError):
                LocalAI(DEFAULT_LOCAL_MODEL, 21434, None, Mock()).validate()
            find.assert_not_called()
        self.assertIsNone(source_backend('qwen3.5:2b-q4_K_M'))

    def test_diagnostics_explains_dormant_backend_without_starting_it(self):
        with patch('news_report.local_ai.ensure_backend') as start, \
                patch('news_report.diagnostics.source_backend', return_value='bundle'), \
                patch('news_report.local_ai.open_loopback', side_effect=URLError(ConnectionRefusedError())):
            msg = _ollama(Settings(local_port=21434), None)
            self.assertIn('연결 확인', msg)
            self.assertIn('자동으로 시작', msg)
            start.assert_not_called()

    def test_local_generation_validates_model_and_revises_only_out_of_range_fields(self):
        settings = Settings(summary_mode='local', local_port=21434, output_dir='private-folder')
        original = Article('공개 장비 기사', 'https://example.com/news', '장비 제조사',
                           '2026-12-07', body='공개 기사 본문만 전달됩니다. ' * 60)
        tags = BytesIO(json.dumps({'models': [{'name': DEFAULT_LOCAL_MODEL, 'size': 3300000000}]}).encode())
        short = stream_result({'summary': '짧음', 'key_point': '핵심 문장', 'implication': '나' * 200})
        revised = stream_result({'summary': '가' * 300})
        with patch('news_report.local_ai.open_loopback', side_effect=[tags, short, revised]) as local:
            result = Summarizer(settings).summarize(original)
        self.assertFalse(result.review_required)
        self.assertEqual(result.mode, 'local')
        self.assertEqual(result.implication, '나' * 200)
        self.assertEqual(local.call_args_list[0].args, (21434, '/api/tags'))
        first = local.call_args_list[1].args[2]
        self.assertFalse(first['think'])
        self.assertEqual(first['format']['properties']['key_point']['maxLength'], 45)
        # Forced padding at the JSON grammar level can produce model writing notes.
        self.assertNotIn('minLength', first['format']['properties']['summary'])
        self.assertIn(original.body, first['messages'][1]['content'])
        self.assertNotIn(settings.output_dir, str(first))
        self.assertEqual(local.call_args.args[2]['format']['required'], ['summary'])

    def test_missing_server_and_missing_local_model_have_different_errors(self):
        settings = Settings(summary_mode='local')
        with patch('news_report.local_ai.open_loopback', side_effect=URLError('refused')):
            with self.assertRaisesRegex(RuntimeError, '포트 11434'):
                Summarizer(settings).validate()
        tags = BytesIO(json.dumps({'models': [{'name': DEFAULT_LOCAL_MODEL, 'size': 0}]}).encode())
        with patch('news_report.local_ai.open_loopback', return_value=tags):
            with self.assertRaisesRegex(RuntimeError, 'ollama pull'):
                Summarizer(settings).validate()

    def test_local_stream_respects_cancellation(self):
        cancellation = threading.Event()
        client = LocalAI(DEFAULT_LOCAL_MODEL, 11434, cancellation, lambda _: None)
        response = Mock()
        response.__enter__ = Mock(return_value=iter([b'{"done":false}\n']))
        response.__exit__ = Mock()

        def open_then_cancel(*_args, **_kwargs):
            cancellation.set()
            return response

        with patch('news_report.local_ai.open_loopback', side_effect=open_then_cancel):
            with self.assertRaises(Cancelled):
                client.generate('example article', {}, 1024, 1)

    def test_ollama_requests_are_sent_only_to_loopback(self):
        with patch('news_report.local_ai._opener.open') as transport:
            open_loopback(21434, '/api/chat', {'model': DEFAULT_LOCAL_MODEL}, timeout=6)
        self.assertEqual(transport.call_args.args[0].full_url, 'http://127.0.0.1:21434/api/chat')
        with self.assertRaises(ValueError):
            open_loopback(70000, '/api/chat', timeout=6)

    def test_grammar_cutoff_does_not_produce_an_incomplete_key_point(self):
        item = Article('공개 장비 계약 체결', 'https://example.com/news', '장비 제조사', '2026-12-07')
        self.assertEqual(source_headline_point(item, 45), item.title)
        item.title = '가' * 55
        self.assertEqual(source_headline_point(item, 45), '')

    def test_capped_point_gets_separate_rewrite_within_three_requests(self):
        original = Article('공개 공급계약 공시', 'https://example.com/article', '장비 제조사',
                           '2026-12-07', body='반도체 제조장비 공급 계약을 체결했다.')
        tags = BytesIO(json.dumps({'models': [{'name': DEFAULT_LOCAL_MODEL, 'size': 3300000000}]}).encode())
        first = stream_result({'summary': '가' * 300, 'key_point': '나' * 42 + '  을', 'implication': '다' * 200})
        point = stream_result({'key_point': '반도체 제조장비 공급 계약을 체결했다.'})
        with patch('news_report.local_ai.open_loopback', side_effect=[tags, first, point]) as local:
            result = Summarizer(Settings(summary_mode='local')).summarize(original)
        self.assertFalse(result.review_required)
        self.assertEqual(result.key_point, '반도체 제조장비 공급 계약을 체결했다.')
        self.assertEqual(local.call_args.args[2]['format']['required'], ['key_point'])
        self.assertNotIn(original.body, local.call_args.args[2]['messages'][1]['content'])

    def test_legacy_report_can_retry_an_edited_article_locally(self):
        article = Article('공개 장비 기사', 'https://example.com/news', '장비 제조사',
                          '2026-12-07', body='공개 기사 본문입니다.', summary='private-local-edit',
                          review_required=True, mode='manual')
        job = Job('2026-12-07', Settings(), [article] + [None] * 7)
        tags = BytesIO(json.dumps({'models': [{'name': DEFAULT_LOCAL_MODEL, 'size': 3300000000}]}).encode())
        generated = stream_result({'summary': '가' * 300, 'key_point': '핵심 문장', 'implication': '나' * 200})
        service = ReportService(local_model_override=DEFAULT_LOCAL_MODEL, local_port_override='21434')
        with patch('news_report.local_ai.open_loopback', side_effect=[tags, generated]) as local, \
             patch.object(service, 'publish', side_effect=lambda work: (work, None)):
            changed, _ = service.retry_article(job, 0)
        self.assertEqual(changed.slots[0].mode, 'local')
        self.assertEqual(changed.settings.local_port, 21434)
        self.assertEqual(job.slots[0].summary, 'private-local-edit')
        self.assertNotIn('private-local-edit', str(local.call_args.args[2]))

    def test_local_summary_with_new_currency_marks_review_even_if_lengths_pass(self):
        original = Article('공급계약 공시', 'https://example.com/news', '장비 제조사', '2026-12-07',
                           body='계약 금액은 425.4억원이고 매출 대비 21.68%다.')
        tags = BytesIO(json.dumps({'models': [{'name': DEFAULT_LOCAL_MODEL, 'size': 3300000000}]}).encode())
        wrong = stream_result({'summary': '가' * 290 + ' 계약금 995억 원',
                               'key_point': '공급계약, 매출 대비 21.68 %',
                               'implication': '나' * 200})
        with patch('news_report.local_ai.open_loopback', side_effect=[tags, wrong]):
            result = Summarizer(Settings(summary_mode='local')).summarize(original)
        self.assertTrue(result.review_required)
        self.assertIn('원문 대조', result.review_reason)
        self.assertIn('99500000000원', result.review_reason)
        self.assertNotIn('21.68%', result.review_reason)
