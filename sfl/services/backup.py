"""Backup: a complete, restorable archive of the database plus every photo
and document file it references. Separate from Export (sfl.services.export),
which produces share/print output, not a restorable copy. create_backup runs
the native Save dialog; _write_backup_zip does the actual work and has no
window dependency, so it can be tested directly."""
import base64
import datetime
import json
import os
import tempfile
import zipfile

import webview

from sfl import config, paths, platform_win, prefs, storage
from sfl.debug_log import describe_error
from sfl.db import connection_lock, resolve_connection
from sfl.services import auto_backup
from sfl.utils import copy_stream


def create_backup(conn, window, log):
    """Native Save dialog, default filename SFL_Backup_MMDDYYYY_HHMM.zip,
    then hands off to _write_backup_zip for the actual archive."""
    try:
        stamp = datetime.datetime.now().strftime("%m%d%Y_%H%M")
        default_name = f"SFL_Backup_{stamp}.zip"
        saved = prefs.load_prefs(log)
        last_folder = saved.get("last_backup_folder")
        directory = last_folder if isinstance(last_folder, str) and os.path.isdir(last_folder) else platform_win.documents_folder()
        result = window.create_file_dialog(
            webview.FileDialog.SAVE, save_filename=default_name, file_types=("ZIP Files (*.zip)",), directory=directory
        )
        if not result:
            return {"ok": True, "cancelled": True}
        path = result[0] if isinstance(result, (list, tuple)) else result
        if not path:
            return {"ok": True, "cancelled": True}
        if not path.lower().endswith(".zip"):
            path += ".zip"
        path = os.path.abspath(path)
        outcome = _write_backup_zip(conn, path, log)
        outcome["path"] = path
        if outcome.get("ok"):
            saved = prefs.load_prefs(log)
            saved["last_manual_backup"] = {
                "path": path,
                "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            }
            saved["last_backup_folder"] = os.path.dirname(path)
            if not prefs.save_prefs(saved, log):
                outcome["warning"] = "Your backup was saved, but the app couldn't record where it was saved."
                log("Manual backup location could not be saved")
        return outcome
    except Exception as e:
        log(f"create_backup failed ({describe_error(e)})")
        return {"ok": False, "error": "Couldn't create the backup."}


def _write_backup_zip(conn, dest_path, log):
    """Writes the actual backup zip to dest_path: a safe SQLite backup-API
    copy of the database, every photo/attachment file on disk, and a
    manifest.json inventory. No window dependency, so this is what tests
    call directly. Missing referenced files are recorded and logged, never
    silently dropped.

    The archive is written to a temporary file in the destination folder and
    moved over dest_path only after the archive and its storage writer close
    without error, so a failed save leaves any existing file at dest_path
    untouched."""
    temporary = None
    try:
        folder = os.path.dirname(dest_path) or "."
        fd, temporary = tempfile.mkstemp(dir=folder, prefix=".SFL_Backup_", suffix=".tmp")
        os.close(fd)
        outcome = _write_backup_archive(conn, temporary, log)
        os.replace(temporary, dest_path)
        temporary = None
        log(f"Backup created: {outcome['counts']['firearms']} firearm(s), {len(outcome['missing'])} missing file(s)")
        return outcome
    except Exception as e:
        log(f"_write_backup_zip failed ({describe_error(e)})")
        return {"ok": False, "error": "Couldn't create the backup."}
    finally:
        if temporary is not None:
            try:
                os.remove(temporary)
            except FileNotFoundError:
                pass
            except OSError as e:
                log(f"Temporary backup file not removed ({describe_error(e)})")


def _write_backup_archive(conn, archive_path, log):
    """Writes the backup archive to archive_path and returns the success
    outcome. Raises on any failure, and _write_backup_zip removes the
    partial file."""
    with connection_lock():
        conn = resolve_connection(conn)
        firearm_count = conn.execute("SELECT COUNT(*) FROM firearms").fetchone()[0]
        photo_rows = conn.execute("SELECT filename FROM photos").fetchall()
        attachment_rows = conn.execute("SELECT filename FROM attachments").fetchall()
        schema_version = conn.execute("PRAGMA user_version").fetchone()[0]

    inventory = []
    missing = []

    db_arcname = config.DB_FILENAME
    files_to_include = []
    for row in photo_rows:
        files_to_include.append((row["filename"], paths._safe_photo_path(row["filename"])))
    for row in attachment_rows:
        files_to_include.append((row["filename"], paths._safe_attachment_path(row["filename"])))

    with storage.current().open_backup_writer(archive_path) as writer, \
            zipfile.ZipFile(writer, "w", zipfile.ZIP_DEFLATED) as zf:
        with connection_lock():
            with storage.current().db_snapshot_reader(conn) as source, \
                    zf.open(db_arcname, "w", force_zip64=True) as destination:
                size, digest = copy_stream(source, destination)
        inventory.append({"path": db_arcname, "size": size, "sha256": digest})
        for stored_filename, full in files_to_include:
            if not full or not os.path.isfile(full):
                missing.append(stored_filename)
                log("Backup: referenced file missing on disk")
                continue
            arcname = stored_filename.replace("\\", "/")
            with storage.current().open_stored_reader(full) as source, \
                    zf.open(arcname, "w", force_zip64=True) as destination:
                size, digest = copy_stream(source, destination)
            inventory.append({
                "path": arcname,
                "size": size,
                "sha256": digest,
            })

        counts = {
            "firearms": firearm_count,
            "photos": len(photo_rows),
            "attachments": len(attachment_rows),
        }
        manifest = {
            "format_version": 1,
            "app_version": config.APP_VERSION,
            "schema_version": schema_version,
            "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "counts": counts,
            "inventory": inventory,
            "missing": missing,
        }
        if auto_backup._extension_data_provider is not None:
            supplied = auto_backup._extension_data_provider()
            if supplied is not None:
                if not isinstance(supplied, bytes):
                    raise TypeError("extension data provider must return bytes or None")
                manifest["extension_data"] = base64.b64encode(supplied).decode("ascii")
        zf.writestr("manifest.json", json.dumps(manifest, indent=2))

    return {"ok": True, "missing": missing, "counts": counts}
