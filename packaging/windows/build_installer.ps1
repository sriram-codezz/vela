<#
.SYNOPSIS
    Build the single-package Windows installer for Vela (PyInstaller + Inno Setup 6).

.DESCRIPTION
    Freezes Vela into `dist\vela\` (verifying zero PyTorch/NeMo files are bundled),
    compiles the per-user Inno Setup installer (`PrivilegesRequired=lowest`, no admin),
    and writes `dist\SHA256SUMS.txt`.

.PARAMETER OfflineFull
    Bundle pre-downloaded ONNX models from ModelsSourceDir into a single offline installer.

.PARAMETER ModelsSourceDir
    Directory containing downloaded ONNX models (defaults to %LOCALAPPDATA%\vela\models).

.PARAMETER SkipPyInstaller
    Reuse an existing `dist\vela\` bundle and only run Inno Setup (`ISCC.exe`).
#>
param(
    [switch]$OfflineFull,
    [string]$ModelsSourceDir = "",
    [switch]$SkipPyInstaller
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Push-Location $RepoRoot
try {
    $PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path $PythonExe)) {
        $PythonExe = "python"
    }

    $Version = (& $PythonExe -c "import vela; print(vela.__version__)").Trim()
    if (-not $Version) {
        throw "Could not read vela.__version__"
    }
    Write-Host "Building Vela $Version for Windows..."

    # Ensure multi-size .ico exists for crisp Explorer/Start Menu/Taskbar icons.
    $IcoPath = Join-Path $RepoRoot "packaging\assets\vela-icon.ico"
    $PngPath = Join-Path $RepoRoot "packaging\assets\vela-icon.png"
    if (-not (Test-Path $IcoPath) -and (Test-Path $PngPath)) {
        & $PythonExe -c "from PIL import Image; img = Image.open(r'$PngPath').convert('RGBA'); img.save(r'$IcoPath', format='ICO', sizes=[(16,16),(32,32),(48,48),(64,64),(128,128),(256,256)])"
    }

    if (-not $SkipPyInstaller) {
        $PyInstallerExe = Join-Path $RepoRoot ".venv\Scripts\pyinstaller.exe"
        if (-not (Test-Path $PyInstallerExe)) {
            $PyInstallerExe = "pyinstaller"
        }
        Write-Host "Running PyInstaller..."
        & $PyInstallerExe --noconfirm --clean (Join-Path $RepoRoot "packaging\pyinstaller\vela.spec")
        if ($LASTEXITCODE -ne 0) {
            throw "PyInstaller failed with exit code $LASTEXITCODE"
        }
    }

    $DistBundle = Join-Path $RepoRoot "dist\vela"
    if (-not (Test-Path (Join-Path $DistBundle "vela.exe"))) {
        throw "Missing frozen bundle: $DistBundle\vela.exe"
    }

    # Hard Rule #2 check: verify NO PyTorch or NeMo files were bundled.
    $Forbidden = Get-ChildItem -Path $DistBundle -Recurse -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '(^|[\\/_-])(torch|torchaudio|torchvision|nemo)([._-]|$)' }
    if ($Forbidden) {
        $names = ($Forbidden | Select-Object -First 5 -ExpandProperty FullName) -join "`n"
        throw "Hard Rule #2 violation: forbidden PyTorch/NeMo files bundled:`n$names"
    }
    Write-Host "Verified zero PyTorch/NeMo files in $DistBundle"

    # Locate Inno Setup compiler (ISCC.exe) in PATH, per-user LocalAppData, or Program Files.
    $Iscc = $null
    $cmd = Get-Command iscc -ErrorAction SilentlyContinue
    if ($cmd) {
        $Iscc = $cmd.Source
    } else {
        foreach ($candidate in @(
            "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
            "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
            "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
        )) {
            if (Test-Path $candidate) {
                $Iscc = $candidate
                break
            }
        }
    }
    if (-not $Iscc) {
        throw "Inno Setup 6 (ISCC.exe) not found. Install with: winget install JRSoftware.InnoSetup"
    }

    $IssPath = Join-Path $RepoRoot "packaging\windows\vela.iss"
    $IsccArgs = @("/DMyAppVersion=$Version")
    if ($OfflineFull) {
        if (-not $ModelsSourceDir) {
            $ModelsSourceDir = Join-Path $env:LOCALAPPDATA "vela\models"
        }
        if (-not (Test-Path $ModelsSourceDir)) {
            throw "OfflineFull requested but models directory not found: $ModelsSourceDir"
        }
        $IsccArgs += "/DOFFLINE_FULL"
        $IsccArgs += "/DModelsSourceDir=$ModelsSourceDir"
    }
    $IsccArgs += $IssPath

    Write-Host "Running Inno Setup: $Iscc $($IsccArgs -join ' ')"
    & $Iscc @IsccArgs
    if ($LASTEXITCODE -ne 0) {
        throw "ISCC failed with exit code $LASTEXITCODE"
    }

    $InstallerName = if ($OfflineFull) {
        "Vela-$Version-offline-full-Setup.exe"
    } else {
        "Vela-$Version-Setup.exe"
    }
    $InstallerPath = Join-Path $RepoRoot "dist\$InstallerName"
    if (-not (Test-Path $InstallerPath)) {
        throw "Expected installer not found: $InstallerPath"
    }

    $Hash = (Get-FileHash -Algorithm SHA256 -Path $InstallerPath).Hash.ToLowerInvariant()
    $SumLine = "$Hash  $InstallerName"
    $SumsFile = Join-Path $RepoRoot "dist\SHA256SUMS.txt"
    Set-Content -Path $SumsFile -Value $SumLine -Encoding Ascii

    $SizeMb = [Math]::Round((Get-Item $InstallerPath).Length / 1MB, 1)
    Write-Host "Built single-package installer: $InstallerPath ($SizeMb MB)"
    Write-Host "SHA-256: $SumLine"
}
finally {
    Pop-Location
}
