' Run a command with a hidden window. Args: <workdir> <exe> [args...]
Set sh = CreateObject("WScript.Shell")
If WScript.Arguments.Count < 2 Then WScript.Quit 0
sh.CurrentDirectory = WScript.Arguments(0)
cmd = ""
For i = 1 To WScript.Arguments.Count - 1
  a = WScript.Arguments(i)
  If InStr(a, " ") > 0 Then a = """" & a & """"
  cmd = cmd & a & " "
Next
sh.Run cmd, 0, False
