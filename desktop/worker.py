"""Transport-independent commands for the WPF client. Keep article identity in Python."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from threading import Event, Lock, Thread
from uuid import uuid4

from news_report.demo import sample_batch
from news_report.diagnostics import check_environment
from news_report.figures import calculation_notes
from news_report.local_ai import LocalAI
from news_report.local_embeddings import prepare_runtime
from news_report.models import (CATEGORIES, LOCAL_MODELS, Settings, execution_date)
from news_report.news import Cancelled
from news_report.review import confirmation_kind, review_issues, suggest_field
from news_report.service import ReportService, open_job
from news_report.text_rules import FIELDS, LABELS

ROOT = Path(__file__).resolve().parents[1]
CONFIG = Path(os.environ.get('LOCALAPPDATA', Path.home() / '.config')) / 'ChipBrief'
EDITABLE = ('output_dir', 'summary_mode', 'include_spaces',
            'tolerance_lower', 'tolerance_upper', 'local_model', 'local_port', 'semantic_duplicates', 'deep_search')


def public_settings(settings):
    return {key: getattr(settings, key) for key in EDITABLE}


def defaults():
    if getattr(sys, 'frozen', False):
        return Settings(output_dir=str(Path.home() / 'Documents' / 'ChipBrief'), summary_mode='local')
    return Settings(output_dir=str(ROOT / 'outputs'),
                    summary_mode='local')


def candidates(articles):
    return [dict(id=i, title=a.title, category=a.category, published=a.published, source=a.source,
                 takeaway=a.takeaway, url=a.url, preview=a.body[:1600]) for i, a in enumerate(articles)]


def slot_view(i, article, settings, pending=False):
    data = dict(index=i, slide=i+3, title='기사 선택 가능', status='빈 슬롯', category='미지정', issues=[])
    if article is None:
        return data
    issues = review_issues(article, settings)
    kind = '' if pending else confirmation_kind(article, settings)
    status = issues[0].status if issues else ('검토 완료' if article.reviewed_at else '정상')
    data.update(status=status, issues=[asdict(issue) for issue in issues],
                can_confirm=bool(kind), short_approval=kind == 'short',
                calculations=[f'{LABELS[key]} · {value}' for key, value in calculation_notes(article)],
                **{key: getattr(article, key) for key in
                   ('title', 'category', 'published', 'source', 'author', 'body', 'url', 'warnings', *FIELDS)})
    return data


class Commands:
    def __init__(self, folder=CONFIG):
        self.path = folder / 'settings-wpf.json'
        self.settings = defaults()
        self.job = self.batch = self.options = None
        self.job_id = self.batch_id = None
        self.sample = False

    def preferences(self, values):
        result = deepcopy(self.settings)
        for name in EDITABLE:
            if name in values:
                setattr(result, name, values[name])
        if result.summary_mode not in ('local', 'extract'):
            raise ValueError('로컬 AI 요약 또는 원문 발췌를 선택하세요.')
        result.validate()
        return result

    def show(self, result):
        job, path = result
        digest = sha256(path.read_bytes()).hexdigest()
        view = [slot_view(i, a, job.settings, i in job.pending) for i, a in enumerate(job.slots)]
        self.job = job
        self.job_id = uuid4().hex
        self.options = None
        return dict(job_id=self.job_id, digest=digest, version=job.version, run_date=job.run_date, slots=view,
                    report=job.report_path, path=str(path), warnings=job.warnings,
                    settings=public_settings(job.settings))

    def execute(self, method, p, log, cancel):
        if method == 'hello':
            previous = self.path.with_name('settings.json')
            source = self.path if self.path.is_file() else previous
            if source.is_file():
                try:
                    self.settings = Settings.load(source)
                except (ValueError, OSError, TypeError, KeyError):
                    log('설정 파일을 읽지 못해 기본값을 표시합니다.')
            return dict(protocol=1, settings=public_settings(self.settings), defaults=public_settings(defaults()),
                        today=execution_date().isoformat(), categories=CATEGORIES, models=LOCAL_MODELS)

        s = self.preferences(p.get('settings', {}))
        if method == 'save':
            s.save(self.path)
            self.settings = s
            return {}
        if method == 'diagnose':
            return dict(message=check_environment(s, cancel, log))
        if method == 'connect':
            LocalAI(s.local_model, s.local_port, cancel, log).validate()
            return dict(message=f'{s.local_model} 연결 확인')
        service = ReportService(log, cancel, semantic_duplicates=s.semantic_duplicates, quick_search=not s.deep_search,
                                local_model_override=s.local_model if s.summary_mode == 'local' or method == 'retry' else None,
                                local_port_override=s.local_port, message_model_override=s.local_model)
        if method in ('search', 'demo', 'generate'):
            if not s.output_dir.strip():
                raise ValueError('설정에서 결과 저장 폴더를 지정하세요.')
            if method in ('search', 'demo'):
                self.batch = sample_batch() if method == 'demo' else service.search_candidates(s)
                self.sample = method == 'demo'
                self.batch_id = uuid4().hex
                return dict(batch_id=self.batch_id, run_date=self.batch.run_date.isoformat(),
                            rows=candidates(self.batch.articles), excluded=self.batch.excluded,
                            warnings=self.batch.warnings)
            if not self.batch or self.batch_id != p.get('batch_id'):
                raise ValueError('후보 목록이 변경되었습니다. 기사를 다시 검색하세요.')
            if self.batch.run_date != execution_date():
                raise ValueError('실행일이 바뀌었습니다. 최근 기사를 다시 검색하세요.')
            if self.sample:
                s.summary_mode = 'extract'
                service.local_model_override = None
            return self.show(service.generate_selected(s, self.batch, p['indices']))

        if method in ('open', 'resume', 'restore'):
            path = Path(p['path']).resolve()
            if not path.name.endswith('.job.json'):
                raise ValueError('작업 파일(.job.json)을 선택하세요.')
            if method == 'restore' and sha256(path.read_bytes()).hexdigest() != p.get('digest'):
                raise ValueError('작업 파일의 내용이 바뀌었습니다. 기존 작업 열기에서 파일을 다시 선택하세요.')
            job = open_job(path)
            if method == 'resume':
                if not job.resumable or job.report_path:
                    raise ValueError('진행 중인 작업을 선택하세요.')
                job.settings.summary_mode = s.summary_mode
                return self.show(service.resume(job, path))
            if job.resumable and not job.report_path:
                raise ValueError('진행 중인 파일은 ‘중단된 작업 이어서 작성’으로 열어 주세요.')
            if method == 'restore':
                if sha256(path.read_bytes()).hexdigest() != p['digest']:
                    raise ValueError('다시 연결하는 동안 작업 파일이 변경되었습니다.')
                self.job, self.job_id, self.options = job, uuid4().hex, None
                return dict(job_id=self.job_id)
            return self.show((job, path))

        if not self.job or p.get('job_id') != self.job_id:
            raise ValueError('현재 보고서를 다시 열어 주세요.')
        job, i = deepcopy(self.job), p['index']
        if type(i) is not int or not 0 <= i < len(job.slots):
            raise ValueError('슬라이드를 선택하세요.')
        if method == 'alternatives':
            rows = service.alternatives(job, i, p['category'])
            token = uuid4().hex
            self.options = (token, i, rows)
            return dict(token=token, rows=candidates(rows), warning=service.filter_warning)
        if method == 'replace':
            choice = p['choice']
            if (not self.options or self.options[:2] != (p['token'], i) or type(choice) is not int
                    or not 0 <= choice < len(self.options[2])):
                raise ValueError('대체 기사 목록을 다시 확인하세요.')
            job.settings.summary_mode = s.summary_mode
            return self.show(service.replace_article(job, i, self.options[2][choice]))
        if method == 'edit':
            return self.show(service.update_article(job, i, p['values'], allow_review=p.get('draft') is True,
                                                    approve_short=p.get('approve_short') is True,
                                                    author=p.get('author')))
        if method == 'confirm':
            return self.show(service.confirm_review(job, i))
        if method == 'retry':
            return self.show(service.retry_article(job, i))
        if method == 'suggest':
            article = job.slots[i]
            issue = review_issues(article, job.settings)[p['issue']]
            if not issue.field:
                raise ValueError('직접 수정하거나 AI 재시도를 사용하세요.')
            client = LocalAI(s.local_model, s.local_port, cancel, log)
            return dict(field=issue.field, text=issue.suggestion or suggest_field(client, article, job.settings, issue))
        raise ValueError('지원하지 않는 작업입니다.')


class Session:
    """One mutating command at a time. The reader stays available for cancellation."""
    def __init__(self, commands, send):
        self.commands = commands
        self.send = send
        self.lock = Lock()
        self.active = None

    def receive(self, request):
        ident = request['id']
        with self.lock:
            if request['method'] == 'cancel':
                if self.active and self.active[0] == ident:
                    self.active[1].set()
                return
            if self.active:
                self.send(dict(id=ident, type='error', message='이전 작업이 진행 중입니다.'))
                return
            cancel = Event()
            task = Thread(target=self.perform, args=(request, cancel))
            self.active = (ident, cancel, task)
            task.start()

    def perform(self, request, cancel):
        ident = request['id']

        def progress(text):
            self.send(dict(id=ident, type='progress', message=str(text)))

        try:
            value = self.commands.execute(request['method'], request.get('params', {}), progress, cancel)
            answer = dict(type='result', data=value)
        except Cancelled:
            answer = dict(type='cancelled', message='작업을 취소했습니다.')
        except Exception as error:
            answer = dict(type='error', message=str(error) or type(error).__name__)
        with self.lock:
            self.active = None
            self.send(dict(id=ident, **answer))

    def stop(self):
        with self.lock:
            task = self.active
        if task:
            task[1].set()
            task[2].join()


def main():
    # Reserve stdout for frames. Library diagnostics must not corrupt the stream.
    output = sys.stdout.buffer
    sys.stdout = sys.stderr
    # On Windows, loading NumPy's native extension in a worker can block until
    # the main thread returns from its stdin read. Load libraries before reading.
    # The actual ONNX session and weights remain lazy.
    if os.name == 'nt':
        try:
            prepare_runtime()
        except RuntimeError as error:
            print(f'문장 비교 라이브러리 준비 실패: {error}', file=sys.stderr)
    writing = Lock()

    def send(frame):
        line = json.dumps(frame, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'
        with writing:
            output.write(line)
            output.flush()

    session = Session(Commands(), send)
    try:
        for line in sys.stdin.buffer:
            try:
                frame = json.loads(line)
                if (not isinstance(frame, dict) or type(frame.get('id')) is not int
                        or not isinstance(frame.get('method'), str) or not isinstance(frame.get('params', {}), dict)):
                    raise ValueError()
                session.receive(frame)
            except (ValueError, TypeError):
                send(dict(id=0, type='error', message='잘못된 요청 형식입니다.'))
    finally:
        session.stop()


if __name__ == '__main__':
    main()
