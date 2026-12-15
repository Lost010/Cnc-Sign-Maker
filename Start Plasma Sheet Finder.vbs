' Starts Plasma Sheet Finder with no console window.
' Works even if .pyw files are not linked to Python.
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
script = fso.BuildPath(here, "plasma_sheet_finder.py")
exe = fso.BuildPath(here, "plasma finder windows\Plasma Sheet Finder\plasma_sheet_finder.exe")
If fso.FileExists(exe) Then
  sh.Run """" & exe & """", 1, False
  WScript.Quit
End If
On Error Resume Next
sh.Run "pyw -3 """ & script & """", 0, False
If Err.Number <> 0 Then
  Err.Clear
  sh.Run "pythonw """ & script & """", 0, False
  If Err.Number <> 0 Then
    MsgBox "Python 3 was not found." & vbCrLf & vbCrLf & "Install it from python.org (tick Add python.exe to PATH)," & vbCrLf & "or run plasma finder windows\Build Plasma Finder EXE.bat.", 16, "Plasma Sheet Finder"
  End If
End If
