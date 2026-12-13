"""Local same-event detection for rewritten news, without additional AI calls."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from .figures import numeric_facts, exchange_match
from functools import lru_cache
from html import unescape
from math import log1p, sqrt
import re
import unicodedata

from .models import Article

# Category words and journalistic filler are weak evidence of a shared event.
STOP_WORDS = frozenset('''반도체 시장 산업 기업 국내 해외 한국 세계 글로벌 올해 내년 지난해 지난 이번 이날
기사 기자 뉴스 검증용 관련 대한 위해 통해 따르면 밝혔다 설명했다 말했다 전했다 분석했다 전망했다
것이다 것으로 있는 있다 한다 했다 됐다 된다 그리고 하지만 또한 특히 다만 반면 따라 보고서
전망 분석 발표 발간 공개 성장 확대 투자 기술 개발 수출 경제 그룹 분야 회사 업체 내용 자료
계획 예정 것으로 대한 위해 위한 등의 이를 이번에도 앞으로 지속 계속 최근 새로운 신규 주요
증가 감소 수준 경우 영향 가운데 한편 가능성 필요 밝혔다고 전망됐다 예상했다 예상됐다 때문
'''.split())
ALIASES = {
    '딜로이트': ('딜로이트', 'deloitte'),
    '한국은행': ('한국은행', '한은'),
    '한국개발연구원': ('한국개발연구원', 'kdi'),
    '국제통화기금': ('국제통화기금', 'imf'),
    '삼성전자': ('삼성전자', 'samsungelectronics'),
    'sk하이닉스': ('sk하이닉스', 'skhynix'),
}
PARTICLES = re.compile(r'(?:에서는|으로는|이라고|이라는|에서|으로|에게|까지|부터|보다|처럼|이며|라고|이라며|에도|에는|은|는|이|가|을|를|의|에|와|과|도)$')


@lru_cache(maxsize=768)
def compact(text: str) -> str:
    return re.sub(r'[^가-힣a-z0-9]', '', unicodedata.normalize('NFKC', unescape(text)).casefold())


def _term(raw: str) -> str:
    term = raw.casefold()
    for _ in range(2):
        shortened = PARTICLES.sub('', term)
        if len(shortened) < 2 or shortened == term:
            break
        term = shortened
    return term


def _report_titles(text: str) -> frozenset[str]:
    titles = set()
    for match in re.finditer(r'''["“'‘]([^"”'’\n]{8,140})["”'’]''', text):
        value = match.group(1)
        context = text[max(0, match.start()-90):match.end()+90]
        cited = re.match(r'\s*(?:보고서|보고자료|연구자료|백서|에\s*따르면)', text[match.end():])
        if cited or (re.search(r'보고서|보고자료|조사결과|연구결과|백서', context)
                     and re.search(r'전망|동향|조사|전략|계획|결과|보고|백서', value)):
            title = re.sub(r'^bok이슈노트', '', compact(value))
            if len(title) >= 10:
                titles.add(title)
    return frozenset(titles)


@dataclass(frozen=True)
class ContentFeatures:
    terms: frozenset[str]
    grams: Counter
    entities: frozenset[str]
    reports: frozenset[str]
    facts: frozenset[str]


@lru_cache(maxsize=512)
def features(text: str) -> ContentFeatures:
    text = unicodedata.normalize('NFKC', unescape(text)).casefold()
    # Standalone timestamps/bylines and site controls aren't event evidence.
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    lines = [line for line in lines if not re.match(r'^(?:입력|수정|등록|공유|댓글|copyright|무단전재)', line)
             and not (len(line) < 45 and re.search(r'기자\s*$', line))]
    text = '\n'.join(lines)
    terms = {_term(raw) for raw in re.findall(r'[가-힣a-z][가-힣a-z0-9]{1,}', text)}
    terms = {term for term in terms if len(term) >= 2 and term not in STOP_WORDS}
    grams = Counter(gram for term in terms for gram in (term[i:i+3] for i in range(len(term)-2))
                    if not gram.isdigit() and gram not in STOP_WORDS)
    full = compact(text)
    entities = {canonical for canonical, names in ALIASES.items() if any(compact(name) in full for name in names)}
    # Also support names outside the alias list through institution/company forms.
    for term in terms:
        if len(term) >= 4 and re.search(r'(?:연구원|연구소|은행|증권|협회|위원회|공사|테크|전자|그룹)$', term):
            canonical = next((name for name, forms in ALIASES.items() if any(compact(form) in term for form in forms)), term)
            entities.add(canonical)
    return ContentFeatures(frozenset(terms), grams, frozenset(entities), _report_titles(text), numeric_facts(text))


@lru_cache(maxsize=192)
def _weights(body):
    return {key: log1p(value) for key, value in features(body).grams.items()}


def content_evidence(a: Article, b: Article) -> dict:
    """Scores are explainable lexical evidence, not an embedding/LLM verdict."""
    left, right = features(a.body[:12000]), features(b.body[:12000])
    shared_terms = left.terms & right.terms
    coverage = len(shared_terms) / min(len(left.terms), len(right.terms)) if left.terms and right.terms else 0.0
    union = left.terms | right.terms
    jaccard = len(shared_terms) / len(union) if union else 0.0
    weights_a, weights_b = _weights(a.body[:12000]), _weights(b.body[:12000])
    denominator = sqrt(sum(v*v for v in weights_a.values()) * sum(v*v for v in weights_b.values()))
    cosine = sum(value * weights_b.get(key, 0) for key, value in weights_a.items()) / denominator if denominator else 0.0
    common = left.facts & right.facts
    converted = bool(left.facts and right.facts and exchange_match(a.body[:12000], b.body[:12000]))
    return {'term_coverage': coverage, 'term_jaccard': jaccard, 'char_cosine': cosine,
            'shared_entities': left.entities & right.entities,
            'shared_reports': left.reports & right.reports,
            'shared_facts': common, 'converted': converted,
            'facts_conflict': bool(left.facts and right.facts and not common and not converted),
            'shared_term_count': len(shared_terms)}


def different_context(left: str, right: str) -> bool:
    """Protect opposite outcomes and distinct time horizons before fuzzy matching."""
    for pattern in (r'20\d{2}년|올해|내년|지난해', r'[1-4]분기'):
        a, b = set(re.findall(pattern, left)), set(re.findall(pattern, right))
        if len(a) == len(b) == 1 and a != b and next(iter(a))[0].isdigit() == next(iter(b))[0].isdigit():
            return True
    for positive, negative in ((r'증가|확대|상승|인상|증설', r'감소|축소|하락|인하|철회'),
                               (r'전망|예상|예측', r'실적 발표|실적 공시|확정|집계됐다')):
        def polarity(text):
            return int(bool(re.search(positive, text))) - int(bool(re.search(negative, text)))
        if polarity(left) * polarity(right) < 0:
            return True
    return False


def distinct_companies(left: str, right: str) -> bool:
    def names(title):
        text = compact(title)
        return {key for key, forms in ALIASES.items()
                if key in ('삼성전자', 'sk하이닉스') and any(compact(v) in text for v in forms)}
    a, b = names(left), names(right)
    return bool(a and b and a.isdisjoint(b))


def shared_event_details(a: Article, b: Article, proof: dict) -> bool:
    """Look for matching event details in the lead, not common background alone."""
    if proof['facts_conflict'] or proof['shared_term_count'] < 16 or proof['term_coverage'] < .25:
        return False
    headlines = [features(x.title) for x in (a, b)]
    for unit in (':원', ':달러'):
        amounts = [{f for f in h.facts if f.endswith(unit)} for h in headlines]
        if all(amounts) and amounts[0].isdisjoint(amounts[1]):
            return False
    shared_title = headlines[0].terms & headlines[1].terms
    left, right = features(a.body[:650]), features(b.body[:650])
    specific = {word for word in left.terms & right.terms if len(word) >= 4}
    if len(specific) < 3:
        return False
    facts = proof['shared_facts']
    amounts = {f for f in facts if f.endswith((':원', ':달러'))}
    rates = {f for f in facts if f.endswith((':%', ':%p'))}
    if amounts and (len(shared_title) >= 2 or len(amounts) >= 2 and len(specific) >= 5):
        return True
    if (len(rates) >= 2 and left.entities & right.entities and
            (shared_title or len(rates) >= 4) and proof['shared_term_count'] >= 25):
        return True
    return (len(shared_title) >= 2 and proof['term_coverage'] >= .55
            and proof['char_cosine'] >= .40 and len(specific) >= 4)


def same_event(a: Article, b: Article) -> bool:
    if min(len(compact(a.body)), len(compact(b.body))) < 120:
        return False
    proof = content_evidence(a, b)
    if distinct_reports(a, b):
        return False
    if proof['shared_reports'] and proof['shared_entities'] and proof['shared_term_count'] >= 4:
        return True
    if proof['shared_term_count'] < 8:
        return False
    if shared_event_details(a, b, proof):
        return True
    if (proof['shared_entities'] and len(proof['shared_facts']) >= 2
            and proof['term_coverage'] >= .40 and proof['char_cosine'] >= .48):
        return True
    return bool(not proof['facts_conflict'] and proof['term_coverage'] >= .72
                and proof['term_jaccard'] >= .50 and proof['char_cosine'] >= .72)


def distinct_reports(a: Article, b: Article) -> bool:
    left = features(a.body[:12000]).reports
    right = features(b.body[:12000]).reports
    return bool(left and right and left.isdisjoint(right))


def semantic_candidate(a: Article, b: Article) -> bool:
    """Require some event evidence even when an embedding match is strong."""
    if min(len(compact(a.body)), len(compact(b.body))) < 120 or distinct_reports(a, b):
        return False
    proof = content_evidence(a, b)
    if proof['facts_conflict'] or not proof['shared_entities'] or proof['shared_term_count'] < 5:
        return False
    # A shared amount or multiple rates can corroborate an event. One common
    # percentage or a product count is too weak on its own.
    facts = proof['shared_facts']
    return proof['converted'] or any(fact.endswith((':원', ':달러')) for fact in facts) or sum(fact.endswith(':%') for fact in facts) >= 2
