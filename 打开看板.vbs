' ScreenTime dashboard launcher (no console window)
Option Explicit
Dim fso, sh, here, found, cmd, base, i, versions
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
here = fso.GetParentFolderName(WScript.ScriptFullName)

' Look for pythonw.exe / python.exe in the common per-user and machine locations.
versions = Array("314", "313", "312", "311", "310")
found = ""
For i = 0 To UBound(versions)
    base = sh.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Programs\Python\Python" & versions(i) & "\"
    If found = "" And fso.FileExists(base & "pythonw.exe") Then
        found = base & "pythonw.exe"
    End If
    If found = "" And fso.FileExists(base & "python.exe") Then
        found = base & "python.exe"
    End If
    base = sh.ExpandEnvironmentStrings("%ProgramFiles%") & "\Python" & versions(i) & "\"
    If found = "" And fso.FileExists(base & "pythonw.exe") Then
        found = base & "pythonw.exe"
    End If
Next

' Fall back to PATH lookup
If found = "" Then
    found = "pythonw.exe"
End If

cmd = """" & found & """ """ & here & "\server.py"" --open"
sh.Run cmd, 0, False