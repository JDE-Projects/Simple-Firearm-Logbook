"""Crash-safe automatic full-backup storage."""
import base64
import datetime
import errno
import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat as stat_module
import threading
import time
from dataclasses import dataclass

from sfl import config, paths, prefs, storage
from sfl.db import connection_lock
from sfl.debug_log import describe_error
from sfl.file_moves import replace_with_retry
from sfl.services import launch_backup, zip_restore_recovery

BACKUP_LOCK = threading.RLock()
# A cancellable quick check asks SQLite to test the cancel signal after this
# many internal steps, so a stop interrupts the integrity check partway.
_SQLITE_CANCEL_STEPS = 1000
BACKUP_FILENAME_RE = re.compile(r"^SFL_Auto_\d{8}-\d{6}-[0-9a-f]{4}\.db\Z", re.ASCII)
LIST_FILENAME_RE = re.compile(r"^SFL_Auto_\d{8}-\d{6}-[0-9a-f]{4}\.json\Z", re.ASCII)
DETAILS_FILENAME_RE = re.compile(r"^SFL_Auto_\d{8}-\d{6}-[0-9a-f]{4}\.details\Z", re.ASCII)
TMP_FILENAME_RE = re.compile(r"^(?:SFL_Auto_\d{8}-\d{6}-[0-9a-f]{4}\.(?:db|json|details)|[0-9a-f]{64}(?:\.[a-z0-9]+)?)\.tmp\Z", re.ASCII)
OBJECT_FILENAME_RE = re.compile(r"^[0-9a-f]{64}(?:\.[a-z0-9]+)?\Z", re.ASCII)
OBJECT_RE = re.compile(r"^files/[0-9a-f]{64}(?:\.[a-z0-9]+)?\Z", re.ASCII)
REQUIRED_LIST_KEYS = {
    "format_version", "created_at", "kind", "app_version", "schema_version", "records",
    "files", "details", "key_marker",
}
BACKUP_KINDS = {"automatic", "before_restore", "before_upgrade", "requested"}
LIST_TEMP_DIRNAME = ".list-tmp"
_PLAIN_NAME_RE = re.compile(r"^[^\\/:]+\Z")
_REPARSE_POINT = getattr(stat_module, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
FAILED_BACKUP_MESSAGE = "The last automatic backup couldn't be saved. The app will try again the next time it opens or closes."
CLEANUP_PROBLEM_MESSAGE = "Old automatic backups couldn't be cleaned up, so they may be using extra space."
DAMAGED_LIST_CLEANUP_MESSAGE = "A damaged automatic backup is slowing cleanup of old backups. It will be removed automatically when it ages out."
DELETE_PROBLEM_MESSAGE = "Some automatic backups couldn't be deleted."
DELETE_ERROR = "Some automatic backups couldn't be deleted. The app will try again during its next cleanup."
DEEP_CHECK_TIME_LIMIT_S = 60
DEEP_CHECK_BYTE_LIMIT = 4 * 1024**3
DEEP_CHECK_PROGRESS_NAME = "deep-check.json"
_ONLINE_ONLY_ATTRIBUTES = 0x1000 | 0x40000 | 0x400000


@dataclass(frozen=True)
class BackupResult:
    ok: bool
    status: str
    detail: str
    warnings: tuple[str, ...] = ()
    name: str = ""
    failure_kind: str = ""
    screen_detail: str = ""


@dataclass(frozen=True)
class VerifyResult:
    status: str
    name: str = ""
    detail: str = ""
    damaged: tuple[str, ...] = ()
    unreachable: tuple[str, ...] = ()
    not_checked: tuple[str, ...] = ()
    cancelled: bool = False
    pass_complete: bool = False


_extension_data_provider = None
_extension_data_restorer = None


def record_problem(message, log):
    """Remember a backup issue without letting settings trouble disrupt backups."""
    try:
        problem = {
            "message": message,
            "at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        if not prefs.update_prefs(lambda saved: saved.__setitem__("backup_problem", problem), log):
            log("Automatic backup problem could not be saved to settings")
    except Exception as error:  # noqa: BLE001 - backup reporting must never escape
        log(f"Automatic backup problem could not be saved ({describe_error(error)})")


def clear_problem(log):
    """Clear a remembered backup issue, best effort."""
    def update(saved):
        if "backup_problem" not in saved:
            return False
        saved.pop("backup_problem", None)

    try:
        if not prefs.update_prefs(update, log):
            log("Automatic backup problem could not be cleared from settings")
    except Exception as error:  # noqa: BLE001 - backup reporting must never escape
        log(f"Automatic backup problem could not be cleared ({describe_error(error)})")


def read_problem(log):
    """Return a well-formed remembered backup issue, if one is present."""
    try:
        problem = prefs.load_prefs(log).get("backup_problem")
        if (isinstance(problem, dict) and isinstance(problem.get("message"), str)
                and isinstance(problem.get("at"), str)):
            return {"message": problem["message"], "at": problem["at"]}
    except Exception as error:  # noqa: BLE001 - a status read must never escape
        log(f"Automatic backup problem could not be read ({describe_error(error)})")
    return None


def set_extension_data_provider(callable_or_none) -> None:
    """Install the optional provider for an embedding edition's backup data."""
    global _extension_data_provider
    _extension_data_provider = callable_or_none


def set_extension_data_restorer(callable_or_none) -> None:
    """Install the optional restorer for an embedding edition's backup data."""
    global _extension_data_restorer
    _extension_data_restorer = callable_or_none


def restore_extension_data(data, restore_id):
    """Restore extension bytes when an embedding edition installed a handler."""
    if _extension_data_restorer is None:
        return False
    _extension_data_restorer(data, restore_id)
    return True


def _folder(data_folder):
    return os.path.join(str(data_folder), config.BACKUPS_DIRNAME)


def _files_folder(folder):
    return os.path.join(folder, "files")


def _list_name(name):
    return os.path.splitext(name)[0] + ".json"


def _details_name(name):
    return os.path.splitext(name)[0] + ".details"


def _read_list(path):
    with open(path, encoding="utf-8") as reader:
        result = json.load(reader)
    if not isinstance(result, dict) or not REQUIRED_LIST_KEYS.issubset(result):
        raise ValueError("backup list has required fields missing")
    return result


def _open_records_backup(path, key_marker):
    """Open a records backup with the key context it was written under."""
    return storage.current().open_records_backup(path, key_marker)


def _write_list(path, payload):
    # stored_writer owns its temporary filename.  Keep that temporary in a
    # folder cleanup owns, so an interrupted write cannot leave an unmatched
    # tmp* file beside committed backup lists.
    with open(path, "w", encoding="utf-8", newline="\n") as writer:
        json.dump(payload, writer, indent=2, sort_keys=True)
        writer.flush()
        os.fsync(writer.fileno())


def _hash_path(path, cancel=None):
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        while chunk := source.read(1024 * 1024):
            if cancel is not None and cancel.is_set():
                return None
            digest.update(chunk)
    if cancel is not None and cancel.is_set():
        return None
    return digest.hexdigest()


def _online_only(details):
    """Whether Windows says a file must be fetched before it can be read."""
    return bool(getattr(details, "st_file_attributes", 0) & _ONLINE_ONLY_ATTRIBUTES)


def _verification_result(name, detail, damaged=(), unreachable=(), not_checked=(), **kwargs):
    status = "damaged" if damaged else "unreachable" if unreachable else "good"
    return VerifyResult(status, name, detail, tuple(damaged), tuple(unreachable),
                        tuple(not_checked), **kwargs)


def _read_verified_list(folder, name):
    payload = _read_list(os.path.join(folder, _list_name(name)))
    _validate_list_payload(name, payload)
    return payload


def _list_timestamp(name, payload=None):
    if payload is not None:
        try:
            created = datetime.datetime.fromisoformat(payload["created_at"])
            if created.tzinfo is not None:
                return created.timestamp()
        except (KeyError, TypeError, ValueError):
            pass
    stamp = name.removeprefix("SFL_Auto_").rsplit("-", 1)[0]
    return datetime.datetime.strptime(stamp, "%Y%m%d-%H%M%S").astimezone().timestamp()


def newest_backup_name(data_folder, log, raise_on_scan_error=False):
    """Return the newest committed backup name, including unreadable lists."""
    folder = _folder(data_folder)
    candidates = []
    try:
        names = os.listdir(folder) if os.path.isdir(folder) else []
    except OSError as error:
        log(f"Automatic backup lists could not be scanned ({describe_error(error)})")
        if raise_on_scan_error:
            raise
        return None
    for list_name in names:
        if not LIST_FILENAME_RE.fullmatch(list_name):
            continue
        name = os.path.splitext(list_name)[0] + ".db"
        try:
            candidates.append((_list_timestamp(name, _read_verified_list(folder, name)), name))
        except Exception as error:  # noqa: BLE001 - unreadable lists still count
            log(f"Automatic backup list could not be read ({describe_error(error)})")
            try:
                candidates.append((_list_timestamp(name), name))
            except (ValueError, OverflowError, OSError):  # Windows rejects far-future dates with OSError.
                log("Automatic backup list name has an invalid timestamp")
    return max(candidates, default=(None, None))[1]


def quick_check(data_folder, name, schema_version, log, check_records=True, cancel=None):
    """Check backup structure only, never raising.

    File details cannot expose unreadable sectors or antivirus blocks while a
    file is read; only deep_check finds those failures.
    """
    with BACKUP_LOCK:
        if cancel is not None and cancel.is_set():
            return _verification_result(name, "quick check cancelled", cancelled=True)
        folder = _folder(data_folder)
        try:
            payload = _read_verified_list(folder, name)
        except OSError as error:
            if isinstance(error, FileNotFoundError):
                return _verification_result(name, "backup list is missing", damaged=("list",))
            return _verification_result(name, "backup list is unreachable", unreachable=("list",))
        except Exception:  # noqa: BLE001 - a check result must never escape
            return _verification_result(name, "backup list is damaged", damaged=("list",))
        try:
            current_key_marker = storage.current().backup_key_marker()
        except OSError:
            return _verification_result(name, "backup key could not be checked", unreachable=("list",))
        except Exception:  # noqa: BLE001 - a check result must never escape
            return _verification_result(name, "backup key could not be checked", damaged=("list",))
        if payload["key_marker"] != current_key_marker:
            return VerifyResult("other_key", name, "backup was made with a different key")
        details = payload["details"]
        details_path = os.path.join(folder, details["name"])
        try:
            details_stat = os.stat(details_path)
            if not stat_module.S_ISREG(details_stat.st_mode) or details_stat.st_size != details["size"]:
                return _verification_result(name, "backup details have the wrong size", damaged=("details",))
            decoded = json.loads(storage.current().read_backup_details(details_path, payload["key_marker"]).decode("utf-8"))
            if not isinstance(decoded, dict) or "counts" not in decoded:
                return _verification_result(name, "backup details are damaged", damaged=("details",))
        except FileNotFoundError:
            return _verification_result(name, "backup details are missing", damaged=("details",))
        except OSError:
            return _verification_result(name, "backup details are unreachable", unreachable=("details",))
        except Exception:  # noqa: BLE001 - a check result must never escape
            return _verification_result(name, "backup details are damaged", damaged=("details",))
        if check_records:
            if cancel is not None and cancel.is_set():
                return _verification_result(name, "quick check cancelled", cancelled=True)
            records_path = os.path.join(folder, name)
            try:
                expected = payload["records"]["file_sha256"]
                first_hash = _hash_path(records_path, cancel)
                if first_hash is None:
                    return _verification_result(name, "quick check cancelled", cancelled=True)
                if first_hash != expected:
                    second_hash = _hash_path(records_path, cancel)
                    if second_hash is None:
                        return _verification_result(name, "quick check cancelled", cancelled=True)
                    if second_hash != expected:
                        return _verification_result(name, "backup records are damaged", damaged=("records",))
                with _open_records_backup(records_path, payload["key_marker"]) as conn:
                    if cancel is not None:
                        conn.set_progress_handler(cancel.is_set, _SQLITE_CANCEL_STEPS)
                    checked = launch_backup.check_backup_connection(conn, schema_version)
                    if cancel is not None and cancel.is_set():
                        return _verification_result(name, "quick check cancelled", cancelled=True)
                    if not checked.ok:
                        return _verification_result(name, "backup records are damaged", damaged=("records",))
            except FileNotFoundError:
                if cancel is not None and cancel.is_set():
                    return _verification_result(name, "quick check cancelled", cancelled=True)
                return _verification_result(name, "backup records are missing", damaged=("records",))
            except OSError:
                if cancel is not None and cancel.is_set():
                    return _verification_result(name, "quick check cancelled", cancelled=True)
                return _verification_result(name, "backup records are unreachable", unreachable=("records",))
            except Exception:  # noqa: BLE001 - a check result must never escape
                if cancel is not None and cancel.is_set():
                    return _verification_result(name, "quick check cancelled", cancelled=True)
                return _verification_result(name, "backup records are damaged", damaged=("records",))
        damaged, unreachable, seen = [], [], set()
        for entry in payload["files"]:
            if cancel is not None and cancel.is_set():
                return _verification_result(name, "quick check cancelled", cancelled=True)
            object_name = entry["object"]
            if object_name in seen:
                continue
            seen.add(object_name)
            try:
                object_stat = os.stat(os.path.join(folder, object_name.replace("/", os.sep)))
                if not stat_module.S_ISREG(object_stat.st_mode) or object_stat.st_size != entry["size"]:
                    damaged.append(object_name)
            except FileNotFoundError:
                damaged.append(object_name)
            except OSError:
                unreachable.append(object_name)
            if cancel is not None and cancel.is_set():
                return _verification_result(name, "quick check cancelled", cancelled=True)
        return _verification_result(name, "backup structure checked", damaged, unreachable)


def _progress_path(folder):
    return os.path.join(folder, DEEP_CHECK_PROGRESS_NAME)


def _load_deep_progress(folder):
    try:
        with open(_progress_path(folder), encoding="utf-8") as reader:
            progress = json.load(reader)
        if (progress.get("format") != 1 or not isinstance(progress.get("queue"), list)
                or not isinstance(progress.get("visited"), list)
                or not all(isinstance(item, str) for item in progress["queue"] + progress["visited"])):
            raise ValueError("invalid deep-check progress")
        return progress["queue"], progress["visited"]
    except Exception:  # noqa: BLE001 - a new pass replaces unusable progress
        return [], []


def _save_deep_progress(folder, queue, visited):
    temporary = _progress_path(folder) + ".tmp"
    with open(temporary, "w", encoding="utf-8", newline="\n") as writer:
        json.dump({"format": 1, "queue": queue, "visited": visited}, writer, sort_keys=True)
        writer.flush()
        os.fsync(writer.fileno())
    replace_with_retry(temporary, _progress_path(folder))


def _deep_hash(path, cancel):
    digest, read = hashlib.sha256(), 0
    with open(path, "rb") as source:
        while chunk := source.read(1024 * 1024):
            if cancel is not None and cancel.is_set():
                return None, read, True
            digest.update(chunk)
            read += len(chunk)
    return digest.hexdigest(), read, False


def _deep_listed_files(payload):
    """Return distinct listed object names and their expected sizes."""
    return {entry["object"]: entry["size"] for entry in payload["files"]}


def _deep_accept(folder, name, object_name, before):
    """Confirm a read object remains listed and unchanged under BACKUP_LOCK.

    "gone" means the backup itself was deleted while the object was read;
    "missing" means the object vanished while the backup still lists it.
    """
    with BACKUP_LOCK:
        try:
            payload = _read_verified_list(folder, name)
        except FileNotFoundError:
            return "gone", {}
        listed = _deep_listed_files(payload)
        if object_name not in listed:
            return "removed", listed
        try:
            after = os.stat(os.path.join(folder, object_name.replace("/", os.sep)))
        except FileNotFoundError:
            return "missing", listed
        if (after.st_size != before.st_size or after.st_mtime_ns != before.st_mtime_ns
                or after.st_size != listed[object_name]):
            return "changed", listed
        return "accepted", listed


def deep_check(data_folder, name, log, cancel=None, time_limit=DEEP_CHECK_TIME_LIMIT_S,
               byte_limit=DEEP_CHECK_BYTE_LIMIT, clock=time.monotonic):
    """Read stored objects over resumable passes, never raising.

    A pass completes after each queued object has been visited once, including
    unreachable and online-only objects. Its saved queue then resets, so the
    following call rebuilds a fresh pass from the current backup list.
    """
    folder, started, bytes_read = _folder(data_folder), clock(), 0
    damaged, unreachable, not_checked = [], [], []
    try:
        with BACKUP_LOCK:
            payload = _read_verified_list(folder, name)
            listed = _deep_listed_files(payload)
            queue, visited = _load_deep_progress(folder)
            queue = [item for item in queue if item in listed]
            visited = [item for item in visited if item in listed]
            if not queue:
                queue, visited = sorted(listed), []
            else:
                queue.extend(item for item in sorted(listed) if item not in queue)
    except Exception:  # noqa: BLE001 - an unreadable list cannot be trusted
        return _verification_result(name, "backup list is damaged", damaged=("list",))

    def finish(object_name, to_back=False):
        item = queue.pop(0)
        if to_back:
            queue.append(item)
        if object_name not in visited:
            visited.append(object_name)

    def save_progress():
        try:
            _save_deep_progress(folder, queue, visited)
        except OSError as error:
            # The progress file is disposable: losing it only restarts the pass.
            log(f"Automatic backup deep-check progress could not be saved ({describe_error(error)})")

    stopped = gone = False
    try:
        while queue and not all(item in visited for item in queue):
            if clock() - started >= time_limit or bytes_read >= byte_limit:
                break
            object_name = queue[0]
            path = os.path.join(folder, object_name.replace("/", os.sep))
            if object_name not in listed:
                queue.pop(0)
                continue
            try:
                before = os.stat(path)
            except FileNotFoundError:
                damaged.append(object_name)
                finish(object_name)
                continue
            except OSError:
                unreachable.append(object_name)
                finish(object_name, to_back=True)
                continue
            if not stat_module.S_ISREG(before.st_mode) or before.st_size != listed[object_name]:
                damaged.append(object_name)
                finish(object_name)
                continue
            if _online_only(before):
                not_checked.append(object_name)
                finish(object_name, to_back=True)
                continue
            expected = os.path.basename(object_name).split(".", 1)[0]
            verdict = "damaged"
            # A mismatch is read a second time before it counts as damage.
            for _attempt in range(2):
                try:
                    digest, read, cancelled = _deep_hash(path, cancel)
                except FileNotFoundError:
                    verdict = "missing"
                    break
                except OSError:
                    verdict = "unreachable"
                    break
                bytes_read += read
                if cancelled:
                    save_progress()
                    return _verification_result(name, "deep check cancelled", damaged, unreachable,
                                                not_checked, cancelled=True)
                try:
                    accepted, current = _deep_accept(folder, name, object_name, before)
                except OSError:
                    verdict = "unreachable"
                    break
                except Exception:  # noqa: BLE001 - a list that stops validating is damage
                    verdict = "list_damaged"
                    break
                if accepted != "accepted":
                    verdict = accepted
                    listed = current or listed
                    break
                listed = current
                if digest == expected:
                    verdict = "good"
                    break
            if verdict == "good":
                finish(object_name)
            elif verdict in {"damaged", "missing"}:
                damaged.append(object_name)
                finish(object_name)
            elif verdict == "unreachable":
                unreachable.append(object_name)
                finish(object_name, to_back=True)
            elif verdict == "removed":
                queue.pop(0)
            elif verdict == "changed":
                continue
            elif verdict == "gone":
                # The backup was deleted mid-check: not damage, just stop.
                stopped = True
                gone = True
                break
            else:
                damaged.append("list")
                stopped = True
                break
    except Exception as error:  # noqa: BLE001 - the deep check must never raise
        log(f"Automatic backup deep check stopped ({describe_error(error)})")
        save_progress()
        return _verification_result(name, "deep check stopped", damaged, unreachable, not_checked)
    complete = not stopped and (not queue or all(item in visited for item in queue))
    if complete:
        queue, visited = [], []
    if not gone:
        save_progress()
    return _verification_result(name, "backup deep check complete" if complete else "backup deep check paused",
                                damaged, unreachable, not_checked, pass_complete=complete)


def _snapshot_hash(conn):
    digest = hashlib.sha256()
    with storage.current().db_snapshot_reader(conn) as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _plain_file(real_base, relative):
    """The path and details of a plain file sitting directly in real_base, or
    None when the name or the file needs the full folder-escape check.

    One lookup per file instead of the full check's four, which dominated
    every launch and close on large logbooks. Only a simple name (no folder
    separators, colon, or leading or trailing dots or spaces) whose own
    details show an ordinary file that is not a link or other reparse point
    qualifies; such a file cannot resolve outside real_base. Everything
    else, including OneDrive online-only files, takes the full check."""
    if (real_base is None or not _PLAIN_NAME_RE.fullmatch(relative)
            or relative != relative.strip(" .")):
        return None
    full_path = os.path.join(real_base, relative)
    try:
        details = os.lstat(full_path)
    except OSError:
        return None
    if not stat_module.S_ISREG(details.st_mode):
        return None
    if getattr(details, "st_file_attributes", 0) & _REPARSE_POINT:
        return None
    return full_path, details


def _table_exists(conn, table):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _backup_failure_info(error):
    """Return the user-facing detail and failure kind without logging the detail."""
    storage_error = isinstance(error, PermissionError)
    if isinstance(error, OSError):
        storage_error = storage_error or error.errno in {errno.EACCES, errno.EROFS, errno.ENOSPC}
        storage_error = storage_error or getattr(error, "winerror", None) in {5, 19, 112}
    if isinstance(error, sqlite3.Error):
        code = getattr(error, "sqlite_errorcode", 0) or 0
        storage_error = storage_error or (code & 0xFF) in {3, 8, 13}
    screen_detail = describe_error(error)
    if isinstance(error, sqlite3.Error) and str(error):
        screen_detail = f"{screen_detail} ({error})"
    return ("storage" if storage_error else "other"), screen_detail


def _referenced_files(conn, data_folder, log):
    references = []
    for table, dirname in (("photos", config.PHOTOS_DIRNAME), ("attachments", config.ATTACHMENTS_DIRNAME)):
        if table == "attachments" and not _table_exists(conn, table):
            continue
        base = os.path.join(str(data_folder), dirname)
        try:
            real_base = os.path.realpath(base)
        except (OSError, ValueError):
            real_base = None
        for row in conn.execute(f"SELECT filename FROM {table}").fetchall():
            stored_filename = row[0]
            relative = stored_filename.replace("\\", "/")
            relative = relative.removeprefix(dirname + "/")
            plain = _plain_file(real_base, relative)
            if plain is not None:
                full_path, details = plain
                references.append((table, stored_filename, full_path, details.st_size, details.st_mtime_ns))
                continue
            full_path = paths._safe_resolve_path(base, relative)
            if not full_path or not os.path.isfile(full_path):
                log("Automatic backup: referenced file missing on disk")
                references.append((table, stored_filename, None, None, None))
                continue
            details = os.stat(full_path)
            references.append((table, stored_filename, full_path, details.st_size, details.st_mtime_ns))
    return references


def _new_name(folder):
    while True:
        stamp = datetime.datetime.now(datetime.timezone.utc).astimezone().strftime("%Y%m%d-%H%M%S")
        name = f"SFL_Auto_{stamp}-{secrets.token_hex(2)}.db"
        if not os.path.exists(os.path.join(folder, name)) and not os.path.exists(os.path.join(folder, _list_name(name))):
            return name


def _remove(path, log, warnings):
    try:
        os.remove(path)
        return True
    except FileNotFoundError:
        return True
    except OSError as error:
        detail = f"Automatic backup cleanup could not delete {os.path.basename(path)} ({describe_error(error)})"
        log(detail)
        warnings.append(detail)
        return False


def _clear_leftovers(folder, log):
    os.makedirs(_files_folder(folder), exist_ok=True)
    warnings = []
    for directory in (folder, _files_folder(folder)):
        for name in os.listdir(directory):
            if TMP_FILENAME_RE.fullmatch(name):
                _remove(os.path.join(directory, name), log, warnings)
    _remove(_progress_path(folder) + ".tmp", log, warnings)
    for name in os.listdir(folder):
        if BACKUP_FILENAME_RE.fullmatch(name) and not os.path.exists(os.path.join(folder, _list_name(name))):
            _remove(os.path.join(folder, name), log, warnings)
    list_temporary = os.path.join(folder, LIST_TEMP_DIRNAME)
    if os.path.isdir(list_temporary):
        for name in os.listdir(list_temporary):
            path = os.path.join(list_temporary, name)
            if os.path.isfile(path):
                _remove(path, log, warnings)
    return warnings


def _committed_lists(folder, log=None):
    committed = []
    for name in os.listdir(folder) if os.path.isdir(folder) else []:
        if not LIST_FILENAME_RE.fullmatch(name):
            continue
        try:
            payload = _read_list(os.path.join(folder, name))
            committed.append((os.path.splitext(name)[0] + ".db", payload))
        except Exception as error:  # noqa: BLE001 - a backup failure must not escape
            if log:
                log(f"Automatic backup list could not be read ({describe_error(error)})")
    return committed


def _latest_list(folder, log):
    lists = _committed_lists(folder, log)
    return max(lists, key=lambda item: item[1].get("created_at", ""), default=None)


def _same_files(references, previous):
    old = {entry.get("stored_filename"): entry for entry in previous.get("files", []) if isinstance(entry, dict)}
    present = [(name, size, mtime) for _table, name, full, size, mtime in references if full]
    if len(present) != len(old):
        return False
    return all(name in old and old[name].get("size") == size and old[name].get("mtime_ns") == mtime
               for name, size, mtime in present)


def has_backup(data_folder, log):
    """Whether at least one committed automatic backup exists."""
    with BACKUP_LOCK:
        return _latest_list(_folder(data_folder), log) is not None


def has_changes(conn, data_folder, log):
    """Whether the live records or referenced files differ from the newest backup."""
    with BACKUP_LOCK:
        latest = _latest_list(_folder(data_folder), log)
        if latest is None:
            return False
        with connection_lock():
            references = _referenced_files(conn, data_folder, log)
            records_hash = _snapshot_hash(conn)
        return (latest[1].get("records", {}).get("snapshot_sha256") != records_hash
                or not _same_files(references, latest[1]))


def _object_present(folder, object_path, size):
    """A stored file an unchanged photo or document can reuse: named by the
    stored-file pattern, present, and the listed size."""
    if not isinstance(object_path, str) or not OBJECT_RE.fullmatch(object_path):
        return False
    full = os.path.join(folder, object_path.replace("/", os.sep))
    return os.path.isfile(full) and os.path.getsize(full) == size


def _copy_object(source, destination, expected_hash):
    temporary = destination + ".tmp"
    with open(source, "rb") as reader, open(temporary, "wb") as writer:
        writer.writelines(iter(lambda: reader.read(1024 * 1024), b""))
        writer.flush()
        os.fsync(writer.fileno())
    if _hash_path(temporary) != expected_hash:
        raise ValueError("stored-file hash verification failed")
    replace_with_retry(temporary, destination)


def _verify_or_repair_object(destination, expected_hash, source, checked_objects, log):
    """Verify a stored object once, repairing it only from matching source bytes.

    False means the damaged object must be left intact because source no longer
    has the bytes named by it. Other repair failures are logged and raised.
    """
    object_name = os.path.basename(destination)
    if checked_objects.get(object_name):
        return True
    if _hash_path(destination) == expected_hash:
        checked_objects[object_name] = True
        return True
    try:
        if _hash_path(source) != expected_hash:
            return False
        _copy_object(source, destination, expected_hash)
    except Exception:
        log(f"Automatic backup found a damaged stored copy it could not repair ({object_name})")
        raise
    checked_objects[object_name] = True
    log(f"Automatic backup repaired a damaged stored copy ({object_name})")
    return True


def _store_new_object(source, files_folder, extension, expected_size, expected_mtime_ns, checked_objects=None, log=None):
    """Store a file no earlier backup listed, reading the source only once.

    The fingerprint is worked out while copying to a random temporary name,
    so the source is not read a second time just to name it. The copy is
    still flushed to disk and re-read against that fingerprint. Because the
    source is read once, a file changed mid-copy is caught instead by the
    copied byte count and the source's size and modified time, checked
    against the details recorded before the copy. Returns the stored name.
    A stored file with the same fingerprint is kept and the copy dropped."""
    temporary = os.path.join(files_folder, secrets.token_hex(32) + extension + ".tmp")
    try:
        digest = hashlib.sha256()
        copied = 0
        with open(source, "rb") as reader, open(temporary, "xb") as writer:
            for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                digest.update(chunk)
                writer.write(chunk)
                copied += len(chunk)
            writer.flush()
            os.fsync(writer.fileno())
        details = os.stat(source)
        if (copied != expected_size or details.st_size != expected_size
                or details.st_mtime_ns != expected_mtime_ns):
            raise ValueError("source file changed while it was being backed up")
        expected_hash = digest.hexdigest()
        if _hash_path(temporary) != expected_hash:
            raise ValueError("stored-file hash verification failed")
        object_name = expected_hash + extension
        destination = os.path.join(files_folder, object_name)
        if os.path.exists(destination):
            if _hash_path(destination) != expected_hash:
                replace_with_retry(temporary, destination)
                if checked_objects is not None:
                    checked_objects[object_name] = True
                if log is not None:
                    log(f"Automatic backup repaired a damaged stored copy ({object_name})")
            else:
                if checked_objects is not None:
                    checked_objects[object_name] = True
                os.remove(temporary)
        else:
            replace_with_retry(temporary, destination)
        return object_name
    except BaseException:
        # Leftover cleanup removes it on the next run if this delete fails.
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise


def create_backup(conn, data_folder, schema_version, log, kind="automatic", force=False, progress=None, protected=(), recheck=()):
    """Create one committed automatic full backup, never raising to its caller."""
    with BACKUP_LOCK:
        folder = _folder(data_folder)
        warnings = []
        try:
            if kind not in BACKUP_KINDS:
                raise ValueError("invalid backup kind")
            recheck_objects = {item.split("/", 1)[1] for item in recheck
                               if isinstance(item, str) and OBJECT_RE.fullmatch(item)}
            os.makedirs(folder, exist_ok=True)
            warnings.extend(_clear_leftovers(folder, log))
            with connection_lock():
                references = _referenced_files(conn, data_folder, log)
                records_hash = _snapshot_hash(conn)
            latest = _latest_list(folder, log)
            if not force and latest and not has_changes(conn, data_folder, log):
                result = BackupResult(True, "skipped_unchanged", "backup unchanged", tuple(warnings))
                if result.warnings:
                    record_problem(CLEANUP_PROBLEM_MESSAGE, log)
                return result
            extension_data = None
            if _extension_data_provider is not None:
                supplied = _extension_data_provider()
                if supplied is not None:
                    if not isinstance(supplied, bytes):
                        raise TypeError("extension data provider must return bytes or None")
                    extension_data = base64.b64encode(supplied).decode("ascii")
            old_files = {} if not latest else {item.get("stored_filename"): item for item in latest[1].get("files", [])}
            entries, missing = [], []
            checked_objects = {}
            copy_total = sum(1 for _table, stored, full, size, mtime in references if full and (
                not old_files.get(stored) or old_files[stored].get("size") != size
                or old_files[stored].get("mtime_ns") != mtime
                or not _object_present(folder, old_files[stored].get("object", ""), size)))
            copied = 0
            for table, stored_filename, full_path, size, mtime_ns in references:
                if not full_path:
                    missing.append(stored_filename)
                    continue
                prior = old_files.get(stored_filename)
                changed = (not prior or prior.get("size") != size or prior.get("mtime_ns") != mtime_ns
                           or not _object_present(folder, prior.get("object", ""), size))
                if changed:
                    extension = os.path.splitext(stored_filename)[1].lower()
                    if prior:
                        # Listed before: likely already stored (a restore
                        # resets modified times), so name it first and copy
                        # only when that stored file is missing.
                        digest = _hash_path(full_path)
                        object_name = digest + extension
                        destination = os.path.join(_files_folder(folder), object_name)
                        if os.path.exists(destination):
                            if not _verify_or_repair_object(destination, digest, full_path, checked_objects, log):
                                log(f"Automatic backup found a damaged stored copy it could not repair ({object_name})")
                                raise ValueError("stored-file source no longer matches its object name")
                        else:
                            _copy_object(full_path, destination, digest)
                    else:
                        object_name = _store_new_object(full_path, _files_folder(folder), extension,
                                                        size, mtime_ns, checked_objects, log)
                    copied += 1
                    if progress:
                        progress(copied, copy_total)
                else:
                    object_name = prior["object"].split("/", 1)[1]
                    if object_name in recheck_objects:
                        expected_hash = object_name.split(".", 1)[0]
                        destination = os.path.join(_files_folder(folder), object_name)
                        if not _verify_or_repair_object(destination, expected_hash, full_path, checked_objects, log):
                            extension = os.path.splitext(stored_filename)[1].lower()
                            object_name = _store_new_object(full_path, _files_folder(folder), extension,
                                                            size, mtime_ns, checked_objects, log)
                entries.append({"table": table, "stored_filename": stored_filename,
                                "object": f"files/{object_name}", "size": size,
                                "mtime_ns": mtime_ns})
            name = _new_name(folder)
            target = os.path.join(folder, name)
            temporary = target + ".tmp"
            started = time.monotonic()
            with connection_lock():
                storage.current().write_records_backup(conn, temporary)
                counts = {"firearms": conn.execute("SELECT COUNT(*) FROM firearms").fetchone()[0],
                          "photos": conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0],
                          "attachments": (conn.execute("SELECT COUNT(*) FROM attachments").fetchone()[0]
                                          if _table_exists(conn, "attachments") else 0)}
            if time.monotonic() - started > launch_backup.BACKUP_TIME_LIMIT_S:
                raise TimeoutError("backup time limit exceeded")
            key_marker = storage.current().backup_key_marker()
            with _open_records_backup(temporary, key_marker) as records_conn:
                checked = launch_backup.check_backup_connection(records_conn, schema_version)
            if not checked.ok:
                raise ValueError(checked.detail)
            replace_with_retry(temporary, target)
            details = {
                "counts": counts,
                "missing": missing, "extension_data": extension_data,
            }
            details_name = _details_name(name)
            storage.current().write_backup_details(os.path.join(folder, details_name), json.dumps(details).encode("utf-8"))
            payload = {
                "format_version": 1,
                "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                "kind": kind,
                "app_version": config.APP_VERSION,
                "schema_version": schema_version,
                "records": {"name": name, "snapshot_sha256": records_hash, "file_sha256": _hash_path(target)},
                "files": entries,
                "details": {"name": details_name, "size": os.path.getsize(os.path.join(folder, details_name))},
                "key_marker": key_marker,
            }
            temporary_list = os.path.join(folder, _list_name(name) + ".tmp")
            _write_list(temporary_list, payload)
            replace_with_retry(temporary_list, os.path.join(folder, _list_name(name)))
            verified = quick_check(data_folder, name, schema_version, log, check_records=False)
            if verified.status != "good":
                detail = f"Automatic backup verification failed ({verified.detail})"
                log(detail)
                record_problem(FAILED_BACKUP_MESSAGE, log)
                return BackupResult(False, "failed", detail, tuple(warnings), name, "verify", verified.detail)
            cleanup_result = cleanup(data_folder, log, set(protected) | {name})
            warnings += list(cleanup_result.warnings)
            if cleanup_result.status != "cleaned" and cleanup_result.detail not in warnings:
                warnings.append(cleanup_result.detail)
            result = BackupResult(True, "saved", "backup saved", tuple(warnings), name)
            if result.warnings:
                message = (DAMAGED_LIST_CLEANUP_MESSAGE if cleanup_result.failure_kind == "damaged_list"
                           else CLEANUP_PROBLEM_MESSAGE)
                record_problem(message, log)
            else:
                clear_problem(log)
            if not missing:
                from sfl.services import launch_check
                launch_check.clear_problem("files_missing", log)
            return result
        except Exception as error:  # noqa: BLE001 - a backup failure must not escape
            detail = f"Automatic backup could not be saved ({describe_error(error)})"
            failure_kind, screen_detail = _backup_failure_info(error)
            log(detail)
            record_problem(FAILED_BACKUP_MESSAGE, log)
            return BackupResult(False, "failed", detail, tuple(warnings), "", failure_kind, screen_detail)


def _validate_list_payload(name, payload):
    """Reject malformed names before any list-controlled path is joined."""
    if not isinstance(payload, dict) or not REQUIRED_LIST_KEYS.issubset(payload):
        raise ValueError("backup list has required fields missing")
    if payload["format_version"] != 1 or payload["kind"] not in BACKUP_KINDS:
        raise ValueError("backup list has invalid format")
    records = payload["records"]
    if (not isinstance(records, dict) or records.get("name") != name
            or not re.fullmatch(r"[0-9a-f]{64}", records.get("file_sha256", ""), re.ASCII)):
        raise ValueError("backup list has invalid records entry")
    details = payload["details"]
    if (not isinstance(details, dict) or details.get("name") != _details_name(name)
            or not isinstance(details.get("size"), int) or details["size"] < 0):
        raise ValueError("backup list has invalid details entry")
    if not isinstance(payload["files"], list):
        raise ValueError("backup list has invalid files")
    for entry in payload["files"]:
        if (not isinstance(entry, dict) or entry.get("table") not in {"photos", "attachments"}
                or not isinstance(entry.get("stored_filename"), str)
                or not OBJECT_RE.fullmatch(entry.get("object", ""))
                or not isinstance(entry.get("size"), int) or entry["size"] < 0
                or not isinstance(entry.get("mtime_ns"), int)):
            raise ValueError("backup list has an invalid file entry")


def check_backup_set(data_folder, name, schema_version):
    """Check a list, details size, records hash, and records database.

    New stored copies are read back when saved; reused copies are checked by
    size when saved and read in full by the background deep check. Each file
    is checked at restore.
    """
    with BACKUP_LOCK:
        try:
            if not BACKUP_FILENAME_RE.fullmatch(name):
                raise ValueError("invalid backup name")
            folder = _folder(data_folder)
            payload = _read_list(os.path.join(folder, _list_name(name)))
            _validate_list_payload(name, payload)
            details = payload["details"]
            details_path = os.path.join(folder, details["name"])
            if not os.path.isfile(details_path) or os.path.getsize(details_path) != details.get("size"):
                raise ValueError("backup details are missing or have the wrong size")
            if _hash_path(os.path.join(folder, name)) != payload["records"]["file_sha256"]:
                raise ValueError("backup records file has changed")
            with _open_records_backup(os.path.join(folder, name), payload["key_marker"]) as conn:
                checked = launch_backup.check_backup_connection(conn, schema_version)
            if not checked.ok:
                return BackupResult(False, "failed", checked.detail)
            return BackupResult(True, "checked", checked.detail)
        except Exception as error:  # noqa: BLE001 - a backup failure must not escape
            return BackupResult(False, "failed", f"backup could not be checked ({describe_error(error)})")


def select_kept(backups, now, protected=()):
    """Select names retained by the automatic-backup retention policy."""
    protected = set(protected)
    parsed = []
    for name, created_at in backups:
        value = datetime.datetime.fromisoformat(created_at)
        if value.tzinfo is None:
            value = value.replace(tzinfo=now.tzinfo)
        parsed.append((name, value))
    parsed.sort(key=lambda item: item[1], reverse=True)
    keep = set(protected)
    daily = set()
    for name, created in parsed:
        age_days = (now.date() - created.astimezone(now.tzinfo).date()).days
        if age_days < 7:
            keep.add(name)
        elif age_days < 30 and created.astimezone(now.tzinfo).date() not in daily:
            keep.add(name)
            daily.add(created.astimezone(now.tzinfo).date())
    keep.update(name for name, _ in parsed[:10])
    if len(keep) > 100:
        protected_daily = set()
        for name, created in parsed:
            age_days = (now.date() - created.astimezone(now.tzinfo).date()).days
            if 7 <= age_days < 30 and name in keep:
                protected_daily.add(name)
        for name, _ in reversed(parsed):
            if len(keep) <= 100:
                break
            if name in keep and name not in protected and name not in protected_daily:
                keep.remove(name)
    return keep


def cleanup(data_folder, log, protected=()):
    """Prune committed backup sets, then unreferenced stored objects when safe.
    Holds BACKUP_LOCK so it never clears a backup still being written."""
    with BACKUP_LOCK:
        return _cleanup_locked(data_folder, log, protected)


def _cleanup_locked(data_folder, log, protected):
    folder = _folder(data_folder)
    warnings = []
    try:
        if not os.path.isdir(folder):
            return BackupResult(True, "cleaned", "no backups")
        recovery_path = zip_restore_recovery.record_path(str(data_folder))
        record = zip_restore_recovery.read_record(str(data_folder))
        if os.path.exists(recovery_path) and record is None:
            detail = "Automatic backup cleanup skipped because the restore recovery record could not be read"
            log(detail)
            return BackupResult(True, "cleanup_skipped", detail)
        if record:
            protected = set(protected) | set(record.get("protected_backups", ()))
        warnings.extend(_clear_leftovers(folder, log))
        lists, unreadable = [], []
        for name in os.listdir(folder):
            if LIST_FILENAME_RE.fullmatch(name):
                db_name = os.path.splitext(name)[0] + ".db"
                try:
                    lists.append((db_name, _read_list(os.path.join(folder, name))))
                except Exception as error:  # noqa: BLE001 - unreadable lists remain eligible by file-name date.
                    detail = f"Automatic backup list could not be read; it will age out by its file-name date ({describe_error(error)})"
                    log(detail)
                    unreadable.append((db_name, detail))
        now = datetime.datetime.now().astimezone()
        retention = [(name, payload["created_at"]) for name, payload in lists]
        invalid_dates = set()
        for name, _detail in unreadable:
            try:
                retention.append((name, datetime.datetime.fromtimestamp(_list_timestamp(name), now.tzinfo).isoformat()))
            except (ValueError, OverflowError, OSError):
                # Windows rejects far-future dates with OSError; never delete what can't be dated.
                invalid_dates.add(name)
        keep = select_kept(retention, now, set(protected) | invalid_dates)
        for name, _ in lists + unreadable:
            if name not in keep:
                _remove(os.path.join(folder, _list_name(name)), log, warnings)
                _remove(os.path.join(folder, name), log, warnings)
                _remove(os.path.join(folder, _details_name(name)), log, warnings)
        remaining = [(name, payload) for name, payload in lists if name in keep]
        referenced = {entry["object"].split("/", 1)[1] for _, payload in remaining for entry in payload["files"]
                      if isinstance(entry, dict) and OBJECT_RE.fullmatch(entry.get("object", ""))}
        objects = _files_folder(folder)
        kept_unreadable = [detail for name, detail in unreadable if name in keep]
        if os.path.isdir(objects) and not kept_unreadable:
            for name in os.listdir(objects):
                if (OBJECT_FILENAME_RE.fullmatch(name) or TMP_FILENAME_RE.fullmatch(name)) and name not in referenced:
                    _remove(os.path.join(objects, name), log, warnings)
        if kept_unreadable:
            return BackupResult(True, "cleaned", "cleanup complete", tuple(warnings + kept_unreadable),
                                failure_kind="damaged_list")
        return BackupResult(True, "cleaned", "cleanup complete", tuple(warnings))
    except Exception as error:  # noqa: BLE001 - cleanup must not escape
        detail = f"Automatic backup cleanup failed ({describe_error(error)})"
        log(detail)
        return BackupResult(False, "failed", detail, tuple(warnings))


def list_backups(data_folder):
    """Return committed backups newest first, retaining an unreadable entry."""
    folder = _folder(data_folder)
    listed = []
    for name in os.listdir(folder) if os.path.isdir(folder) else []:
        if not LIST_FILENAME_RE.fullmatch(name):
            continue
        db_name = os.path.splitext(name)[0] + ".db"
        try:
            payload = _read_list(os.path.join(folder, name))
            _validate_list_payload(db_name, payload)
            item = {"name": db_name, "created_at": payload["created_at"], "kind": payload["kind"]}
            try:
                raw = storage.current().read_backup_details(os.path.join(folder, payload["details"]["name"]), payload["key_marker"])
                item["counts"] = json.loads(raw.decode("utf-8"))["counts"]
            except Exception:
                if payload["key_marker"] != storage.current().backup_key_marker():
                    item["earlier_password"] = True
                else:
                    item["unreadable"] = True
            listed.append(item)
        except Exception:  # noqa: BLE001 - unreadable lists remain visible
            listed.append({"name": db_name, "unreadable": True})
    return sorted(listed, key=lambda item: item.get("created_at", ""), reverse=True)


def delete_all(data_folder, log):
    """Remove automatic-backup artifacts while leaving user files and folders alone."""
    with BACKUP_LOCK:
        recovery_path = zip_restore_recovery.record_path(str(data_folder))
        if os.path.exists(recovery_path):
            return {"ok": False, "error": "A restore is still finishing. Restart the app, then try again."}

        folder = _folder(data_folder)
        files = _files_folder(folder)
        list_temporary = os.path.join(folder, LIST_TEMP_DIRNAME)
        lists, remainder = [], []

        def add_matches(directory, matcher, destination):
            if not os.path.isdir(directory):
                return
            for name in os.listdir(directory):
                path = os.path.join(directory, name)
                if matcher(name) and os.path.isfile(path):
                    destination.append(path)

        try:
            add_matches(folder, LIST_FILENAME_RE.fullmatch, lists)
            add_matches(folder, lambda name: bool(
                BACKUP_FILENAME_RE.fullmatch(name) or DETAILS_FILENAME_RE.fullmatch(name)
                or TMP_FILENAME_RE.fullmatch(name) or launch_backup.BACKUP_FILENAME_RE.fullmatch(name)
                or launch_backup.BACKUP_TMP_FILENAME_RE.fullmatch(name)
                or name in {DEEP_CHECK_PROGRESS_NAME, DEEP_CHECK_PROGRESS_NAME + ".tmp"}
            ), remainder)
            add_matches(files, lambda name: bool(OBJECT_FILENAME_RE.fullmatch(name) or TMP_FILENAME_RE.fullmatch(name)), remainder)
            if os.path.isdir(list_temporary):
                for name in os.listdir(list_temporary):
                    path = os.path.join(list_temporary, name)
                    if os.path.isfile(path):
                        remainder.append(path)
        except Exception as error:  # noqa: BLE001 - a failed scan must be reported, not half-run
            log(f"Automatic backup deletion could not scan files ({describe_error(error)})")
            record_problem(DELETE_PROBLEM_MESSAGE, log)
            return {"ok": False, "deleted": 0, "failed": 0, "error": DELETE_ERROR}

        deleted = failed = 0
        for path in lists + remainder:
            try:
                os.remove(path)
                deleted += 1
            except FileNotFoundError:
                pass
            except OSError as error:
                failed += 1
                log(f"Automatic backup deletion failed ({describe_error(error)})")
        if failed:
            record_problem(DELETE_PROBLEM_MESSAGE, log)
            return {"ok": False, "deleted": deleted, "failed": failed, "error": DELETE_ERROR}
        return {"ok": True, "deleted": deleted, "failed": 0}
