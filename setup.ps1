<#
Controls Submittal Review Agent: one command setup for a fresh Windows PC.

  powershell -ExecutionPolicy Bypass -File .\setup.ps1
  powershell -ExecutionPolicy Bypass -File .\setup.ps1 -JobsDir D:\reviews\jobs

What it does, in order:
  1. Checks for Python 3.12, Git and Ollama. Anything missing is listed with its
     official download page, and setup stops. It never downloads an installer.
  2. Creates .venv with Python 3.12 and installs requirements.txt into it.
  3. Starts Ollama if it is not answering, then runs: ollama pull gemma3:4b
  4. Creates the jobs folder (default: Documents\submittal_review_jobs) and records
     it in local_settings.json, which is never committed. Job data, verdict logs and
     miss logs live there, never in the repo.
  5. Runs a smoke test: the agent on one synthetic job (the seeded fixture and its
     clean twin), prints the scorecard, then PASS or FAIL.

Switches:
  -JobsDir <path>   jobs folder outside this repo
  -SkipModelPull    skip ollama pull (the model is already there)
  -Offline          smoke test with recorded replies, no Ollama needed (Ollama is still checked)
#>
param(
    [string]$JobsDir = "",
    [switch]$SkipModelPull,
    [switch]$Offline
)

$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $MyInvocation.MyCommand.Path
$Model = "gemma3:4b"
$Links = @{
    "Python 3.12" = "https://www.python.org/downloads/windows/"
    "Git"         = "https://git-scm.com/download/win"
    "Ollama"      = "https://ollama.com/download/windows"
}

function Write-Step([string]$text) { Write-Host ""; Write-Host "== $text" }

function Find-Python312 {
    $ErrorActionPreference = "Continue"  # a missing version writes to stderr; that is an answer, not an error
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) {
        $exe = & $py.Source -3.12 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $exe) { return $exe.Trim() }
    }
    foreach ($name in @("python", "python3")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if (-not $cmd -or $cmd.Source -like "*WindowsApps*") { continue }  # skip the Microsoft Store stub
        $ver = & $cmd.Source -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver -and $ver.Trim() -eq "3.12") { return $cmd.Source }
    }
    $default = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"
    if (Test-Path $default) { return $default }
    return $null
}

function Find-Ollama {
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $default = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
    if (Test-Path $default) { return $default }
    return $null
}

function Test-OllamaUp {
    try { Invoke-RestMethod -Uri "http://localhost:11434/api/tags" -TimeoutSec 3 | Out-Null; return $true }
    catch { return $false }
}

# ---- 1. prerequisites ----------------------------------------------------------
Write-Step "Checking for Python 3.12, Git and Ollama"
$python = Find-Python312
$git = Get-Command git -ErrorAction SilentlyContinue
$ollama = Find-Ollama
$missing = @()
if ($python) { Write-Host "  Python 3.12: $python" } else { $missing += "Python 3.12" }
if ($git) { Write-Host "  Git: $($git.Source)" } else { $missing += "Git" }
if ($ollama) { Write-Host "  Ollama: $ollama" } else { $missing += "Ollama" }
if ($missing.Count -gt 0) {
    Write-Host ""
    Write-Host "Missing. Install each from its official page, then run setup.ps1 again:"
    foreach ($m in $missing) { Write-Host ("  {0,-12} {1}" -f $m, $Links[$m]) }
    if ($missing -contains "Python 3.12") {
        Write-Host "  (Python: tick 'Add python.exe to PATH' or keep the py launcher, both work.)"
    }
    Write-Host "SETUP FAIL"
    exit 1
}

# ---- 2. virtual environment ------------------------------------------------------
Write-Step "Creating .venv and installing requirements"
$venvPy = Join-Path $Repo ".venv\Scripts\python.exe"
if (Test-Path $venvPy) {
    $ver = & $venvPy -c "import sys; print('%d.%d' % sys.version_info[:2])"
    if ($ver.Trim() -ne "3.12") {
        Write-Host "  .venv uses Python $ver; rebuilding it with Python 3.12"
        Remove-Item -Recurse -Force (Join-Path $Repo ".venv")
    }
}
if (-not (Test-Path $venvPy)) {
    & $python -m venv (Join-Path $Repo ".venv")
    if ($LASTEXITCODE -ne 0) { Write-Host "Could not create .venv."; Write-Host "SETUP FAIL"; exit 1 }
}
& $venvPy -m pip install --disable-pip-version-check -q -r (Join-Path $Repo "requirements.txt")
if ($LASTEXITCODE -ne 0) { Write-Host "pip install failed (see above)."; Write-Host "SETUP FAIL"; exit 1 }
Write-Host "  .venv ready: $venvPy"

# ---- 3. local model -----------------------------------------------------------
Write-Step "Local model $Model"
if (-not (Test-OllamaUp)) {
    Write-Host "  Ollama is not answering on localhost:11434; starting it"
    Start-Process -FilePath $ollama -ArgumentList "serve" -WindowStyle Hidden
    $deadline = (Get-Date).AddSeconds(45)
    while (-not (Test-OllamaUp) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 2 }
}
if (-not (Test-OllamaUp)) {
    Write-Host "  Ollama did not start. Open the Ollama app from the Start menu, then run setup.ps1 again."
    if (-not $Offline) { Write-Host "SETUP FAIL"; exit 1 }
} elseif ($SkipModelPull) {
    Write-Host "  skipped ollama pull (-SkipModelPull)"
} else {
    & $ollama pull $Model
    if ($LASTEXITCODE -ne 0) { Write-Host "ollama pull $Model failed (see above)."; Write-Host "SETUP FAIL"; exit 1 }
}

# ---- 4. jobs folder, outside the repo --------------------------------------------
Write-Step "Jobs folder"
if (-not $JobsDir) { $JobsDir = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "submittal_review_jobs" }
$JobsDir = [IO.Path]::GetFullPath($JobsDir)
$repoFull = [IO.Path]::GetFullPath($Repo).TrimEnd("\")
if ($JobsDir.TrimEnd("\") -eq $repoFull -or $JobsDir.StartsWith($repoFull + "\", [StringComparison]::OrdinalIgnoreCase)) {
    Write-Host "  $JobsDir is inside the repo. Job data never lives in the repo; pick another -JobsDir."
    Write-Host "SETUP FAIL"
    exit 1
}
New-Item -ItemType Directory -Force -Path $JobsDir | Out-Null
$settings = @{ jobs_dir = $JobsDir } | ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $Repo "local_settings.json"), $settings, (New-Object Text.UTF8Encoding $false))
Write-Host "  $JobsDir (saved in local_settings.json, which git ignores)"

# ---- 5. smoke test ------------------------------------------------------------
Write-Step "Smoke test: one synthetic job"
$classifier = "ollama"
if ($Offline) { $classifier = "recorded" }
Push-Location $Repo
try {
    & $venvPy -m improve smoke --classifier $classifier --jobs-dir $JobsDir
    $smoke = $LASTEXITCODE
} finally { Pop-Location }
Write-Host ""
if ($smoke -eq 0) {
    Write-Host "PASS"
    Write-Host "Next: README.txt, section FIRST_RUN."
    exit 0
}
Write-Host "FAIL (the scorecard above shows what differed)"
exit 1
