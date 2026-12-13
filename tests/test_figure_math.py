import unittest

from news_report.figures import calculation_notes, review_unmatched_figures
from news_report.models import Article, Settings
from news_report.review import check_edit, review_issues


class FigureMathTests(unittest.TestCase):
    def verify(self, body, valid, invalid):
        article = Article('반도체 뉴스', '', '반도체 시장', '2026-12-13', body=body)
        for text in valid:
            with self.subTest(accepted=text):
                article.summary = text
                self.assertFalse(review_unmatched_figures(article))
        for text in invalid:
            with self.subTest(flagged=text):
                article.summary = text
                self.assertTrue(review_unmatched_figures(article))

    def test_exchange_requires_a_unique_source_rate_and_matching_context(self):
        source = '내년 반도체 수출 1조4000억 달러.'
        target = '내년 반도체 수출 약 1900조 원'
        self.verify(source + ' 달러당 1,350원 적용.', [target, '내년 반도체 수출 1890조 원'],
                    ['내년 반도체 수출 1900조 원', '내년 반도체 수출 약 2100조 원',
                     '올해 반도체 수출 약 1900조 원', '내년 총수출 약 1900조 원',
                     '내년 반도체 수출 1350원'])
        article = Article('반도체 뉴스', '', '반도체 시장', '2026-12-13',
                          body=source + ' 달러당 1,350원 적용.', summary=target)
        self.assertIn('1,890조 원 (약 1,900조 원)', dict(calculation_notes(article))['summary'])
        self.verify(source, [], [target, target + ' (달러당 1,350원 적용)'])
        self.verify(source + ' 달러당 1350원, 달러당 1400원.', [], [target])
        self.verify(source + ' 올해 원/달러 환율은 1350원으로 전망된다.', [], [target])
        self.verify(source + ' 다른 회사 매출 350달러(달러당 1350원 적용).', [], [target])
        self.verify('투자액은 1조4000억 원이다. 1달러=1400원.', ['투자액은 10억 달러다.'], [])
        self.verify('삼성전자 매출 10억 달러 (달러당 1400원).', ['삼성전자 매출 1조4000억원'],
                    ['하이닉스 매출 1조4000억원'])

    def test_money_rounding_requires_approximation_and_correct_precision(self):
        self.verify('매출은 478억8000만 원이다.', ['매출 약 479억 원', '매출 479억원 수준'],
                    ['매출 479억 원', '매출 약 478억 원', '매출 약 479.0억 원', '영업이익 약 479억 원'])
        self.verify('수출액 263조8622억원.', [], ['수출액 약 263억원', '수출액 약 263조원'])

    def test_review_explains_unverifiable_conversion_and_preserves_previous_status(self):
        article = Article('반도체 뉴스', '', '반도체 시장', '2026-12-13',
                          body='투자액 10억 달러.', summary='가'*300, implication='가'*200,
                          key_point='투자액 약 1조4000억 원.')
        settings = Settings()
        check_edit(article, settings)
        issue, = review_issues(article, settings)
        self.assertIn('환율 확인 불가', issue.label)
        self.assertEqual(issue.evidence, article.body)
        article.body += ' 달러당 1,400원 적용.'
        issue, = review_issues(article, settings)
        self.assertIn('기존 검토 기록', issue.label)
        self.assertTrue(article.review_required)
        self.assertFalse(check_edit(article, settings).review_required)
        article.body, article.key_point = '매출 20% 증가.', '매출 20% 감소.'
        check_edit(article, settings)
        issue, = review_issues(article, settings)
        self.assertEqual(issue.status, '오류 의심')
        self.assertIn('방향', issue.label)

    def test_percentage_points_and_growth_are_not_interchangeable(self):
        self.verify('점유율은 5.9%에서 5.4%로 하락했다.',
                    ['점유율 0.5%p 하락', '점유율은 0.5퍼센트포인트 감소했다.'],
                    ['점유율 0.5% 하락', '점유율 0.5%p 상승', '점유율 5.4% 하락'])
        self.verify('올해 매출은 120억 원에서 100억 원으로 감소했다.',
                    ['올해 매출 16.7% 감소', '올해 매출 20억원 감소'],
                    ['올해 매출 16.7% 증가', '내년 매출 16.7% 감소',
                     '올해 매출 16.7%p 감소', '올해 영업이익 20억원 감소'])
        self.verify('매출 100억원에서 200억원으로 증가했다.', ['매출 100억원 증가'],
                    ['매출 100억원 감소', '매출 200억원 증가'])
        self.verify('매출 0원에서 100만원으로 증가했다.', [], ['매출 100% 증가'])
        self.verify('매출 20% 증가.', [], ['매출 20% 감소'])

    def test_totals_are_not_arbitrary_subsets(self):
        self.verify('국비 150억 원과 도비 75억 원, 시비 75억 원이 투입된다.',
                    ['국비와 도비, 시비를 합쳐 총 300억원을 투입한다.'],
                    ['국비와 도비, 시비를 합쳐 총 225억원', '국비 300억원'])
        self.verify('삼성전자 매출 100억원과 하이닉스 매출 200억원.',
                    ['삼성전자와 하이닉스의 합산 매출 300억원'],
                    ['삼성전자 총 매출 300억원', '총 매출 300억원'])
        for source in ('매출 100억 원과 영업이익 200억 원.', '매출 100억원. 매출 200억원.',
                       '매출 100억원과 매출 200억달러.', '올해 매출 100억원, 내년 매출 200억원.'):
            self.verify(source, [], ['총 매출 300억원'])

    def test_comparison_baseline_and_year_span(self):
        self.verify('내년 반도체 수출이 올해보다 최대 25% 증가한다.',
                    ['내년 반도체 수출 25% 증가'], ['올해 반도체 수출 25% 증가'])
        self.verify('올해 수출은 지난해 대비 66.4% 증가했다.',
                    ['올해 수출 66.4% 증가'], ['지난해 수출 66.4% 증가'])
        self.verify('2026년부터 2030년까지 총 300억원 투입.',
                    ['2026년부터 5년간 300억원'], ['2026년부터 3년간 300억원'])

    def test_calculation_notes_and_manual_review(self):
        article = Article('반도체 뉴스', '', '반도체 시장', '2026-12-13',
                          body='매출이 100억원에서 120억원으로 늘었다. 점유율은 5.9%에서 5.4%로 하락했다.',
                          summary='가'*280 + '. 매출 20% 증가.', key_point='매출 20억원 증가',
                          implication='가'*185 + '. 점유율 0.5%p 하락.')
        self.assertFalse(check_edit(article, Settings()).review_required)
        notes = dict(calculation_notes(article))
        self.assertIn('÷ 100억원', notes['summary'])
        self.assertIn('20억원 증가', notes['key_point'])
        self.assertIn('5.9% → 5.4%', notes['implication'])
        article.key_point = '매출 20억원 감소'
        self.assertTrue(check_edit(article, Settings()).review_required)
        self.assertNotIn('key_point', dict(calculation_notes(article)))
