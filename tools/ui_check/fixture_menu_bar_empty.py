"""ui_drive fixture for an empty-logbook File menu check.

The app starts with no firearm rows. Writes only inside UI_DRIVE_APP_DIR.
"""
import json
import time

print(json.dumps({"empty_logbook": True}), flush=True)
while True:
    time.sleep(60)
