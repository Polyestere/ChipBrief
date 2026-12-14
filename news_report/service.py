from __future__ import annotations

from copy import deepcopy
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from .article_messages import MessageFilter, quality, rank_relevance
from .byline import normalize_byline
from .models import Article, CATEGORIES, Job, KST, Settings, execution_date
from .review import check_edit, review_issues, confirmation_kind
from .drafts import best_field, clean_saved_draft
from .figures import review_unmatched_figures
from .news import DuplicateFilter, NewsCollector, article_url_key, check_cancel, exclude_duplicates
from .ppt import build_report
from .summary import Summarizer
from .text_rules import FIELDS, length_issues, mark_review, length_signature


CANDIDATES_PER_CATEGORY = 60
CATEGORY_TARGETS = {'공정 기술': 10, '반도체 시장': 20, '장비 제조사': 15}


@dataclass(frozen=True)
class CandidateBatch:
    run_date: date
    articles: tuple[Article, ...]
    warnings: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()

    @property
    def selection_size(self) -> int:
        return min(8, len(self.articles))

    def accepts_count(self, count: int) -> bool:
        return 1 <= count <= self.selection_size


class ReportService:
    def __init__(self, log=lambda message: None, cancel=None, *, semantic_duplicates=None,
                 local_model_override=None, local_port_override=None, message_model_override=None,
                 quick_search=False):
        self.log = log
        self.cancel = cancel
        self.semantic_duplicates = semantic_duplicates
        self.local_model_override = local_model_override
        self.local_port_override = local_port_override
        self.message_model_override = message_model_override
        self.quick_search = quick_search
        self.filter_warning = ''

    def _duplicate_filter(self, settings: Settings) -> DuplicateFilter:
        enabled = settings.semantic_duplicates if self.semantic_duplicates is None else self.semantic_duplicates
        return DuplicateFilter(enabled, self.log)

    def _apply_local_mode(self, settings: Settings) -> None:
        if self.local_model_override is not None:
            settings.summary_mode = 'local'
            settings.local_model = self.local_model_override
            if self.local_port_override is not None:
                try:
                    settings.local_port = int(self.local_port_override)
                except (TypeError, ValueError):
                    raise ValueError('로컬 Ollama 포트는 1~65535 사이의 정수여야 합니다.') from None

    def _message_filter(self, settings: Settings) -> MessageFilter:
        connection = deepcopy(settings)
        if self.message_model_override:
            connection.local_model = self.message_model_override
        if self.local_port_override is not None:
            try:
                connection.local_port = int(self.local_port_override)
            except (TypeError, ValueError):
                connection.local_port = 0
        return MessageFilter(connection, self.cancel, self.log, quick=self.quick_search)

    def search_candidates(self, settings: Settings) -> CandidateBatch:
        settings.validate()
        today = execution_date()
        duplicate = self._duplicate_filter(settings)
        collector = NewsCollector(Path(settings.output_dir) / '.news_cache', self.log, self.cancel,
                                  duplicate=duplicate)
        candidates, warnings = {}, []
        priority = ['장비 제조사', '공정 기술', '반도체 시장']
        available = priority.copy()
        enabled = duplicate.enabled
        if self.quick_search and enabled:
            self.log('빠른 검색 · 원문 핵심 문장과 기존 분석 결과를 이용해 의미를 비교합니다.')
        for attempt in range(3):
            for category in available.copy():
                check_cancel(self.cancel)
                try:
                    found = collector.candidates(category, today - timedelta(days=2), today, [],
                                                 limit=CANDIDATES_PER_CATEGORY, spread=True)
                except RuntimeError as error:
                    warnings.append(str(error))
                    self.log(str(error))
                    available.remove(category)
                    continue
                for article in found:
                    key = article_url_key(article.url) or article.url
                    previous = candidates.get(key)
                    if not previous or priority.index(article.category) < priority.index(previous.category):
                        candidates[key] = article
                if not collector.has_more(category):
                    available.remove(category)
            if len(warnings) == len(CATEGORIES):
                raise RuntimeError('세 분야의 뉴스 검색에 실패했습니다. 인터넷 연결을 확인하고 다시 실행하세요.')
            distinct, excluded = [], []
            self.log(f'중복 검사 중 · 원문 {len(candidates)}건')
            for article in sorted(candidates.values(), key=quality, reverse=True):
                check_cancel(self.cancel)
                match = next((old for old in distinct if duplicate(article, old)), None)
                if match:
                    excluded.append(f'{article.title} → {match.title}')
                else:
                    distinct.append(article)
            messages = self._message_filter(settings)
            if enabled:
                distinct = messages.filter(distinct)
                excluded.extend(messages.excluded)
            counts = Counter(item.category for item in distinct)
            self.log('중복 제외 후 후보 · ' + ' / '.join(f'{name} {counts[name]}건' for name in CATEGORIES))
            available = [name for name in available if counts[name] < CATEGORY_TARGETS.get(name, 0)]
            if not available or attempt == 2:
                break
            self.log(f'{", ".join(available)} · 다음 후보를 추가 수집합니다.')
        if not enabled:
            warnings.append('설정에서 의미 비교가 꺼져 있어 기본 중복 검사만 적용했습니다.')
        elif messages.warning:
            warnings.append(messages.warning)
        check_cancel(self.cancel)
        self.log(f'후보 정렬 중 · {len(distinct)}건')
        ranked = rank_relevance(distinct, enabled, self.log)
        check_cancel(self.cancel)
        return CandidateBatch(today, tuple(ranked), tuple(warnings), tuple(excluded))

    def generate_selected(self, settings: Settings, batch: CandidateBatch, indices: list[int]) -> tuple[Job, Path]:
        settings.validate()
        count = len(indices)
        if not batch.accepts_count(count):
            if not batch.articles:
                raise ValueError('생성할 기사가 없습니다.')
            raise ValueError(f'기사를 1건 이상, 최대 {batch.selection_size}건까지 선택하세요.')
        if (any(type(index) is not int or not 0 <= index < len(batch.articles) for index in indices)
                or len(set(indices)) != count):
            raise ValueError('후보 목록에서 서로 다른 기사를 선택하세요.')
        selected = [batch.articles[index] for index in indices]
        if any(article.category not in CATEGORIES
               or not batch.run_date - timedelta(days=2) <= date.fromisoformat(article.published) <= batch.run_date
               for article in selected):
            raise ValueError('선택한 기사의 분야 또는 발행일이 올바르지 않습니다.')
        work = deepcopy(settings)
        # Keep click order within each section. Old preferences never reserve slides.
        selected.sort(key=lambda article: CATEGORIES.index(article.category))
        if count == 8:
            counts = Counter(article.category for article in selected)
            work.allocation = {category: counts[category] for category in CATEGORIES}
        job = Job(batch.run_date.isoformat(), work, [None] * 8)
        for position, article in enumerate(selected):
            job.slots[position] = mark_review(deepcopy(article), work, '작성 대기 중')
            job.pending.append(position)
        if count < 8:
            job.warnings.append(f'선택한 기사 {count}건 · 마지막 {8-count}장은 비워 둡니다.')
        job.resumable = True
        return self.resume(job, self._start_progress(job))

    def resume(self, original: Job, progress: Path):
        if not original.resumable or original.report_path:
            raise ValueError('이어서 작성할 기사가 없습니다.')
        job = deepcopy(original)
        self._apply_local_mode(job.settings)
        summarizer = Summarizer(job.settings, self.cancel, self.log)
        if job.pending:
            summarizer.validate()
        for index in job.pending.copy():
            self._write_article(job, index, job.slots[index], summarizer, progress)
        return self._finish_generation(job, progress)

    def _start_progress(self, job: Job) -> Path:
        progress = Path(job.settings.output_dir) / '.progress' / f'{job.run_date}_{uuid4().hex[:12]}.job.json'
        job.save(progress)
        self.log(f'진행 중 작업 저장: {progress.resolve()}')
        return progress

    def _write_article(self, job, index, article, summarizer, progress):
        check_cancel(self.cancel)
        self.log(f'기사 정리 중: {article.title}')
        job.slots[index] = mark_review(article, job.settings, '작성 중인 기사입니다.')
        try:
            article = summarizer.summarize(article)
        except ValueError as error:
            mark_review(article, job.settings, str(error))
            self.log(f'검토 필요: {error} — {article.title}')
        except Exception:
            mark_review(article, job.settings, '요약이 중단되었습니다. 이 기사만 다시 시도할 수 있습니다.')
            job.save(progress)
            self.log(f'중단 전 작업 보존: {progress.resolve()}')
            raise
        job.slots[index] = article
        if index in job.pending:
            job.pending.remove(index)
        job.save(progress)

    def _finish_generation(self, job: Job, progress: Path) -> tuple[Job, Path]:
        check_cancel(self.cancel)
        result = self.publish(job)
        result[0].save(progress)
        return result

    def generate(self, settings: Settings) -> tuple[Job, Path]:
        settings.validate()
        summarizer = Summarizer(settings, self.cancel, self.log)
        summarizer.validate()
        job = Job(execution_date().isoformat(), deepcopy(settings), [None] * 8)
        progress = self._start_progress(job)
        duplicate = self._duplicate_filter(settings)
        collector = NewsCollector(Path(settings.output_dir) / '.news_cache', self.log, self.cancel,
                                  duplicate=duplicate)
        selected: list[Article] = []
        offset = 0
        for category in CATEGORIES:
            count = settings.allocation[category]
            if not count:
                continue
            candidates = collector.candidates(category, job.start_date, date.fromisoformat(job.run_date), selected, limit=count+3)
            candidates = exclude_duplicates(candidates, selected, duplicate)
            written = 0
            for article in candidates:
                if written >= count:
                    break
                self._write_article(job, offset + written, article, summarizer, progress)
                selected.append(job.slots[offset + written])
                written += 1
            if written < count:
                job.warnings.append(f'{category}: 요청 {count}개 중 {written}개 확보. {count-written}개 슬롯은 비워 둡니다.')
            offset += count
        return self._finish_generation(job, progress)

    def alternatives(self, job: Job, index: int, category: str | None = None) -> list[Article]:
        if not 0 <= index < 8:
            raise ValueError('기사 슬롯 번호가 올바르지 않습니다.')
        category = job.categories()[index] if category is None else category
        if category not in CATEGORIES:
            raise ValueError('공정 기술, 반도체 시장, 장비 제조사 중 교체할 분야를 선택하세요.')
        exclude = [a for a in job.slots if a]
        duplicate = self._duplicate_filter(job.settings)
        collector = NewsCollector(Path(job.settings.output_dir) / '.news_cache', self.log, self.cancel,
                                  duplicate=duplicate)
        candidates = []
        self.filter_warning = ''
        for _ in range(3):
            more = collector.candidates(category, job.start_date, date.fromisoformat(job.run_date), exclude,
                                        limit=CANDIDATES_PER_CATEGORY, spread=True)
            candidates.extend(more)
            filtered = exclude_duplicates(sorted(candidates, key=quality, reverse=True), exclude, duplicate)
            if duplicate.enabled:
                messages = self._message_filter(job.settings)
                filtered = messages.filter(filtered, exclude)
                self.filter_warning = messages.warning
            if len(filtered) >= CATEGORY_TARGETS.get(category, 0) or not collector.has_more(category):
                break
        if len(filtered) < len(candidates):
            self.log(f'대체 후보 중복 {len(candidates)-len(filtered)}개 제외 · 남은 후보 {len(filtered)}개')
        return rank_relevance(filtered, duplicate.enabled, self.log)

    def replace_article(self, job: Job, index: int, candidate: Article) -> tuple[Job, Path]:
        if not 0 <= index < 8:
            raise ValueError('기사 슬롯 번호가 올바르지 않습니다.')
        if candidate.category not in CATEGORIES:
            raise ValueError('선택한 기사의 분야가 올바르지 않습니다.')
        if not job.start_date <= date.fromisoformat(candidate.published) <= date.fromisoformat(job.run_date):
            raise ValueError('선택한 기사가 기존 보고서 검색 기간을 벗어났습니다.')
        duplicate = self._duplicate_filter(job.settings)
        existing = [old for old in job.slots if old]
        if any(duplicate(candidate, old) for old in existing):
            raise ValueError('현재 보고서에 이미 포함된 기사입니다.')
        if duplicate.enabled and not self._message_filter(job.settings).filter([candidate], existing):
            raise ValueError('현재 보고서의 기사와 핵심 메시지가 겹칩니다.')
        new_job = deepcopy(job)
        self._apply_local_mode(new_job.settings)
        if self.semantic_duplicates is not None:
            new_job.settings.semantic_duplicates = self.semantic_duplicates
        article = deepcopy(candidate)
        summarizer = Summarizer(new_job.settings, self.cancel, self.log)
        summarizer.validate()
        try:
            article = summarizer.summarize(article)
        except ValueError as error:
            mark_review(article, new_job.settings, str(error))
        new_job.slots[index] = article
        # Recompute shortages so filled empty slots don't retain outdated warnings.
        new_job.warnings = [f'{i+1}번 슬롯: 기사 미확보' for i, a in enumerate(new_job.slots) if a is None]
        new_job.version += 1
        check_cancel(self.cancel)
        return self.publish(new_job)

    def retry_article(self, job: Job, index: int) -> tuple[Job, Path]:
        if not 0 <= index < 8 or job.slots[index] is None:
            raise ValueError('재시도할 기사를 선택하세요.')
        work = deepcopy(job)
        self._apply_local_mode(work.settings)
        if work.settings.summary_mode != 'local':
            work.settings.summary_mode = 'local'
        summarizer = Summarizer(work.settings, self.cancel, self.log)
        summarizer.validate()
        article = work.slots[index]
        previous = job.slots[index]
        # A manual edit stays local. An explicit AI retry starts from public text,
        # instead of uploading any text the user entered into the manual editor.
        if article.mode in ('manual', 'extract') or not article.review_required:
            for key in FIELDS:
                setattr(article, key, '')
        article.reviewed_at = article.reviewed_reason = article.approved_length = ''
        article.review_required = True
        try:
            work.slots[index] = summarizer.summarize(article)
            if previous.mode == 'local' and not previous.review_required:
                # An explicit retry can start from scratch. Compare before committing it.
                result = work.slots[index]
                for key in FIELDS:
                    chosen = best_field(result, work.settings, key, getattr(result, key), getattr(previous, key))
                    setattr(result, key, chosen)
                mark_review(result, work.settings, review_unmatched_figures(result))
        except ValueError as error:
            if previous.mode == 'local' and not previous.review_required:
                article = work.slots[index] = deepcopy(previous)
            mark_review(article, work.settings, str(error))
        work.version += 1
        check_cancel(self.cancel)
        return self.publish(work)

    def update_article(self, job: Job, index: int, values: dict[str, str], *, allow_review=False,
                       author=None, approve_short=False) -> tuple[Job, Path]:
        if not 0 <= index < 8 or job.slots[index] is None:
            raise ValueError('수정할 기사를 선택하세요.')
        if set(values) != set(FIELDS) or any(not isinstance(value, str) for value in values.values()):
            raise ValueError('요약·핵심포인트·시사점을 입력하세요.')
        work = deepcopy(job)
        article = work.slots[index]
        if author is not None and author != article.author:
            if not isinstance(author, str) or len(author) > 60 or '\n' in author or '\r' in author:
                raise ValueError('기자명은 60자 이내 한 줄로 입력하세요.')
            article.author, article.author_manual = author.strip(), True
            if not approve_short and all(values[k].replace('\r\n', '\n') == getattr(article, k).replace('\r\n', '\n') for k in FIELDS):
                # Correcting only the byline must preserve unresolved content checks.
                work.version += 1
                check_cancel(self.cancel)
                return self.publish(work)
        for key in FIELDS:
            setattr(article, key, values[key].strip())
        check_edit(article, work.settings)
        if approve_short:
            if job.slots[index].mode == 'extract' or confirmation_kind(article, work.settings) != 'short':
                raise ValueError('분량 부족 외의 검토 항목을 먼저 해결하세요.')
            return self.confirm_review(work, index)
        if article.review_required and not allow_review:
            raise ValueError('작성 내용을 확인하세요.\n' + '\n'.join(
                issue.label for issue in review_issues(article, work.settings)))
        work.version += 1
        check_cancel(self.cancel)
        return self.publish(work)

    def confirm_review(self, job: Job, index: int) -> tuple[Job, Path]:
        if not 0 <= index < len(job.slots) or not job.slots[index]:
            raise ValueError('검토할 기사를 선택하세요.')
        work = deepcopy(job)
        article = work.slots[index]
        kind = confirmation_kind(article, work.settings)
        if not kind or index in work.pending:
            raise ValueError('미작성, 초과 분량, 원문 수치 등 다른 검토 사유를 먼저 확인하세요.')
        article.reviewed_at = datetime.now(KST).isoformat(timespec='seconds')
        article.reviewed_reason = ('분량 부족 승인 · ' if kind == 'short' else '') + article.review_reason
        article.approved_length = length_signature(article, work.settings) if kind == 'short' else ''
        article.review_required = False
        article.review_reason = ''
        work.version += 1
        check_cancel(self.cancel)
        return self.publish(work)

    def publish(self, job: Job) -> tuple[Job, Path]:
        output = Path(job.settings.output_dir)
        output.mkdir(parents=True, exist_ok=True)
        stem = f'ChipBrief({job.run_date.replace("-", ".")})'
        version = job.version
        while True:
            suffix = '' if version == 1 else f'_v{version}'
            target = output / f'{stem}{suffix}.pptx'
            sidecar = target.with_suffix('.job.json')
            if not target.exists() and not sidecar.exists():
                break
            version += 1
        working = deepcopy(job)
        working.resumable = False
        working.pending.clear()
        for article in working.slots:
            if article:
                normalize_byline(article)
                clean_saved_draft(article, working.settings)
            if article and not article.review_required and (length_issues(article, working.settings) or article.mode == 'extract'):
                mark_review(article, working.settings)
        working.version = version
        working.report_path = str(target.resolve())
        try:
            self.log('PPT 작성 및 결과 검증 중')
            extra = build_report(working, target)
            working.warnings = list(dict.fromkeys(working.warnings + extra))
            # Persist portable paths in the JSON while keeping absolute paths in memory.
            portable = deepcopy(working)
            portable.report_path = target.name
            portable.save(sidecar)
        except Exception:
            # These paths were reserved by this operation and did not exist beforehand.
            target.unlink(missing_ok=True)
            sidecar.unlink(missing_ok=True)
            raise
        self.log(f'저장 완료: {target.name}')
        return working, sidecar.resolve()


def open_job(path: Path) -> Job:
    job = Job.load(path)
    for article in job.slots:
        if article:
            normalize_byline(article)
            clean_saved_draft(article, job.settings)
        if article and not article.review_required and (length_issues(article, job.settings) or article.mode == 'extract'):
            mark_review(article, job.settings)
    if job.report_path and not Path(job.report_path).is_absolute():
        job.report_path = str((path.parent / job.report_path).resolve())
    # Subsequent versions are saved next to the opened bundle, including after a move.
    destination = path.parent.parent if path.parent.name == '.progress' else path.parent
    job.settings.output_dir = str(destination.resolve())
    return job
