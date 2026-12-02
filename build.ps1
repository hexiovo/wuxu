param([string] $DistPath = (Join-Path $PSScriptRoot "dist"))

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
$DistPath = [IO.Path]::GetFullPath($DistPath)
uv sync --frozen --group build --python 3.12
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$buildHostPath = $env:PATH
try {
    # Keep unrelated native libraries (such as Conda's ICU) out of the frozen Qt application.
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
    & ./.venv/Scripts/python.exe -m PyInstaller --noconfirm --clean --distpath $DistPath scripts/Wuxu.spec
    $freezeExit = $LASTEXITCODE
} finally {
    $env:PATH = $buildHostPath
}
if ($freezeExit -ne 0) { exit $freezeExit }
Copy-Item -LiteralPath install.ps1,Install.cmd,mcp.example.json,README.md -Destination (Join-Path $DistPath "Wuxu")
& ./.venv/Scripts/python.exe scripts/package.py $DistPath
exit $LASTEXITCODE
