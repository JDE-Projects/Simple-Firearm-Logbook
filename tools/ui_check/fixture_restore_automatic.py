"""Build an automatic backup with one firearm, photo, and document, then
change the live logbook so the restore scenario has something to undo.
Writes only inside UI_DRIVE_APP_DIR and UI_DRIVE_OUT_DIR."""
import json
import os
import sys
import time

app_dir = os.environ["UI_DRIVE_APP_DIR"]
out_dir = os.environ["UI_DRIVE_OUT_DIR"]
sys.path.insert(0, app_dir)

from sfl import config, paths  # noqa: E402
from sfl.api import Api  # noqa: E402
from sfl.db import open_db  # noqa: E402
from sfl.services import auto_backup  # noqa: E402

paths.app_dir = lambda: app_dir
conn = open_db(os.path.join(app_dir, config.DB_FILENAME))
api = Api()
api.set_conn(conn)
saved = api.create_firearm("Smith & Wesson", "686", serial_number="INBACKUP")
firearm_id = saved["firearm_id"]
photo_name = "photos/00001_1.jpg"
document_name = "attachments/00001_document.txt"
os.makedirs(os.path.join(app_dir, config.PHOTOS_DIRNAME), exist_ok=True)
os.makedirs(os.path.join(app_dir, config.ATTACHMENTS_DIRNAME), exist_ok=True)
with open(os.path.join(app_dir, photo_name), "wb") as file:
    file.write(b"\xff\xd8\xff\xe0 automatic-restore photo \xff\xd9")
with open(os.path.join(app_dir, document_name), "wb") as file:
    file.write(b"automatic-restore document\n")
conn.execute(
    "INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, ?, 1, 1)",
    (firearm_id, photo_name),
)
conn.execute(
    "INSERT INTO attachments (firearm_id, filename, label, seq, size_bytes) VALUES (?, ?, ?, 1, ?)",
    (firearm_id, document_name, "document.txt", os.path.getsize(os.path.join(app_dir, document_name))),
)
conn.commit()
backup = auto_backup.create_backup(conn, app_dir, config.SCHEMA_VERSION, lambda message: None)
api.create_firearm("Glock", "19", serial_number="AFTERBACKUP")
conn.close()

print(json.dumps({"backup_name": backup.name, "ok": backup.ok}), flush=True)
while True:
    time.sleep(60)
