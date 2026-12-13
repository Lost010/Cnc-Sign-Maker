<#
  Sign Maker - build a standalone Windows sign_maker.exe
  ------------------------------------------------------
    1. Finds a working 64-bit Python 3.9+ (or installs Python 3.12 for this
       user only - no admin needed).
    2. Makes a private build environment in .\build\venv (nothing on the PC
       is changed).
    3. Installs shapely, ezdxf, fonttools, pillow, pyarmor and pyinstaller
       (each on its own, with a retry, so one hiccup can't stop the rest).
    4. Downloads the fonts used to cut the lettering and packs them inside.
    5. Obfuscates the code with PyArmor, then packs everything into ONE file:
       .\Sign Maker\sign_maker.exe
    6. Tests the exe, then (unless you pass -KeepSource) DELETES the source
       files here (sign_maker.py, the .ps1 and the .bat), leaving only the
       finished program.
  Double-clicking the exe opens the designer in a clean app window (Microsoft
  Edge or Chrome in app mode - both already on Windows). The exe hosts the page
  itself on 127.0.0.1 on a free port and serves it from memory - no copy on
  disk, nothing fetched from the internet, and no heavy GUI packages to install.
  Run by double-clicking "Build EXE.bat".
#>
param(
    [switch]$KeepSource,   # keep sign_maker.py / .ps1 / .bat after building
    [switch]$KeepBuild     # keep the temporary build folder
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Here
$Build = Join-Path $Here "build"
$OutDir = Join-Path $Here "Sign Maker"
$Script = Join-Path $Here "sign_maker.py"

function Say($t, $c = "Cyan") { Write-Host ""; Write-Host "==> $t" -ForegroundColor $c }
function Fail($t) { Write-Host ""; Write-Host "BUILD FAILED: $t" -ForegroundColor Red; Read-Host "Press Enter to close"; exit 1 }

if (-not (Test-Path $Script)) { Fail "sign_maker.py must be in the same folder as this script." }

# ---------------------------------------------------------------- 1. Python
function Test-Python([string[]]$cmd) {
    try {
        $rest = if ($cmd.Length -gt 1) { $cmd[1..($cmd.Length - 1)] } else { @() }
        $out = & $cmd[0] @rest -c "import sys,struct;print(sys.version_info[0],sys.version_info[1],struct.calcsize('P')*8,sys.executable,sep='|')" 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $out) { return $null }
        $pp = ($out | Select-Object -Last 1).Split("|")
        if ([int]$pp[0] -ne 3 -or [int]$pp[1] -lt 9) { return $null }
        if ($pp[3] -like "*WindowsApps*" -and -not (Test-Path $pp[3])) { return $null }
        return [pscustomobject]@{ Exe = $pp[3]; Version = "$($pp[0]).$($pp[1])"; Bits = [int]$pp[2] }
    } catch { return $null }
}
function Find-Python {
    $found = @()
    foreach ($c in @(@("py", "-3.12"), @("py", "-3.11"), @("py", "-3.13"), @("py", "-3.10"), @("py", "-3"), @("python"), @("python3"))) {
        if (Get-Command $c[0] -ErrorAction SilentlyContinue) { $r = Test-Python $c; if ($r) { $found += $r } }
    }
    foreach ($dir in @("$env:LOCALAPPDATA\Programs\Python", "$env:ProgramFiles\Python*")) {
        Get-ChildItem -Path $dir -Filter python.exe -Recurse -ErrorAction SilentlyContinue | ForEach-Object {
            $r = Test-Python @($_.FullName); if ($r) { $found += $r } }
    }
    $pref = @{ "3.12" = 0; "3.11" = 1; "3.13" = 2; "3.10" = 3 }
    return $found | Sort-Object @{ Expression = { -$_.Bits } }, @{ Expression = { if ($pref.ContainsKey($_.Version)) { $pref[$_.Version] } else { 9 } } } | Select-Object -First 1
}
function Install-Python {
    Say "No usable Python found - installing Python 3.12 for this user"
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        try { winget install --id Python.Python.3.12 -e --scope user --silent --accept-package-agreements --accept-source-agreements | Out-Host } catch {}
    }
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")
    if (Find-Python) { return }
    $name = "python-3.12.8-amd64.exe"; if (-not [Environment]::Is64BitOperatingSystem) { $name = "python-3.12.8.exe" }
    $setup = Join-Path $env:TEMP $name
    Invoke-WebRequest -Uri "https://www.python.org/ftp/python/3.12.8/$name" -OutFile $setup -UseBasicParsing
    Start-Process -FilePath $setup -ArgumentList "/quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1" -Wait
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")
}

Say "Looking for Python"
$py = Find-Python
if (-not $py) { Install-Python; $py = Find-Python }
if (-not $py) { Fail "Python could not be installed. Get Python 3.12 from https://www.python.org/downloads/ (tick 'Add to PATH') and run again." }
Write-Host "Using Python $($py.Version) ($($py.Bits)-bit)" -ForegroundColor Green

# ---------------------------------------------------------------- 2. environment
$Venv = Join-Path $Build "venv"
$VPy = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path $VPy)) {
    Say "Creating a private build environment"
    New-Item -ItemType Directory -Force -Path $Build | Out-Null
    & $py.Exe -m venv $Venv
    if (-not (Test-Path $VPy)) { Fail "Could not create the build environment." }
}

# ---------------------------------------------------------------- 3. libraries
Say "Installing build libraries (first time takes a minute)"
& $VPy -m pip install --upgrade pip setuptools wheel --disable-pip-version-check -q 2>$null

function Pip-One([string]$pkg) {
    # prefer a prebuilt wheel; if that is unavailable, allow a source build; retry once
    foreach ($attempt in 1..2) {
        & $VPy -m pip install --disable-pip-version-check --prefer-binary -q $pkg
        if ($LASTEXITCODE -eq 0) { return $true }
        Start-Sleep -Seconds 2
    }
    & $VPy -m pip install --disable-pip-version-check -q $pkg      # last try, no binary preference
    return ($LASTEXITCODE -eq 0)
}

foreach ($pkg in @("shapely>=2.0", "ezdxf", "fonttools", "pillow", "pyinstaller>=6.0")) {
    Write-Host "  $pkg"
    if (-not (Pip-One $pkg)) { Fail "Could not install $pkg. Check the internet connection and run again." }
}
$HasArmor = Pip-One "pyarmor"
if (-not $HasArmor) { Write-Host "PyArmor unavailable; the exe will still be compiled bytecode, just without the extra obfuscation layer." -ForegroundColor Yellow }

# ---------------------------------------------------------------- 4. fonts (for cutting the lettering)
Say "Downloading the lettering fonts to pack inside the exe"
$Fonts = Join-Path $Build "fonts"
& $VPy $Script --download-fonts $Fonts
if ($LASTEXITCODE -ne 0) { Fail "Font download failed. Check the internet connection and try again." }

# ---------------------------------------------------------------- icon
$Ico = Join-Path $Build "sign_maker.ico"
& $VPy -c @"
from PIL import Image, ImageDraw
im = Image.new('RGBA', (256, 256), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
d.ellipse((8, 8, 248, 248), fill=(22, 25, 28)); d.ellipse((30, 30, 226, 226), fill=(0, 0, 0, 0))
d.rectangle((20, 118, 236, 138), fill=(22, 25, 28)); d.rectangle((108, 40, 148, 216), fill=(31, 91, 255))
im.save(r'$Ico', sizes=[(16,16),(32,32),(48,48),(64,64),(128,128),(256,256)])
"@

# ---------------------------------------------------------------- 5. obfuscate + pack
function Build-Exe([string]$SourcePy, [string[]]$Extra) {
    $Work = Join-Path $Build "pyi"
    $ExeDir = Join-Path $Build "exe"
    Remove-Item -Recurse -Force $ExeDir -ErrorAction SilentlyContinue
    $common = @(
        "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", "sign_maker", "--icon", $Ico,
        "--distpath", $ExeDir, "--workpath", $Work, "--specpath", $Build,
        "--add-data", "$Fonts;fonts",
        "--collect-all", "shapely", "--collect-data", "ezdxf", "--collect-submodules", "ezdxf",
        "--hidden-import", "fontTools.ttLib.woff2", "--collect-submodules", "fontTools.ttLib.tables",
        "--exclude-module", "tkinter", "--exclude-module", "matplotlib", "--exclude-module", "PyQt5", "--exclude-module", "pytest"
    )
    & $VPy -m PyInstaller @common @Extra $SourcePy
    return (Join-Path $ExeDir "sign_maker.exe")
}
function Test-Exe([string]$Exe) {
    $t = Join-Path $Build "selftest"
    Remove-Item -Recurse -Force $t -ErrorAction SilentlyContinue
    $p = Start-Process -FilePath $Exe -ArgumentList @("--name", "HAWLEY", "--letter", "H", "--decor", "flower", "--out", "`"$t`"") -Wait -PassThru -WindowStyle Hidden
    return ($p.ExitCode -eq 0 -and (Get-ChildItem $t -Filter *.dxf -ErrorAction SilentlyContinue))
}

$SourcePy = $Script
$Extra = @()
if ($HasArmor) {
    Say "Obfuscating the code with PyArmor"
    $Obf = Join-Path $Build "obf"
    Remove-Item -Recurse -Force $Obf -ErrorAction SilentlyContinue
    try {
        & $VPy -m pyarmor.cli gen -O $Obf $Script
        $ObfPy = Join-Path $Obf "sign_maker.py"
        $Rt = Get-ChildItem $Obf -Directory -Filter "pyarmor_runtime*" -ErrorAction SilentlyContinue | Select-Object -First 1
        if ((Test-Path $ObfPy) -and $Rt) {
            $SourcePy = $ObfPy
            $Extra = @("--paths", $Obf, "--collect-all", $Rt.Name, "--hidden-import", $Rt.Name)
        } else { Write-Host "PyArmor output not found; building without it." -ForegroundColor Yellow }
    } catch { Write-Host "PyArmor step failed; building without it." -ForegroundColor Yellow; $SourcePy = $Script; $Extra = @() }
}

Say "Packing sign_maker.exe"
$Exe = Build-Exe $SourcePy $Extra
if (-not (Test-Path $Exe)) { Fail "PyInstaller could not build the exe (see messages above)." }

Say "Testing the new exe"
if (-not (Test-Exe $Exe)) {
    if ($SourcePy -ne $Script) {
        Write-Host "The obfuscated exe did not pass its test; rebuilding without obfuscation." -ForegroundColor Yellow
        $Exe = Build-Exe $Script @()
        if (-not (Test-Path $Exe) -or -not (Test-Exe $Exe)) { Fail "The exe did not pass its self-test." }
    } else { Fail "The exe built but did not make a DXF in its self-test." }
}
Write-Host "Self-test passed: the exe made a cut-ready DXF." -ForegroundColor Green

# ---------------------------------------------------------------- deliver
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
Copy-Item $Exe $OutDir -Force
@"
letter,name,top_left,top_right
H,HAWLEY,EST,1966
S,SMITH,EST,2024
,JOHNSON,,
"@ | Set-Content -Encoding UTF8 (Join-Path $OutDir "example names.csv")
@"
SIGN MAKER
==========
Double-click sign_maker.exe: the designer opens in its own window with a live
preview. The program hosts the page itself on your own computer (127.0.0.1)
and serves it from memory, so nothing is written to disk and nothing is loaded
from the internet.

Other ways to run it (Command Prompt in this folder):
  sign_maker.exe --name SMITH --letter S --top-right 2024 --decor pine,bird
  sign_maker.exe --batch "example names.csv"
  sign_maker.exe --menu       (a simple text menu)
  sign_maker.exe --help

Finished files go into the 'signs' folder next to sign_maker.exe.
Copy this folder to any 64-bit Windows 10/11 PC; nothing needs installing.
If Windows SmartScreen warns, click 'More info' > 'Run anyway'.
"@ | Set-Content -Encoding UTF8 (Join-Path $OutDir "READ ME.txt")

if (-not $KeepBuild) { Remove-Item -Recurse -Force (Join-Path $Build "pyi") -ErrorAction SilentlyContinue }
$size = [math]::Round((Get-Item $Exe).Length / 1MB, 1)
Say "Done!  $OutDir\sign_maker.exe  ($size MB)" "Green"

# ---------------------------------------------------------------- remove the source files
if (-not $KeepSource) {
    Say "Removing the source files (the exe is finished)" "Yellow"
    foreach ($f in @("sign_maker.py", "Sign Designer.html", "Run Sign Maker.bat")) {
        Remove-Item -Force (Join-Path $Here $f) -ErrorAction SilentlyContinue
    }
    Remove-Item -Recurse -Force $Build -ErrorAction SilentlyContinue
    # this .ps1 can delete itself; the .bat that is still running is removed by a tiny detached command
    $bat = Join-Path $Here "Build EXE.bat"
    Start-Process cmd -ArgumentList '/c', "ping 127.0.0.1 -n 3 >nul & del /q `"$bat`" `"$PSCommandPath`"" -WindowStyle Hidden
    Write-Host "Only the 'Sign Maker' folder is left. Keep a copy of the originals if you may want to rebuild." -ForegroundColor Yellow
} else {
    Write-Host "Source files kept (-KeepSource)." -ForegroundColor Green
}
Write-Host ""
Write-Host "Double-click sign_maker.exe to open the designer." -ForegroundColor Cyan
