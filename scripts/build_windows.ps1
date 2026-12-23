param(
    [string]$Iscc = $env:INNO_SETUP_ISCC,
    [string]$Version = $env:RELEASE_VERSION,
    [switch]$TestInstaller
)
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
if ($env:OS -ne 'Windows_NT') { throw 'Build the Windows application on a Windows runner.' }

function Invoke-Python {
    & python @args
    if ($LASTEXITCODE -ne 0) { throw "Python command failed ($LASTEXITCODE): $args" }
}
function Find-Iscc {
    if ($Iscc) {
        if (-not (Test-Path -LiteralPath $Iscc -PathType Leaf)) {
            throw 'INNO_SETUP_ISCC must point to an accessible ISCC.exe.'
        }
        return (Resolve-Path -LiteralPath $Iscc).Path
    }
    $command = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    foreach ($root in @(${env:ProgramFiles(x86)}, $env:ProgramFiles, $env:LOCALAPPDATA)) {
        if (-not $root) { continue }
        foreach ($relative in @('Inno Setup 6\ISCC.exe', 'Programs\Inno Setup 6\ISCC.exe')) {
            $candidate = Join-Path $root $relative
            if (Test-Path -LiteralPath $candidate -PathType Leaf) { return $candidate }
        }
    }
    throw 'Inno Setup 6 compiler not found. Configure INNO_SETUP_ISCC for this runner.'
}
function Assert-Smoke([string]$Exe, [string]$Report) {
    Remove-Item -LiteralPath $Report -ErrorAction SilentlyContinue
    $process = Start-Process -FilePath $Exe -ArgumentList @('--smoke-test', ('"{0}"' -f $Report)) -PassThru -Wait
    if ($process.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $Report)) {
        throw "Packaged executable smoke test failed ($($process.ExitCode))."
    }
    $result = Get-Content -LiteralPath $Report -Raw | ConvertFrom-Json
    if ($result.status -ne 'ok' -or $result.checks -ne 6 -or $result.version -ne $version) {
        throw "Incomplete or incorrect version in smoke report (expected $version, got $($result.version))."
    }
}

if ([string]::IsNullOrWhiteSpace($Version)) {
    $Version = (& python -c "import tomllib; from pathlib import Path; print(tomllib.loads(Path('pyproject.toml').read_text(encoding='utf-8'))['project']['version'])").Trim()
    if ($LASTEXITCODE -ne 0) { throw 'Invalid application version.' }
}
$version = $Version.Trim()
if ($version -notmatch '^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(\.(0|[1-9]\d*))?$') { throw 'Invalid application version.' }
$root = (Get-Location).Path
$work = Join-Path $root 'build\desktop'
$dist = Join-Path $root 'dist\desktop'
$release = Join-Path $root 'dist\release'
foreach ($path in @($work, $dist, $release)) {
    if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Recurse -Force }
    New-Item -Path $path -ItemType Directory | Out-Null
}
$versionFile = Join-Path $work '_build_version.txt'
$version | Set-Content -LiteralPath $versionFile -Encoding ascii
$icon = Join-Path $work 'ovgme.ico'
Invoke-Python scripts/make_icon.py $icon
$freeze = @(
    '-m', 'PyInstaller', '--noconfirm', '--clean', '--onedir', '--windowed',
    '--name', 'OVGME-Package-Builder', '--icon', $icon, '--paths', 'src',
    '--distpath', $dist, '--workpath', (Join-Path $work 'pyinstaller'), '--specpath', $work,
    '--collect-data', 'ovgme_builder', '--copy-metadata', 'ovgme-package-builder',
    '--add-data', "${versionFile}:ovgme_builder",
    '--collect-data', 'webview', '--collect-binaries', 'webview', '--copy-metadata', 'pywebview',
    '--hidden-import', 'webview.platforms.winforms', '--hidden-import', 'webview.platforms.edgechromium',
    'scripts/windows_entry.py'
)
Invoke-Python @freeze
$bundle = Join-Path $dist 'OVGME-Package-Builder'
$exe = Join-Path $bundle 'OVGME-Package-Builder.exe'
Assert-Smoke $exe (Join-Path $work 'portable-smoke.json')

$portable = Join-Path $release "OVGME-Package-Builder-$version-win-x64.zip"
Compress-Archive -Path $bundle -DestinationPath $portable -CompressionLevel Optimal
$compiler = Find-Iscc
& $compiler "/DAppVersion=$version" "/DSourceDir=$bundle" "/DOutputDir=$release" "/DIconPath=$icon" 'packaging\installer.iss'
if ($LASTEXITCODE -ne 0) { throw 'Inno Setup compilation failed.' }
$installer = Join-Path $release "OVGME-Package-Builder-$version-win-x64-Setup.exe"
if (-not (Test-Path -LiteralPath $installer -PathType Leaf)) { throw 'Installer missing.' }

# Only run installer/uninstaller on disposable hosted PR/branch runners.
if ($TestInstaller) {
    $installDir = Join-Path $work 'installed'
    $process = Start-Process -FilePath $installer -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART', ('/DIR="{0}"' -f $installDir)) -PassThru -Wait
    if ($process.ExitCode -ne 0) { throw "Installer smoke failed ($($process.ExitCode))." }
    try {
        Assert-Smoke (Join-Path $installDir 'OVGME-Package-Builder.exe') (Join-Path $work 'installed-smoke.json')
    } finally {
        $uninstaller = Join-Path $installDir 'unins000.exe'
        if (Test-Path -LiteralPath $uninstaller) {
            $process = Start-Process -FilePath $uninstaller -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART') -PassThru -Wait
            if ($process.ExitCode -ne 0) { throw "Uninstaller smoke failed ($($process.ExitCode))." }
        }
    }
}
$checksums = @(Get-ChildItem -LiteralPath $release -File | ForEach-Object {
    $hash = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    "$hash  $($_.Name)"
})
$checksums | Set-Content -LiteralPath (Join-Path $release 'SHA256SUMS.txt') -Encoding ascii
