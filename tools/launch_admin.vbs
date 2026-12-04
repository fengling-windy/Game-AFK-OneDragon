Option Explicit
' Launch GUI as admin (forwards any CLI flags such as --tray).
' Relay through wscript so every child console is created with SW_HIDE (no black window).
Dim fso, shellApp, root, ts, f, args, i, arg
Set fso = CreateObject("Scripting.FileSystemObject")
Set shellApp = CreateObject("Shell.Application")
root = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
args = ""
For i = 0 To WScript.Arguments.Count - 1
    arg = WScript.Arguments(i)
    If InStr(arg, " ") > 0 Then
        args = args & " """ & arg & """"
    Else
        args = args & " " & arg
    End If
Next
ts = root & "\logs\launch_trace.log"
On Error Resume Next
Set f = fso.OpenTextFile(ts, 8, True)
f.WriteLine Now & " launch_admin enter args=[" & args & "]"
f.Close
Err.Clear
shellApp.ShellExecute "wscript.exe", """" & root & "\tools\hidden_run.vbs""" & args, root, "runas", 1
Set f = fso.OpenTextFile(ts, 8, True)
f.WriteLine Now & " ShellExecute Err=" & Err.Number & " " & Err.Description
f.Close
On Error Goto 0
