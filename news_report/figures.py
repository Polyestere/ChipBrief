"""Parse Korean amounts once for article comparison and source checks."""
from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import lru_cache
import re
import unicodedata

NUMBER = r'\d+(?:,\d{3})*(?:\.\d+)?'
FACT = re.compile(
    rf'(?<![\d.,])(?P<amount>(?:{NUMBER}\s*[조억만천백십]+\s*)*{NUMBER}\s*[조억만천백십]*)'
    r'\s*(?P<unit>달러|원|엔|유로|위안|퍼센트\s*포인트|퍼센트|%\s*(?:포인트|[pP])|%|명|대|개)')
PART = re.compile(rf'({NUMBER})\s*([조억만천백십]*)')
BIG = {'조': 10**12, '억': 10**8, '만': 10000}
SMALL = {'천': 1000, '백': 100, '십': 10}
MONEY = {'원', '달러', '엔', '유로', '위안'}
RATE = re.compile(rf'(?:달러당|1\s*달러\s*[=:]|원[/·]달러\s*환율(?:은|을|이|로)?)\s*(?:약\s*)?({NUMBER})\s*원(?!대)')
METRIC = re.compile(r'반도체\s*수출|총수출|전체\s*수출|한국\s*수출|수출|수입|매출|영업이익|순이익|'
                    r'투자액|투자(?=\s*(?:규모|금액|[은는이가]?\s*(?:약\s*)?\d))|수주액|계약금액|성장률|점유율|금리|가격|무역수지')
QUARTER = r'(?:[1-4]\s*~\s*)?[1-4]\s*분기'
PERIOD = re.compile(rf'(?:20\d{{2}}\s*년|올해|내년|지난해|작년|금년|전년)(?:\s*{QUARTER})?|{QUARTER}')
YEAR_SPAN = re.compile(r'(20\d{2})\s*년부터\s*(?:(20\d{2})\s*년까지|(\d{1,2})\s*년간)')
MONTH_DAY = re.compile(r'(?<!\d)(\d{1,2})\s*월\s*(\d{1,2})\s*일')


def amount_value(text: str) -> Decimal:
    total = Decimal(0)
    subtotal = Decimal(0)
    previous_big, previous_small = 10**16, 10000
    for digits, units in PART.findall(text):
        number = Decimal(digits.replace(',', ''))
        big = BIG.get(units[-1:]) if units else None
        small = units[:-1] if big else units
        if small:
            if small not in SMALL or number >= 10 or SMALL[small] >= previous_small:
                raise ValueError('모호한 소단위')
            previous_small = SMALL[small]
            number *= previous_small
        subtotal += number
        if big:
            if big >= previous_big or (previous_big < 10**16 and subtotal * big >= previous_big):
                raise ValueError('단위 순서 확인')
            total += subtotal * big
            subtotal = Decimal(0)
            previous_big, previous_small = big, 10000
    return total + subtotal


def metric_name(value):
    value = re.sub(r'\s+', '', value)
    if value == '투자':
        return '투자액'
    return '총수출' if value in ('전체수출', '한국수출') else value


def target_period(prefix):
    # In "내년 수출은 올해보다 25% 증가", 올해 is the baseline.
    periods = [m for m in PERIOD.finditer(prefix)
               if not re.match(r'\s*(?:보다|대비|에\s*비해|와\s*비교|과\s*비교)', prefix[m.end():])]
    if not periods:
        return ''
    last = periods[-1]
    for span in YEAR_SPAN.finditer(prefix):
        if span.start() <= last.start() < span.end():
            end = int(span[2]) if span[2] else int(span[1]) + int(span[3]) - 1
            return f'{span[1]}~{end}년'
    return re.sub(r'\s+', '', last.group())


@dataclass(frozen=True)
class Figure:
    value: Decimal
    unit: str
    metric: str
    period: str
    sentence: str
    approximate: bool
    start: int
    end: int

    @property
    def raw(self):
        return self.sentence[self.start:self.end]

    @property
    def key(self):
        return f'{self.value.normalize():f}:{self.unit}'

    def compatible(self, other):
        if self.period and other.period and self.period != other.period:
            return False
        if self.metric and other.metric and self.metric != other.metric:
            return '수출' in (self.metric, other.metric) and all(
                m.endswith('수출') for m in (self.metric, other.metric))
        return True


@lru_cache(maxsize=128)
def figures(text: str):
    found, ambiguous = [], []
    for sentence in re.split(r'(?<=[.!?])\s+|\n+', unicodedata.normalize('NFKC', text)):
        for match in FACT.finditer(sentence):
            try:
                value = amount_value(match['amount'])
            except (ValueError, InvalidOperation):
                ambiguous.append(match.group())
                continue
            unit = match['unit']
            if unit.startswith(('%', '퍼센트')):
                unit = '%' if unit in ('%', '퍼센트') else '%p'
            prefix = sentence[:match.start()]
            metrics = METRIC.findall(prefix)
            approximate = bool(re.search(r'(?:약|대략|한화로 약)\s*$', prefix)
                               or re.match(r'\s*(?:안팎|가량|수준|정도)', sentence[match.end():]))
            found.append(Figure(value, unit, metric_name(metrics[-1]) if metrics else '',
                                target_period(prefix), sentence, approximate,
                                match.start(), match.end()))
    return tuple(found), tuple(ambiguous)


def numeric_facts(text):
    return frozenset(item.key for item in figures(text)[0])


def exchange_match(left: str, right: str) -> bool:
    """Only use an explicitly quoted rate for the same metric and time period."""
    for first in figures(left)[0]:
        if not first.metric or not first.period or first.unit not in MONEY:
            continue
        for second in figures(right)[0]:
            if ({first.unit, second.unit} != {'원', '달러'} or first.metric != second.metric
                    or first.period != second.period):
                continue
            dollars, won = (first, second) if first.unit == '달러' else (second, first)
            rates = set(RATE.findall(first.sentence + ' ' + second.sentence))
            if len(rates) != 1:
                continue
            converted = dollars.value * Decimal(rates.pop().replace(',', ''))
            tolerance = converted * Decimal('0.01') if won.approximate or dollars.approximate else 0
            if converted and abs(converted - won.value) <= tolerance:
                return True
    return False


def supported(item, originals):
    for src in originals:
        if src.unit != item.unit or not item.compatible(src):
            continue
        if _is_rate(item) != _is_rate(src):
            continue
        if _direction(item) and (_direction(src) == -_direction(item)
                                 or re.match(r'\s*(?:에서|(?:으)?로)', src.sentence[src.end:])):
            # A level in "100억원에서 200억원으로" is not evidence of a change of 100억원.
            continue
        if src.value == item.value:
            return True
        # Only allow ordinary decimal rounding of percentages with a fractional digit.
        if (src.unit in ('%', '%p') and src.value.as_tuple().exponent < item.value.as_tuple().exponent < 0
                and abs(src.value - item.value) <= Decimal('0.05')
                and src.value.quantize(item.value, rounding=ROUND_HALF_UP) == item.value):
            return True
    return False


@dataclass(frozen=True)
class FactCheck:
    field: str
    code: str
    label: str
    evidence: str = ''
    suggestion: str = ''
    kind: str = 'check'


def display_amount(item):
    if item.unit not in MONEY or item.value != item.value.to_integral_value():
        return f'{item.value.normalize():f}{item.unit}'
    value = int(item.value)
    groups = []
    for unit, scale in BIG.items():
        count, value = divmod(value, scale)
        if count:
            groups.append(f'{count:,}{unit}')
    if value or not groups:
        groups.append(f'{value:,}')
    return ' '.join(groups) + ' ' + item.unit


def shared_subject(left, right):
    """Require a shared subject before proposing a number from another sentence."""
    def words(sentence):
        sentence = re.sub(r'\b([A-Za-z]{2,})\s+(?=[가-힣])', r'\1', sentence)
        return {re.sub(r'(?:에서|은|는|과|와|에|의|이|가)$', '', word)
                for word in re.findall(r'[가-힣A-Za-z]{3,}', sentence.lower())}
    shared = words(left) & words(right)
    generic = {'반도체', '점유율', '공급계약', '계약금액', '제조장비', '계약규모', '공급계약을',
               '지난해', '올해', '내년', '매출액', '시장점유율', '영업이익', '공급계약금액'}
    return any(len(word) >= 3 and word not in generic and not word.endswith(('다', '을', '를', '하며', '하는'))
               for word in shared)


# Derive values only from source sentences. Never use a rate or operands
# supplied by the generated text to validate that same text.
CHANGE = re.compile(r'\s*(?:가량\s*|정도\s*)?(증가|상승|확대|늘|올랐|감소|하락|축소|줄|떨어)')
TOTAL = re.compile(r'합계|합산|합쳐|합치면|더한|모두|총(?!수출|수입)')
FUNDING = re.compile(r'국비|도비|시비|군비|지방비|민자')


def _is_rate(item):
    return any(m.start() < item.end and item.start < m.end() for m in RATE.finditer(item.sentence))


def _conversion_rate(originals):
    rates = {}
    for sentence in dict.fromkeys(f.sentence for f in originals):
        for match in RATE.finditer(sentence):
            rate = Decimal(match[1].replace(',', ''))
            rates.setdefault(rate, set()).add(sentence)
    if len(rates) != 1:
        return None, set()
    rate, sentences = next(iter(rates.items()))
    # A forecast of a future exchange rate isn't a stated conversion basis.
    sentences = {s for s in sentences if not re.search(r'전망|예상|예측|목표|가정', s)
                 or re.search(r'적용|환산|기준', s)}
    return rate, sentences


def _direction(item):
    match = CHANGE.match(item.sentence[item.end:])
    if not match:
        return 0
    return 1 if match[1] in ('증가', '상승', '확대', '늘', '올랐') else -1


def _subject(item):
    prefix = PERIOD.sub('', item.sentence[:item.start])
    prefix = re.split(r'[,;]', prefix)[-1]
    metric = METRIC.search(prefix)
    subject = prefix[:metric.start()].strip() if metric else ''
    subject = TOTAL.sub('', subject).strip()
    return re.sub(r'(?:은|는|의|이|가)$', '', subject).strip()


def _same_context(item, src):
    # Require a matching metric or an identifiable common subject. Do not
    # infer the period of a forecast from a different year in the article.
    if item.period and item.period != src.period:
        return False
    if item.metric != src.metric:
        return False
    if not item.metric:
        return shared_subject(item.sentence, src.sentence)
    subject = _subject(item)
    return not subject or subject in src.sentence


def _matches_result(item, value):
    if value == item.value:
        return True
    if not value or not item.value:
        return False
    # Percentages may be rounded to the displayed decimal place. Whole
    # percentages and monetary amounts require an explicit approximation.
    if item.unit in ('%', '%p'):
        step = Decimal(1).scaleb(item.value.as_tuple().exponent)
        if step >= 1 and not item.approximate:
            return False
    else:
        if not item.approximate or abs(item.value - value) > abs(value) * Decimal('.01'):
            return False
        number, suffix = PART.findall(item.raw)[-1]
        scale = BIG.get(suffix[-1:], 1)
        if scale != 1:
            suffix = suffix[:-1]
        step = Decimal(scale * SMALL.get(suffix, 1)).scaleb(Decimal(number.replace(',', '')).as_tuple().exponent)
    return (value / step).to_integral_value(rounding=ROUND_HALF_UP) * step == item.value


def _change_proof(item, first, last):
    if (first.unit != last.unit or first.metric != last.metric or not _same_context(item, last)
            or first.approximate or last.approximate):
        return
    middle = first.sentence[first.end:last.start].strip()
    if not re.fullmatch(r'에서\s*(?:' + PERIOD.pattern + r')?\s*', middle):
        return
    if not re.match(r'\s*(?:으)?로', last.sentence[last.end:]):
        return
    delta = last.value - first.value
    if _direction(item) * delta <= 0:
        return
    if first.unit == '%' and item.unit == '%p':
        result = abs(delta)
        expression = f'{first.raw} → {last.raw}'
    elif first.unit in MONEY and item.unit == '%':
        if not first.value:
            return
        result = abs(delta) * 100 / first.value
        expression = f'|{last.raw} − {first.raw}| ÷ {first.raw} × 100'
    elif first.unit in MONEY and item.unit == first.unit:
        result = abs(delta)
        expression = f'{first.raw} → {last.raw}'
    else:
        return
    if _matches_result(item, result):
        return f'{expression}  ·  {item.raw} {"증가" if delta > 0 else "감소"}'


def _total_proof(item, group):
    if not TOTAL.search(item.sentence[:item.start]) or item.unit not in MONEY:
        return
    if any(f.unit != item.unit or f.period != item.period or f.metric != item.metric
           or f.approximate or _direction(f) for f in group):
        return
    source = group[0].sentence
    # Sum a single explicit list, never arbitrary subsets or separate sentences.
    if not 2 <= len(group) <= 8 or re.search(r'에서|대비|중복|포함|제외|이상|이하|[~∼]', source):
        return
    funding = set(FUNDING.findall(source))
    if not item.metric:
        if len(funding) != len(group) or funding != set(FUNDING.findall(item.sentence)):
            return
    else:
        # Distinct owners must all be named in a combined total.
        owners = set()
        for f, previous in zip(group, (None, *group[:-1])):
            prefix = source[previous.end if previous else 0:f.start]
            prefix = re.sub(r'^\s*(?:과|와|및|,|\+)\s*', '', PERIOD.sub('', prefix)).strip()
            metric = METRIC.search(prefix)
            if metric:
                owner = re.sub(r'(?:은|는|의|이|가)$', '', prefix[:metric.start()].strip())
                if owner:
                    owners.add(owner)
        if any(owner not in item.sentence for owner in owners):
            return
        subject = _subject(item)
        if subject and any(part.strip() not in source for part in re.split(r'와\s+|과\s+|및\s+', subject)):
            return
    if not all(re.match(r'\s*(?:과|와|및|,|\+|을 더해|를 더해)', source[a.end:b.start])
               for a, b in zip(group, group[1:])):
        return
    if _matches_result(item, sum(f.value for f in group)):
        return ' + '.join(f.raw for f in group) + '  →  ' + item.raw


def _derived_proof(item, groups, rate, rate_sentences):
    if _is_rate(item):
        return
    proofs = set()
    for group in groups.values():
        if len(group) == 2 and _direction(item):
            proof = _change_proof(item, *group)
            if proof:
                proofs.add(proof)
        if len(group) > 1:
            proof = _total_proof(item, group)
            if proof:
                proofs.add(proof)
        for src in group:
            if not _same_context(item, src) or _direction(item) != _direction(src):
                continue
            if src.unit == item.unit and item.approximate and not src.approximate:
                if _matches_result(item, src.value):
                    proofs.add(f'반올림  ·  {src.raw} → {item.raw}')
            elif rate and src.period == item.period and {src.unit, item.unit} == {'원', '달러'}:
                if not any(s == src.sentence or (s not in groups and not PERIOD.search(s)) for s in rate_sentences):
                    continue
                if sum(f.unit == src.unit for f in group) != 1 or (src.approximate and not item.approximate):
                    continue
                value = src.value * rate if src.unit == '달러' else src.value / rate
                if value and abs(item.value - value) <= (value * Decimal('.01') if item.approximate else 0):
                    op = '×' if src.unit == '달러' else '÷'
                    result = display_amount(replace(item, value=value))
                    if value != item.value:
                        result += f' (약 {display_amount(item)})'
                    proofs.add(f'환산  ·  {src.raw} {op} {rate:,}원/달러 = {result}')
    return next(iter(proofs)) if len(proofs) == 1 else None


def _comparison_issue(field, item, groups, rate_sentences):
    """Only cite an alternative source sentence when it is unambiguous."""
    related = [src for group in groups.values() for src in group if _same_context(item, src)]
    label, code = display_amount(item), item.key.replace(':', '')
    if _direction(item):
        opposite = {src.sentence for src in related if src.key == item.key and _direction(src) == -_direction(item)}
        if len(opposite) == 1:
            return FactCheck(field, code, f'{label} 증가·감소 방향 확인', opposite.pop(), kind='direction')
    if item.unit in ('원', '달러') and not _is_rate(item):
        foreign = [src for src in related if {src.unit, item.unit} == {'원', '달러'}]
        if len(foreign) == 1 and not any(s.unit == item.unit for s in related):
            reason = '환산 금액 확인' if rate_sentences else '원문에서 적용 환율 확인 불가'
            return FactCheck(field, code, f'{label} · {reason}', foreign[0].sentence)


def money_check(field, text, item, originals):
    code = item.key.replace(':', '')
    label = display_amount(item)
    # A similar amount alone cannot establish the identity of a transaction.
    candidates = [s for s in originals if s.unit == item.unit and item.compatible(s)
                  and not _is_rate(s) and _direction(item) == _direction(s)
                  and s.value and 0 < abs(s.value - item.value) <= s.value * Decimal('.01')]
    if len(candidates) == 1 and item.value:
        src = candidates[0]
        exact = display_amount(src)
        evidence = src.sentence
        contract = all(re.search(r'계약|수주|공급', s) for s in (item.sentence, evidence))
        same_subject = shared_subject(item.sentence, evidence)
        matches = [m for m in FACT.finditer(text) if len(figures(m.group())[0]) == 1
                   and figures(m.group())[0][0].key == item.key]
        if (len(matches) == 1 and same_subject and (contract or item.metric and item.metric == src.metric)
                and not src.approximate and not item.approximate):
            match = matches[0]
            proposed = text[:match.start()] + exact + text[match.end():]
            return FactCheck(field, code, f'금액 확인 · {label} → {exact}', evidence, proposed, 'amount')
        return FactCheck(field, code, f'{label} 원문 금액 확인', evidence)
    return FactCheck(field, code, f'{label} 원문 근거 확인')


SHARE_CHANGE = re.compile(r'점유율(?:은|이|이란)?\s*(\d+(?:\.\d+)?)\s*%\s*(하락|상승|증가|감소)')
SHARE_SOURCE = re.compile(r'점유율(?:은|이)?\s*(\d+(?:\.\d+)?)\s*%\s*에서\s*(\d+(?:\.\d+)?)\s*%\s*로\s*(하락|상승|증가|감소)')


def share_checks(field, text, source):
    for match in SHARE_CHANGE.finditer(text):
        hits = [(s, m) for s in re.split(r'(?<=[.!?])\s+|\n+', source)
                for m in SHARE_SOURCE.finditer(s) if Decimal(m[2]) == Decimal(match[1])]
        if not hits:
            continue
        sentence, original = hits[0]
        proposal = ''
        context = re.split(r'(?<=[.!?])\s+|\n+', text[:match.start()])[-1]
        if len(hits) == 1 and original[3] == match[2] and shared_subject(context, sentence):
            proposal = (text[:match.start(1)] + f'{original[1]}%에서 {original[2]}%로 ' +
                        text[match.start(2):])
        yield FactCheck(field, match[1] + '%', '점유율과 변동률 혼동 의심', sentence, proposal, 'share')


def figure_checks(article, calculations=None):
    source = article.title + '\n' + article.body
    originals, uncertain = figures(source)
    groups = {}
    rate, rate_sentences = _conversion_rate(originals)
    for src in dict.fromkeys(originals):
        if src.unit not in MONEY | {'%', '%p'}:
            continue
        if _is_rate(src):
            continue
        if not figures(src.sentence)[1]:
            groups.setdefault(src.sentence, []).append(src)
    if uncertain:
        value = ', '.join(dict.fromkeys(uncertain))[:100]
        yield FactCheck('', '금액 단위 확인 ' + value, '원문 금액 단위 확인 · ' + value)
    pairs = {(a.key, b.key) for a, b in zip(originals, originals[1:])
             if a.sentence == b.sentence and '에서' in a.sentence}
    for field in ('summary', 'key_point', 'implication'):
        text = getattr(article, field)
        output, invalid = figures(text)
        if invalid:
            value = ', '.join(dict.fromkeys(invalid))[:100]
            yield FactCheck(field, '금액 단위 확인 ' + value, '금액 단위 확인 · ' + value)
        shares = list(share_checks(field, text, article.body))
        yield from shares
        for item in output:
            if item.unit not in MONEY | {'%', '%p'} or supported(item, originals):
                continue
            proof = _derived_proof(item, groups, rate, rate_sentences)
            if proof:
                if calculations is not None:
                    calculations.append((field, proof))
                continue
            comparison = _comparison_issue(field, item, groups, rate_sentences)
            if comparison:
                yield comparison
            elif item.unit in MONEY:
                yield money_check(field, text, item, figures(article.body)[0])
            elif not any(check.code == display_amount(item) for check in shares):
                yield FactCheck(field, item.key.replace(':', ''), display_amount(item) + ' 원문 근거 확인')
        for year in sorted(set(re.findall(r'(?<!\d)(20\d{2})\s*년', text))):
            if not re.search(rf'(?<!\d){year}\s*년', source):
                yield FactCheck(field, year + '년', f'원문에 없는 연도 · {year}년', kind='date')
        for month, day in sorted(set(MONTH_DAY.findall(text)) - set(MONTH_DAY.findall(source))):
            value = f'{month}월 {day}일'
            yield FactCheck(field, value, '원문에 없는 날짜 · ' + value, kind='date')
        if re.search(r'으로부터[^.!?\n]{0,55}공급(?:했|한다|할|했다|하는)', text):
            yield FactCheck(field, '공급자와 수주처 방향 확인', '공급한 회사와 공급받은 회사 확인')
        for first, last in zip(output, output[1:]):
            if first.sentence != last.sentence or first.key == last.key or '에서' not in first.sentence:
                continue
            if (last.key, first.key) in pairs and (first.key, last.key) not in pairs:
                yield FactCheck(field, '변화 방향 확인', '수치의 변화 방향이 원문과 반대', kind='direction')
        if re.search(r'[\u4e00-\u9fff]{3,}', text) and not re.search(r'[\u4e00-\u9fff]{3,}', source):
            yield FactCheck(field, '한국어 문장에 다른 언어 혼입', '다른 언어가 섞인 문장 확인')


def calculation_notes(article):
    notes = []
    for _ in figure_checks(article, notes):
        pass
    return list(dict.fromkeys(notes))


def review_unmatched_figures(article):
    # Keep the stored reason compatible with previous job files.
    codes = dict.fromkeys(check.code for check in figure_checks(article))
    return '원문 대조 필요 · ' + ', '.join(codes)[:160] if codes else ''
