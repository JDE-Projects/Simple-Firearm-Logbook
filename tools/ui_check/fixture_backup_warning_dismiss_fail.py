"""Plant a repair-failure record and hold the preferences file open.

There is no automatic backup at launch, so the launch check cannot clear the
record. Holding the ordinary preferences file open prevents its atomic replace
when Dismiss saves, exercising the real failed-save path without an app hook.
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
held = open(paths._pref_path(), "rb")

print(json.dumps({"ok": True, "pref_held": True}), flush=True)
while True:
    time.sleep(60)
