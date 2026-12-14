from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from desktop.worker import slot_view
from news_report.drafts import clean_model_text, extend_field
from news_report.models import Article, Job, Settings
from news_report.review import confirmation_kind
from news_report.service import ReportService, open_job
from news_report.summary import Summarizer
from news_report.text_rules import length_issues, mark_review


def sample(**changes):
    item = Article('시험 기사', 'https://example.org/story', '반도체 시장', '2026-12-14',
                   body='설비 시험을 마쳤다. 검사 시간을 단축했다.', mode='local',
                   summary='가' * 210 + '.', key_point='검사 시간 단축', implication='나' * 180 + '.')
    return replace(item, **changes)


class DraftTests(unittest.TestCase):
    def test_keep_each_best_field_and_only_ask_for_missing_text(self):
        engine = Summarizer(Settings(summary_mode='local'))
        engine.local = Mock()
        engine.local.generate.side_effect = [
            dict(summary='가'*210+'. (211 자)', key_point='검사 시간 단축', implication='나'*145+'.'),
            dict(summary='다'*39+'.', implication='라'*42+'.', key_point='바꾸지 말 것'),
            dict(summary='다'*39+'.', implication='마'*19+'.'),
        ]
        item = engine.summarize(sample())
        self.assertEqual(item.summary, '가'*210+'. '+'다'*39+'.')
        self.assertEqual(item.implication, '나'*145+'. '+'라'*42+'.')
        self.assertEqual(item.key_point, '검사 시간 단축')
        calls = engine.local.generate.call_args_list
        self.assertIn('새 문장만', calls[1].args[0])
        self.assertEqual(calls[2].args[1]['required'], ['summary'])
        self.assertIn('분량', calls[2].args[0])
        self.assertTrue(item.review_required)

    def test_second_attempt_better_than_last_and_invalid_figure_rejected(self):
        engine = Summarizer(Settings(summary_mode='local'))
        engine.local = Mock()
        engine.local.generate.side_effect = [
            dict(summary='가'*210, key_point='핵심', implication='시'*200),
            dict(summary='가'*259),
            dict(summary='계약 금액은 9000억원이다. '+'다'*280),
        ]
        item = engine.summarize(sample())
        self.assertEqual(item.summary, '가'*259)

    def test_addition_checks_numbers_repetition_and_excluding_spaces(self):
        item = sample()
        result = extend_field(item, Settings(include_spaces=False), 'summary', item.summary,
                              [item.summary, '2031년 매출이 99억원이다.', '나 '*64+'끝.'])
        self.assertEqual(result, item.summary+' '+'나 '*64+'끝.')

    def test_extension_rejects_rewording_of_two_existing_numbers(self):
        item = sample(summary='성장률 전망은 4.1%다. 수출이 둔화되면 성장률이 0.14%p 하락한다.')
        item.body = item.summary
        repeated = '성장률 전망은 4.1%지만 수출 둔화로 0.14%p 낮아질 수 있다.'
        self.assertEqual(extend_field(item, Settings(), 'summary', item.summary, [repeated]), item.summary)

    def test_model_notes_removed_but_facts_and_source_survive(self):
        text = '성장률은 4.1%다. (267 자) 원문에서 비중이 24.3%로 확대된 점을 추가하여 분량을 보충한다.'
        self.assertEqual(clean_model_text(text), '성장률은 4.1%다.')
        self.assertEqual(clean_model_text('제3자 배정 소식이다. (공백 포함 305자)'), '제3자 배정 소식이다.')
        self.assertEqual(clean_model_text('원문에 따르면 확대가 어렵다는 점을 명시한다.'), '확대가 어렵다.')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'work.job.json'
            Job('2026-12-14', Settings(), [sample(summary=text, body=text), sample(mode='manual', summary=text)]+[None]*6).save(path)
            before = path.read_bytes()
            job = open_job(path)
            self.assertEqual(job.slots[0].summary, '성장률은 4.1%다.')
            self.assertTrue(job.slots[0].review_required)
            self.assertEqual(job.slots[0].body, text)
            self.assertEqual(job.slots[1].summary, text)
            self.assertEqual(before, path.read_bytes())

    def test_explicit_retry_does_not_replace_a_good_result_with_a_shorter_one(self):
        with tempfile.TemporaryDirectory() as directory, patch('news_report.service.build_report', return_value=[]):
            settings = Settings(output_dir=directory, summary_mode='local')
            job = Job('2026-12-14', settings, [sample(summary='기'*299+'.')]+[None]*7)
            with patch.object(Summarizer, 'validate'), patch.object(Summarizer, 'summarize', return_value=sample()):
                changed, _ = ReportService().retry_article(job, 0)
            self.assertEqual(changed.slots[0].summary, job.slots[0].summary)
            self.assertFalse(changed.slots[0].review_required)

    def test_approval_persists_until_changed_and_applies_to_edits(self):
        with tempfile.TemporaryDirectory() as directory, patch('news_report.service.build_report', return_value=[]):
            settings = Settings(output_dir=directory)
            item = mark_review(sample(implication='다'*149), settings)
            job = Job('2026-12-14', settings, [item]+[None]*7)
            service = ReportService()
            self.assertTrue(slot_view(0, item, settings)['short_approval'])
            self.assertFalse(slot_view(0, item, settings, True)['can_confirm'])
            _, path = service.confirm_review(job, 0)
            reopened = open_job(path)
            approved = reopened.slots[0]
            self.assertFalse(approved.review_required)
            self.assertFalse(length_issues(approved, settings))
            self.assertTrue(approved.reviewed_at)
            self.assertTrue(item.review_required)
            values = dict(summary='수정 후에도 짧은 문장입니다.', key_point='새 핵심', implication='시'*190)
            modified, _ = service.update_article(reopened, 0, values, allow_review=True)
            self.assertTrue(modified.slots[0].review_required)
            self.assertFalse(modified.slots[0].approved_length)
            _, saved = service.update_article(reopened, 0, values, approve_short=True)
            new = open_job(saved).slots[0]
            self.assertFalse(new.review_required)
            self.assertEqual(new.summary, values['summary'])
            self.assertNotEqual(new.approved_length, approved.approved_length)

    def test_short_approval_keeps_independent_checks(self):
        s = Settings()
        for changes in [dict(summary=''), dict(key_point='두\n줄'), dict(mode='extract'),
                        dict(implication='나'*251), dict(key_point='공급액은 9999억 원이다.')]:
            with self.subTest(changes=changes):
                a = mark_review(sample(**changes), s)
                self.assertFalse(confirmation_kind(a, s))
                with self.assertRaises(ValueError):
                    ReportService().confirm_review(Job('2026-12-14', s, [a]+[None]*7), 0)
