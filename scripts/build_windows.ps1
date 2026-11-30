param(
    [string]$Python = "",
    [string]$InstallerCompiler = ""
)

$ErrorActionPreference = "Stop"

function Invoke-Checked {
    param([string]$Command, [string[]]$Arguments)
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Command exited with code $LASTEXITCODE."
    }
}

$root = Split-Path -Parent $PSScriptRoot
if (!$Python) {
    $Python = Join-Path $root ".venv\Scripts\python.exe"
}
if (!$InstallerCompiler) {
    $InstallerCompiler = Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"
}
if (!(Test-Path -LiteralPath $InstallerCompiler)) {
    throw "Install Inno Setup 6.3 or later and pass -InstallerCompiler with the path to ISCC.exe."
}

$architecture = & $Python -c "import platform; print(platform.machine().lower())"
if ($LASTEXITCODE -ne 0 -or $architecture -ne "amd64") {
    throw "Use an x86_64 Windows Python environment."
}

$build = Join-Path $root ".build\windows-x86_64"
$dist = Join-Path $root "dist"
New-Item -ItemType Directory -Force $build, $dist | Out-Null

Push-Location $root
try {
    $version = & $Python -c "import plistlib; print(plistlib.load(open('desktop/Info.plist', 'rb'))['PSDReleaseVersion'])"
    if ($LASTEXITCODE -ne 0) { throw "Could not read the release version." }
    Invoke-Checked $Python @(
        "-m", "PyInstaller", "--noconfirm", "--onedir", "--windowed", "--name", "PSD Shelf",
        "--paths", $root, "--add-data", "${root}\psd_shelf\static:psd_shelf/static",
        "--icon", "$root\desktop\AppIcon.ico", "--distpath", "$build\bundle",
        "--copy-metadata", "numpy", "--copy-metadata", "Pillow", "--copy-metadata", "psutil",
        "--recursive-copy-metadata", "pywebview",
        "--workpath", "$build\pyi", "--specpath", $build, "desktop\windows.py"
    )

    $bundle = Join-Path $build "bundle\PSD Shelf"
    Invoke-Checked $InstallerCompiler @(
        "/Qp", "/DReleaseVersion=$version", "/DBundleDir=$bundle", "/O$build", "desktop\windows.iss"
    )

    $filename = "PSD-Shelf-$version-windows-x86_64-setup.exe"
    $installer = Join-Path $build $filename
    $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $installer).Hash.ToLowerInvariant()
    Set-Content -LiteralPath "$installer.sha256" -Encoding ascii -Value "$hash  $filename"
    Move-Item -LiteralPath $installer, "$installer.sha256" -Destination $dist -Force
    Write-Output (Join-Path $dist $filename)
} finally {
    Pop-Location
}
