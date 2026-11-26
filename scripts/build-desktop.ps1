param(
    [string]$SdkRoot = '',
    [string]$SdkVersion = '',
    [string]$TargetDir = '',
    [string]$TempDir = '',
    [string]$PythonExe = '',
    [string]$ReleaseNotes = '',
    [switch]$RustTestOnly,
    [switch]$UpdateSignerTestOnly,
    [switch]$SkipSidecarBuild,
    [switch]$AllowUnsignedAuthenticode,
    [switch]$AuditBuild
)

$ErrorActionPreference = 'Stop'
function Invoke-ReleaseCommand {
    param([string]$Executable, [string[]]$CommandArguments, [string]$FailureMessage)
    # Tauri, Cargo and PyInstaller write ordinary progress to stderr. Windows
    # PowerShell 5 must not treat that as a failed build when streams are logged.
    # Resolve the tool first, then enforce its real process exit code.
    Get-Command $Executable -ErrorAction Stop | Out-Null
    $previousErrorPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & $Executable @CommandArguments 2>&1 | ForEach-Object { $_.ToString() }
        $commandExitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorPreference
    }
    if ($commandExitCode -ne 0) { throw "$FailureMessage (exit code $commandExitCode)." }
}
$projectRoot = Split-Path -Parent $PSScriptRoot
$targetTriple = 'x86_64-pc-windows-msvc'
if (-not $TargetDir) { $TargetDir = Join-Path $projectRoot 'build\cargo' }
if (-not $TempDir) { $TempDir = Join-Path $projectRoot 'build\temp' }
if (-not $PythonExe) {
    $localPython = Join-Path $projectRoot '.venv\Scripts\python.exe'
    $PythonExe = if (Test-Path -LiteralPath $localPython) { $localPython } else { 'python' }
}
if (-not [Environment]::Is64BitOperatingSystem) { throw 'Only Windows 10/11 x64 releases are supported.' }
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
if (-not (Test-Path -LiteralPath $vswhere)) { throw 'Visual Studio C++ Build Tools with a Windows SDK are required on the build machine.' }
$vsPath = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vsPath) { throw 'Visual Studio C++ Build Tools are required on the build machine.' }
$devCmd = Join-Path $vsPath 'Common7\Tools\VsDevCmd.bat'
if (-not (Test-Path -LiteralPath $devCmd)) { throw 'Visual Studio compiler environment script is missing.' }
# Windows PowerShell treats native stderr as a terminating error under Stop,
# even when VsDevCmd returns success on a worker with an explicitly selected
# external SDK. Capture diagnostics at cmd level and use the actual exit code;
# required compiler/SDK resources are still checked below.
$compilerDiagnosticsDirectory = [IO.Path]::GetFullPath($TempDir)
New-Item -ItemType Directory -Force -Path $compilerDiagnosticsDirectory | Out-Null
$compilerDiagnostics = Join-Path $compilerDiagnosticsDirectory 'msvc-environment.stderr.log'
$compilerEnvironment = & $env:ComSpec /d /c "call `"$devCmd`" -arch=x64 -host_arch=x64 >nul 2>`"$compilerDiagnostics`" && set"
if ($LASTEXITCODE -ne 0) { throw "Could not initialize the MSVC build environment. See $compilerDiagnostics" }
if ((Get-Item -LiteralPath $compilerDiagnostics).Length -gt 0) {
    Write-Warning "MSVC initialization emitted diagnostics at $compilerDiagnostics; selected SDK resources will be validated."
}
foreach ($line in $compilerEnvironment) {
    if ($line -match '^([^=]+)=(.*)$') { [Environment]::SetEnvironmentVariable($matches[1], $matches[2], 'Process') }
}

# Prefer the SDK selected by Visual Studio. -SdkRoot also supports Microsoft
# Windows SDK NuGet packages extracted by a build worker, with no drive assumptions.
if (-not $SdkRoot) {
    $SdkRoot = $env:WindowsSdkDir
    if (-not $SdkRoot) { $SdkRoot = Join-Path ${env:ProgramFiles(x86)} 'Windows Kits\10' }
}
$nugetHeaders = Join-Path $SdkRoot 'microsoft.windows.sdk.cpp\c'
if (Test-Path -LiteralPath $nugetHeaders) {
    $sdkHeaders = $nugetHeaders
    $sdkLibraries = Join-Path $SdkRoot 'microsoft.windows.sdk.cpp.x64\c'
} else {
    $sdkHeaders = $SdkRoot
    $sdkLibraries = ''
}
if (-not $SdkVersion) {
    $includeDir = Join-Path $sdkHeaders 'Include'
    if (-not (Test-Path -LiteralPath $includeDir)) { throw 'Windows SDK not found. Install it or pass -SdkRoot with an SDK directory.' }
    $SdkVersion = Get-ChildItem -LiteralPath $includeDir -Directory |
        Where-Object { $_.Name -match '^\d+\.\d+\.\d+\.\d+$' } |
        Sort-Object { [version]$_.Name } -Descending |
        Select-Object -First 1 -ExpandProperty Name
}
if (-not $SdkVersion) { throw 'No usable Windows SDK version found.' }
if (-not $sdkLibraries) { $sdkLibraries = Join-Path $SdkRoot "Lib\$SdkVersion" }
$resourceCompiler = Join-Path $sdkHeaders "bin\$SdkVersion\x64\rc.exe"
$includeRoot = Join-Path $sdkHeaders "Include\$SdkVersion"
foreach ($required in @($resourceCompiler, "$includeRoot\um\Windows.h", "$sdkLibraries\um\x64\kernel32.lib", "$sdkLibraries\ucrt\x64\ucrt.lib")) {
    if (-not (Test-Path -LiteralPath $required)) { throw "Missing Windows SDK build resource: $required" }
}
$env:WindowsSdkDir = "$sdkHeaders\"
$env:WindowsSDKVersion = "$SdkVersion\"
$env:RC = $resourceCompiler
$env:PATH = "$(Split-Path -Parent $resourceCompiler);$env:PATH"
$env:INCLUDE = "$includeRoot\ucrt;$includeRoot\shared;$includeRoot\um;$includeRoot\winrt;$env:INCLUDE"
$env:LIB = "$sdkLibraries\ucrt\x64;$sdkLibraries\um\x64;$env:LIB"
$env:CARGO_TARGET_DIR = [IO.Path]::GetFullPath($TargetDir)
$env:CARGO_BUILD_JOBS = '1'
$env:TEMP = [IO.Path]::GetFullPath($TempDir)
$env:TMP = $env:TEMP
New-Item -ItemType Directory -Force -Path $env:CARGO_TARGET_DIR, $env:TEMP | Out-Null
$previousAuditEnvironment = $env:ELECTRO_AUDIT_BUILD
$previousReleasePipeline = $env:ELECTRO_RELEASE_PIPELINE
$previousUnsignedAuthenticode = $env:ELECTRO_ALLOW_UNSIGNED_AUTHENTICODE
$env:ELECTRO_AUDIT_BUILD = if ($AuditBuild) { '1' } else { '0' }
$env:ELECTRO_ALLOW_UNSIGNED_AUTHENTICODE = if ($AllowUnsignedAuthenticode) { '1' } else { '0' }
$env:ELECTRO_RELEASE_PIPELINE = '1'
if ($AllowUnsignedAuthenticode -and -not $AuditBuild) {
    Write-Warning 'Windows Authenticode certificate check bypassed (-AllowUnsignedAuthenticode); Tauri minisign updater signing remains enforced.'
}

Push-Location $projectRoot
try {
    if ($UpdateSignerTestOnly) {
        Invoke-ReleaseCommand -Executable 'cargo' -CommandArguments @('test', '--locked', '--manifest-path', 'scripts/update-signer/Cargo.toml', '--target', $targetTriple, '--target-dir', (Join-Path $projectRoot 'build\update-signer')) -FailureMessage 'Version-bound updater signer tests failed'
        return
    }
    if ($RustTestOnly) {
        Invoke-ReleaseCommand -Executable 'cargo' -CommandArguments @('test', '--manifest-path', 'src-tauri/Cargo.toml', '--target', $targetTriple, '--lib') -FailureMessage 'Rust unit tests failed'
        return
    }
    Invoke-ReleaseCommand -Executable 'node' -CommandArguments @('scripts/version.mjs', '--check') -FailureMessage 'Application version is inconsistent; run npm run version:sync'
    if (-not $SkipSidecarBuild) {
        $sidecarArgs = @('backend/build_sidecar.py', '--skip-deps')
        if ($AuditBuild) { $sidecarArgs += '--audit-build' }
        Invoke-ReleaseCommand -Executable $PythonExe -CommandArguments $sidecarArgs -FailureMessage 'Sidecar build failed'
    }
    Invoke-ReleaseCommand -Executable 'node' -CommandArguments @('scripts/stage-runtime.mjs') -FailureMessage 'Desktop runtime staging failed'
    Invoke-ReleaseCommand -Executable 'node' -CommandArguments @('scripts/release-check.mjs') -FailureMessage 'Release validation failed'
    Invoke-ReleaseCommand -Executable 'npm.cmd' -CommandArguments @('run', 'icons') -FailureMessage 'Desktop icon generation failed'
    $buildArgs = @('run', 'build')
    if ($AuditBuild) { $buildArgs += @('--', '--config', (Join-Path $projectRoot 'src-tauri\tauri.audit.conf.json')) }
    Invoke-ReleaseCommand -Executable 'npm.cmd' -CommandArguments $buildArgs -FailureMessage 'Desktop release build failed'
    $bundleDirectory = Join-Path $env:CARGO_TARGET_DIR "$targetTriple\release\bundle"
    if (-not $AuditBuild) {
        $msiDirectory = Join-Path $bundleDirectory 'msi'
        Invoke-ReleaseCommand -Executable 'node' -CommandArguments @('scripts/sign-updates.mjs', '--bundle-dir', $msiDirectory) -FailureMessage 'Version-bound updater signing failed; do not publish these artifacts'
        $manifestArgs = @('scripts/generate-latest-json.mjs', '--bundle-dir', $msiDirectory)
        if ($ReleaseNotes) { $manifestArgs += @('--notes', $ReleaseNotes) }
        Invoke-ReleaseCommand -Executable 'node' -CommandArguments $manifestArgs -FailureMessage 'Updater manifest generation failed'
    }
    $configuredTargets = (Get-Content -LiteralPath (Join-Path $projectRoot 'src-tauri\tauri.conf.json') -Raw | ConvertFrom-Json).bundle.targets
    foreach ($bundleTarget in $configuredTargets) {
        Write-Host "Installer directory: $(Join-Path $bundleDirectory $bundleTarget)"
    }
    if ($AuditBuild) { Write-Warning 'AUDIT ARTIFACT: unsigned and unconfigured; do not distribute as a commercial release.' }
} finally {
    $env:ELECTRO_AUDIT_BUILD = $previousAuditEnvironment
    $env:ELECTRO_RELEASE_PIPELINE = $previousReleasePipeline
    $env:ELECTRO_ALLOW_UNSIGNED_AUTHENTICODE = $previousUnsignedAuthenticode
    Pop-Location
}
