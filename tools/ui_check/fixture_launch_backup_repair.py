"""Plant a logbook with one committed automatic backup, then damage it by
deleting one stored photo copy, so the launch check replaces it."""
import json
import os
import sys
import time

app_dir = os.environ["UI_DRIVE_APP_DIR"]
sys.path.insert(0, app_dir)

from sfl import config, paths  # noqa: E402
from sfl.db import open_db  # noqa: E402
from sfl.services import auto_backup  # noqa: E402

paths.app_dir = lambda: app_dir
conn = open_db(os.path.join(app_dir, config.DB_FILENAME))
conn.execute(
    "INSERT INTO firearms (log_number, make, model, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
    ("00001", "Glock", "19", "now", "now"),
)
firearm_id = conn.execute("SELECT id FROM firearms").fetchone()[0]
photos = os.path.join(app_dir, config.PHOTOS_DIRNAME)
os.makedirs(photos, exist_ok=True)
for number in (1, 2):
    filename = f"00001_{number}.jpg"
    with open(os.path.join(photos, filename), "wb") as file:
        file.write(b"\xff\xd8\xff\xe0 repair sample photo " + str(number).encode() + b" \xff\xd9")
    conn.execute(
        "INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, ?, ?, ?)",
        (firearm_id, f"photos/{filename}", number, number == 1),
    )
conn.commit()
saved = auto_backup.create_backup(conn, app_dir, config.SCHEMA_VERSION, lambda _message: None, force=True)
conn.close()

backups = os.path.join(app_dir, config.BACKUPS_DIRNAME)
with open(os.path.join(backups, auto_backup._list_name(saved.name)), encoding="utf-8") as reader:
    listed = json.load(reader)
damaged = next(entry for entry in listed["files"] if entry["stored_filename"].endswith("00001_2.jpg"))
os.remove(os.path.join(backups, damaged["object"].replace("/", os.sep)))

print(json.dumps({"ok": saved.ok, "damaged_backup": saved.name}), flush=True)
while True:
    time.sleep(60)
