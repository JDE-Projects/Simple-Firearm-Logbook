"""Restore: unpack a backup zip (see sfl.services.backup, which writes the
manifest.json and inventory this reads back) and replace the live database,
photos, and attachments with its contents. Mirrors the CSV import wizard's
three-stage shape: restore_pick runs the native Open dialog then hands off
to inspect_backup for the actual unpack and validation (no window
dependency, so tests call it directly), and restore_commit does the actual
file swap, moving the current logbook aside rather than deleting it so a
mid-way failure can always be rolled back."""
import json
import base64
import errno
import os
import shutil
import sqlite3
import tempfile
import uuid
import time
import zipfile

import webview

from sfl import config, paths
from sfl import storage
from sfl.debug_log import describe_error
from sfl.services import auto_backup, zip_restore_recovery
from sfl.utils import copy_stream, sha256_stream

STAGING_PREFIX = "sfl_restore_"
MAX_BACKUP_MEMBERS = 200_000
MAX_CENTRAL_DIRECTORY_BYTES = 64 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024 * 1024
DISK_SPACE_ERROR = "There isn't enough free disk space to restore this backup."
# Staged extension data. Written only from a validated manifest or details
# file, so a zip member that would land on this name is refused.
EXTENSION_DATA_FILENAME = ".sfl_extension_data"
# A staging folder touched more recently than this is left alone by the
# launch sweep: the free and Pro editions share the prefix, so another
# running copy of the app may be showing a restore preview from it.
STALE_STAGING_SECONDS = 60 * 60
# Simple Firearm Logbook Pro's password-protected backups start with this
# mark. Only Pro can open them, so restore names where they open instead of
# calling them invalid.
PRO_LOCKED_BACKUP_MARK = b"SFLPBACK"
PRO_LOCKED_BACKUP_ERROR = (
    "This backup is locked by Simple Firearm Logbook Pro's password protection. "
    "Restore it in Simple Firearm Logbook Pro."
)


def restore_pick(window, log, schema_version=config.SCHEMA_VERSION):
    """Stage 1: native Open dialog restricted to .zip. Extraction and
    validation happen in inspect_backup; this just picks the file and hands
    off a fresh staging folder. Returns inspect_backup's preview dict, which
    carries the staging path the caller must hold until commit or cancel."""
    try:
        result = window.create_file_dialog(
            webview.FileDialog.OPEN, file_types=("ZIP Files (*.zip)",)
        )
        if not result:
            return {"ok": True, "cancelled": True}
        path = result[0] if isinstance(result, (list, tuple)) else result
        if not path:
            return {"ok": True, "cancelled": True}
        staging_dir = os.path.join(paths.app_dir(), f".sfl_zip_restore_stage-{uuid.uuid4().hex[:8]}")
        os.mkdir(staging_dir)
        outcome = inspect_backup(path, staging_dir, log, schema_version)
        if outcome.get("ok"):
            outcome["file_name"] = os.path.basename(path)
        if not outcome.get("ok"):
            _cleanup_path(staging_dir, log)
        return outcome
    except Exception as e:
        log(f"restore_pick failed ({describe_error(e)})")
        return {"ok": False, "error": "Couldn't read that backup file."}


def _preview_staged(staging_dir, manifest, log, schema_version):
    """Return the common restore preview after either source staged its files."""
    db_full = os.path.join(staging_dir, config.DB_FILENAME)
    newer_msg = "This backup was made by a newer version of the app. Update the app to restore it."
    blocked, reason = manifest.get("schema_version", 0) > schema_version, ""
    integrity_ok = True
    if blocked:
        reason = newer_msg
    pro_database = False
    if os.path.isfile(db_full) and _sqlite_opens_cleanly(db_full, log, "restore preview"):
        conn = storage.current().connect_file(db_full)
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            pro_database = conn.execute("PRAGMA application_id").fetchone()[0] == config.PRO_APPLICATION_ID
            if version > schema_version:
                blocked, reason = True, newer_msg
        finally:
            conn.close()
    else:
        blocked, reason = True, "The backup's database file is missing or damaged. It can't be restored."
        integrity_ok = False
    if pro_database:
        blocked = True
        reason = "This backup was made by Simple Firearm Logbook Pro. Restore it in Simple Firearm Logbook Pro."
    return {"ok": True, "staging": staging_dir, "blocked": blocked, "block_reason": reason,
            "created_at": manifest.get("created_at", ""), "app_version": manifest.get("app_version", ""),
            "counts": manifest.get("counts", {}), "incomplete": bool(manifest.get("missing", [])),
            "missing": manifest.get("missing", []), "integrity_ok": integrity_ok,
            "integrity_warnings": manifest.get("integrity_warnings", [])}


def stage_automatic_backup(data_folder, name, staging_dir, log, schema_version):
    """Rebuild one checked automatic backup in staging for the normal swap."""
    try:
        with auto_backup.BACKUP_LOCK:
            if not auto_backup.BACKUP_FILENAME_RE.fullmatch(name):
                return {"ok": False, "error": "Couldn't read that backup file."}
            checked = auto_backup.check_backup_set(data_folder, name, schema_version)
            if not checked.ok:
                log(f"stage_automatic_backup check failed ({checked.detail})")
                return {"ok": False, "error": "That backup is damaged and can't be restored."}
            folder = os.path.join(data_folder, config.BACKUPS_DIRNAME)
            payload = auto_backup._read_list(os.path.join(folder, auto_backup._list_name(name)))
            needed = os.path.getsize(os.path.join(folder, name)) + sum(item["size"] for item in payload["files"])
            if needed + needed // 10 + 100 * 1024 * 1024 > shutil.disk_usage(os.path.dirname(staging_dir)).free:
                return {"ok": False, "error": DISK_SPACE_ERROR}
            os.makedirs(staging_dir, exist_ok=True)
            key_marker = payload["key_marker"]
            storage.current().restore_records_backup(os.path.join(folder, name), os.path.join(staging_dir, config.DB_FILENAME), key_marker)
            warnings = []
            for item in payload["files"]:
                stored = item["stored_filename"]
                dirname = config.PHOTOS_DIRNAME if item["table"] == "photos" else config.ATTACHMENTS_DIRNAME
                rel = stored.replace("\\", "/").removeprefix(dirname + "/")
                destination = paths._safe_resolve_path(os.path.join(staging_dir, dirname), rel)
                if not destination:
                    log("stage_automatic_backup rejected an unsafe stored filename")
                    _cleanup_path(staging_dir, log)
                    return {"ok": False, "error": "That backup file looks corrupted or unsafe."}
                source = os.path.join(folder, item["object"].replace("/", os.sep))
                if not os.path.isfile(source) or os.path.getsize(source) != item["size"] or auto_backup._hash_path(source) != item["object"].split("/", 1)[1].split(".", 1)[0]:
                    warnings.append(f"{stored} is missing or has changed since the backup was made.")
                    continue
                os.makedirs(os.path.dirname(destination), exist_ok=True)
                storage.current().restore_stored_file(source, destination, key_marker)
            details = json.loads(storage.current().read_backup_details(os.path.join(folder, payload["details"]["name"]), key_marker).decode("utf-8"))
            if details.get("extension_data") is not None:
                with open(os.path.join(staging_dir, EXTENSION_DATA_FILENAME), "wb") as file:
                    file.write(base64.b64decode(details["extension_data"], validate=True))
            return _preview_staged(staging_dir, {**payload, **details, "integrity_warnings": warnings}, log, schema_version)
    except Exception as error:  # noqa: BLE001
        log(f"stage_automatic_backup failed ({describe_error(error)})")
        return {"ok": False, "error": "Couldn't read that backup file."}


def inspect_backup(zip_path, staging_dir, log, schema_version=config.SCHEMA_VERSION):
    """Stage 2: extracts zip_path into staging_dir (guarding against zip
    path traversal by resolving every member's real path before trusting
    it), reads manifest.json, and checks every inventory entry's hash. The
    database is a hard block if it's missing, altered, or won't open;
    photos and documents are a soft warning only, since the rest of the
    logbook is still worth restoring. No window dependency, so tests call
    this directly."""
    try:
        try:
            with storage.current().open_backup_reader(zip_path) as reader:
                if reader.read(len(PRO_LOCKED_BACKUP_MARK)) == PRO_LOCKED_BACKUP_MARK:
                    return {"ok": False, "error": PRO_LOCKED_BACKUP_ERROR}
                reader.seek(0)
                end_record = zipfile._EndRecData(reader)
                if end_record is None:
                    return {"ok": False, "error": "That doesn't look like a valid backup file."}
                if (
                    end_record[zipfile._ECD_ENTRIES_TOTAL] > MAX_BACKUP_MEMBERS
                    or end_record[zipfile._ECD_SIZE] > MAX_CENTRAL_DIRECTORY_BYTES
                ):
                    return {"ok": False, "error": "That backup file looks corrupted or unsafe."}
                reader.seek(0)
                with zipfile.ZipFile(reader) as zf:
                    members = []
                    reserved = os.path.normcase(
                        os.path.join(os.path.realpath(staging_dir), EXTENSION_DATA_FILENAME)
                    )
                    for member in zf.infolist():
                        full = paths._safe_resolve_path(staging_dir, member.filename)
                        if full is None:
                            return {"ok": False, "error": "That backup file looks corrupted or unsafe."}
                        if os.path.normcase(full) == reserved:
                            log("inspect_backup refused a zip member named like the extension data file")
                            return {"ok": False, "error": "That backup file looks corrupted or unsafe."}
                        members.append((member, full))
                    try:
                        manifest_member = zf.getinfo("manifest.json")
                    except KeyError:
                        manifest_member = None
                    if manifest_member and manifest_member.file_size > MAX_MANIFEST_BYTES:
                        return {"ok": False, "error": "That backup file looks corrupted or unsafe."}
                    total = sum(
                        ((member.file_size + 4095) // 4096) * 4096 + 4096
                        for member, _ in members if not member.is_dir()
                    )
                    needed = total + total // 10 + 100 * 1024 * 1024
                    os.makedirs(staging_dir, exist_ok=True)
                    free = shutil.disk_usage(staging_dir).free
                    log(f"Restore preview disk space: needed={needed // (1024 * 1024)} MB, free={free // (1024 * 1024)} MB")
                    if needed > free:
                        return {"ok": False, "error": DISK_SPACE_ERROR}
                    for member, full in members:
                        if member.is_dir():
                            os.makedirs(full, exist_ok=True)
                        else:
                            os.makedirs(os.path.dirname(full), exist_ok=True)
                            with zf.open(member) as source, storage.current().stored_writer(full) as destination:
                                copy_stream(source, destination)
        except zipfile.BadZipFile:
            return {"ok": False, "error": "That doesn't look like a valid backup file."}
        except OSError as e:
            if e.errno == errno.ENOSPC or getattr(e, "winerror", None) == 112:
                log(f"inspect_backup extraction ran out of disk space ({describe_error(e)})")
                return {"ok": False, "error": DISK_SPACE_ERROR}
            log(f"inspect_backup extraction failed ({describe_error(e)})")
            return {"ok": False, "error": "Couldn't open that backup file."}
        except Exception as e:
            log(f"inspect_backup extraction failed ({describe_error(e)})")
            return {"ok": False, "error": "Couldn't open that backup file."}

        manifest_path = os.path.join(staging_dir, "manifest.json")
        try:
            manifest = json.loads(storage.current().read_bytes(manifest_path).decode("utf-8"))
        except Exception as e:
            log(f"inspect_backup manifest read failed ({describe_error(e)})")
            return {"ok": False, "error": "That backup file is missing its manifest."}
        if manifest.get("extension_data") is not None:
            try:
                with open(os.path.join(staging_dir, EXTENSION_DATA_FILENAME), "wb") as file:
                    file.write(base64.b64decode(manifest["extension_data"], validate=True))
            except Exception as error:  # noqa: BLE001 - invalid extension bytes are unsafe input.
                log(f"inspect_backup extension data failed ({describe_error(error)})")
                return {"ok": False, "error": "That backup file looks corrupted or unsafe."}

        format_version = manifest.get("format_version", 0)
        backup_schema_version = manifest.get("schema_version", 0)
        counts = manifest.get("counts", {})
        missing = manifest.get("missing", [])
        inventory = manifest.get("inventory", [])
        created_at = manifest.get("created_at", "")
        app_version = manifest.get("app_version", "")

        newer_msg = "This backup was made by a newer version of the app. Update the app to restore it."
        newer_schema_blocked = backup_schema_version > schema_version
        blocked = False
        block_reason = ""
        if format_version > 1 or newer_schema_blocked:
            blocked = True
            block_reason = newer_msg

        integrity_warnings = []
        integrity_ok = True
        db_arcname = config.DB_FILENAME

        for entry in inventory:
            entry_path = entry.get("path", "")
            full = os.path.join(staging_dir, entry_path.replace("/", os.sep))
            is_db = entry_path == db_arcname
            entry_ok = os.path.isfile(full)
            if entry_ok:
                with storage.current().open_stored_reader(full) as stream:
                    actual_hash = sha256_stream(stream)
                entry_ok = actual_hash == entry.get("sha256")
            if not entry_ok:
                if is_db:
                    integrity_ok = False
                    if not blocked:
                        blocked = True
                        block_reason = "The backup's database file is missing or damaged. It can't be restored."
                else:
                    integrity_warnings.append(
                        f"{entry_path} is missing or has changed since the backup was made."
                    )
                    # Flagged non-database files must be truly skipped, not
                    # just warned about: if the staged copy exists but failed
                    # its check (missing or hash mismatch), remove it here so
                    # restore_commit's wholesale folder move can't bring a
                    # tampered file into the live logbook. A file entirely
                    # absent from the zip is already fine as-is.
                    if os.path.isfile(full):
                        try:
                            storage.current().remove(full)
                        except Exception as e:
                            log(f"inspect_backup: couldn't remove flagged staged file ({describe_error(e)})")

        # A backup with no database is unusable and must never restore: guard
        # the file's existence explicitly, because opening it below would
        # otherwise CREATE an empty database at that path and let a tampered
        # backup (one whose manifest never listed the db) replace the live
        # logbook with nothing.
        db_full = os.path.join(staging_dir, db_arcname)
        if not blocked and not os.path.isfile(db_full):
            integrity_ok = False
            blocked = True
            block_reason = "The backup's database file is missing or damaged. It can't be restored."

        # The database hash matched (or there was no hash to check against);
        # confirm it actually opens as SQLite and isn't stamped with a schema
        # this build doesn't understand, same policy as db.open_db.
        pro_database = False
        if integrity_ok and os.path.isfile(db_full):
            if _sqlite_opens_cleanly(db_full, log, "inspect_backup"):
                try:
                    test_conn = storage.current().connect_file(db_full)
                    try:
                        db_version = test_conn.execute("PRAGMA user_version").fetchone()[0]
                        pro_database = (
                            test_conn.execute("PRAGMA application_id").fetchone()[0]
                            == config.PRO_APPLICATION_ID
                        )
                    finally:
                        test_conn.close()
                    if db_version > schema_version:
                        newer_schema_blocked = True
                        blocked = True
                        block_reason = newer_msg
                except sqlite3.DatabaseError as e:
                    log(f"inspect_backup: staged database won't open ({describe_error(e)})")
                    integrity_ok = False
                    if not blocked:
                        blocked = True
                        block_reason = "The backup's database file is missing or damaged. It can't be restored."
            else:
                integrity_ok = False
                if not blocked:
                    blocked = True
                    block_reason = "The backup's database file is missing or damaged. It can't be restored."

        if newer_schema_blocked and pro_database:
            block_reason = (
                "This backup was made by Simple Firearm Logbook Pro. Restore it in "
                "Simple Firearm Logbook Pro."
            )

        log(
            f"Restore preview: blocked={blocked}, "
            f"integrity_warnings={len(integrity_warnings)}"
        )
        return {
            "ok": True,
            "staging": staging_dir,
            "blocked": blocked,
            "block_reason": block_reason,
            "created_at": created_at,
            "app_version": app_version,
            "counts": counts,
            "incomplete": bool(missing),
            "missing": missing,
            "integrity_ok": integrity_ok,
            "integrity_warnings": integrity_warnings,
        }
    except Exception as e:
        log(f"inspect_backup failed ({describe_error(e)})")
        return {"ok": False, "error": "Couldn't read that backup file."}


def restore_commit(staging_dir, log, protected_backups=()):
    """Stage 3: the actual replace. Moves the live db, photos\\, and
    attachments\\ aside (never deletes them until the staged files are
    fully in place), then moves the staged files into their spot. Any
    failure during the swap rolls every moved-aside original back, so the
    live logbook is never left half-replaced. The result carries
    extension_pending when the backup's extension data still has to be
    applied from staging_dir. Files only: the caller closes
    the sqlite connection before calling this and reopens it after."""
    staged_db = os.path.join(staging_dir, config.DB_FILENAME)
    not_changed = " Your logbook was not changed."
    if not os.path.isfile(staged_db):
        return {"ok": False, "error": "The staged backup is missing its database." + not_changed}
    if not _sqlite_opens_cleanly(staged_db, log, "restore_commit"):
        return {"ok": False, "error": "The staged backup's database is damaged." + not_changed}

    base = paths.app_dir()
    live_db = os.path.join(base, config.DB_FILENAME)
    try:
        record = zip_restore_recovery.make_record(base, staging_dir)
        record["protected_backups"] = list(protected_backups)
        record["extension_pending"] = os.path.isfile(os.path.join(staging_dir, EXTENSION_DATA_FILENAME))
        for _, filename, kind in zip_restore_recovery.PARTS:
            staged = os.path.join(staging_dir, filename)
            if kind == "file" and os.path.isfile(staged):
                zip_restore_recovery._fsync_file(staged)
        aside_dir = os.path.join(base, record["aside_name"])
        os.mkdir(aside_dir)
        zip_restore_recovery.write_record(base, record)
        for name, filename, _kind in zip_restore_recovery.PARTS:
            live = os.path.join(base, filename)
            if record["parts"][name]["live"]:
                zip_restore_recovery.replace_with_retry(live, os.path.join(aside_dir, filename))
        for name, filename, _kind in zip_restore_recovery.PARTS:
            staged = os.path.join(staging_dir, filename)
            if record["parts"][name]["staged"]:
                zip_restore_recovery.replace_with_retry(staged, os.path.join(base, filename))
        record = {**record, "stage": "swapped"}
        zip_restore_recovery.write_record(base, record)
        completion = zip_restore_recovery.complete_swapped(base, record)
        if completion == "mismatch":
            return {"ok": False, "recovery_required": True, "error": f"Restore needs recovery. Files were kept in {base}."}
        if completion == "cleanup_pending":
            log("restore_commit: swap completed; cleanup will retry at next launch")
    except Exception as e:
        log(f"restore_commit: swap failed ({describe_error(e)})")
        if not os.path.exists(zip_restore_recovery.record_path(base)):
            return {"ok": False, "error": "Couldn't start the restore." + not_changed}
        try:
            record = zip_restore_recovery.read_record(base)
            if record is None:
                raise OSError("restore record is unavailable")
            zip_restore_recovery.write_record(base, {**record, "stage": "aborting"})
            if not zip_restore_recovery.undo(base, {**record, "stage": "aborting"}):
                # The originals are back but the leftovers couldn't be
                # deleted: the record says rolled_back, so the next launch
                # finishes the cleanup and the logbook is unchanged now.
                rolled_back = zip_restore_recovery.read_record(base)
                if not (rolled_back and rolled_back["stage"] == "rolled_back"
                        and zip_restore_recovery._live_matches(base, rolled_back, "live")):
                    raise OSError("undo did not complete")
                log("restore_commit: undo completed; cleanup will retry at next launch")
        except Exception as undo_error:
            log(f"restore_commit: recovery required ({describe_error(undo_error)})")
            return {"ok": False, "recovery_required": True, "error": f"Restore needs recovery. Files were kept in {base}."}
        return {"ok": False, "error": "Couldn't restore the backup." + not_changed}

    counts = {}
    try:
        conn = storage.current().connect_file(live_db)
        try:
            counts = {
                "firearms": conn.execute("SELECT COUNT(*) FROM firearms").fetchone()[0],
                "photos": conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0],
                "attachments": (conn.execute("SELECT COUNT(*) FROM attachments").fetchone()[0]
                                if conn.execute(
                                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='attachments'"
                                ).fetchone() is not None else 0),
            }
        finally:
            conn.close()
    except Exception as e:
        log(f"restore_commit: couldn't read counts from the restored database ({describe_error(e)})")

    log(f"Restore committed: {counts}")
    result = {"ok": True, "counts": counts}
    if completion == "extension_pending":
        result["extension_pending"] = True
    return result


def _sqlite_opens_cleanly(db_path, log, context):
    """Connects to db_path, runs a harmless read-only query to confirm it's
    actually an openable SQLite database, then closes. Returns True if it
    opened cleanly, False if sqlite3.DatabaseError was raised (logged via
    log, tagged with context so the caller's log line is identifiable)."""
    try:
        conn = storage.current().connect_file(db_path)
        try:
            conn.execute("SELECT count(*) FROM sqlite_master")
        finally:
            conn.close()
        return True
    except sqlite3.DatabaseError as e:
        log(f"{context}: staged database won't open ({describe_error(e)})")
        return False


def discard_staging(staging_dir, log):
    """Deletes a staged backup that is no longer needed: a cancelled
    preview, or a restore that finished or failed. A folder still named
    in a zip-restore record is left for launch recovery, and so is any
    folder while a record exists but can't be read, since it may be named
    there. A failure is logged, and launch removes the unrecorded folder on
    a later start."""
    base = os.path.dirname(staging_dir)
    record = zip_restore_recovery.read_record(base)
    if record is None and os.path.lexists(zip_restore_recovery.record_path(base)):
        log("restore: kept the working folder because the restore record couldn't be read")
        return
    if record and os.path.basename(staging_dir) in {record["staging_name"], record["aside_name"]}:
        return
    _cleanup_path(staging_dir, log)


def sweep_stale_staging(log, temp_dir=None, now=None):
    """Deletes restore staging folders left in the temp folder by an older
    build that never cleared them (a crash, or Windows ending the process).
    Only folders named with STAGING_PREFIX are touched, never links, and
    never one modified within STALE_STAGING_SECONDS."""
    temp_dir = temp_dir or tempfile.gettempdir()
    now = time.time() if now is None else now
    try:
        entries = list(os.scandir(temp_dir))
    except OSError as e:
        log(f"restore: couldn't scan leftover restore folders ({describe_error(e)})")
        return
    for entry in entries:
        if not entry.name.startswith(STAGING_PREFIX):
            continue
        try:
            if entry.is_symlink() or getattr(entry, "is_junction", lambda: False)():
                continue
            if not entry.is_dir(follow_symlinks=False):
                continue
            if now - entry.stat(follow_symlinks=False).st_mtime < STALE_STAGING_SECONDS:
                continue
        except OSError as e:
            log(f"restore: couldn't check leftover restore folder ({describe_error(e)})")
            continue
        _cleanup_path(entry.path, log)


def _cleanup_path(path, log):
    """Best-effort delete of a file or directory. Never raises."""
    try:
        if os.path.isdir(path):
            shutil.rmtree(path)
        elif os.path.isfile(path):
            os.remove(path)
    except Exception as e:
        log(f"restore: cleanup failed ({describe_error(e)})")
