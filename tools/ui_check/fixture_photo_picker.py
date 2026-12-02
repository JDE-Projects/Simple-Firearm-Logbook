"""Plant a logbook with one firearm and no photos, plus a real sample image
in the run folder for the native photo picker to choose."""
import json
import os
import sys
import time

app_dir = os.environ["UI_DRIVE_APP_DIR"]
out_dir = os.environ["UI_DRIVE_OUT_DIR"]
sys.path.insert(0, app_dir)

from PIL import Image  # noqa: E402

from sfl import config, paths  # noqa: E402
from sfl.db import open_db  # noqa: E402

paths.app_dir = lambda: app_dir
conn = open_db(os.path.join(app_dir, config.DB_FILENAME))
conn.execute(
    "INSERT INTO firearms (log_number, make, model, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
    ("00001", "Glock", "19", "now", "now"),
)
conn.commit()
conn.close()

pick_dir = os.path.join(out_dir, "pick")
os.makedirs(pick_dir, exist_ok=True)
sample = os.path.join(pick_dir, "sample.jpg")
Image.new("RGB", (320, 240), (20, 140, 130)).save(sample, "JPEG")

print(json.dumps({"sample": sample}), flush=True)
while True:
    time.sleep(60)
