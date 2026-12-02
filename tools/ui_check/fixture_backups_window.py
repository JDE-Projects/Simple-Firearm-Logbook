"""Plant backup-window data in the copied app folder for the ui_drive check.

Writes only inside UI_DRIVE_APP_DIR and UI_DRIVE_OUT_DIR.  The problem note is
kept in place until the check deletes the automatic backups, and the manual
backup file is moved after the check deletes the automatic backups, so
reopening the window can prove the wording for a file that is no longer present.
"""
import datetime
import json
import os
import sys
import threading
import time

app_dir = os.environ["UI_DRIVE_APP_DIR"]
out_dir = os.environ["UI_DRIVE_OUT_DIR"]
sys.path.insert(0, app_dir)

from sfl import config, paths, prefs  # noqa: E402
from sfl.api import Api  # noqa: E402
from sfl.db import open_db  # noqa: E402
from sfl.services import auto_backup  # noqa: E402

paths.app_dir = lambda: app_dir
conn = open_db(os.path.join(app_dir, config.DB_FILENAME))
api = Api()
api.set_conn(conn)
api.create_firearm("Ruger", "10/22", serial_number="BACKUPS1")
first = auto_backup.create_backup(conn, app_dir, config.SCHEMA_VERSION, lambda message: None)
api.create_firearm("Glock", "19", serial_number="BACKUPS2")
second = auto_backup.create_backup(conn, app_dir, config.SCHEMA_VERSION, lambda message: None)
conn.close()

manual_path = os.path.join(out_dir, "manual-backup.zip")
moved_manual_path = os.path.join(out_dir, "manual-backup-moved.zip")
with open(manual_path, "wb") as file:
    file.write(b"manual backup placeholder\n")
problem_message = "The planted automatic-backup warning."
backups_folder = os.path.join(app_dir, config.BACKUPS_DIRNAME)


def _list_count():
    if not os.path.isdir(backups_folder):
        return 0
    return sum(1 for name in os.listdir(backups_folder) if auto_backup.LIST_FILENAME_RE.fullmatch(name))


def _save_pref(key, value):
    saved = prefs.load_prefs()
    saved[key] = value
    prefs.save_prefs(saved)


_save_pref("last_manual_backup", {
    "path": manual_path,
    "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
})


def _stage_events():
    # The app's own launch backup clears any problem note, and the app's own
    # settings saves can overwrite this process's write, so keep the note in
    # place until the check deletes the automatic backups (T6).
    deadline = time.time() + 15
    while _list_count() < 3 and time.time() < deadline:
        time.sleep(0.25)
    while _list_count() > 1:
        if not prefs.load_prefs().get("backup_problem"):
            _save_pref("backup_problem", {
                "message": problem_message,
                "at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            })
        time.sleep(0.5)
    # Then move the manual file so reopening the window shows "last saved to".
    if os.path.isfile(manual_path):
        os.replace(manual_path, moved_manual_path)


threading.Thread(target=_stage_events, daemon=True).start()
print(json.dumps({
    "ok": first.ok and second.ok,
    "manual_path": manual_path,
    "problem": problem_message,
}), flush=True)
while True:
    time.sleep(60)
