[CmdletBinding()]
param (
    [Parameter(Mandatory)]
    [string] $OutputPath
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
[void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($output))

$compilerArgs = @(
    '/nologo', '/target:winexe', '/platform:x64', '/optimize+', '/checked+', '/warnaserror+'
    '/codepage:65001', '/reference:System.Drawing.dll', '/reference:System.Windows.Forms.dll'
    '/reference:System.Runtime.Serialization.dll', "/out:$output", "/win32icon:$icon", "/win32manifest:$manifest"
) + $sources
& $compiler @compilerArgs
if ($LASTEXITCODE -ne 0) {
    throw "The EchoMemo entry point failed to compile (exit $LASTEXITCODE)."
}
