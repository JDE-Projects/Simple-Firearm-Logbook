"""Plant records and enough photos, with no automatic backup, that the first
backup is still copying when the first-backup-close check asks to close."""
import json
import os
import sys
import time

app_dir = os.environ["UI_DRIVE_APP_DIR"]
sys.path.insert(0, app_dir)

from sfl import config, paths  # noqa: E402
from sfl.db import open_db  # noqa: E402

PHOTO_COUNT = 400

paths.app_dir = lambda: app_dir
conn = open_db(os.path.join(app_dir, config.DB_FILENAME))
conn.execute(
    "INSERT INTO firearms (log_number, make, model, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
    ("00001", "Glock", "19", "now", "now"),
)
firearm_id = conn.execute("SELECT id FROM firearms").fetchone()[0]
photos = os.path.join(app_dir, config.PHOTOS_DIRNAME)
os.makedirs(photos, exist_ok=True)
# Distinct contents, so every photo is its own copy in the backup.
for number in range(1, PHOTO_COUNT + 1):
    filename = f"00001_{number}.jpg"
    with open(os.path.join(photos, filename), "wb") as file:
        file.write(b"\xff\xd8" + number.to_bytes(4, "big") + bytes(500_000) + b"\xff\xd9")
    conn.execute(
        "INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, ?, ?, ?)",
        (firearm_id, f"photos/{filename}", number, number == 1),
    )
conn.commit()
conn.close()

print(json.dumps({"firearm_id": firearm_id, "photo_count": PHOTO_COUNT}), flush=True)
while True:
    time.sleep(60)
