"""Resolve display names locally, including sites that host several publications."""
from html import unescape
import json
import re
from urllib.parse import urlsplit

from trafilatura.utils import load_html


_UNKNOWN = '언론사 미확인'
_MAGAZINES = {
    'job-joy': '한경JOB&JOY',
    'business': '한경비즈니스',
    'money': '한경머니',
}
_HOSTS = {
    'magazine.hankyung.com': '한경매거진&북', 'hankyung.com': '한국경제',
    'stock.mk.co.kr': '매일경제 마켓', 'mk.co.kr': '매일경제',
    'yna.co.kr': '연합뉴스', 'thelec.kr': '디일렉', 'etnews.com': '전자신문',
    'inews24.com': '아이뉴스24', 'epnc.co.kr': '테크월드', 'newsis.com': '뉴시스',
    'seoulfn.com': '서울파이낸스', 'fnnews.com': '파이낸셜뉴스', 'ddaily.co.kr': '디지털데일리',
    'zdnet.co.kr': '지디넷코리아', 'mt.co.kr': '머니투데이', 'sedaily.com': '서울경제',
    'edaily.co.kr': '이데일리', 'asiae.co.kr': '아시아경제', 'core.asiae.co.kr': '아시아경제 CORE',
    'ajunews.com': '아주경제', 'biz.chosun.com': '조선비즈', 'biz.heraldcorp.com': '헤럴드경제',
}
_ADDRESS = re.compile(r'(?:https?://|www\.|(?:[\w-]+\.)+[a-z]{2,63}\b)', re.I)
_INVALID = re.compile(r'copyright|all rights? reserved|©|저작권자|무단\s*(?:전재|복제)|[<>@]', re.I)


def _name(value):
    if not isinstance(value, str):
        return ''
    value = ' '.join(unescape(value).split()).removeprefix('미래를 보는 창 - ')
    if (not value or value == _UNKNOWN or len(value) > 60
            or _ADDRESS.search(value) or _INVALID.search(value)):
        return ''
    return value


def _page_name(raw):
    """Read publisher metadata from the already downloaded document, without fetching links."""
    try:
        root = load_html(raw)
    except (TypeError, ValueError, UnicodeError):
        return ''
    if root is None:
        return ''
    for node in root.xpath('//meta[@property="og:site_name" or @name="application-name"]'):
        name = _name(node.get('content'))
        if name:
            return name
    for script in root.xpath('//script[@type="application/ld+json"]/text()'):
        try:
            data = json.loads(script)
        except (ValueError, RecursionError):
            continue
        objects = data if isinstance(data, list) else [data]
        for obj in objects:
            if not isinstance(obj, dict):
                continue
            graph = obj.get('@graph')
            for entry in [obj, *(graph if isinstance(graph, list) else [])]:
                if not isinstance(entry, dict):
                    continue
                publisher = entry.get('publisher')
                if isinstance(publisher, dict):
                    publisher = publisher.get('name')
                name = _name(publisher)
                if name:
                    return name
    return ''


def publisher_name(url, source, *, feed='', raw=None):
    parts = urlsplit(url)
    host = (parts.hostname or '').rstrip('.').removeprefix('www.').removeprefix('m.')
    if host == 'magazine.hankyung.com':
        section = parts.path.strip('/').split('/', 1)[0].lower()
        if section in _MAGAZINES:
            return _MAGAZINES[section]
    name = _name(source)
    if name:
        return name
    if host in _HOSTS:
        return _HOSTS[host]
    if host.endswith('.zdnet.co.kr'):
        return '지디넷코리아'
    name = _name(feed) or (_page_name(raw) if raw else '')
    return name or (_UNKNOWN if source or feed or raw else '')
