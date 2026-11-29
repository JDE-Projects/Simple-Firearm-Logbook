"""ui_drive fixture for the update-label scenario.

Saves the app's minimum window size and disables the startup update check.
Writes only inside UI_DRIVE_APP_DIR.
"""
import json
import os
import sys
import time

app_dir = os.environ["UI_DRIVE_APP_DIR"]
sys.path.insert(0, app_dir)

from sfl import paths, prefs  # noqa: E402

paths.app_dir = lambda: app_dir

window = {"x": 200, "y": 150, "width": 1000, "height": 680}
saved = prefs.save_prefs({"window": window, "startup_update_check": False})

print(json.dumps({"saved": saved, "window": window, "startup_update_check": False}), flush=True)
while True:
    time.sleep(60)
