"""Plant a logbook with one firearm and one photo, so launch takes the first
automatic backup and close has something to back up."""
import json
import os
import sys
import time

app_dir = os.environ["UI_DRIVE_APP_DIR"]
sys.path.insert(0, app_dir)

from sfl import config, paths  # noqa: E402
from sfl.db import open_db  # noqa: E402

paths.app_dir = lambda: app_dir
conn = open_db(os.path.join(app_dir, config.DB_FILENAME))
conn.execute(
    "INSERT INTO firearms (log_number, make, model, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
    ("00001", "Glock", "19", "now", "now"),
)
firearm_id = conn.execute("SELECT id FROM firearms").fetchone()[0]
os.makedirs(os.path.join(app_dir, config.PHOTOS_DIRNAME), exist_ok=True)
with open(os.path.join(app_dir, config.PHOTOS_DIRNAME, "00001_1.jpg"), "wb") as file:
    file.write(b"\xff\xd8\xff\xe0 close-backup sample photo \xff\xd9")
conn.execute(
    "INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, ?, 1, 1)",
    (firearm_id, "photos/00001_1.jpg"),
)
conn.commit()
conn.close()

print(json.dumps({"firearm_id": firearm_id}), flush=True)
while True:
    time.sleep(60)
