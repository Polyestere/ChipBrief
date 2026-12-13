"""Fetch the pinned model assets for a developer checkout or release build."""
from hashlib import file_digest, sha256
from pathlib import Path
import os
import tempfile
from urllib.request import urlopen

MODEL_URL = ('https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'
             '/resolve/e8f8c211226b894fcb81acc59f3b34ba3efd5f42/')
ASSETS = {
    'model.onnx': ('onnx/model_quint8_avx2.onnx', 118453870,
                   '98a01d88b7de996cdea58c32ca71208c09968d143798814b2ea09d3439dc334f'),
    'tokenizer.json': ('tokenizer.json', 9081518,
                       '2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8'),
}


def fetch_model(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, (asset, total, expected) in ASSETS.items():
        destination = folder / name
        if destination.is_file():
            with destination.open('rb') as existing:
                if file_digest(existing, 'sha256').hexdigest() == expected:
                    continue
        print(f'Fetching {name} ({total / 1_000_000:.1f} MB)', flush=True)
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as output:
            temp = Path(output.name)
        try:
            digest = sha256()
            received = 0
            with urlopen(MODEL_URL + asset, timeout=45) as source, temp.open('wb') as output:
                while block := source.read(1024 * 1024):
                    received += len(block)
                    if received > total:
                        raise ValueError(f'Unexpected size for {name}')
                    digest.update(block)
                    output.write(block)
            if received != total or digest.hexdigest() != expected:
                raise ValueError(f'Integrity check failed for {name}')
            os.replace(temp, destination)
        finally:
            temp.unlink(missing_ok=True)


if __name__ == '__main__':
    fetch_model(Path(__file__).resolve().parents[1] / '.build' / 'local_model')
