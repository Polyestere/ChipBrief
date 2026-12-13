$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$pythonPath = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) {
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Python environment creation failed.' }
}
& $pythonPath -c "import importlib.util as u; import sys; sys.exit(0 if all(u.find_spec(m) for m in ('trafilatura', 'pptx', 'lxml', 'PIL', 'socks')) else 1)"
if ($LASTEXITCODE -ne 0) {
    & $pythonPath -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Could not install Python dependencies.' }
}
dotnet build desktop\NewsDesktop.csproj -c Release --nologo
if ($LASTEXITCODE -ne 0) { throw 'WPF build failed. Install the .NET 8 SDK for Windows.' }
Start-Process -FilePath (Join-Path $PSScriptRoot 'desktop\bin\Release\net8.0-windows\NewsDesktop.exe') -WorkingDirectory $PSScriptRoot
