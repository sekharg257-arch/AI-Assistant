param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$SpriteArgs
)

$ErrorActionPreference = "SilentlyContinue"
Set-Location "C:\SpriteAssistant"

# Lock AI compute strictly to GPU 0 (NVIDIA GeForce RTX 3050 6 GB VRAM) + two-way Edge-TTS active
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

$dxReg = "HKCU:\Software\Microsoft\DirectX\UserGpuPreferences"
if (-not (Test-Path $dxReg)) { New-Item -Path $dxReg -Force | Out-Null }
Set-ItemProperty -Path $dxReg -Name "C:\SpriteAssistant\.venv\Scripts\python.exe" -Value "GpuPreference=2;"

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

if (-not $SpriteArgs -or $SpriteArgs.Count -eq 0) {
    $SpriteArgs = @("tui")
}

$pyExe = "C:\SpriteAssistant\.venv\Scripts\python.exe"
$entryScript = "C:\SpriteAssistant\sprite.py"
$argStr = ($SpriteArgs | ForEach-Object { '"' + ($_ -replace '"', '\"') + '"' }) -join ' '

$wtCmd = Get-Command "wt.exe" -ErrorAction SilentlyContinue
if ($wtCmd) {
    Start-Process -FilePath $wtCmd.Source `
        -ArgumentList "--title `"Sprite Cyber-Terminal`" -d `"C:\SpriteAssistant`" powershell.exe -NoProfile -ExecutionPolicy Bypass -Command `"& '$pyExe' '$entryScript' $argStr`"" `
        -WorkingDirectory "C:\SpriteAssistant"
} else {
    Start-Process -FilePath "powershell.exe" `
        -ArgumentList "-NoProfile -ExecutionPolicy Bypass -Command `"& '$pyExe' '$entryScript' $argStr`"" `
        -WorkingDirectory "C:\SpriteAssistant"
}
