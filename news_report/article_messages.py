"""Find candidates whose main takeaway repeats an article already kept."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
import json
import re
from datetime import date
from pathlib import Path

from .cache import NewsCache
from .content_similarity import compact, different_context, distinct_companies, features
from .figures import exchange_match
from .local_ai import LocalAI
from .local_embeddings import load_local_model
from .models import Article, Settings
from .news import Cancelled, check_cancel


BATCH_SIZE = 4
MESSAGE_THRESHOLD = .78
MESSAGE_FIELDS = ('message', 'target', 'development', 'actor', 'direction', 'kind', 'period')
DIRECTIONS = ('increase', 'decrease', 'mixed', 'unchanged', 'other')
PROMPT = '''기사마다 독자가 한 줄로 기억할 핵심 결론을 뽑는다. 기사 본문에 근거하고 제목과 첫 문단의 중심 사안에 집중한다.
message: 핵심 결론 한 문장. 발표 기관명과 세부 전망 수치를 빼고 무엇이 왜 바뀌는지 쓴다.
target: 국내 반도체 수출, 미국 기준금리처럼 실제 변화 대상과 지표를 나타내는 짧은 명사구.
development: 그 대상의 변화 또는 결정. 중요하다면 원인도 포함한다.
actor: 개별 기업의 수주·납품·투자·기술 개발 자체가 중심일 때만 당사 기업명. 시장 전망, 경제 동향, 기업을 배경으로만 다루는 기사는 빈 문자열.
direction: 주요 대상의 방향을 increase, decrease, mixed, unchanged, other 중 하나로 답한다.
kind: 전망이나 예측은 forecast, 이미 집계한 실적은 result, 개별 계약·투자·발표는 event, 나머지는 other.
period: 핵심 지표의 대상 연도나 분기만 원문 표현 그대로 작성. 발행일은 제외하고 불명확하면 빈 문자열.
다른 기관의 비슷한 전망은 같은 표현으로 쓴다. 시장 동향과 개별 기업의 실제 계약·투자·기술 변화는 구체적으로 구분한다.
'''


@dataclass(frozen=True)
class ArticleMessage:
    message: str
    target: str
    development: str
    actor: str
    direction: str
    kind: str = 'other'
    period: str = ''

    def vector_text(self) -> str:
        return f'{self.message}\n{self.target} {self.development}'


def conflicts(left: ArticleMessage, right: ArticleMessage) -> bool:
    if {left.kind, right.kind} == {'forecast', 'result'}:
        return True
    if different_context(left.period, right.period):
        return True
    if not (left.period and right.period) and different_context(left.message, right.message):
        return True
    if {left.direction, right.direction} == {'increase', 'decrease'}:
        return True
    actors = [compact(item.actor) for item in (left, right)]
    if left.kind == right.kind == 'forecast' and not any(
            actor and actor in compact(item.target) for actor, item in zip(actors, (left, right))):
        return False
    if all(actors) and actors[0] not in actors[1] and actors[1] not in actors[0]:
        return True
    return False


def quality(article: Article):
    lead = (article.title + ' ' + article.body[:500]).lower()
    focus = len(set(re.findall(r'반도체|hbm|웨이퍼|파운드리|메모리|장비|세정|d램|낸드', lead)))
    content = features(article.body[:5000])
    score = (30 * min(1, focus / 3) + 25 * min(1, len(article.body) / 1800)
             + 10 * bool(article.source) + 10 * bool(article.author or content.reports)
             + 15 * min(1, len(content.facts) / 4))
    return score + 5 * date.fromisoformat(article.published).toordinal(), article.url


def rank_relevance(articles, enabled, log):
    """Rank within a field using similarity to the industry focus of the report."""
    if not enabled or len(articles) < 2:
        return articles
    topics = {'공정 기술': '반도체 공정 미세화, 수율 개선, 첨단 패키징 기술 개발',
              '장비 제조사': '반도체 제조 장비 업체의 공정 기술 개발과 수주, 공급 및 생산 투자',
              '반도체 시장': '반도체 시장 수요 공급과 가격, 생산, 설비 투자 및 기술 동향'}
    try:
        model = load_local_model()
        def relevance(article):
            subject = replace(article, title='', body=topics[article.category])
            text = article.title + '\n' + (article.takeaway or article.body[:250])
            return model.score(subject, replace(article, title='', body=text))
        return sorted(articles, key=relevance, reverse=True)
    except Exception:
        log('관련도 순위를 계산할 수 없어 기본 순서로 표시합니다.')
        return articles


def export_outlook(article):
    # An economy-wide forecast can still be primarily about chip exports.
    title = compact(article.title)
    return ('수출' in title + compact(article.body[:220]) and '반도체' in title and '전망' in title + article.body[:350]
            and bool(re.search(r'내년|20\d\d년', title)))


def lead_message(article):
    """Use an intact sentence from the lead. Never cache an excerpt as generated text."""
    text = re.sub(r'^\s*\[[^\]\n]{1,55}기자\]\s*', '', article.body[:1200])
    parts = [s.strip() for s in re.split(r'(?<=[.!?])\s+|\n+', text)]
    sentences = [s for s in parts if 24 <= len(s) <= 170 and s.endswith(('.', '다', '!', '?'))
                 and not re.search(r'@|무단전재|저작권|사진\s*=', s)]
    title = features(article.title).terms
    return max(sentences[:4], key=lambda s: len(title & features(s).terms), default=article.title)


class MessageFilter:
    def __init__(self, settings: Settings, cancel, log, *, quick=False):
        self.quick = quick
        self.client = LocalAI(settings.local_model, settings.local_port, cancel, log)
        self.cancel = cancel
        self.log = log
        self.warning = ''
        self.cache = NewsCache(Path(settings.output_dir) / '.news_cache', log) if settings.output_dir else None
        self.excluded = []

    def _extract(self, articles: list[Article]) -> list[ArticleMessage | None]:
        keys = [str(i + 1) for i in range(len(articles))]
        fields = {name: {'type': 'string'} for name in MESSAGE_FIELDS}
        fields['direction']['enum'] = list(DIRECTIONS)
        fields['kind']['enum'] = ['forecast', 'result', 'event', 'other']
        record = {'type': 'object', 'properties': fields, 'required': list(MESSAGE_FIELDS),
                  'additionalProperties': False}
        schema = {'type': 'object', 'properties': dict.fromkeys(keys, record), 'required': keys,
                  'additionalProperties': False}
        sources = {key: {'title': article.title[:240], 'body': article.body[:1600]}
                   for key, article in zip(keys, articles)}
        values = self.client.generate(PROMPT + '\n공개 기사 JSON:\n' + json.dumps(sources, ensure_ascii=False),
                                      schema, 1400, temperature=0.0)
        result = []
        for key in keys:
            item = values.get(key)
            if (isinstance(item, dict) and all(isinstance(item.get(name), str) for name in MESSAGE_FIELDS)
                    and all(item[name].strip() for name in ('message', 'target', 'development'))
                    and item['direction'] in DIRECTIONS):
                result.append(ArticleMessage(**{name: item[name].strip() for name in MESSAGE_FIELDS}))
            else:
                result.append(None)
        return result

    def _warn(self, message):
        if not self.warning:
            self.warning = message
            self.log(message)

    def filter(self, candidates: list[Article], existing: Sequence[Article] = ()) -> list[Article]:
        articles = [*existing, *candidates]
        if not candidates:
            return candidates
        try:
            if not self.quick:
                self.client.validate()
            model = load_local_model()
        except Cancelled:
            raise
        except Exception as error:
            self._warn(f'핵심 메시지 비교를 사용할 수 없어 기본 중복 검사 결과를 표시합니다. ({error})')
            return candidates

        messages = [None] * len(articles)
        missing = []
        excerpts = set()
        keys = [NewsCache.key('message-v2', self.client.model, PROMPT, a.title, a.body) for a in articles]
        for i, key in enumerate(keys):
            cached = self.cache.get(key) if self.cache else None
            if isinstance(cached, dict) and all(isinstance(cached.get(k), str) for k in MESSAGE_FIELDS):
                messages[i] = ArticleMessage(**{k: cached[k] for k in MESSAGE_FIELDS})
            elif self.quick:
                a = articles[i]
                messages[i] = ArticleMessage(lead_message(a), a.title, '', '', 'other')
                excerpts.add(i)
            else:
                missing.append(i)
        if self.quick:
            self.log(f'핵심 문장 의미 비교 · 원문 발췌 {len(excerpts)}건, 기존 AI 분석 {len(articles)-len(excerpts)}건')
        for start in range(0, len(missing), BATCH_SIZE):
            check_cancel(self.cancel)
            indices = missing[start:start+BATCH_SIZE]
            self.log(f'핵심 메시지 분석 중 · {start+1}~{start+len(indices)}/{len(missing)}건')
            try:
                results = self._extract([articles[i] for i in indices])
                for i, message in zip(indices, results):
                    messages[i] = message
                    if message and self.cache:
                        self.cache.put(keys[i], asdict(message), 3 * 86400)
            except ValueError:
                continue
            except RuntimeError:
                break
        if None in messages:
            self._warn('일부 기사의 핵심 메시지를 읽지 못해 해당 기사에는 기본 중복 검사만 적용했습니다.')

        texts = [replace(article, title='', body=message.vector_text()) if message else None
                 for article, message in zip(articles, messages)]
        for i in range(len(existing), len(articles)):
            if messages[i]:
                articles[i] = replace(articles[i], takeaway=messages[i].message, topic=messages[i].target)
        accepted = list(range(len(existing)))
        excluded = []
        try:
            for index in sorted(range(len(existing), len(articles)), key=lambda i: quality(articles[i]), reverse=True):
                check_cancel(self.cancel)
                duplicate = None
                for other in accepted:
                    if not texts[index] or not texts[other] or conflicts(messages[index], messages[other]):
                        continue
                    left, right = articles[index], articles[other]
                    if different_context(left.title, right.title) or distinct_companies(left.title, right.title):
                        continue
                    if index in excerpts or other in excerpts or messages[index].kind == messages[other].kind == 'event':
                        amounts = [{v for v in features(article.title).facts if v.endswith((':원', ':달러'))}
                                   for article in (left, right)]
                        if (all(amounts) and amounts[0].isdisjoint(amounts[1])
                                and {v.split(':')[1] for v in amounts[0]} == {v.split(':')[1] for v in amounts[1]}):
                            continue
                    score = model.score(texts[index], texts[other])
                    if (score >= MESSAGE_THRESHOLD or
                            (score >= .60 and (messages[index].kind == messages[other].kind == 'forecast'
                                               or index in excerpts or other in excerpts)
                             and export_outlook(left) and export_outlook(right)) or
                            (score >= .65 and exchange_match(left.body[:4000], right.body[:4000]))):
                        duplicate = other
                        break
                if duplicate is None:
                    accepted.append(index)
                else:
                    excluded.append((index, duplicate))
        except Cancelled:
            raise
        except Exception:
            # Inference errors from an optional ONNX runtime must not block selection.
            self._warn('핵심 문장 유사도를 계산하지 못해 기본 중복 검사 결과를 표시합니다.')
            return candidates

        for index, duplicate in excluded:
            detail = f'{articles[index].title} → {articles[duplicate].title}'
            self.excluded.append(detail)
            self.log('핵심 메시지 중복 제외 · ' + detail)
        return [articles[index] for index in accepted[len(existing):]]
