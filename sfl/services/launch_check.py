"""Cancellable launch-time verification and one-shot repair of automatic backups."""
import datetime
import json
import os

from sfl import config, prefs, storage
from sfl.debug_log import describe_error
from sfl.services import auto_backup

REPAIR_FAILED_MESSAGE = "Your newest automatic backup is damaged and a replacement couldn't be made. Your logbook has not been changed."
FILES_MISSING_MESSAGE = "A damaged automatic backup was replaced, but some photos or documents are missing from your data folder, so the new backup doesn't include them."
UNCHECKED_MESSAGE = "Your newest backup couldn't be checked. The app will try again next time it opens."

_CAUSES = ("repair_failed", "files_missing", "unchecked")


def _read_all(log):
    try:
        records = prefs.load_prefs(log).get("backup_check")
        return records if isinstance(records, dict) else {}
    except Exception as error:  # noqa: BLE001 - preferences must not stop the checker.
        log(f"Launch backup check problem could not be read ({describe_error(error)})")
        return {}


def read_problem(cause, log):
    """Return one well-formed launch-check problem, if it exists."""
    if cause not in _CAUSES:
        return None
    record = _read_all(log).get(cause)
    if not isinstance(record, dict) or not isinstance(record.get("at"), str):
        return None
    if cause == "repair_failed" and not isinstance(record.get("dismissed"), bool):
        return None
    return dict(record)


def record_problem(cause, log, dismissed=False):
    """Remember one launch-check issue, best effort."""
    if cause not in _CAUSES:
        return
    try:
        saved = prefs.load_prefs(log)
        records = saved.get("backup_check")
        records = dict(records) if isinstance(records, dict) else {}
        record = {"at": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}
        if cause == "repair_failed":
            record["dismissed"] = bool(dismissed)
        records[cause] = record
        saved["backup_check"] = records
        prefs.save_prefs(saved, log)
    except Exception as error:  # noqa: BLE001 - preferences must not stop the checker.
        log(f"Launch backup check problem could not be saved ({describe_error(error)})")


def clear_problem(cause, log):
    """Clear one launch-check issue, best effort."""
    if cause not in _CAUSES:
        return
    try:
        saved = prefs.load_prefs(log)
        records = saved.get("backup_check")
        if not isinstance(records, dict) or cause not in records:
            return
        records = dict(records)
        records.pop(cause, None)
        if records:
            saved["backup_check"] = records
        else:
            saved.pop("backup_check", None)
        prefs.save_prefs(saved, log)
    except Exception as error:  # noqa: BLE001 - preferences must not stop the checker.
        log(f"Launch backup check problem could not be cleared ({describe_error(error)})")


def dismiss_problem(log):
    """Dismiss the repair-failure bar while retaining its original record."""
    try:
        saved = prefs.load_prefs(log)
        records = saved.get("backup_check")
        if not isinstance(records, dict) or not isinstance(records.get("repair_failed"), dict):
            return
        records = dict(records)
        record = dict(records["repair_failed"])
        if not isinstance(record.get("at"), str):
            return
        record["dismissed"] = True
        records["repair_failed"] = record
        saved["backup_check"] = records
        prefs.save_prefs(saved, log)
    except Exception as error:  # noqa: BLE001 - preferences must not stop the checker.
        log(f"Launch backup check problem could not be dismissed ({describe_error(error)})")


def clear_all_problems(log):
    for cause in _CAUSES:
        clear_problem(cause, log)


def problems(log):
    return {cause: read_problem(cause, log) for cause in _CAUSES}


def _cancelled(cancel):
    return cancel is not None and cancel.is_set()


def _read_missing(folder, name):
    list_path = os.path.join(folder, config.BACKUPS_DIRNAME, auto_backup._list_name(name))
    payload = auto_backup._read_verified_list(os.path.dirname(list_path), name)
    raw = storage.current().read_backup_details(
        os.path.join(os.path.dirname(list_path), payload["details"]["name"]), payload["key_marker"]
    )
    details = json.loads(raw.decode("utf-8"))
    return details.get("missing", []) if isinstance(details, dict) else []


def _held_files(folder, name):
    """Stored file names the damaged backup lists, or None when unreadable."""
    try:
        payload = auto_backup._read_verified_list(os.path.join(folder, config.BACKUPS_DIRNAME), name)
        return {entry["stored_filename"] for entry in payload["files"]}
    except Exception:  # noqa: BLE001 - an unreadable list can't rule out a loss.
        return None


def _repair(api, folder, schema_version, name, cancel, before_backup, progress):
    """Recheck under the lock, then make one forced replacement when needed."""
    if _cancelled(cancel) or (before_backup is not None and not before_backup()):
        return
    failed = False
    try:
        with auto_backup.BACKUP_LOCK:
            if _cancelled(cancel):
                return
            newest = auto_backup.newest_backup_name(folder, api._log)
            if newest is None:
                return
            if newest != name:
                checked = auto_backup.quick_check(folder, newest, schema_version, api._log, check_records=True)
                if checked.status != "damaged":
                    return
            held = _held_files(folder, newest)
            result = auto_backup.create_backup(
                api._conn, folder, schema_version, api._log, kind="automatic", force=True, progress=progress
            )
            if not result.ok or result.status != "saved":
                raise RuntimeError(result.detail)
            try:
                missing = _read_missing(folder, result.name)
            except Exception as error:  # noqa: BLE001 - the replacement itself was saved and verified.
                api._log(f"Replacement backup's missing-file list could not be read ({describe_error(error)})")
                missing = None
            # Only files the damaged backup held count: one already missing
            # from it was not lost by replacing it.
            if missing and (held is None or set(missing) & held):
                record_problem("files_missing", api._log)
            elif missing is not None:
                clear_problem("files_missing", api._log)
            clear_problem("repair_failed", api._log)
            clear_problem("unchecked", api._log)
            api._log("Damaged automatic backup replaced")
    except Exception as error:  # noqa: BLE001 - a failed repair must leave a durable warning.
        failed = True
        record_problem("repair_failed", api._log)
        api._log(f"Damaged automatic backup could not be replaced ({describe_error(error)})")
    if failed:
        api.notify_backup_warning()


def run(api, folder, schema_version, cancel=None, before_backup=None, progress=None):
    """Check the newest backup once, repairing it at most once. Never raises."""
    try:
        if _cancelled(cancel):
            return
        name = auto_backup.newest_backup_name(folder, api._log)
        if name is None or _cancelled(cancel):
            return
        quick = auto_backup.quick_check(folder, name, schema_version, api._log, check_records=True)
        if _cancelled(cancel):
            return
        if quick.status == "other_key":
            api._log("Newest automatic backup uses another key")
            return
        if quick.status == "unreachable":
            record_problem("unchecked", api._log)
            return
        if quick.status == "damaged":
            _repair(api, folder, schema_version, name, cancel, before_backup, progress)
            return
        deep = auto_backup.deep_check(folder, name, api._log, cancel=cancel)
        if _cancelled(cancel) or deep.cancelled:
            return
        if deep.status == "damaged" or deep.damaged:
            _repair(api, folder, schema_version, name, cancel, before_backup, progress)
        elif deep.status == "unreachable" or deep.unreachable:
            record_problem("unchecked", api._log)
        else:
            # Online-only files are skipped, not unreachable, so they don't
            # keep the "couldn't be checked" record alive.
            clear_problem("unchecked", api._log)
            if deep.pass_complete:
                clear_problem("repair_failed", api._log)
    except Exception as error:  # noqa: BLE001 - launch must survive verification trouble.
        api._log(f"Launch backup check stopped ({describe_error(error)})")
