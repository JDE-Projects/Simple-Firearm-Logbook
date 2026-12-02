"""ui_drive fixture for the backup-location-fail scenario. Plants one firearm
in the copied app folder, writes a settings file, then keeps it open. Python
opens files on Windows without delete sharing, so the app can still read the
settings but every save of them fails. While the app runs, a watcher fills in
the app's Windows Save dialog with a backup path in the run folder the first
time one appears, the same way a person would type it. The handle closes when
drive.py ends the run. Writes only inside UI_DRIVE_APP_DIR and UI_DRIVE_OUT_DIR."""
import ctypes
import json
import os
import sys
import threading
import time
from ctypes import wintypes

app_dir = os.environ["UI_DRIVE_APP_DIR"]
out_dir = os.environ["UI_DRIVE_OUT_DIR"]
sys.path.insert(0, app_dir)

from sfl import config, paths  # noqa: E402
from sfl.api import Api  # noqa: E402
from sfl.db import open_db  # noqa: E402

# The fixture runs from tools\ui_check, so point the app's folder lookup at
# the copied app, where the app itself will look.
paths.app_dir = lambda: app_dir

APP_TITLE = "Simple Firearm Logbook"
backup_path = os.path.join(out_dir, "ui-check-location-fail-backup.zip")

conn = open_db(os.path.join(app_dir, config.DB_FILENAME))
api = Api()
api.set_conn(conn)
created = api.create_firearm("Ruger", "10/22", serial_number="LOCFAIL1")
conn.close()

pref_path = os.path.join(app_dir, "simple_firearm_logbook.pref")
with open(pref_path, "w", encoding="utf-8") as f:
    json.dump({"theme": "dark"}, f)
held = open(pref_path, "rb")

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetWindow.restype = wintypes.HWND
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetDlgItem.restype = wintypes.HWND
user32.GetDlgItem.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetParent.restype = wintypes.HWND
user32.GetParent.argtypes = [wintypes.HWND]
user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumChildWindows.argtypes = [wintypes.HWND, EnumProc, wintypes.LPARAM]

GW_OWNER = 4
WM_SETTEXT = 0x000C
BM_CLICK = 0x00F5
IDOK = 1


def _text(hwnd, fn):
    buf = ctypes.create_unicode_buffer(256)
    fn(hwnd, buf, 256)
    return buf.value


def _find_dialog():
    """The visible standard dialog owned by the app's main window."""
    found = []

    def visit(hwnd, _):
        if user32.IsWindowVisible(hwnd) and _text(hwnd, user32.GetClassNameW) == "#32770":
            owner = user32.GetWindow(hwnd, GW_OWNER)
            if owner and _text(owner, user32.GetWindowTextW) == APP_TITLE:
                found.append(hwnd)
                return False
        return True

    user32.EnumWindows(EnumProc(visit), 0)
    return found[0] if found else None


def _file_name_box(dialog):
    """The Save dialog's file name box: an Edit inside a ComboBox, at any
    depth (the Save dialog nests it deeper than the Open dialog does)."""
    found = []

    def visit(hwnd, _):
        if _text(hwnd, user32.GetClassNameW) == "Edit":
            parent = user32.GetParent(hwnd)
            if parent and _text(parent, user32.GetClassNameW) == "ComboBox":
                found.append(hwnd)
                return False
        return True

    user32.EnumChildWindows(dialog, EnumProc(visit), 0)
    return found[0] if found else None


def _fill_dialog_once():
    status_path = os.path.join(out_dir, "dialog_watcher.txt")
    deadline = time.time() + 90
    while time.time() < deadline:
        dialog = _find_dialog()
        if dialog:
            time.sleep(1.0)  # let the dialog finish building its controls
            edit = _file_name_box(dialog)
            if not edit:
                with open(status_path, "w", encoding="utf-8") as f:
                    f.write("dialog found, file name box not found\n")
                return
            user32.SendMessageW(edit, WM_SETTEXT, 0, backup_path)
            user32.PostMessageW(user32.GetDlgItem(dialog, IDOK), BM_CLICK, 0, 0)
            with open(status_path, "w", encoding="utf-8") as f:
                f.write("filled\n")
            return
        time.sleep(0.25)
    with open(status_path, "w", encoding="utf-8") as f:
        f.write("no dialog appeared\n")


threading.Thread(target=_fill_dialog_once, daemon=True).start()

print(json.dumps({"firearm_ok": bool(created.get("ok")), "backup_path": backup_path}), flush=True)
while True:
    time.sleep(60)
