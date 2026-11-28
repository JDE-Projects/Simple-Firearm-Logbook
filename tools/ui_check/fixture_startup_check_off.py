"""ui_drive fixture for startup-check-off. Writes the preference that disables
the quiet startup update check. Writes only inside UI_DRIVE_APP_DIR."""
import json
import os
import time

app_dir = os.environ["UI_DRIVE_APP_DIR"]
path = os.path.join(app_dir, "simple_firearm_logbook.pref")
with open(path, "w", encoding="utf-8") as f:
    json.dump({"startup_update_check": False}, f)

print(json.dumps({"startup_update_check": False}), flush=True)
while True:
    time.sleep(60)
