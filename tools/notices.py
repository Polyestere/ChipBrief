from importlib import metadata
from pathlib import Path
import sys
from urllib.request import urlopen
from fetch_local_model import MODEL_URL


def package_notices(target) -> None:
    with urlopen('https://www.apache.org/licenses/LICENSE-2.0.txt', timeout=30) as source:
        apache_license = source.read().decode('utf-8')
    notices = ['Bundled model: sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2',
               f'Model source: {MODEL_URL}', 'License: Apache-2.0', apache_license]
    python_license = Path(sys.base_prefix) / 'LICENSE.txt'
    if python_license.is_file():
        notices.extend(['Python', python_license.read_text(encoding='utf-8', errors='replace')])
    seen = set()
    for package in metadata.distributions():
        for relative in package.files or ():
            filename = relative.name.lower()
            if 'license' not in filename and 'notice' not in filename and 'copying' not in filename:
                continue
            if not any(part.endswith('.dist-info') for part in relative.parts) and 'thirdpartynotice' not in filename:
                continue
            content = package.locate_file(relative)
            if content.is_file() and content not in seen:
                seen.add(content)
                notices.extend([f'{package.metadata["Name"]} — {relative.name}',
                                content.read_text(encoding='utf-8', errors='replace')])
    (target / 'ThirdPartyNotices.txt').write_text('\n\n'.join(notices), encoding='utf-8')
