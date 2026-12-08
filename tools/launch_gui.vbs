Option Explicit
Dim fso, sh, root, exePath, pywPath, mainPy, args, i, arg
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
root = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
sh.CurrentDirectory = root
args = ""
For i = 0 To WScript.Arguments.Count - 1
    arg = WScript.Arguments(i)
    If InStr(arg, " ") > 0 Then
        args = args & " """ & arg & """"
    Else
        args = args & " " & arg
    End If
Next
pywPath = root & "\.venv\Scripts\pythonw.exe"
mainPy = root & "\gui\main.py"
exePath = root & "\Game-AFK-OneDragon.exe"
If fso.FileExists(pywPath) And fso.FileExists(mainPy) Then
    sh.Run """" & pywPath & """ """ & mainPy & """" & args, 0, False
ElseIf fso.FileExists(exePath) Then
    sh.Run """" & exePath & """" & args, 1, False
Else
    MsgBox "Neither .venv\Scripts\pythonw.exe nor Game-AFK-OneDragon.exe was found.", 16, "Game-AFK-OneDragon"
End If
