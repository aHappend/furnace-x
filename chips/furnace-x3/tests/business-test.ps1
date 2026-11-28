param(
    [switch]$CompileOnly,
    [string]$ExpectedMagic,
    [string]$ExpectedWorkloadSha256,
    [string]$ExpectedScriptSha256,
    [string]$RunIdentity,
    [string]$DevicePath,
    [string]$InputPath,
    [string]$ExpectedInputSha256,
    [string]$TracePath
)

$ErrorActionPreference = 'Stop'
$companion = Join-Path $PSScriptRoot 'Workload.cs'
if ((Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256).Hash -ine $ExpectedScriptSha256) {
    throw 'business-test.ps1 SHA-256 does not match the reviewed binding'
}
if ((Get-FileHash -LiteralPath $companion -Algorithm SHA256).Hash -ine $ExpectedWorkloadSha256) {
    throw 'Workload.cs SHA-256 does not match the reviewed binding'
}
Add-Type -TypeDefinition ([IO.File]::ReadAllText($companion)) -ReferencedAssemblies 'System.Web.Extensions.dll'
if ($CompileOnly) {
    [Console]::Write('{"compile_only":true,"passed":true,"hardware_access":false}')
    exit 0
}

$json = [FurnaceWorkload]::Run($DevicePath, $RunIdentity, $InputPath, $ExpectedInputSha256, $ExpectedMagic)
$bytes = [Text.UTF8Encoding]::new($false).GetBytes($json)
$stream = [IO.File]::Open($TracePath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
try {
    $stream.Write($bytes, 0, $bytes.Length)
    $stream.Flush($true)
} finally {
    $stream.Dispose()
}
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::Write($json)
