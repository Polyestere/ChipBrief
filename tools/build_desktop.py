"""Build the complete CPU edition."""
import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.request import urlopen

from notices import package_notices
from fetch_local_model import fetch_model

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / '.build' / 'release22'
APP = BUILD / 'app' / 'NewsWorker'
VERSION = '2.2.0'
NET_RUNTIME = '8.0.31'
MANIFEST = 'library/qwen3.5/4b-q4_K_M'
PRIMARY_HASH = '0bfd9b30a103a15f8293afaf1846a5073890afad5248553f3ea978626372c586'


def checksum(path):
    with path.open('rb') as fp:
        return file_digest(fp, 'sha256').hexdigest()


def stage_ai(src):
    runtime = src if (src / 'ollama.exe').is_file() else src / 'ollama-v0.40.21'
    model = src / 'models'
    files = {Path('ollama.exe'): runtime / 'ollama.exe'}
    for file in (runtime / 'lib' / 'ollama').iterdir():
        if file.is_file():
            files[file.relative_to(runtime)] = file
    primary = model / 'manifests/registry.ollama.ai' / MANIFEST
    if checksum(primary) != PRIMARY_HASH:
        raise ValueError('Unexpected Qwen 3.5 4B manifest')
    manifest = json.loads(primary.read_bytes())
    secondary = model / 'manifests-v2/ollama.com' / MANIFEST
    for item in [manifest['config'], *manifest['layers']]:
        digest = item['digest'].split(':')[1]
        blob = model / 'blobs' / ('sha256-' + digest)
        if blob.stat().st_size != item['size'] or checksum(blob) != digest:
            raise ValueError(f'Invalid model blob: {blob.name}')
        files[blob.relative_to(src)] = blob
    if not any(item['digest'] == 'sha256:' + checksum(secondary) for item in manifest['layers']):
        raise ValueError('Unexpected v2 manifest')
    for file in (primary, secondary):
        files[file.relative_to(src)] = file
    dest = BUILD / 'ai'
    for relative, original in files.items():
        target = dest / relative
        target.parent.mkdir(exist_ok=True, parents=True)
        if not target.exists() or checksum(target) != checksum(original):
            shutil.copyfile(original, target)
    license_file = ROOT / '.build/compiler/Ollama-LICENSE.txt'
    license_file.parent.mkdir(parents=True, exist_ok=True)
    if not license_file.is_file():
        with urlopen('https://raw.githubusercontent.com/ollama/ollama/v0.40.21/LICENSE', timeout=30) as response:
            license_file.write_bytes(response.read())
    shutil.copyfile(license_file, dest / 'Ollama-LICENSE.txt')
    extra = {f.relative_to(dest) for f in dest.rglob('*') if f.is_file()} - set(files) - {Path('Ollama-LICENSE.txt')}
    if extra:
        raise ValueError(f'Unexpected files in staging folder: {extra}')


def make_icon():
    from PIL import Image, ImageDraw
    icon = Image.new('RGBA', (256, 256))
    pen = ImageDraw.Draw(icon)
    pen.rounded_rectangle((4, 4, 252, 252), radius=55, fill='#142946')
    pen.rounded_rectangle((42, 43, 214, 212), radius=19, fill='#F5FAFF')
    pen.rectangle((65, 68, 191, 85), fill='#1857B6')
    for x, top, color in [(66, 153, '#71B8FF'), (110, 130, '#2373D7'), (154, 106, '#008873')]:
        pen.rounded_rectangle((x, top, x+34, 185), radius=5, fill=color)
    icon.save(BUILD / 'Report.ico', sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])


def build_app():
    make_icon()
    model = ROOT / '.build/local_model'
    fetch_model(model)
    subprocess.run([
        sys.executable, '-m', 'PyInstaller', '--noconfirm', '--console', '--onedir',
        '--icon', str(BUILD / 'Report.ico'),
        '--name', 'NewsWorker', '--distpath', str(APP.parent), '--paths', str(ROOT),
        '--workpath', str(BUILD / 'pyinstaller'), '--specpath', str(BUILD),
        '--add-data', f'{model};local_model', '--add-data', f'{ROOT / "news_report/manual"};news_report/manual',
        '--collect-data', 'justext', '--collect-data', 'trafilatura', '--collect-data', 'tld',
        str(ROOT / 'desktop/worker.py'),
    ], cwd=ROOT, check=True)
    publish_desktop()


def publish_desktop():
    subprocess.run([
        'dotnet', 'publish', str(ROOT / 'desktop/NewsDesktop.csproj'), '-c', 'Release',
        '-r', 'win-x64', '--self-contained', 'true', '-o', str(APP),
        '-p:AssemblyName=ChipBrief', '-p:DebugType=None', '-p:DebugSymbols=false',
        '-p:Version=' + VERSION, '-p:RuntimeFrameworkVersion=' + NET_RUNTIME,
        '-p:ApplicationIcon=' + str(BUILD / 'Report.ico'),
    ], cwd=ROOT, check=True)
    (APP / 'release.version').write_text(VERSION, encoding='ascii')
    for name in ('ChipBrief.exe', 'ChipBrief.dll', 'NewsWorker.exe', 'coreclr.dll',
                 'PresentationFramework.dll', '_internal/local_model/model.onnx',
                 '_internal/news_report/manual/index.html'):
        if not (APP / name).is_file():
            raise RuntimeError(f'Incomplete application bundle: {name}')


def prepare_launcher():
    package_notices(APP)
    csc = Path(os.environ['SystemRoot']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    version = BUILD / 'Version.cs'
    version.write_text(f'[assembly: System.Reflection.AssemblyVersion("{VERSION}.0")]', encoding='ascii')
    subprocess.run([str(csc), '/nologo', '/target:winexe', '/platform:x64', '/codepage:65001',
                    '/optimize+', '/win32icon:' + str(BUILD / 'Report.ico'), '/out:' + str(BUILD / 'Launcher.exe'),
                    str(version), str(ROOT / 'installer/Launcher.cs')], check=True)


def package(compiler):
    (ROOT / 'dist').mkdir(exist_ok=True)
    subprocess.run([str(compiler), '/Qp', f'/DReleaseVersion={VERSION}', str(ROOT / 'installer/desktop.iss')],
                   cwd=ROOT, check=True)
    output = ROOT / 'dist' / f'ChipBrief-Setup-{VERSION}-x64.exe'
    print(output, checksum(output), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--ai', required=True, type=Path)
    parser.add_argument('--iscc', type=Path, default=ROOT / '.build/compiler/Inno7/ISCC.exe')
    args = parser.parse_args()
    BUILD.mkdir(parents=True, exist_ok=True)
    stage_ai(args.ai.resolve(strict=True))
    build_app()
    prepare_launcher()
    package(args.iscc.resolve(strict=True))
