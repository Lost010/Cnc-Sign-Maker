<#
  Plasma Sheet Finder - build a standalone Windows exe (no console window)
  -----------------------------------------------------------------------
    1. Finds a 64-bit Python 3.9+ (or installs Python 3.12 for this user).
    2. Makes a private build environment in .\build\venv.
    3. Installs pyserial + pyinstaller there.
    4. Packs ..\plasma_sheet_finder.py into ONE windowed file:
         .\Plasma Sheet Finder\plasma_sheet_finder.exe
  The source files are kept. Double-click "Build Plasma Finder EXE.bat".
  The exe updates itself from GitHub releases (tags plasma-vX.Y.Z).
#>
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Here
$Build = Join-Path $Here "build"
$OutDir = Join-Path $Here "Plasma Sheet Finder"
$Script = Join-Path (Split-Path -Parent $Here) "plasma_sheet_finder.py"

function Say($t, $c = "Cyan") { Write-Host ""; Write-Host "==> $t" -ForegroundColor $c }
function Fail($t) { Write-Host ""; Write-Host "BUILD FAILED: $t" -ForegroundColor Red; exit 1 }
if (-not (Test-Path $Script)) { Fail "plasma_sheet_finder.py must be in the folder above this one." }

function Test-Python([string[]]$cmd) {
    try {
        $rest = if ($cmd.Length -gt 1) { $cmd[1..($cmd.Length - 1)] } else { @() }
        $out = & $cmd[0] @rest -c "import sys,struct,tkinter;print(sys.version_info[0],sys.version_info[1],struct.calcsize('P')*8,sys.executable,sep='|')" 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $out) { return $null }
        $pp = ($out | Select-Object -Last 1).Split("|")
        if ([int]$pp[0] -ne 3 -or [int]$pp[1] -lt 9) { return $null }
        return [pscustomobject]@{ Exe = $pp[3]; Version = "$($pp[0]).$($pp[1])"; Bits = [int]$pp[2] }
    } catch { return $null }
}
function Find-Python {
    foreach ($c in @(@("py", "-3.12"), @("py", "-3.11"), @("py", "-3.13"), @("py", "-3"), @("python"), @("python3"))) {
        if (Get-Command $c[0] -ErrorAction SilentlyContinue) { $r = Test-Python $c; if ($r -and $r.Bits -eq 64) { return $r } }
    }
    foreach ($dir in @("$env:LOCALAPPDATA\Programs\Python", "$env:ProgramFiles\Python*")) {
        $hit = Get-ChildItem -Path $dir -Filter python.exe -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($hit) { $r = Test-Python @($hit.FullName); if ($r) { return $r } }
    }
    return $null
}

Say "Looking for Python"
$py = Find-Python
if (-not $py) {
    Say "Installing Python 3.12 for this user (no admin needed)"
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        try { winget install --id Python.Python.3.12 -e --scope user --silent --accept-package-agreements --accept-source-agreements | Out-Host } catch {}
    }
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")
    $py = Find-Python
    if (-not $py) {
        $setup = Join-Path $env:TEMP "python-3.12.8-amd64.exe"
        Invoke-WebRequest -Uri "https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe" -OutFile $setup -UseBasicParsing
        Start-Process -FilePath $setup -ArgumentList "/quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1 Include_tcltk=1" -Wait
        $env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")
        $py = Find-Python
    }
}
if (-not $py) { Fail "Python could not be installed. Get Python 3.12 from python.org (tick 'Add to PATH') and run again." }
Write-Host "Using Python $($py.Version)" -ForegroundColor Green

$Venv = Join-Path $Build "venv"
$VPy = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path $VPy)) {
    Say "Creating a private build environment"
    New-Item -ItemType Directory -Force -Path $Build | Out-Null
    & $py.Exe -m venv $Venv
}
Say "Installing pyserial and pyinstaller"
& $VPy -m pip install --upgrade pip --disable-pip-version-check -q 2>$null
& $VPy -m pip install --disable-pip-version-check -q pyserial "pyinstaller>=6.0"
if ($LASTEXITCODE -ne 0) { Fail "Could not install the build libraries. Check the internet connection." }

Say "Packing plasma_sheet_finder.exe (no console window)"
& $VPy -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name plasma_sheet_finder `
    --hidden-import serial.tools.list_ports `
    --distpath $OutDir --workpath (Join-Path $Build "pyi") --specpath $Build `
    $Script
$Exe = Join-Path $OutDir "plasma_sheet_finder.exe"
if (-not (Test-Path $Exe)) { Fail "PyInstaller could not build the exe (see messages above)." }
Remove-Item -Recurse -Force (Join-Path $Build "pyi") -ErrorAction SilentlyContinue
$size = [math]::Round((Get-Item $Exe).Length / 1MB, 1)
Say "Done!  $Exe  ($size MB)" "Green"
Write-Host "Double-click plasma_sheet_finder.exe - no black window. It updates itself from GitHub releases." -ForegroundColor Cyan
