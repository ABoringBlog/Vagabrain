# AI menu for Windows 10/11 - PowerShell 5.1 compatible, no Win11-only APIs.
# Parallel to Linux ./ai ; original Linux files are untouched.
$ErrorActionPreference = "Continue"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
try { $OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Python = $null
foreach ($c in @("python","py")) { $cmd = Get-Command $c -ErrorAction SilentlyContinue; if ($cmd) { $Python = $cmd.Source; break } }
if (-not $Python) { Write-Host "Python 3 not found in PATH."; exit 1 }

$TextNames = @("Qwen3.6-35B-A3B","Qwen3.8 Flash-Next","Qwen3.5-397B-A17B Opus")
$TextKeys  = @("fast","balanced","max")
$ImgNames  = @("FLUX.1 dev Q5 (max)","RealVisXL V5 (balanced)","RealVisXL Lightning (fast)","Chroma1-HD Q8_0","Lustify v10 Krea Turbo INT8","PixelWave FLUX.1-schnell Q8_0","bigASP 3 FLUX.2 Klein 9B","CyberRealistic Pony v18 FP32")
$ImgTiers  = @("max","balanced","fast","chroma","lustify","pixelwave","bigasp","pony")

function Invoke-Py {
    param([string[]]$PyArgs)
    & $Python -B @PyArgs | Out-Host
    return [int]$LASTEXITCODE
}
function Show-Menu {
    Write-Host ""
    Write-Host "+--------------------------------------------------------------------------+"
    Write-Host "| MODEL LAUNCHER (Windows 10/11)                                           |"
    Write-Host "+--------------------------------------------------------------------------+"
    $free = ""
    try { $d = Get-PSDrive -Name ($Root.Substring(0,1)) -ErrorAction Stop; $free = "C: free (not AI partition): {0:N1} GB" -f ($d.Free/1GB) } catch {}
    if ($free) { Write-Host $free }
    Write-Host "TEXT MODELS"
    for ($i=0; $i -lt 3; $i++) { Write-Host ("  {0}  {1}" -f ($i+1), $TextNames[$i]) }
    Write-Host "IMAGE MODELS (stable-diffusion.cpp, needs Windows sd-cli.exe)"
    for ($i=0; $i -lt 8; $i++) { Write-Host ("  {0}  {1}" -f ($i+4), $ImgNames[$i]) }
    Write-Host "  12  Image upscaler 4x-UltraSharp"
    Write-Host "  F   First-run check (firstrun-win.py --check)"
    Write-Host "  P   Change launch password"
    Write-Host "  I   Import host storage ZIP   X   Export host storage ZIP"
    Write-Host "SYSTEM OPTIONS"
    $st = & $Python -B (Join-Path $Root "firstrun-win.py") --settings 2>$null | ConvertFrom-Json
    Write-Host ("  E   Exclusive mode (NAS/Linux only)   S  Auto swap/pagefile [{0}]   M  mmap [{1}]" -f $(if($st.auto_swap){"ON"}else{"OFF"}), $(if($st.mmap){"ON"}else{"OFF"}))
    Write-Host "  13  Unmount hint (stop Pengwin; does not power off)"
    Write-Host "  Q   Exit menu"
    Write-Host "+--------------------------------------------------------------------------+"
}

# Password gate (same config/password.json as Linux)
$Storage = & $Python -B (Join-Path $Root "local_storage.py") show
if (Test-Path (Join-Path $Storage "config\password.json")) {
    $rc = Invoke-Py @((Join-Path $Root "firstrun-win.py"), "--password-gate")
    if ($rc -ne 0) { exit 1 }
}
# First-run menu check (read-only); full firstrun only on request via F / firstrun-win.py
$rc = Invoke-Py @((Join-Path $Root "firstrun-win.py"), "--menu-check")
if ($rc -ne 0) { Write-Host "First-run check reported problems (see above). Entering menu anyway." }

Invoke-Py @((Join-Path $Root "firstrun-win.py"), "--pagefile-status") | Out-Null
while ($true) {
    Show-Menu
    $sel = Read-Host "Select"
    if ($null -eq $sel) { break }
    $sel = $sel.Trim()
    switch -Regex ($sel) {
        '^[Qq]$' { return }
        '^[Ii]$' { Invoke-Py @((Join-Path $Root "local_storage.py"), "import") | Out-Null; continue }
        '^[Xx]$' { Invoke-Py @((Join-Path $Root "local_storage.py"), "export") | Out-Null; continue }
        '^[Pp]$' { Invoke-Py @((Join-Path $Root "firstrun-win.py"), "--password-set") | Out-Null; continue }
        '^[Ff]$' { Invoke-Py @((Join-Path $Root "firstrun-win.py"), "--check") | Out-Null; continue }
        '^[Ss]$' { $st = & $Python -B (Join-Path $Root "firstrun-win.py") --settings | ConvertFrom-Json; $v = if($st.auto_swap){"off"}else{"on"}; Invoke-Py @((Join-Path $Root "firstrun-win.py"), "--set-auto-swap", $v) | Out-Null; if($v -eq "on"){ Invoke-Py @((Join-Path $Root "firstrun-win.py"), "--apply-pagefile") | Out-Null }; continue }
        '^[Mm]$' { $st = & $Python -B (Join-Path $Root "firstrun-win.py") --settings | ConvertFrom-Json; $v = if($st.mmap){"off"}else{"on"}; Invoke-Py @((Join-Path $Root "firstrun-win.py"), "--set-mmap", $v) | Out-Null; continue }
        '^[Ee]$' { Write-Host "Exclusive mode pauses NAS services; it is Linux/NAS only and is not run on Windows."; continue }
        '^13$' { Write-Host "To unmount: close this menu, then stop the Pengwin process / scheduled task PengwinAI. Windows will not be powered off."; continue }
        '^[1-3]$' {
            $i = [int]$sel - 1
            Invoke-Py @((Join-Path $Root "firstrun-win.py"), "--pagefile-status") | Out-Null
            Invoke-Py @((Join-Path $Root "win11\run-text-win.py"), $TextKeys[$i]) | Out-Null
            continue
        }
        '^([4-9]|10|11)$' {
            $i = [int]$sel - 4
            $prompt = Read-Host "Prompt (English recommended)"
            if (-not $prompt) { $prompt = "a photorealistic portrait, natural light" }
            Invoke-Py @((Join-Path $Root "win11\run-image-win.py"), $ImgTiers[$i], $prompt) | Out-Null
            continue
        }
        '^12$' {
            $inp = Read-Host "Input PNG path"
            if ($inp) {
                $factor = Read-Host "Factor 2/4/8/16 [4]"
                if (-not $factor) { $factor = "4" }
                $out = [System.IO.Path]::ChangeExtension($inp, $null).TrimEnd('.') + "-${factor}x.png"
                Invoke-Py @((Join-Path $Root "win11\run-image-win.py"), "upscale", $inp, $out, $factor) | Out-Null
            }
            continue
        }
        default { Write-Host "Unknown selection." }
    }
}
