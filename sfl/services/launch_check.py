"""Cancellable launch-time verification and one-shot repair of automatic backups."""
import datetime
import json
import os

from sfl import config, prefs, storage
from sfl.debug_log import describe_error
from sfl.services import auto_backup

REPAIR_FAILED_MESSAGE = ("Your newest automatic backup is damaged, and the app couldn't make a good replacement. "
                         "Your logbook has not been changed. A failing drive, antivirus software, or a sync tool "
                         "such as OneDrive changing the backups folder is the usual cause.")
FILES_MISSING_MESSAGE = ("A damaged automatic backup was replaced, but some photos or documents were already missing "
                         "from the app's folder, so the replacement doesn't include them. A backup zip you manually "
                         "saved earlier may still have them.")
REPAIR_COVER_TEXT = "Replacing a damaged backup. Your logbook is fine..."
UNCHECKED_MESSAGE = "Your newest backup couldn't be checked. The app will try again next time it opens."

_CAUSES = ("repair_failed", "files_missing", "unchecked")
# A dismissed repair-failure bar comes back after this many days while the
# repair keeps failing, so a lasting problem is never hidden for good.
REMIND_AFTER_DAYS = 7
# Problems whose save to preferences failed, kept for this run so the warning
# still shows. Only touched from the launch check and bridge calls.
_unsaved = {}


def _now():
    return datetime.datetime.now().astimezone()


def _read_all(log):
    try:
        records = prefs.load_prefs(log).get("backup_check")
        return records if isinstance(records, dict) else {}
    except Exception as error:  # noqa: BLE001 - preferences must not stop the checker.
        log(f"Launch backup check problem could not be read ({describe_error(error)})")
        return {}


def _well_formed(cause, record):
    if not isinstance(record, dict) or not isinstance(record.get("at"), str):
        return False
    return cause != "repair_failed" or isinstance(record.get("dismissed"), bool)


def read_problem(cause, log):
    """Return one well-formed launch-check problem, if it exists."""
    if cause not in _CAUSES:
        return None
    record = _unsaved.get(cause)
    if record is None:
        record = _read_all(log).get(cause)
    return dict(record) if _well_formed(cause, record) else None


def warning_due(record, now=None):
    """True when a repair-failure record should show the main-screen bar."""
    if record is None:
        return False
    if not record.get("dismissed"):
        return True
    try:
        dismissed_at = datetime.datetime.fromisoformat(record["dismissed_at"])
    except (KeyError, TypeError, ValueError):
        return True
    if dismissed_at.tzinfo is None:
        return True
    return (now or _now()) - dismissed_at >= datetime.timedelta(days=REMIND_AFTER_DAYS)


def _save_records(saved, records):
    if records:
        saved["backup_check"] = records
    else:
        saved.pop("backup_check", None)


def record_problem(cause, log):
    """Remember one launch-check issue. A failed save is kept for this run."""
    if cause not in _CAUSES:
        return
    record = {"at": _now().isoformat(timespec="seconds")}
    unsaved = _unsaved.get(cause)

    def update(saved):
        records = saved.get("backup_check")
        records = dict(records) if isinstance(records, dict) else {}
        if cause == "repair_failed":
            # A repeat failure keeps an earlier dismissal and its date, so the
            # bar returns on the weekly reminder rather than every launch.
            previous = unsaved or records.get(cause)
            previous = previous if _well_formed(cause, previous) else {}
            record["dismissed"] = bool(previous.get("dismissed"))
            if record["dismissed"] and isinstance(previous.get("dismissed_at"), str):
                record["dismissed_at"] = previous["dismissed_at"]
        records[cause] = record
        _save_records(saved, records)

    try:
        if prefs.update_prefs(update, log):
            _unsaved.pop(cause, None)
            return
        log("Launch backup check problem could not be saved (settings save failed)")
    except Exception as error:  # noqa: BLE001 - preferences must not stop the checker.
        log(f"Launch backup check problem could not be saved ({describe_error(error)})")
    if cause == "repair_failed":
        record.setdefault("dismissed", False)
    _unsaved[cause] = record


def clear_problem(cause, log):
    """Clear one launch-check issue, best effort."""
    if cause not in _CAUSES:
        return
    _unsaved.pop(cause, None)

    changed = False

    def update(saved):
        nonlocal changed
        records = saved.get("backup_check")
        if not isinstance(records, dict) or cause not in records:
            return False
        records = dict(records)
        records.pop(cause, None)
        _save_records(saved, records)
        changed = True

    try:
        if not prefs.update_prefs(update, log) and changed:
            log("Launch backup check problem could not be cleared (settings save failed)")
    except Exception as error:  # noqa: BLE001 - preferences must not stop the checker.
        log(f"Launch backup check problem could not be cleared ({describe_error(error)})")


def dismiss_problem(log):
    """Dismiss the repair-failure bar, remembering when. False when it couldn't be saved."""
    stamp = _now().isoformat(timespec="seconds")
    if "repair_failed" in _unsaved:
        # Preferences already refused this record; hide it for this run only.
        _unsaved["repair_failed"] = dict(_unsaved["repair_failed"], dismissed=True, dismissed_at=stamp)
        return True

    def update(saved):
        records = saved.get("backup_check")
        if not isinstance(records, dict) or not _well_formed("repair_failed", records.get("repair_failed")):
            return False
        records = dict(records)
        records["repair_failed"] = dict(records["repair_failed"], dismissed=True, dismissed_at=stamp)
        _save_records(saved, records)

    try:
        if prefs.update_prefs(update, log):
            return True
        log("Launch backup check problem could not be dismissed (settings save failed)")
        return False
    except Exception as error:  # noqa: BLE001 - preferences must not stop the checker.
        log(f"Launch backup check problem could not be dismissed ({describe_error(error)})")
        return False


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


def _repair(api, folder, schema_version, name, cancel, before_backup, progress, recheck=()):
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
                checked = auto_backup.quick_check(folder, newest, schema_version, api._log, check_records=True,
                                                  cancel=cancel)
                if checked.cancelled:
                    return
                if checked.status != "damaged":
                    recheck_objects = {item for item in recheck
                                       if isinstance(item, str) and auto_backup.OBJECT_RE.fullmatch(item)}
                    if not recheck_objects:
                        return
                    try:
                        payload = auto_backup._read_verified_list(
                            os.path.join(folder, config.BACKUPS_DIRNAME), newest
                        )
                        newer_objects = {entry["object"] for entry in payload["files"]}
                    except Exception:  # noqa: BLE001 - an unreadable list can't rule the copy out.
                        newer_objects = None
                    if newer_objects is not None and not recheck_objects & newer_objects:
                        return
            held = _held_files(folder, newest)
            result = auto_backup.create_backup(
                api._conn, folder, schema_version, api._log, kind="automatic", force=True, progress=progress,
                recheck=recheck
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
        try:
            name = auto_backup.newest_backup_name(folder, api._log, raise_on_scan_error=True)
        except OSError:
            record_problem("unchecked", api._log)
            return
        if name is None or _cancelled(cancel):
            return
        quick = auto_backup.quick_check(folder, name, schema_version, api._log, check_records=True, cancel=cancel)
        if quick.cancelled or _cancelled(cancel):
            return
        if quick.status == "other_key":
            api._log("Newest automatic backup uses another key")
            return
        if quick.status == "unreachable":
            record_problem("unchecked", api._log)
            return
        if quick.status == "damaged":
            _repair(api, folder, schema_version, name, cancel, before_backup, progress, quick.damaged)
            return
        deep = auto_backup.deep_check(folder, name, api._log, cancel=cancel)
        if _cancelled(cancel) or deep.cancelled:
            return
        if deep.not_checked:
            # Count only: stored file names stay out of the debug log.
            api._log(f"Launch backup check skipped {len(deep.not_checked)} online-only stored copies")
        if deep.status == "damaged" or deep.damaged:
            _repair(api, folder, schema_version, name, cancel, before_backup, progress, deep.damaged)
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
