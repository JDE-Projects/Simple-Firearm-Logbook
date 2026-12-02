"""Plant a logbook whose first automatic backup is already committed, the
state the first backup leaves behind, plus one photo for the check to add.
Writes only inside UI_DRIVE_APP_DIR."""
import base64
import io
import json
import os
import sys
import time

app_dir = os.environ["UI_DRIVE_APP_DIR"]
sys.path.insert(0, app_dir)

from PIL import Image  # noqa: E402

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
for number in (1, 2, 3):
    filename = f"00001_{number}.jpg"
    with open(os.path.join(photos, filename), "wb") as file:
        file.write(b"\xff\xd8" + bytes([number]) * 1000 + b"\xff\xd9")
    conn.execute(
        "INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, ?, ?, ?)",
        (firearm_id, f"photos/{filename}", number, number == 1),
    )
conn.commit()
result = auto_backup.create_backup(conn, app_dir, config.SCHEMA_VERSION, lambda _message: None)
conn.close()
if not result.ok:
    raise SystemExit(f"the planted first backup failed: {result.detail}")

buf = io.BytesIO()
Image.new("RGB", (64, 48), (200, 60, 60)).save(buf, "JPEG")
print(json.dumps({
    "firearm_id": firearm_id,
    "photo_jpeg": base64.b64encode(buf.getvalue()).decode("ascii"),
}), flush=True)
while True:
    time.sleep(60)
