Set WshShell = CreateObject("WScript.Shell")
Set FSO = CreateObject("Scripting.FileSystemObject")
WshShell.CurrentDirectory = "C:\SpriteAssistant"

Function IsServerUp(url)
    On Error Resume Next
    Dim http
    Set http = CreateObject("WinHttp.WinHttpRequest.5.1")
    http.SetTimeouts 300, 300, 300, 300
    http.Open "GET", url, False
    http.Send
    IsServerUp = (Err.Number = 0 And http.Status = 200)
    On Error GoTo 0
End Function

Function PostJson(url, body)
    On Error Resume Next
    Dim http
    Set http = CreateObject("WinHttp.WinHttpRequest.5.1")
    http.SetTimeouts 1000, 1000, 1500, 1500
    http.Open "POST", url, False
    http.SetRequestHeader "Content-Type", "application/json"
    http.Send body
    PostJson = (Err.Number = 0 And http.Status = 200)
    On Error GoTo 0
End Function

Function IsOllamaUp()
    IsOllamaUp = IsServerUp("http://127.0.0.1:11434/api/tags")
End Function

Dim wantOverlayOnly
wantOverlayOnly = False
Dim aIdx
For aIdx = 0 To WScript.Arguments.Count - 1
    If LCase(WScript.Arguments(aIdx)) = "--overlay" Then wantOverlayOnly = True
Next

Dim procEnv
Set procEnv = WshShell.Environment("PROCESS")
procEnv("CUDA_VISIBLE_DEVICES") = "0"
procEnv("OLLAMA_MAX_LOADED_MODELS") = "1"
procEnv("OLLAMA_NUM_PARALLEL") = "1"
procEnv("OLLAMA_KEEP_ALIVE") = "2m"
procEnv("OLLAMA_FLASH_ATTENTION") = "1"
procEnv("SPRITE_ENABLE_TTS") = "1"

If Not IsOllamaUp() Then
    Dim ollamaPath
    ollamaPath = WshShell.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Programs\Ollama\ollama.exe"
    If FSO.FileExists(ollamaPath) Then
        WshShell.Run """" & ollamaPath & """ serve", 0, False
    Else
        WshShell.Run "ollama serve", 0, False
    End If
    WScript.Sleep 1200
End If

If IsServerUp("http://127.0.0.1:8765/api/health") Then
    If wantOverlayOnly Then
        PostJson "http://127.0.0.1:8765/api/overlay", "{""action"":""open"",""corner"":""bottom-right""}"
    Else
        PostJson "http://127.0.0.1:8765/api/app/open", "{""spawn_if_missing"":true}"
        If WshShell.ExpandEnvironmentStrings("%SPRITE_NO_OVERLAY%") <> "1" Then
            PostJson "http://127.0.0.1:8765/api/overlay", "{""action"":""open"",""corner"":""bottom-right""}"
        End If
    End If
    WScript.Quit 0
End If

Dim appCmd
appCmd = """C:\SpriteAssistant\.venv\Scripts\pythonw.exe"" ""C:\SpriteAssistant\sprite_app.py"""
If wantOverlayOnly Then
    appCmd = appCmd & " --overlay"
ElseIf WshShell.ExpandEnvironmentStrings("%SPRITE_NO_OVERLAY%") = "1" Then
    appCmd = appCmd & " --no-overlay"
End If
WshShell.Run appCmd, 0, False
