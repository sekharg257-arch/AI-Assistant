param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$SpriteArgs
)

$ErrorActionPreference = "SilentlyContinue"
Set-Location "C:\SpriteAssistant"

# Lock AI compute strictly to GPU 0 (RTX 3050 6 GB VRAM) + streaming Edge-TTS enabled
$gpuEnv = @{
    "CUDA_VISIBLE_DEVICES"     = "0"
    "OLLAMA_MAX_LOADED_MODELS" = "1"
    "OLLAMA_NUM_PARALLEL"      = "1"
    "OLLAMA_KEEP_ALIVE"        = "2m"
    "OLLAMA_FLASH_ATTENTION"   = "1"
    "SPRITE_ENABLE_TTS"        = "1"
}
foreach ($k in $gpuEnv.Keys) {
    Set-Item -Path ("Env:" + $k) -Value $gpuEnv[$k]
    [Environment]::SetEnvironmentVariable($k, $gpuEnv[$k], "User")
}

# Pin Python, Pythonw, & WebView2 binaries to Windows 11 High Performance GPU 0 (RTX 3050)
$dxReg = "HKCU:\Software\Microsoft\DirectX\UserGpuPreferences"
if (-not (Test-Path $dxReg)) { New-Item -Path $dxReg -Force | Out-Null }
Set-ItemProperty -Path $dxReg -Name "C:\SpriteAssistant\.venv\Scripts\python.exe" -Value "GpuPreference=2;"
Set-ItemProperty -Path $dxReg -Name "C:\SpriteAssistant\.venv\Scripts\pythonw.exe" -Value "GpuPreference=2;"
Get-ChildItem "C:\Program Files (x86)\Microsoft\EdgeWebView\Application\*\msedgewebview2.exe" -ErrorAction SilentlyContinue | ForEach-Object {
    Set-ItemProperty -Path $dxReg -Name $_.FullName -Value "GpuPreference=2;"
}

function Test-HttpUp {
    param([string]$Url)
    try {
        $resp = Invoke-WebRequest -Uri $Url -TimeoutSec 2 -UseBasicParsing
        return ($resp.StatusCode -eq 200)
    } catch {
        return $false
    }
}

if (-not (Test-HttpUp "http://127.0.0.1:11434/api/tags")) {
    $ollamaExe = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
    if (Test-Path $ollamaExe) {
        Start-Process -FilePath $ollamaExe -ArgumentList "serve" -WindowStyle Hidden
    } else {
        Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden
    }
    Start-Sleep -Milliseconds 1200
}

if (Test-HttpUp "http://127.0.0.1:8765/api/health") {
    try {
        $openRes = Invoke-RestMethod -Uri "http://127.0.0.1:8765/api/app/open" -Method Post -ContentType "application/json" -Body '{"spawn_if_missing":true}' -TimeoutSec 3
        if ($openRes.restored -or $openRes.spawned) {
            exit 0
        }
    } catch {}
}

$appArgs = '"C:\SpriteAssistant\sprite_app.py"'
if ($SpriteArgs -contains "--no-overlay" -or $env:SPRITE_NO_OVERLAY -eq "1") {
    $appArgs = '"C:\SpriteAssistant\sprite_app.py" --no-overlay'
}
Start-Process -FilePath "C:\SpriteAssistant\.venv\Scripts\pythonw.exe" `
    -ArgumentList $appArgs `
    -WorkingDirectory "C:\SpriteAssistant" `
    -WindowStyle Hidden
