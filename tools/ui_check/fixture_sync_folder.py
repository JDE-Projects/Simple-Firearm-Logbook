"""ui_drive fixture for the sync-folder scenarios. Plants one firearm in the
copied app folder so the app takes its normal first automatic backup at
launch. Writes only inside UI_DRIVE_APP_DIR."""
import json
import os
import sys
import time

app_dir = os.environ["UI_DRIVE_APP_DIR"]
sys.path.insert(0, app_dir)

from sfl import config, paths  # noqa: E402
from sfl.api import Api  # noqa: E402
from sfl.db import open_db  # noqa: E402

paths.app_dir = lambda: app_dir
conn = open_db(os.path.join(app_dir, config.DB_FILENAME))
api = Api()
api.set_conn(conn)
created = api.create_firearm("Ruger", "10/22", serial_number="SYNC1")
conn.close()

print(json.dumps({"firearm_ok": bool(created and created.get("ok", True))}), flush=True)
while True:
    time.sleep(60)
