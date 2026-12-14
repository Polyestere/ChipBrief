"""Length validation and conservative whole-sentence shortening."""
import re
import hashlib
import json

from .models import Article, Settings

FIELDS = ('summary', 'key_point', 'implication')
LABELS = {'summary': '기사 요약', 'key_point': '핵심포인트', 'implication': '시사점'}


def char_count(text: str, include_spaces: bool) -> int:
    return len(text if include_spaces else re.sub(r'\s', '', text))


def bounds(key: str, settings: Settings) -> tuple[int, int]:
    if key == 'key_point':
        return 1, 45
    target = {'summary': 300, 'implication': 200}[key]
    return target - settings.tolerance_lower, target + settings.tolerance_upper


def field_valid(key: str, text: str, settings: Settings) -> bool:
    minimum, maximum = bounds(key, settings)
    count = len(text) if key == 'key_point' else char_count(text, settings.include_spaces)
    return bool(text.strip()) and minimum <= count <= maximum and (key != 'key_point' or not re.search(r'[\r\n]', text))


def invalid_fields(values: dict[str, str], settings: Settings) -> list[str]:
    return [key for key in FIELDS if not field_valid(key, values.get(key, ''), settings)]


def length_signature(article, settings):
    """Tie a short-text approval to the reviewed version and counting rules."""
    snapshot = [article.url, article.title, article.body, article.mode,
                settings.include_spaces, settings.tolerance_lower, settings.tolerance_upper,
                *(getattr(article, key) for key in FIELDS)]
    return hashlib.sha256(json.dumps(snapshot, ensure_ascii=False).encode()).hexdigest()


def only_short(article, settings):
    invalid = invalid_fields(vars(article), settings)
    return bool(invalid) and all(
        key != 'key_point' and getattr(article, key).strip()
        and char_count(getattr(article, key), settings.include_spaces) < bounds(key, settings)[0]
        for key in invalid)


def length_issues(article: Article, settings: Settings) -> list[str]:
    if (article.approved_length and article.reviewed_at and only_short(article, settings)
            and article.approved_length == length_signature(article, settings)):
        return []
    values = {key: getattr(article, key) for key in FIELDS}
    result = []
    for key in invalid_fields(values, settings):
        minimum, maximum = bounds(key, settings)
        text = values[key]
        count = len(text) if key == 'key_point' else char_count(text, settings.include_spaces)
        result.append(f'{LABELS[key]} {count}자 (허용 {minimum}~{maximum}자' +
                      ('·한 줄)' if key == 'key_point' else ')'))
    return result


def mark_review(article: Article, settings: Settings, reason='') -> Article:
    if article.approved_length and article.approved_length != length_signature(article, settings):
        article.approved_length = article.reviewed_at = article.reviewed_reason = ''
    if article.mode == 'extract' and not reason:
        reason = '원문 발췌·검토용'
    issues = length_issues(article, settings)
    article.review_required = bool(reason or issues or article.mode == 'extract')
    article.review_reason = '; '.join([part for part in (reason, *issues) if part])
    return article


def shorten_sentences(text: str, minimum: int, maximum: int, include_spaces: bool) -> str:
    """Prefer a complete prefix, then an ordered subset retaining the opening."""
    if char_count(text, include_spaces) <= maximum:
        return text
    best = text
    # A decimal point or a punctuation mark inside a word isn't a sentence end.
    for match in re.finditer(r'''[.!?。！？]+["”’')\]]*(?=\s|$)|\n+''', text):
        prefix = text[:match.end()].strip()
        count = char_count(prefix, include_spaces)
        if count > maximum:
            break
        if minimum <= count:
            best = prefix
    if best != text:
        return best
    complete = re.findall(r'''[^\n]+?[.!?。！？]+["”’')\]]*(?=\s|$)''', text)
    if not 3 <= len(complete) <= 20:
        return text
    # Keep at most one candidate per length. Avoid detached dependent clauses.
    first = complete[0].strip()
    options = {char_count(first, include_spaces): first}
    for sentence in complete[1:]:
        sentence = sentence.strip()
        if re.match(r'^(?:이에|이는|이러한|따라서|이로써|그 결과|그러나|반면|하지만)\s', sentence):
            continue
        for prefix in list(options.values()):
            value = prefix + ' ' + sentence
            length = char_count(value, include_spaces)
            if length <= maximum:
                options.setdefault(length, value)
    valid = [n for n in options if minimum <= n <= maximum]
    return options[max(valid)] if valid else text


def normalize_lengths(article: Article, settings: Settings) -> Article:
    for key in FIELDS:
        text = getattr(article, key)
        minimum, maximum = bounds(key, settings)
        trimmed = shorten_sentences(text, minimum, maximum, True if key == 'key_point' else settings.include_spaces)
        if trimmed != text:
            setattr(article, key, trimmed)
            note = f'{LABELS[key]}: 긴 초안을 문장 단위로 자동 보정했습니다.'
            if note not in article.warnings:
                article.warnings.append(note)
    return article
