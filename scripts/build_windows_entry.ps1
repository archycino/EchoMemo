[CmdletBinding()]
param (
    [Parameter(Mandatory)]
    [string] $OutputPath,
    [switch] $FromSource
)

$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') {
    throw 'The EchoMemo entry point must be built on Windows.'
}

$framework = Join-Path $env:WINDIR 'Microsoft.NET'
$compiler = Join-Path $framework 'Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) {
    $compiler = Join-Path $framework 'Framework\v4.0.30319\csc.exe'
}
if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) {
    throw 'The Windows .NET Framework 4.x C# compiler is required.'
}

$sources = Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot 'windows_entry') -Filter '*.cs' -File |
    ForEach-Object { $_.FullName }
$icon = Join-Path $PSScriptRoot 'windows_entry\EchoMemo.ico'
$manifest = Join-Path $PSScriptRoot 'windows_entry\EchoMemo.manifest'
$output = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputPath)
if ($FromSource) {
    # Check the editable install with the same isolation as the launcher and its worker.
    $checkout = [IO.Path]::GetDirectoryName($output)
    $python = Join-Path $checkout '.venv\Scripts\python.exe'
    $pythonw = Join-Path $checkout '.venv\Scripts\pythonw.exe'
    $module = Join-Path $checkout 'src\echomemo\portable.py'
    if (-not ((Test-Path -LiteralPath $python -PathType Leaf) -and
              (Test-Path -LiteralPath $pythonw -PathType Leaf) -and
              (Test-Path -LiteralPath $module -PathType Leaf))) {
        throw 'Build the source entry in the checkout after running uv sync --locked --python 3.12.'
    }
    $checkSource = @'
from importlib.util import find_spec
from pathlib import Path
import sys

spec = find_spec('echomemo.portable')
if not spec or not spec.origin or not Path(sys.argv[1]).samefile(spec.origin):
    sys.exit(1)
'@
    & $python -I -B -X utf8 -c $checkSource $module
    if ($LASTEXITCODE -ne 0) {
        throw 'The virtual environment must load this checkout. Run uv sync --locked --python 3.12 and retry.'
    }
}
[void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($output))

$compilerArgs = @(
    '/nologo', '/target:winexe', '/platform:x64', '/optimize+', '/checked+', '/warnaserror+'
    '/codepage:65001', '/reference:System.Drawing.dll', '/reference:System.Windows.Forms.dll'
    '/reference:System.Runtime.Serialization.dll', "/out:$output", "/win32icon:$icon", "/win32manifest:$manifest"
) + $sources
if ($FromSource) {
    $compilerArgs += '/define:ECHOMEMO_SOURCE'
}
& $compiler @compilerArgs
if ($LASTEXITCODE -ne 0) {
    throw "The EchoMemo entry point failed to compile (exit $LASTEXITCODE)."
}
