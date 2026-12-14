from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import json
import os
import tempfile

CATEGORIES = ('공정 기술', '반도체 시장', '장비 제조사')
DEFAULT_LOCAL_MODEL = 'qwen3.5:4b-q4_K_M'
LOCAL_MODELS = (DEFAULT_LOCAL_MODEL, 'qwen3.5:2b-q4_K_M')
DEFAULT_LOCAL_PORT = 11434
KST = timezone(timedelta(hours=9))


def execution_date() -> date:
    return datetime.now(KST).date()


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


@dataclass
class Settings:
    output_dir: str = ''
    allocation: dict[str, int] = field(default_factory=lambda: dict(zip(CATEGORIES, (2, 3, 3))))
    include_spaces: bool = True
    tolerance_lower: int = 30
    tolerance_upper: int = 50
    summary_mode: str = 'local'
    local_model: str = DEFAULT_LOCAL_MODEL
    local_port: int = DEFAULT_LOCAL_PORT
    semantic_duplicates: bool = True
    deep_search: bool = False

    def validate(self) -> None:
        if set(self.allocation) != set(CATEGORIES) or any(type(n) is not int or n < 0 or n > 8 for n in self.allocation.values()):
            raise ValueError('분야별 기사 수는 0~8 사이의 정수여야 합니다.')
        if sum(self.allocation.values()) != 8:
            raise ValueError('분야별 기사 수의 합계는 8이어야 합니다.')
        for value in (self.tolerance_lower, self.tolerance_upper):
            if type(value) is not int or not 0 <= value <= 100:
                raise ValueError('글자 수 부족·초과 허용치는 각각 0~100자로 설정하세요.')
        if self.summary_mode not in ('local', 'extract'):
            raise ValueError('요약 모드가 올바르지 않습니다.')
        if self.local_model not in LOCAL_MODELS:
            raise ValueError('목록에서 로컬 Ollama 모델을 선택하세요.')
        if type(self.local_port) is not int or not 1 <= self.local_port <= 65535:
            raise ValueError('로컬 Ollama 포트는 1~65535 사이의 정수여야 합니다.')
        if type(self.semantic_duplicates) is not bool or type(self.deep_search) is not bool:
            raise ValueError('의미 유사도 검사 설정이 올바르지 않습니다.')

    def save(self, path: Path) -> None:
        self.validate()
        atomic_json(path, asdict(self))

    @classmethod
    def from_dict(cls, data: dict) -> Settings:
        # Old symmetric tolerance is intentionally replaced by -30/+50.
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})

    @classmethod
    def load(cls, path: Path) -> Settings:
        if not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding='utf-8'))
        obj = cls.from_dict(data)
        obj.validate()
        return obj


@dataclass
class Article:
    title: str
    url: str
    category: str
    published: str
    body: str = ''
    source: str = ''
    author: str = ''
    summary: str = ''
    key_point: str = ''
    implication: str = ''
    mode: str = 'local'
    warnings: list[str] = field(default_factory=list)
    review_required: bool = False
    review_reason: str = ''
    original_draft: dict[str, str] = field(default_factory=dict)
    takeaway: str = ''
    topic: str = ''
    reviewed_at: str = ''
    reviewed_reason: str = ''
    author_manual: bool = False
    approved_length: str = ''


@dataclass
class Job:
    run_date: str
    settings: Settings
    slots: list[Article | None]
    warnings: list[str] = field(default_factory=list)
    report_path: str = ''
    version: int = 1
    pending: list[int] = field(default_factory=list)
    resumable: bool = False

    @property
    def start_date(self) -> date:
        return date.fromisoformat(self.run_date) - timedelta(days=2)

    def categories(self) -> list[str]:
        return [article.category if article else '미지정' for article in self.slots]

    def save(self, path: Path) -> None:
        atomic_json(path, {'schema_version': 1, **asdict(self)})

    @classmethod
    def load(cls, path: Path) -> Job:
        data = json.loads(path.read_text(encoding='utf-8'))
        if data.pop('schema_version', None) != 1:
            raise ValueError('지원하지 않는 작업 파일 형식입니다.')
        settings = Settings.from_dict(data.pop('settings'))
        settings.validate()
        slots = [Article(**a) if a else None for a in data.pop('slots')]
        job = cls(settings=settings, slots=slots, **data)
        date.fromisoformat(job.run_date)
        if len(slots) != 8:
            raise ValueError('작업 파일의 기사 슬롯은 8개여야 합니다.')
        for article in slots:
            if article and (article.category not in CATEGORIES or not job.start_date <= date.fromisoformat(article.published) <= date.fromisoformat(job.run_date)):
                raise ValueError('작업 파일의 기사 분야 또는 발행일이 올바르지 않습니다.')
        if (not isinstance(job.pending, list) or any(type(i) is not int or not 0 <= i < 8 or slots[i] is None
                                                     for i in job.pending) or len(set(job.pending)) != len(job.pending)):
            raise ValueError('진행 중인 기사 목록이 올바르지 않습니다.')
        return job
