"""Plant a repair-failure record without an automatic backup.

The launch check has no backup to inspect, so it cannot clear this record.
The app may take its first automatic backup after page load, but that does not
clear repair-failure records. This keeps the warning available for the check.
"""
import json
import os
import sys
import time

app_dir = os.environ["UI_DRIVE_APP_DIR"]
sys.path.insert(0, app_dir)

from sfl import paths  # noqa: E402
from sfl.services import launch_check  # noqa: E402

paths.app_dir = lambda: app_dir
launch_check.record_problem("repair_failed", lambda _message: None)

print(json.dumps({"ok": True, "message": launch_check.REPAIR_FAILED_MESSAGE}), flush=True)
while True:
    time.sleep(60)
