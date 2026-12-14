"""Clean and compare model drafts without changing the source article."""
from dataclasses import replace
from difflib import SequenceMatcher
import re

from .content_similarity import compact, features
from .figures import figure_checks, review_unmatched_figures
from .text_rules import FIELDS, bounds, char_count, field_valid, mark_review

_COUNT = re.compile(
    r'[(（\[]\s*(?:(?:글자\s*수|공백\s*(?:포함|제외)|총|약)\s*[:：]?\s*)*'
    r'\d{2,4}\s*(?:글자|자)(?:\s*[,·/]\s*공백\s*(?:포함|제외))?\s*[)）\]]'
    r'|(?:^|(?<=\s))(?:글자\s*수\s*[:：]\s*|총\s*)\d{2,4}\s*자\s*[.]?$')
_META = re.compile(
    r'(?<![가-힣])(?:분량|글자\s*수|자수)(?:을|를|이|가)?\s*(?:맞추|보충|보완|채우|늘리|조절|조정|충족|부족)'
    r'|(?:요약|시사점|초안)(?:을|를)?\s*\d{2,4}\s*자(?:로|에 맞춰)\s*(?:작성|수정|확장)')
_EDITORIAL = re.compile(r'^(?:원문에 따르면|원문에서)\s+(.+다)는 점을 명시한다\.?$')
_END = re.compile(r"""[.!?。！？]["'”’)]*$""")
_SPLIT = re.compile(r'(?<=[.!?。！？])\s+|\n+')


def clean_model_text(text):
    text = _COUNT.sub(' ', text)
    kept = []
    for sentence in _SPLIT.split(text.strip()):
        sentence = ' '.join(sentence.split())
        if not sentence or _META.search(sentence):
            continue
        kept.append(_EDITORIAL.sub(r'\1.', sentence))
    return ' '.join(kept)


def clean_saved_draft(article, settings):
    """Repair old AI drafts in memory. Do not rewrite sources, manual work, or files."""
    if article.mode != 'local':
        return
    changed = False
    for key in FIELDS:
        old = getattr(article, key)
        if _COUNT.search(old) or _META.search(old) or '점을 명시한다' in old:
            value = clean_model_text(old)
            if value != old:
                setattr(article, key, value)
                changed = True
    if changed:
        article.reviewed_at = article.reviewed_reason = article.approved_length = ''
        mark_review(article, settings, review_unmatched_figures(article))


def similar_sentence(sentence, previous):
    target = compact(sentence)
    if previous:
        new, old = features(sentence), features(' '.join(previous))
        # Rephrasing two already-covered measurements is a common kind of filler.
        if (new.facts <= old.facts and
                ((len(new.facts) >= 2 and new.terms & old.terms)
                 or (len(new.terms) >= 5 and len(new.terms & old.terms) >= len(new.terms) * .8))):
            return True
    return any(target == compact(line) or (len(target) >= 12 and
               SequenceMatcher(None, target, compact(line), autojunk=False).ratio() >= .80)
               for line in previous)


def field_errors(article, key, text):
    return sum(1 for check in figure_checks(replace(article, **{key: text})) if check.field == key)


def best_field(article, settings, key, previous, candidate):
    """A tie keeps the earlier text. Never trade a supported value for more characters."""
    if not previous or not candidate or candidate == previous:
        return candidate or previous
    low, high = bounds(key, settings)
    target = {'summary': 300, 'implication': 200, 'key_point': 32}[key]
    def score(text):
        size = char_count(text, key == 'key_point' or settings.include_spaces)
        lines = _SPLIT.split(text)
        repeated = any(similar_sentence(line, lines[:i]) for i, line in enumerate(lines) if i)
        complete = key == 'key_point' or (size >= 12 and bool(_END.search(text)))
        return (-field_errors(article, key, text), not repeated, complete,
                field_valid(key, text, settings), -max(low-size, size-high, 0), -abs(size-target))
    return max((previous, candidate), key=score)


def can_extend(key, current, settings):
    # A fragment such as "짧은 시사점." needs a full draft first.
    return (key in ('summary', 'implication') and bool(_END.search(current))
            and 12 <= char_count(current, settings.include_spaces) < bounds(key, settings)[0])


def extension_instruction(key, current, settings):
    low, high = bounds(key, settings)
    size = char_count(current, settings.include_spaces)
    margin = 1 if settings.include_spaces else 0
    target = 300 if key == 'summary' else 200
    goal = '원문에 명시된 다른 사실이나 배경' if key == 'summary' else '원문에 근거한 영향이나 추가 확인 사항'
    return (f'기존 초안 뒤에 덧붙일 새 문장만 반환한다. {goal}을 담는다. '
            f'추가 분량은 {max(1, low-size-margin)}~{high-size-margin}자, 목표 {target-size-margin}자. '
            '초안을 다시 쓰거나 반복하지 않는다. 글자 수와 작성 과정은 출력하지 않는다. '
            '온전한 문장으로 끝내고, 새 근거가 없으면 빈 문자열을 반환한다.')


def unused_evidence(article, current, limit=4):
    """Prefer self-contained source sentences containing facts missing from the draft."""
    used = features(current)
    choices = []
    for line in _SPLIT.split(article.body):
        line = line.strip()
        if (not 20 <= len(line) <= 350 or not _END.search(line) or '기자 =' in line
                or '기사 본문과 함께' in line or similar_sentence(line, [current])):
            continue
        src = features(line)
        novel = src.terms - used.terms
        if not novel:
            continue
        rank = (bool(src.facts - used.facts), len(src.terms & used.terms), len(novel))
        choices.append((rank, line))
    choices.sort(key=lambda item: item[0], reverse=True)
    return '\n'.join(line for _, line in choices[:limit])


def extend_field(article, settings, key, current, additions):
    """Consider each non-redundant sentence alone or combined within the available space."""
    high = bounds(key, settings)[1]
    options = [current]
    for addition in additions:
        if not isinstance(addition, str):
            continue
        for line in _SPLIT.split(clean_model_text(addition)):
            if not _END.search(line):
                continue
            for previous in list(options):
                value = previous + ' ' + line
                if char_count(value, settings.include_spaces) > high or similar_sentence(line, _SPLIT.split(previous)):
                    continue
                if value not in options and not field_errors(article, key, value):
                    options.append(value)
                if len(options) >= 16:
                    break
            if len(options) >= 16:
                break
        if len(options) >= 16:
            break
    target = 300 if key == 'summary' else 200
    return min(options, key=lambda s: (not field_valid(key, s, settings),
                                        abs(char_count(s, settings.include_spaces) - target)))
