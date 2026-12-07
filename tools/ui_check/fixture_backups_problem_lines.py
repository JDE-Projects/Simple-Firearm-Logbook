"""Plant every non-repair backup problem for the Backups problem-lines check.

This fixture creates a committed unchanged backup, preventing a launch backup.
The launch deep check can clear unchecked, so the helper rewrites all three
records until the scenario reads them. It writes only in UI_DRIVE_APP_DIR.
"""
import json
import os
import sys
import threading
import time

app_dir = os.environ["UI_DRIVE_APP_DIR"]
sys.path.insert(0, app_dir)

from sfl import config, paths  # noqa: E402
from sfl.db import open_db  # noqa: E402
from sfl.services import auto_backup, launch_check  # noqa: E402

paths.app_dir = lambda: app_dir
conn = open_db(os.path.join(app_dir, config.DB_FILENAME))
saved = auto_backup.create_backup(conn, app_dir, config.SCHEMA_VERSION, lambda _message: None, force=True)
conn.close()


def plant_problems():
    while True:
        launch_check.record_problem("files_missing", lambda _message: None)
        launch_check.record_problem("unchecked", lambda _message: None)
        auto_backup.record_problem(auto_backup.DAMAGED_LIST_CLEANUP_MESSAGE, lambda _message: None)
        time.sleep(0.25)


threading.Thread(target=plant_problems, daemon=True).start()
print(json.dumps({"ok": saved.ok}), flush=True)
while True:
    time.sleep(60)
