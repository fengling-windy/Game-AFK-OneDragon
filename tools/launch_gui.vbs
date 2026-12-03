Option Explicit
Dim fso, sh, root, exePath, args, i
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
root = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
sh.CurrentDirectory = root
args = ""
For i = 0 To WScript.Arguments.Count - 1
    args = args & " " & WScript.Arguments(i)
Next
exePath = root & "\Game-AFK-OneDragon.exe"
If Not fso.FileExists(exePath) Then
    exePath = root & "\Auto-AFK.exe"
End If
If fso.FileExists(exePath) Then
    sh.Run """" & exePath & """" & args, 1, False
Else
    sh.Run """" & root & "\.venv\Scripts\pythonw.exe"" """ & root & "\gui\main.py""" & args, 0, False
End If
