"""Human-readable review issues and single-field edits for the results screen."""
from dataclasses import dataclass
import json
import re

from .figures import figure_checks, review_unmatched_figures
from .drafts import best_field, can_extend, clean_model_text, extend_field, extension_instruction, unused_evidence
from .text_rules import (FIELDS, LABELS, bounds, char_count, field_valid, shorten_sentences,
                         mark_review, only_short, length_issues)


@dataclass(frozen=True)
class Issue:
    status: str
    label: str
    action: str
    field: str = ''
    evidence: str = ''
    suggestion: str = ''
    generate: bool = False


def review_issues(article, settings):
    if not article or not article.review_required:
        return []
    raw = article.review_reason.strip()
    if not raw:
        return [Issue('확인 필요', '사유 미기록', '직접 확인')]
    empty = all(not getattr(article, key).strip() for key in FIELDS)
    failure = re.search(r'오류|시간 초과|시간이 초과|대기 시간|연결|중단|실패|응답|출력 한도|작성 대기', raw)
    if empty and failure:
        return [Issue('작성 실패', '기사 작성 미완료 · 초안 없음', '다시 작성')]
    known = ('원문 대조 필요' in raw or '허용 ' in raw or '3회 요청' in raw or failure
             or article.mode == 'extract')
    if not known:
        return [Issue('확인 필요', raw, '직접 확인')]
    issues = []
    for check in dict.fromkeys(figure_checks(article)):
        field = check.field
        name = LABELS.get(field, '기사')
        status = '오류 의심' if check.kind in ('share', 'date', 'direction') else '확인 필요'
        if check.suggestion:
            action = '원문 금액 적용' if check.kind == 'amount' else '표현 수정'
        elif check.kind == 'date':
            action = '날짜 재작성'
        else:
            action = '원문 비교'
        issues.append(Issue(status, f'{name} · {check.label}', action, field, check.evidence,
                            check.suggestion, check.kind == 'date'))
    issues.sort(key=lambda issue: issue.status != '오류 의심')
    if article.mode == 'extract':
        issues.append(Issue('확인 필요', '원문 발췌본 · 요약과 시사점 작성 필요', '로컬 AI 작성'))
    for field in FIELDS:
        text = getattr(article, field)
        if field_valid(field, text, settings):
            continue
        low, high = bounds(field, settings)
        spaces = field == 'key_point' or settings.include_spaces
        size = char_count(text, spaces)
        proposal = ''
        if not text.strip():
            label, action = '미작성', '항목 작성'
        elif size < low:
            label, action = f'{low - size}자 부족', '분량 보완'
        elif size > high:
            label, action = f'{size - high}자 초과', '분량 축소'
            trimmed = shorten_sentences(text, low, high, spaces)
            if field_valid(field, trimmed, settings):
                proposal = trimmed
        else:
            label, action = '줄바꿈 포함', '한 줄로 정리'
            proposal = ' '.join(text.split())
        detail = f'현재 {size}자 · 허용 {low}~{high}자 · 공백 ' + ('포함' if spaces else '제외')
        issues.append(Issue('분량 조정', f'{LABELS[field]} {label}', action, field, detail, proposal, not proposal))
    if failure:
        label = 'AI 응답 시간 초과' if '시간' in raw else 'AI 작성 중단'
        issues.append(Issue('작성 실패', label + ' · 초안 확인', '다시 작성'))
    if not issues and raw.startswith('원문 대조 필요') and ';' not in raw:
        return [Issue('확인 필요', '기존 검토 기록 · 현재 기준으로 수치 불일치 없음', '직접 확인')]
    if not issues:
        issues.append(Issue('확인 필요', raw, '직접 확인'))
    return issues


def check_edit(article, settings):
    article.mode = 'manual'
    article.reviewed_at = article.reviewed_reason = article.approved_length = ''
    return mark_review(article, settings, review_unmatched_figures(article))


def confirmation_kind(article, settings):
    if not article.review_required or article.mode == 'extract':
        return ''
    if not length_issues(article, settings):
        return 'review'
    if (only_short(article, settings) and not review_unmatched_figures(article)
            and all(i.action == '분량 보완' for i in review_issues(article, settings))):
        return 'short'
    return ''


def review_summary(issues):
    if not issues:
        return ''
    return issues[0].label + (f' 외 {len(issues)-1}건' if len(issues) > 1 else '')


def suggest_field(client, article, settings, issue):
    """Generate only the requested field. Never write back model output here."""
    field = issue.field
    low, high = bounds(field, settings)
    include_spaces = field == 'key_point' or settings.include_spaces
    rule = '공백 포함' if include_spaces else '공백 제외'
    current = getattr(article, field).strip()
    client.validate()
    if issue.action == '분량 보완' and can_extend(field, current, settings):
        evidence = unused_evidence(article, current, limit=3) if field == 'summary' else ''
        source = ({'추가 근거': evidence} if evidence else
                  {'제목': article.title, '기사': article.body[:7000], '초안': current})
        brief = (f'{LABELS[field]} 보완 후보 세 개를 각각 작성한다. {rule}. '
                 '서로 다른 내용으로, 원문에 없는 사실이나 수치를 만들지 않는다. '
                 + extension_instruction(field, current, settings)
                 + json.dumps(source, ensure_ascii=False))
        names = ('first', 'second', 'third')
        schema = {'type': 'object', 'properties': {k: {'type': 'string'} for k in names},
                  'required': list(names), 'additionalProperties': False}
        response = client.generate(brief, schema, 800, temperature=.15)
        proposed = extend_field(article, settings, field, current, [response.get(k) for k in names])
        if proposed == current:
            raise ValueError('중복이나 수치 오류 없이 추가할 문장이 없어 기존 내용을 유지했습니다.')
        return proposed
    prompt = (f'다음 공개 기사를 근거로 {LABELS[field]}만 자연스러운 한국어로 다시 작성한다. '
              f'{rule} {low}~{high}자, 목표 {(low+high)//2}자. '
              f'수정할 문제는 {issue.label}. 원문에 없는 연도·날짜·수치·거래 당사자는 추측하지 않는다. '
              '기존 문장의 의미와 주제를 유지한다. 관련 없는 다른 공시나 기사는 제외한다. '
              + ('핵심포인트는 한 줄로 작성한다. ' if field == 'key_point' else '문장을 반복하지 않는다. ')
              + json.dumps({'제목': article.title, '원문': article.body[:7000],
                            '기존 문장': getattr(article, field)[:1500]}, ensure_ascii=False))
    schema = {'type': 'object', 'properties': {field: {'type': 'string'}},
              'required': [field], 'additionalProperties': False}
    answer = client.generate(prompt, schema, 1600, temperature=.1).get(field)
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError('수정안을 받지 못했습니다.')
    answer = shorten_sentences(clean_model_text(answer), low, high, include_spaces)
    if not answer:
        raise ValueError('수정안에 사용할 본문이 없습니다.')
    if issue.status == '분량 조정':
        answer = best_field(article, settings, field, current, answer)
    return answer
