"""Resolve Korean news bylines from signatures, never from names in prose."""
import re
from urllib.parse import urlsplit


_ROLE = r'(?:(?:인턴|객원|수습|선임|전문|특파|편집|산업부)\s*)?(?:기자|특파원|기자단|논설위원)'
_NAME = r'[가-힣]{2,4}'
_GROUP = rf'{_NAME}(?:\s*[,·ㆍ]\s*{_NAME})*'
_SIGNATURE = re.compile(rf'(?<![가-힣])({_GROUP})\s*({_ROLE})(?=$|[\s=\]/,:(])')
_ORG = re.compile(r'(?:기자단?|편집부|취재팀|보도국|뉴스룸|편집국|산업부|경제부|관리자|디지털팀|사진|자료|영상|제공|취재|입력|수정|인턴|특파원)$|(?:뉴스|신문|일보|미디어|방송|타임즈)$')
_MAIL = re.compile(r'(?:[\w.+-]+@[\w.-]+|\[email protected\])', re.I)


def _names(value, source):
    names = []
    for part in re.split(r'[;,·ㆍ/|]', _MAIL.sub('', value)):
        part = part.split('=')[-1].strip(' []()')
        if source and part.startswith(source):
            part = part[len(source):].strip()
        part = re.sub(r'\s*(?:입력|등록|수정).*$', '', part)
        part = re.sub(rf'\s*(?:{_ROLE}|인턴)$', '', part).strip()
        if (part and part != source and not _ORG.search(part)
                and re.fullmatch(rf"{_NAME}|[A-Z][a-zA-Z'-]+(?: [A-Z][a-zA-Z'-]+){{1,3}}", part)
                and part not in names):
            names.append(part)
    return names


def _signature(body, source):
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    signatures = {}
    for line in lines[:6] + lines[-5:]:
        for hit in _SIGNATURE.finditer(line[:200]):
            prefix, suffix = line[:hit.start()].strip(), line[hit.end():].strip()
            if re.search(r'사진|촬영|제공|자료|그래픽|영상', prefix):
                continue
            bracket = prefix.startswith(('[', '(')) and len(prefix) <= 48 and suffix.startswith((']', '=', ')'))
            credit = (not prefix or prefix in ('/', source, source + ' /') or bool(_MAIL.fullmatch(prefix)))
            dated = re.match(r'^\|?\s*(?:입력|등록)\s*[:\d]', suffix)
            if not (bracket or (credit and (not suffix or dated or suffix.startswith('=') or _MAIL.search(suffix[:60])))):
                continue
            names = _names(hit[1], source)
            if names:
                signatures[tuple(names)] = hit[2].replace('인턴기자', '인턴 기자')
    for names, role in signatures.items():
        if all(set(others) <= set(names) for others in signatures):
            return list(names), role
    if signatures:
        return [], 'conflict'
    return [], ''


def byline(article):
    source = article.source.strip()
    if source.startswith('미래를 보는 창 - '):
        source = source.split(' - ', 1)[1]
    if re.search(r'copyright|all rights? reserved|©', source, re.I):
        host = urlsplit(article.url).hostname or ''
        source = '지디넷코리아' if host == 'zdnet.co.kr' or host.endswith('.zdnet.co.kr') else host
    if article.author_manual:
        return source, article.author
    names, role = _signature(article.body, source)
    if role == 'conflict':
        return source, ''
    metadata = _names(article.author, source)
    if not names:
        names = metadata
        role = '인턴 기자' if '인턴' in article.author else '특파원' if '특파원' in article.author else '기자'
    return source, ('·'.join(names) + ' ' + role if names else '')


def normalize_byline(article):
    article.source, article.author = byline(article)
    return article
