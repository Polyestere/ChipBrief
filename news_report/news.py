from __future__ import annotations

from datetime import date, datetime
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from functools import lru_cache
from http.client import HTTPException
from html import unescape
from itertools import chain, zip_longest
from pathlib import Path
import re
import threading
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit, parse_qsl
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

import trafilatura

from .models import Article, KST
from .cache import NewsCache
from .byline import normalize_byline
from .publishers import publisher_name
from .content_similarity import different_context, distinct_companies, same_event, semantic_candidate
from .local_embeddings import load_local_model
from .sections import SECTIONS, read_section
from .relevance import CHIPS, TOOLS, PROCESS, TopicMatcher
from lxml import etree

QUERIES = {
    '공정 기술': ['반도체 공정 미세화', '반도체 소재 개발', '칩 패키징 기술'],
    '반도체 시장': ['반도체 시장 전망', '반도체 수요 가격 HBM', '반도체 수출 투자 동향'],
    '장비 제조사': ['반도체 장비 개발 투자', '반도체 세정 장비 신기술', '반도체 장비 업체 수주'],
}
EXPANDED_QUERIES = {
    '공정 기술': ['반도체 수율', '반도체 EUV', '반도체 식각 증착', '하이브리드 본딩'],
    '반도체 시장': ['반도체 시장', '파운드리', '반도체 패키징', 'AI 반도체', '메모리 가격', '반도체 공급망'],
    '장비 제조사': ['반도체 장비', '반도체 장비 공급 계약', '반도체 장비 업체', '반도체 패키징 장비',
                 '반도체 공정 장비', '반도체 검사장비', '반도체 노광 장비', '웨이퍼 장비', '반도체 후공정 장비'],
}
MANUFACTURERS = ('세메스', '원익', '주성', '유진테크', '테스', '피에스케이', '한미반도체',
                 '디아이', '케이씨텍', '에이피티씨', '넥스틴', 'HPSP', 'ASML', '램리서치',
                 '램 리서치', '어플라이드', '도쿄일렉트론', '도쿄 일렉트론', 'SCREEN', '스크린',
                 '씨앤지하이테크', '디바이스이엔지', '엘오티베큠', '에스티아이', '제우스')
NON_NEWS_HOSTS = ('note.com', 'tistory.com', 'blog.naver.com', 'youtube.com',
                  'youtu.be', 'reddit.com', 'facebook.com', 'instagram.com')
NEWS_TIMEOUT_SECONDS = 30
PUBLISHER_FEEDS = {
    '연합뉴스 산업': 'https://www.yna.co.kr/rss/industry.xml',
    '디일렉': 'https://www.thelec.kr/rss/allArticle.xml',
    '전자신문': 'https://rss.etnews.com/Section902.xml',
    '매일경제 증권': 'https://www.mk.co.kr/rss/50200011/',
    '아이뉴스24 IT': 'https://www.inews24.com/rss/news_it.xml',
    '한국경제 경제': 'https://www.hankyung.com/feed/economy',
    '테크월드': 'https://www.epnc.co.kr/rss/allArticle.xml',
    '연합뉴스 경제': 'https://www.yna.co.kr/rss/economy.xml',
    '연합뉴스 마켓': 'https://www.yna.co.kr/rss/market.xml',
    '한국경제 IT': 'https://www.hankyung.com/feed/it',
    '매일경제 기업': 'https://www.mk.co.kr/rss/50100032/',
    '아이뉴스24 경제': 'https://www.inews24.com/rss/news_economy.xml',
    '뉴시스 경제': 'https://www.newsis.com/RSS/economy.xml',
    '서울파이낸스': 'https://www.seoulfn.com/rss/allArticle.xml',
    '파이낸셜뉴스 산업': 'https://www.fnnews.com/rss/r20/fn_realnews_industry.xml',
}
SEMANTIC_DUPLICATE_THRESHOLD = .77


class Cancelled(Exception):
    pass


def check_cancel(event: threading.Event | None):
    if event and event.is_set():
        raise Cancelled('작업을 취소했습니다.')


def is_timeout(error: BaseException) -> bool:
    reason = error
    for _ in range(5):
        if isinstance(reason, TimeoutError):
            return True
        if isinstance(reason, URLError):
            reason = reason.reason
        else:
            break
    return 'timed out' in str(reason).lower() or 'timeout' in str(reason).lower()


def download(url: str, *, limit=5_000_000, timeout=NEWS_TIMEOUT_SECONDS) -> tuple[bytes, str]:
    if urlsplit(url).scheme not in ('http', 'https'):
        raise ValueError('HTTP 또는 HTTPS 주소만 지원합니다.')
    request = Request(url, headers={'User-Agent': 'Mozilla/5.0 (compatible; ChipBrief/1.0)',
                                    'Accept-Language': 'ko-KR,ko;q=0.9,en;q=0.5'})
    with urlopen(request, timeout=timeout) as response:
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError('다운로드 크기 제한을 초과했습니다.')
        return data, response.geturl()


def canonical_url(url: str) -> str:
    parsed = urlsplit(url)
    # Bing RSS uses an apiclick wrapper; its url parameter is the original article.
    if parsed.hostname and (parsed.hostname == 'bing.com' or parsed.hostname.endswith('.bing.com')):
        url = parse_qs(parsed.query).get('url', [url])[0]
        parsed = urlsplit(url)
    query = urlencode([(k, v) for k, v in parse_qsl(parsed.query)
                       if not k.lower().startswith('utm_') and k.lower() not in ('fbclid', 'gclid')])
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip('/'), query, ''))


def similar(a: Article, b: Article) -> bool:
    left_url, right_url = article_url_key(a.url), article_url_key(b.url)
    if left_url and left_url == right_url:
        return True
    if different_context(a.title, b.title) or distinct_companies(a.title, b.title):
        return False
    left_title, right_title = clean_text(a.title), clean_text(b.title)
    if left_title and left_title == right_title:
        return True
    # Distinguish similarly worded reports with different numeric facts. Exact
    # URLs or copied article bodies can still identify an updated/syndicated item.
    numbers_a, numbers_b = set(re.findall(r'\d+(?:[.,]\d+)*', a.title)), set(re.findall(r'\d+(?:[.,]\d+)*', b.title))
    different_numbers = numbers_a and numbers_b and numbers_a != numbers_b
    if not different_numbers and min(len(left_title), len(right_title)) >= 10:
        if SequenceMatcher(None, left_title, right_title, autojunk=False).ratio() >= .73:
            return True
    left_body, right_body = clean_text(a.body[:4000]), clean_text(b.body[:4000])
    if min(len(left_body), len(right_body)) < 120:
        return False
    if left_body == right_body:
        return True
    # Avoid SequenceMatcher's automatic removal of frequent Korean characters;
    # compare character shingles for linear-time copy detection instead.
    grams_a = _shingles(left_body)
    grams_b = _shingles(right_body)
    shared = len(grams_a & grams_b)
    if shared and shared / min(len(grams_a), len(grams_b)) >= .88 and shared / len(grams_a | grams_b) >= .70:
        return True
    return same_event(a, b)


@lru_cache(maxsize=128)
def _shingles(body):
    return frozenset(body[i:i+12] for i in range(len(body)-11))


@lru_cache(maxsize=512)
def clean_text(value: str) -> str:
    value = unicodedata.normalize('NFKC', unescape(value)).casefold()
    return re.sub(r'[^가-힣a-z0-9]', '', value)


def article_url_key(url: str) -> str:
    """Comparison-only identity; do not rewrite publisher URLs used for fetches."""
    if not url.strip():
        return ''
    try:
        # Decode only explicit ampersand entities in URLs. General HTML unescape
        # also changes valid query names such as '&section' into an entity.
        url = re.sub(r'&(?:amp|#0*38|#x0*26);', '&', url.strip(), flags=re.IGNORECASE)
        parsed = urlsplit(canonical_url(url))
        port = parsed.port
    except ValueError:
        return ''
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        return ''
    hostname = parsed.hostname.lower()
    for prefix in ('www.', 'mobile.', 'm.'):
        if hostname.startswith(prefix):
            hostname = hostname[len(prefix):]
            break
    query = [(k, v) for k, v in parse_qsl(parsed.query)
             if k.lower() not in ('nclick', 'nclicks', 'cmpid', 'referrer', 'msclkid')]
    host = hostname if port in (None, 80, 443) else f'{hostname}:{port}'
    return urlunsplit(('', host, parsed.path.rstrip('/'), urlencode(sorted(query)), ''))


class DuplicateFilter:
    def __init__(self, enabled: bool, log):
        self.enabled = enabled
        self.log = log

    def __call__(self, candidate: Article, other: Article) -> bool:
        if similar(candidate, other):
            return True
        if (not self.enabled or different_context(candidate.title, other.title)
                or distinct_companies(candidate.title, other.title) or not semantic_candidate(candidate, other)):
            return False
        try:
            score = load_local_model().score(candidate, other)
        except Exception:
            # A missing or unusable optional runtime must not stop collection.
            self.enabled = False
            self.log('로컬 의미 비교를 사용할 수 없어 기본 중복 검사로 계속합니다.')
            return False
        if score >= SEMANTIC_DUPLICATE_THRESHOLD:
            self.log(f'의미가 비슷한 기사 제외: {candidate.title} (비교: {other.title})')
            return True
        return False


def exclude_duplicates(candidates: list[Article], existing: list[Article], duplicate=similar) -> list[Article]:
    """Exclude all current report articles and repeated candidates, preserving order."""
    result = []
    for candidate in candidates:
        if not any(duplicate(candidate, old) for old in existing + result):
            result.append(candidate)
    return result


def publisher_candidate(article: Article) -> bool:
    title = article.title.lower()
    if article.category == '공정 기술':
        return bool(PROCESS.search(title))
    if article.category == '장비 제조사':
        return '장비' in title or any(name.lower() in title for name in MANUFACTURERS)
    return bool(re.search('반도체|hbm|메모리|웨이퍼|파운드리|d램|dram|낸드|하이닉스|tsmc', title))


def news_host(url):
    host = (urlsplit(url).hostname or '').lower()
    return not any(host == blocked or host.endswith('.' + blocked) for blocked in NON_NEWS_HOSTS)


def equipment_focus(text):
    # Short names such as 테스 also occur in unrelated words like 테스트.
    text = re.sub(r'소재[·ㆍ, ]*부품[·ㆍ, ]*장비|(?:통신|냉각|공조|의료|방산)\s*장비', '', text)
    return bool(TOOLS.search(text) or re.search(r'(?<![가-힣])테스(?!트|라)', text)
                or any(name.lower() in text.lower() for name in MANUFACTURERS if name != '테스'))


def relevant(article: Article, *, expanded=False) -> bool:
    title = article.title.lower()
    lead = (title + ' ' + article.body[:600]).lower()
    text = (title + ' ' + article.body[:4000]).lower()
    if not news_host(article.url):
        return False
    if article.category == '공정 기술':
        return bool(CHIPS.search(text) and PROCESS.search(lead))
    if expanded and re.search(r'전셋값|전세가|아파트|분양가|임원\s*인사|승진|특징주|뉴욕증시|레버리지\s*ETF', title, re.I):
        return False
    semiconductor = any(word in text for word in ('반도체', 'semiconductor', 'hbm', '웨이퍼', 'd램', '파운드리', '낸드'))
    focus = title + ' ' + article.body[:300]
    if expanded:
        semiconductor = semiconductor or bool(CHIPS.search(focus))
    if article.category == '장비 제조사':
        if re.search(r'승진|임원\s*인사', title) and not re.search(r'수주|계약|공급', title):
            return False
        equipment = equipment_focus(title)
        if expanded:
            equipment = equipment or (equipment_focus(focus) and CHIPS.search(focus) is not None and
                                      bool(re.search(r'장비(?:사|업체|기업)|장비\s*(?:공급|개발|수주|시장)|'
                                                     r'제조장비|공정장비|이송|세정|증착|식각|노광|본딩|도금|검사|계측', focus)))
        development = any(word in lead for word in ('개발', '기술', '투자', '증설', '수주', '공급', '양산', '특허'))
        return semiconductor and equipment and development
    focused = publisher_candidate(article) or 'semiconductor' in title
    if expanded:
        focused = focused or bool(CHIPS.search(focus))
    trend = any(word in text for word in ('시장', '수요', '전망', '가격', '투자', '수출', '공급', '실적', '성장', '매출', '동향'))
    return semiconductor and focused and trend


def parse_feed(data: bytes, category: str, start: date, end: date, *, snippets=False) -> list[Article]:
    result = []
    root = ET.fromstring(data)
    for item in root.findall('.//item'):
        try:
            stamp = item.findtext('pubDate', '').strip()
            try:
                dt = parsedate_to_datetime(stamp)
            except (ValueError, TypeError):
                dt = datetime.fromisoformat(stamp)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=KST)
            day = dt.astimezone(KST).date()
        except (TypeError, ValueError, OverflowError):
            continue
        if not start <= day <= end:
            continue
        title, link = unescape(item.findtext('title', '')).strip(), item.findtext('link', '').strip()
        if not title or not link:
            continue
        try:
            url = canonical_url(link)
        except ValueError:
            continue
        source = next((e.text or '' for e in item if e.tag.rsplit('}', 1)[-1].lower() == 'source'), '')
        snippet = ''
        if snippets:
            description = unescape(item.findtext('description', '') or '')
            snippet = ' '.join(re.sub(r'<[^>]*>', ' ', description).split())[:400]
        result.append(Article(title, url, category, day.isoformat(), source=source, body=snippet))
    return result


class NewsCollector:
    def __init__(self, cache: Path, log=lambda message: None, cancel=None, *, duplicate=similar):
        self.log = log
        self.cancel = cancel
        self.duplicate = duplicate
        self.storage = NewsCache(cache, log)
        self.publisher_data = {}
        self.queues = {}
        self.matcher = TopicMatcher(getattr(duplicate, 'enabled', True), log, self.storage)

    def has_more(self, category):
        return bool(self.queues.get(category))

    def _cached_fetch(self, article):
        check_cancel(self.cancel)
        key = NewsCache.key('article-v1', article_url_key(article.url), article.published)
        data = self.storage.get(key)
        if data:
            try:
                item = Article(**data)
                item.category = article.category
                item.source = publisher_name(item.url, item.source, feed=article.source)
                return normalize_byline(item)
            except (TypeError, ValueError):
                pass
        try:
            item = self.fetch(article)
            self.storage.put(key, asdict(item), 1200)
            return item
        except (HTTPError, URLError, HTTPException, ValueError, OSError) as error:
            self.log(f'기사 본문 수집 시간 초과: {article.title}' if is_timeout(error)
                     else f'기사 제외 ({type(error).__name__}): {article.title}')
            return None

    def _shortlist(self, category, start, end):
        feeds = list(self._feeds(category, start, end, publishers=True))
        unique = {}
        for row in zip_longest(*feeds):
            for article in row:
                if not article:
                    continue
                key = article_url_key(article.url)
                if key and news_host(article.url) and (key not in unique or len(article.body) > len(unique[key].body)):
                    unique[key] = article
        items = list(unique.values())
        if category == '공정 기술':
            return deque(a for a in items if PROCESS.search(a.title + ' ' + a.body) and CHIPS.search(a.title + ' ' + a.body))
        scores = self.matcher.score(items, lambda: check_cancel(self.cancel))
        ranked = []
        for item, (market, equipment) in zip(items, scores):
            preview = item.title + ' ' + item.body
            chips = bool(CHIPS.search(preview))
            if category == '장비 제조사':
                tools = equipment_focus(preview)
                if tools or (chips and equipment >= .44) or equipment >= .57:
                    ranked.append((equipment + .5 * tools + .25 * chips, item))
            elif chips or market >= .46 or item.source in SECTIONS:
                ranked.append((market + .25 * chips, item))
        ranked.sort(key=lambda pair: -pair[0])
        return deque(item for _, item in ranked)

    def _spread_candidates(self, category, start, end, exclude, limit):
        if category not in self.queues:
            self.queues[category] = self._shortlist(category, start, end)
            self.log(f'{category}: 원문 확인 대상 {len(self.queues[category])}건')
        queue = self.queues[category]
        count = min(len(queue), limit)
        result = []
        with ThreadPoolExecutor(max_workers=6) as workers:
            # Schedule the next URL as soon as any worker is free. Preserve ranking.
            requests = [queue.popleft() for _ in range(count)]
            for pos, article in enumerate(workers.map(self._cached_fetch, requests), 1):
                check_cancel(self.cancel)
                if pos % 10 == 0 or pos == count:
                    self.log(f'{category} · 원문 확인 {pos}/{count}건')
                if not article or not start <= date.fromisoformat(article.published) <= end:
                    continue
                if relevant(article, expanded=True) and not any(self.duplicate(article, old) for old in exclude):
                    result.append(article)
                    self.log(f'후보 확보: {article.title}')
        return result

    def candidates(self, category: str, start: date, end: date,
                   exclude: list[Article], limit=10, *, spread=False) -> list[Article]:
        if spread:
            return self._spread_candidates(category, start, end, exclude, limit)
        candidates = []
        visited = set()
        feeds = self._feeds(category, start, end)
        articles = chain.from_iterable(feeds)
        for article in articles:
            check_cancel(self.cancel)
            if article.url in visited:
                continue
            visited.add(article.url)
            if any(similar(article, old) for old in exclude + candidates):
                continue
            try:
                article = self.fetch(article)
                if not start <= date.fromisoformat(article.published) <= end:
                    continue
                if not relevant(article) or any(self.duplicate(article, old) for old in exclude + candidates):
                    continue
                candidates.append(article)
                self.log(f'후보 확보: {article.title}')
                if len(candidates) >= limit:
                    return candidates
            except (HTTPError, URLError, HTTPException, ValueError, OSError) as e:
                self.log(f'기사 본문 수집 시간 초과({NEWS_TIMEOUT_SECONDS}초): {article.title}. 다른 후보를 확인합니다.'
                         if is_timeout(e) else f'기사 제외 ({type(e).__name__}): {article.title}')
        return candidates

    def _feeds(self, category, start, end, publishers=False):
        feed_success = 0
        sources = {}
        for query in QUERIES[category] + (EXPANDED_QUERIES[category] if publishers else []):
            sources[query] = 'https://www.bing.com/news/search?' + urlencode({
                'q': query, 'format': 'rss', 'setlang': 'ko-kr', 'cc': 'kr', 'count': 50,
                'qft': 'sortbydate="1"',
            })
        if publishers:
            sources.update(PUBLISHER_FEEDS)
            sources.update(SECTIONS)

        def read_feed(pair):
            query, url = pair
            check_cancel(self.cancel)
            try:
                key = (url, start, end, publishers)
                if key not in self.publisher_data:
                    self.log(f'{category}: 검색 중 — {query}')
                    if query in SECTIONS:
                        feed = read_section(query, start, end, lambda u: download(u, limit=4_000_000, timeout=6)[0],
                                            lambda: check_cancel(self.cancel))
                    else:
                        raw, _ = download(url, limit=2_000_000, timeout=6 if publishers else NEWS_TIMEOUT_SECONDS)
                        feed = parse_feed(raw, category, start, end, snippets=publishers)
                        if query in PUBLISHER_FEEDS:
                            for item in feed:
                                item.source = item.source or query
                    self.publisher_data[key] = feed
                return [replace(item, category=category, warnings=[]) for item in self.publisher_data[key]]
            except (HTTPError, URLError, OSError, HTTPException, ET.ParseError, etree.Error, ValueError) as e:
                self.log(f'{category}: 뉴스 검색 서버 응답 시간 초과 · {query}'
                         if is_timeout(e) else f'{category}: 검색 실패 · {query} ({type(e).__name__})')
                return None

        with ThreadPoolExecutor(max_workers=6) as workers:
            for feed in workers.map(read_feed, sources.items()):
                if feed is not None:
                    feed_success += 1
                    yield feed
        if not feed_success:
            raise RuntimeError(f'{category}: 모든 검색 요청에 실패했습니다. 인터넷 연결을 확인하세요.')

    def fetch(self, article: Article) -> Article:
        check_cancel(self.cancel)
        self.log(f'기사 본문 수집 중: {article.title}')
        raw, final_url = download(article.url, timeout=8)
        doc = trafilatura.bare_extraction(
            raw, url=final_url, with_metadata=True, include_comments=False,
            include_tables=False, favor_precision=True,
            date_extraction_params={'original_date': True, 'extensive_search': False},
        )
        if doc is None or not doc.text or len(doc.text) < 180:
            raise ValueError('기사 본문을 충분히 확보하지 못했습니다.')
        article.url = canonical_url(final_url)
        article.body = doc.text
        if doc.title:
            article.title = re.sub(r'\s+', ' ', doc.title).strip()
        article.author = doc.author or ''
        article.source = publisher_name(article.url, doc.sitename, feed=article.source, raw=raw)
        normalize_byline(article)
        if doc.date:
            try:
                day = datetime.fromisoformat(doc.date.replace('Z', '+00:00'))
                article.published = (day.astimezone(KST).date() if day.tzinfo else day.date()).isoformat()
            except ValueError:
                article.warnings.append('원문 발행일 해석 실패: 검색 결과 발행일 적용')
        else:
            article.warnings.append('원문 발행일 미확인: 검색 결과 발행일 적용')
        return article
