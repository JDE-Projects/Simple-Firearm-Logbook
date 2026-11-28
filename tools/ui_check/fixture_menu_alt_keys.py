"""ui_drive fixture for the menu-alt-keys scenario. Presses real Alt+S and
Alt+F through Windows' own keyboard input, so the keys pass through Qt the
way a person's would (the driver's own key events go straight to the page).

The page script signals each step by saving the startup update check
setting, which this fixture sees in the settings file: off means "press
Alt+S", then on means "press Alt+F". Before each press the app window is
brought to the front and clicked once in an empty spot so the page holds
keyboard focus. Keys and the click are sent only while the app window is
the active window; otherwise the step is skipped and the reason written to
menu_alt_keys.txt in the run folder, so no key ever reaches another program.
Writes only inside UI_DRIVE_APP_DIR and UI_DRIVE_OUT_DIR."""
import ctypes
import json
import os
import time
from ctypes import wintypes

app_dir = os.environ["UI_DRIVE_APP_DIR"]
out_dir = os.environ["UI_DRIVE_OUT_DIR"]
pref_path = os.path.join(app_dir, "simple_firearm_logbook.pref")
status_path = os.path.join(out_dir, "menu_alt_keys.txt")

APP_TITLE = "Simple Firearm Logbook"
VK_MENU = 0x12
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004

user32 = ctypes.WinDLL("user32", use_last_error=True)
EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [EnumProc, wintypes.LPARAM]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_void_p]
user32.mouse_event.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]


def _status(line):
    with open(status_path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _app_window():
    found = []

    def visit(hwnd, _):
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, buf, 256)
        if user32.IsWindowVisible(hwnd) and buf.value == APP_TITLE:
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(EnumProc(visit), 0)
    return found[0] if found else None


def _startup_check_pref():
    try:
        with open(pref_path, encoding="utf-8") as f:
            return json.load(f).get("startup_update_check")
    except (OSError, ValueError):
        return None


def _wait_for_pref(value, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _startup_check_pref() is value:
            return True
        time.sleep(0.2)
    return False


def _is_front(hwnd):
    return user32.GetForegroundWindow() == hwnd


def _focus_page(hwnd):
    """Bring the window forward and click an empty spot low in the page."""
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.3)
    if not _is_front(hwnd):
        return False
    rect = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    point = wintypes.POINT(rect.right // 2, int(rect.bottom * 0.7))
    user32.ClientToScreen(hwnd, ctypes.byref(point))
    before = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(before))
    if not _is_front(hwnd):
        return False
    user32.SetCursorPos(point.x, point.y)
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, None)
    user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, None)
    user32.SetCursorPos(before.x, before.y)
    time.sleep(0.3)
    return _is_front(hwnd)


def _press_alt(letter, hwnd):
    if not _focus_page(hwnd):
        _status(f"Alt+{letter}: skipped, the app window was not the active window")
        return
    vk = ord(letter)
    user32.keybd_event(VK_MENU, 0, 0, None)
    user32.keybd_event(vk, 0, 0, None)
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, None)
    user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, None)
    _status(f"Alt+{letter}: sent")


def _run():
    for value, letter in ((False, "S"), (True, "F")):
        if not _wait_for_pref(value):
            _status(f"Alt+{letter}: skipped, the page never signalled")
            return
        hwnd = _app_window()
        if not hwnd:
            _status(f"Alt+{letter}: skipped, the app window was not found")
            return
        _press_alt(letter, hwnd)


print(json.dumps({"ready": True}), flush=True)
_run()
while True:
    time.sleep(60)
