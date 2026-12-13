"""Offline topic screening for public headlines and article excerpts."""
import re

from .cache import NewsCache
from .local_embeddings import load_local_model

MARKET = (
    '반도체 시장 수요와 공급 변화, 메모리 가격과 수출 전망',
    '인공지능 칩과 GPU, HBM 생산 경쟁으로 반도체 기업 실적 성장',
    '글로벌 파운드리와 첨단 공정, 칩 생산 시설 투자 확대',
    '반도체 산업 공급망과 수출 규제, 주요 기업의 기술 경쟁',
)
EQUIPMENT = (
    '반도체 제조 장비 업체가 신규 장비를 개발해 고객사에 공급했다',
    '웨이퍼 세정, 식각, 증착 공정 장비와 노광기 제조사',
    '반도체 후공정 패키징 장비와 검사 장비 공급 계약을 수주했다',
    '첨단 공정 설비 제조 업체가 생산 시설 투자와 기술 개발을 확대한다',
)
CHIPS = re.compile(r'반도체|semiconductor|hbm|웨이퍼|파운드리|d램|dram|낸드|하이닉스|tsmc|'
                   r'메모리|팹리스|엔비디아|인공지능\s*칩|ai\s*칩|gpu|npu|노광기|칩셋', re.I)
TOOLS = re.compile(r'장비|노광기|검사기|테스터|본더|증착기|세정기|식각기|도금기|계측기|프로버')
PROCESS = re.compile(r'미세화|나노미터|공정|수율|본딩|패키징|식각|증착|EUV|포토레지스트|GAA', re.I)


class TopicMatcher:
    def __init__(self, enabled, log, storage=None):
        self.enabled = enabled
        self.log = log
        self.scores = {}
        self.anchors = None
        self.storage = storage
        self.cache_key = NewsCache.key('topic-minilm-v1', MARKET, EQUIPMENT)
        self.cached = None

    def score(self, articles, cancel_check):
        texts = [(a.title + ' ' + a.body[:85]).strip() for a in articles]
        if self.enabled and self.storage and self.cached is None:
            saved = self.storage.get(self.cache_key)
            self.cached = saved if isinstance(saved, dict) else {}
        if self.enabled and self.cached:
            for text in texts:
                pair = self.cached.get(NewsCache.key(text))
                if isinstance(pair, list) and len(pair) == 2 and all(type(v) is float and -1 <= v <= 1 for v in pair):
                    self.scores[text] = tuple(pair)
        pending = list(dict.fromkeys(t for t in texts if t not in self.scores))
        if self.enabled and pending:
            # Each batch is padded to its longest item. Keep similar lengths together.
            pending.sort(key=len)
            self.log(f'기사 분야 분석 중 · 제목과 미리보기 {len(pending)}건')
            for i in range(0, len(pending), 16):
                cancel_check()
                if i and i % 160 == 0:
                    self.log(f'기사 분야 분석 중 · {i}/{len(pending)}건')
                batch = pending[i:i+16]
                try:
                    model = load_local_model()
                    if self.anchors is None:
                        self.anchors = model.encode_batch(list(MARKET + EQUIPMENT)).T
                    values = model.encode_batch(batch) @ self.anchors
                    for text, row in zip(batch, values):
                        self.scores[text] = (float(max(row[:len(MARKET)])), float(max(row[len(MARKET):])))
                except Exception as error:
                    self.enabled = False
                    self.log(f'로컬 분야 분석 실패 · 제목과 본문 기준으로 계속합니다. ({type(error).__name__})')
                    break
            if self.storage and self.enabled:
                # Only keep digests and scores from this search, never the excerpts.
                scores = {NewsCache.key(text): pair for text, pair in self.scores.items()}
                self.storage.put(self.cache_key, scores, 86400)
        return [self.scores.get(text, (0., 0.)) for text in texts]
