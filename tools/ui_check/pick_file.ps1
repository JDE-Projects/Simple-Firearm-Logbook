# Answers the native Windows Open dialog for the ui_drive photo-picker
# scenario. Start it just before that run. It acts only on an Open dialog
# owned by a process whose command line runs from a %TEMP%\ui-drive-* run
# folder, types that run folder's pick\sample.jpg, and presses Open.
# Gives up after the timeout without touching anything else.
param([int]$TimeoutSeconds = 90)
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type @"
using System; using System.Runtime.InteropServices; using System.Text;
public static class PickW32 {
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern IntPtr SendMessage(IntPtr h, uint m, IntPtr w, string l);
  [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
}
"@
$root = [System.Windows.Automation.AutomationElement]::RootElement
$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
while ((Get-Date) -lt $deadline) {
  $dialogs = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants,
    (New-Object System.Windows.Automation.PropertyCondition(
      [System.Windows.Automation.AutomationElement]::ClassNameProperty, "#32770")))
  foreach ($d in $dialogs) {
    $procId = $d.Current.ProcessId
    $cmd = (Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction SilentlyContinue).CommandLine
    if ($cmd -notmatch '\\Temp\\(ui-drive-[0-9a-f]{32})\\') { continue }
    $sample = Join-Path $env:TEMP "$($Matches[1])\pick\sample.jpg"
    if (-not (Test-Path -LiteralPath $sample)) { continue }
    # The file name box (id 1148) holds an Edit control; set its text with
    # WM_SETTEXT, then press Open by sending the dialog IDOK (WM_COMMAND 1).
    $combo = $d.FindFirst([System.Windows.Automation.TreeScope]::Descendants,
      (New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, "1148")))
    if (-not $combo) { continue }
    $edit = $combo.FindFirst([System.Windows.Automation.TreeScope]::Descendants,
      (New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Edit)))
    if (-not $edit) { $edit = $combo }
    $editHwnd = [IntPtr]$edit.Current.NativeWindowHandle
    $dialogHwnd = [IntPtr]$d.Current.NativeWindowHandle
    if ($editHwnd -eq [IntPtr]::Zero -or $dialogHwnd -eq [IntPtr]::Zero) { continue }
    [void][PickW32]::SendMessage($editHwnd, 0x000C, [IntPtr]::Zero, $sample)
    Start-Sleep -Milliseconds 300
    [void][PickW32]::PostMessage($dialogHwnd, 0x0111, [IntPtr]1, [IntPtr]::Zero)
    "picked $sample"
    exit 0
  }
  Start-Sleep -Milliseconds 500
}
"no matching Open dialog within $TimeoutSeconds s"
exit 1
