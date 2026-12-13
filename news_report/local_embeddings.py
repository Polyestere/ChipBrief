"""Offline sentence embeddings for news selection and duplicate checks."""
from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path
import sys


def model_folder() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(sys._MEIPASS) / 'local_model'
    return Path(__file__).resolve().parents[1] / '.build' / 'local_model'


@lru_cache(maxsize=1)
def _runtime():
    try:
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer
        return np, ort, Tokenizer
    except Exception as error:
        # Do not retry a failed native import from a worker while stdin is blocked.
        return str(error)


def prepare_runtime():
    runtime = _runtime()
    if isinstance(runtime, str):
        raise RuntimeError(runtime)
    return runtime


class LocalEmbeddings:
    def __init__(self, folder: Path):
        np, ort, Tokenizer = prepare_runtime()

        self.np = np
        self.tokenizer = Tokenizer.from_file(str(folder / 'tokenizer.json'))
        self.tokenizer.enable_truncation(max_length=128, stride=16)
        self.pad_id = self.tokenizer.token_to_id('<pad>')
        options = ort.SessionOptions()
        options.intra_op_num_threads = min(4, max(1, (os.cpu_count() or 2) // 2))
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(folder / 'model.onnx'), options,
                                            providers=['CPUExecutionProvider'])
        self.input_names = {item.name for item in self.session.get_inputs()}

    @lru_cache(maxsize=192)
    def encode(self, title: str, body: str):
        # Keep the first paragraphs separate and include overflow within the
        # model's token limit. A long title never hides the article body.
        chunks = []
        for paragraph in body[:5000].splitlines():
            if paragraph.strip():
                encoded = self.tokenizer.encode(paragraph)
                chunks.extend([encoded, *encoded.overflowing])
            if len(chunks) >= 10:
                break
        if not chunks:
            chunks = [self.tokenizer.encode(title)]
        chunks = chunks[:10]
        return self._vectors(chunks)

    def encode_batch(self, texts):
        # One truncated vector per headline and excerpt, with independent padding.
        return self._vectors(self.tokenizer.encode_batch(texts))

    def _vectors(self, chunks):
        length = max(len(chunk.ids) for chunk in chunks)
        for chunk in chunks:
            chunk.pad(length, pad_id=self.pad_id, pad_token='<pad>')
        np = self.np
        ids = np.asarray([chunk.ids for chunk in chunks], dtype=np.int64)
        mask = np.asarray([chunk.attention_mask for chunk in chunks], dtype=np.int64)
        inputs = {'input_ids': ids, 'attention_mask': mask}
        if 'token_type_ids' in self.input_names:
            inputs['token_type_ids'] = np.zeros_like(ids)
        hidden = self.session.run(None, inputs)[0]
        masked = mask[..., None]
        pooled = (hidden * masked).sum(axis=1) / masked.sum(axis=1).clip(1)
        return pooled / np.linalg.norm(pooled, axis=1, keepdims=True).clip(1e-9)

    def score(self, left, right) -> float:
        matrix = self.encode(left.title, left.body[:5000]) @ self.encode(right.title, right.body[:5000]).T
        # Require agreement in both directions, rather than a single matching
        # paragraph that may be background shared by unrelated articles.
        return float(min(matrix.max(axis=0).mean(), matrix.max(axis=1).mean()))


@lru_cache(maxsize=1)
def load_local_model() -> LocalEmbeddings:
    return LocalEmbeddings(model_folder())
