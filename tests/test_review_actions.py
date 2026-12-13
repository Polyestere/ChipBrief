from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from news_report.figures import review_unmatched_figures
from news_report.models import Article, Job, Settings
from news_report.review import check_edit, review_issues, review_summary, suggest_field
from news_report.service import ReportService, open_job


def sample():
    article = Article('가온장비 공급계약', 'https://example.com', '장비 제조사', '2026-12-13',
                      body='가온장비는 누리반도체와 478억8000만원 규모의 반도체 장비 공급계약을 체결했다.',
                      summary='요' * 300, implication='시' * 200,
                      key_point='가온장비, 누리반도체와 478 억 원 규모의 공급 계약을 체결했다.')
    return check_edit(article, Settings())


class ActionTests(unittest.TestCase):
    def test_compare_amount_and_revalidate_only_after_application(self):
        article = sample()
        issue, = review_issues(article, Settings())
        self.assertEqual(issue.action, '원문 금액 적용')
        self.assertIn('478억 8,000만 원', issue.suggestion)
        self.assertIn('478억8000만원', issue.evidence)
        self.assertNotIn('47800000000', issue.label)
        self.assertIn('478 억 원', article.key_point)
        article.key_point = issue.suggestion
        self.assertFalse(check_edit(article, Settings()).review_required)

    def test_ambiguous_money_has_no_proposal(self):
        article = sample()
        article.body += ' 가온장비는 다른 업체와 479억원 공급계약을 체결했다.'
        issue, = review_issues(article, Settings())
        self.assertEqual(issue.action, '원문 비교')
        self.assertFalse(issue.suggestion)

    def test_similar_amount_for_another_company_has_no_proposal(self):
        article = sample()
        article.body = '하나상사는 478억8000만원 규모의 공급 계약을 체결했다.'
        issue, = review_issues(article, Settings())
        self.assertEqual(issue.action, '원문 비교')
        self.assertFalse(issue.suggestion)

    def test_percentage_endpoint_is_not_the_change(self):
        article = sample()
        article.body = '삼성전자 점유율은 5.9%에서 5.4%로 하락했다.'
        article.key_point = '삼성전자 점유율 5.4% 하락'
        check_edit(article, Settings())
        issue, = review_issues(article, Settings())
        self.assertEqual(issue.status, '오류 의심')
        self.assertEqual(issue.action, '표현 수정')
        article.key_point = issue.suggestion
        self.assertIn('5.9%에서 5.4%로', article.key_point)
        self.assertFalse(review_unmatched_figures(article))

    def test_issue_order_length_and_space_settings(self):
        settings = Settings(include_spaces=False)
        article = sample()
        article.key_point = '계약 체결'
        article.summary = '2024년 ' + '가 ' * 235
        check_edit(article, settings)
        issues = review_issues(article, settings)
        self.assertEqual(issues[0].action, '날짜 재작성')
        self.assertIn('외 1건', review_summary(issues))
        self.assertEqual(issues[1].label, '기사 요약 30자 부족')
        article.summary = '가' * 300 + '. ' + '나' * 100 + '.'
        check_edit(article, settings)
        issue, = review_issues(article, settings)
        self.assertEqual(issue.action, '분량 축소')
        self.assertEqual(issue.suggestion, '가' * 300 + '.')

    def test_length_suggestion_preserves_input_and_excludes_new_numbers(self):
        article = sample()
        article.summary = '가' * 240 + '.'
        article.key_point = '공급 계약'
        check_edit(article, Settings())
        issue, = review_issues(article, Settings())
        client = Mock()
        client.generate.return_value = {'first': '2025년 ' + '가' * 49 + '.', 'second': '나' * 51 + '.'}
        suggestion = suggest_field(client, article, Settings(), issue)
        self.assertEqual(suggestion, article.summary + ' ' + '나' * 51 + '.')
        client.generate.assert_called_once()

    def test_approval_and_history_survive_reopen(self):
        with tempfile.TemporaryDirectory() as folder, patch('news_report.service.build_report', return_value=[]):
            settings = Settings(output_dir=folder)
            original = Job('2026-12-13', settings, [sample()] + [None] * 7)
            service = ReportService()
            _, path = service.confirm_review(original, 0)
            job = open_job(path)
            self.assertTrue(job.slots[0].reviewed_at)
            self.assertFalse(job.slots[0].review_required)
            self.assertEqual(job.slots[0].reviewed_reason, original.slots[0].review_reason)
            self.assertTrue(original.slots[0].review_required)
            values = dict(summary='요' * 300, implication='시' * 200, key_point='계약 19억 원')
            with self.assertRaises(ValueError):
                service.update_article(job, 0, values)
            draft, _ = service.update_article(job, 0, values, allow_review=True)
            self.assertTrue(draft.slots[0].review_required)
            self.assertFalse(draft.slots[0].reviewed_at)
            draft.slots[0].summary = ''
            with self.assertRaises(ValueError):
                service.confirm_review(draft, 0)
