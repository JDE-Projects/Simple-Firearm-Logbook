"""Bridge exposed to the UI. A thin facade: holds the live state (db
connection, window, debug log) and delegates every method to a plain
service function in sfl.services.*, passing that state through as explicit
arguments. Methods return JSON-able dicts; the UI awaits."""
import json
import os
import queue
import sqlite3
import threading
import urllib.parse
import uuid

from sfl import config, db, paths, platform_win, prefs
from sfl.debug_log import DebugLog, describe_error
from sfl.services import app_window as app_window_service
from sfl.services import attachments as attachments_service
from sfl.services import (
    auto_backup,
    launch_backup,
    launch_check,
    sync_folders,
    zip_restore_recovery,
)
from sfl.services import backup as backup_service
from sfl.services import export as export_service
from sfl.services import extension as extension_service
from sfl.services import firearms as firearms_service
from sfl.services import imports as imports_service
from sfl.services import photos as photos_service
from sfl.services import readme as readme_service
from sfl.services import restore as restore_service
from sfl.services import settings as settings_service
from sfl.utils import _redact_username

# The only names the page may write to the debug log. Anything else is logged
# as "unknown", never as the value the page sent.
_PAGE_LOG_EVENTS = (
    "extension_handler_failed",
    "extension_load_failed",
    "extension_script_failed",
    "extension_reported",
)



def _about_links(links, log):
    """The About window's links as label and address pairs. Only plain https
    addresses with a label are passed to the page; anything else is left out
    and logged."""
    result = []
    for entry in links or ():
        try:
            label, url = entry
        except (TypeError, ValueError):
            log("About link skipped: not a label and address pair")
            continue
        try:
            parts = urllib.parse.urlsplit(url) if isinstance(url, str) else None
        except ValueError:
            parts = None
        if not isinstance(label, str) or not label.strip() or parts is None or parts.scheme != "https" or not parts.netloc:
            log("About link skipped: needs a label and an https address")
            continue
        result.append({"label": label, "url": url})
    return result


EXTENSION_PENDING_WARNING = (
    "The restore finished, but the extension's details aren't finished yet. "
    "The app will try again next time it opens."
)


class Api:
    """Bridge exposed to the UI. Methods return JSON-able dicts; the UI awaits."""

    def __init__(self):
        self._window = None
        self._conn = None
        self._debug_warning_lock = threading.Lock()
        self._debug_warnings = []
        self._debug_warning_queue = queue.Queue()
        self._debug_warning_worker = None
        self._backup_warning_queue = queue.Queue()
        self._backup_warning_worker = None
        self._backup_warning_pending = False
        self._launch_notices = []
        self._page_loaded = False
        self._debug_log = DebugLog(
            paths.app_dir(),
            "Simple Firearm Logbook",
            redact=_redact_username,
            on_warning=self._on_debug_warning,
        )
        self._restore_staging = None
        self._restore_running = False
        self._restore_automatic_name = None
        self._app_description = None

    def set_window(self, w):
        with self._debug_warning_lock:
            self._window = w

    def exit_app(self):
        return app_window_service.request_close(self._window, self._log)

    def flush_debug_warnings(self):
        with self._debug_warning_lock:
            self._page_loaded = True
            window = self._window
            if window is None:
                return
            for message in self._debug_warnings:
                self._queue_debug_warning(window, message)
            self._debug_warnings = []
            notices = self._launch_notices
            self._launch_notices = []
        if notices:
            self._show_launch_notice(window, " ".join(notices))
        with self._debug_warning_lock:
            pending = self._backup_warning_pending
            self._backup_warning_pending = False
        if pending:
            self.notify_backup_warning()

    def _show_debug_warning(self, window, message):
        # Send the log's real state with the warning, so a log that turned
        # itself off also turns the switch off.
        try:
            on = self._debug_log.is_enabled()
            window.evaluate_js(f"showDebugWarning({json.dumps(message)}, {json.dumps(on)});")
        except Exception:  # noqa: BLE001, S110 - warning display is best effort.
            pass

    def _on_debug_warning(self, message):
        with self._debug_warning_lock:
            window = self._window
            if window is None or not self._page_loaded:
                self._debug_warnings.append(message)
                return
            self._queue_debug_warning(window, message)

    def _queue_debug_warning(self, window, message):
        # Warnings are shown by one worker thread, never by the thread that
        # logged them. evaluate_js waits for the window's thread, and a logger
        # may hold BACKUP_LOCK while the window's thread waits for that same
        # lock in the close handler; showing the warning inline would leave
        # both waiting forever. One worker keeps warnings in order.
        # Callers hold _debug_warning_lock, so only one worker is started.
        self._debug_warning_queue.put((window, message))
        if self._debug_warning_worker is None:
            self._debug_warning_worker = threading.Thread(
                target=self._run_debug_warning_worker, name="debug-warning-display", daemon=True
            )
            self._debug_warning_worker.start()

    def _run_debug_warning_worker(self):
        while True:
            window, message = self._debug_warning_queue.get()
            try:
                self._show_debug_warning(window, message)
            finally:
                self._debug_warning_queue.task_done()

    def _show_launch_notice(self, window, message):
        try:
            window.evaluate_js(f"showToast({json.dumps(message)});")
        except Exception:  # noqa: BLE001, S110 - notice display is best effort.
            pass

    def add_launch_notice(self, message):
        with self._debug_warning_lock:
            window = self._window
            if window is None or not self._page_loaded:
                self._launch_notices.append(message)
                return
        self._show_launch_notice(window, message)

    def backup_damage_advice(self):
        return "Save a backup to another drive to keep a safe copy until this is fixed."

    def _show_backup_warning(self, window):
        try:
            window.evaluate_js("window.onBackupWarning && window.onBackupWarning();")
        except Exception:  # noqa: BLE001, S110 - warning display is best effort.
            pass

    def notify_backup_warning(self):
        with self._debug_warning_lock:
            window = self._window
            if window is None or not self._page_loaded:
                self._backup_warning_pending = True
                return {"ok": True}
            self._backup_warning_queue.put(window)
            if self._backup_warning_worker is None:
                self._backup_warning_worker = threading.Thread(
                    target=self._run_backup_warning_worker, name="backup-warning-display", daemon=True
                )
                self._backup_warning_worker.start()
        return {"ok": True}

    def _run_backup_warning_worker(self):
        while True:
            window = self._backup_warning_queue.get()
            try:
                self._show_backup_warning(window)
            finally:
                self._backup_warning_queue.task_done()

    def get_backup_warning(self):
        try:
            problem = launch_check.read_problem("repair_failed", self._log)
            if not launch_check.warning_due(problem):
                return {"warning": None}
            return {"warning": {"message": launch_check.REPAIR_FAILED_MESSAGE,
                                "advice": self.backup_damage_advice(), "at": problem["at"]}}
        except Exception as error:  # noqa: BLE001 - bridge calls must not escape.
            self._log(f"Backup warning could not be read ({describe_error(error)})")
            return {"warning": None}

    def dismiss_backup_warning(self):
        try:
            if launch_check.read_problem("repair_failed", self._log) is not None:
                if not launch_check.dismiss_problem(self._log):
                    return {"ok": False,
                            "error": "Couldn't hide this warning. It will show again next time the app opens."}
            return {"ok": True}
        except Exception as error:  # noqa: BLE001 - bridge calls must not escape.
            self._log(f"Backup warning could not be dismissed ({describe_error(error)})")
            return {"ok": False,
                    "error": "Couldn't hide this warning. It will show again next time the app opens."}

    def set_conn(self, conn: sqlite3.Connection):
        with db.connection_lock():
            self._conn = conn

    def set_app_description(self, description):
        self._app_description = description

    def get_app_info(self):
        if self._app_description is None:
            return {"ok": False, "error": "Application description has not been set."}
        return {
            "ok": True,
            "product_name": self._app_description.product_name,
            "update_link": self._app_description.update_link,
            "about_links": _about_links(self._app_description.about_links, self._log),
        }

    def get_extension(self):
        if self._app_description is None:
            return {"ok": True, "script": None, "stylesheet": None, "errors": []}
        return extension_service.read_extension_files(
            self._app_description.extension_script,
            self._app_description.extension_stylesheet,
            self._log,
        )

    def close_conn(self):
        with db.connection_lock():
            try:
                if self._conn is not None:
                    self._conn.close()
            except Exception:
                pass

    # --- config -------------------------------------------------------------
    def get_config(self):
        return firearms_service.get_config(self._log)

    def get_autocomplete(self):
        with db.connection_lock():
            return firearms_service.get_autocomplete(self._conn, self._log)

    # --- firearms -------------------------------------------------------------
    def _get_firearm_row(self, firearm_id):
        with db.connection_lock():
            return firearms_service._get_firearm_row(self._conn, firearm_id)

    def _get_photos(self, firearm_id) -> list:
        with db.connection_lock():
            return photos_service._get_photos(self._conn, firearm_id)

    def _attachment_stats(self, firearm_id):
        with db.connection_lock():
            return attachments_service._attachment_stats(self._conn, firearm_id)

    def _before_save(self, cur, event):
        """Override point an embedding app can use before a firearm save commits."""

    def list_firearms(self):
        with db.connection_lock():
            return firearms_service.list_firearms(self._conn, self._log)

    def get_firearm(self, firearm_id):
        with db.connection_lock():
            return firearms_service.get_firearm(self._conn, firearm_id, self._log)

    def create_firearm(self, make, model, serial_number="", firearm_type="", caliber="",
                        acquisition_date="", acquired_from="", purchase_price="",
                        estimated_value="", insured_value="", storage_location="", notes="",
                        sub_type="", held_in_trust=0, trust_name="", is_nfa=0,
                        nfa_form_type="", nfa_stamp_date="", extension_data=None):
        with auto_backup.BACKUP_LOCK:
            with db.connection_lock():
                return firearms_service.create_firearm(
                    self._conn, self._log, make, model, serial_number, firearm_type, caliber,
                    acquisition_date, acquired_from, purchase_price,
                    estimated_value, insured_value, storage_location, notes,
                    sub_type, held_in_trust, trust_name, is_nfa,
                    nfa_form_type, nfa_stamp_date,
                    extension_data=extension_data, before_save=self._before_save,
                )

    def update_firearm(self, firearm_id, make, model, serial_number="", firearm_type="", caliber="",
                        acquisition_date="", acquired_from="", purchase_price="",
                        estimated_value="", insured_value="", storage_location="", notes="",
                        sub_type="", held_in_trust=0, trust_name="", is_nfa=0,
                        nfa_form_type="", nfa_stamp_date="", extension_data=None):
        """Edits identity/notes fields only; log number and disposition are
        untouched (disposition has its own editing action)."""
        with auto_backup.BACKUP_LOCK:
            with db.connection_lock():
                return firearms_service.update_firearm(
                self._conn, self._log, firearm_id, make, model, serial_number, firearm_type, caliber,
                acquisition_date, acquired_from, purchase_price,
                estimated_value, insured_value, storage_location, notes,
                sub_type, held_in_trust, trust_name, is_nfa,
                nfa_form_type, nfa_stamp_date,
                extension_data=extension_data, before_save=self._before_save,
                )

    def update_disposition(self, firearm_id, status, date="", to="", address="", amount="", notes="",
                           extension_data=None):
        """Record or clear a disposition. Setting the status back to Owned
        clears the rest of the disposition fields, since the UI hides them
        once a firearm is owned again."""
        with auto_backup.BACKUP_LOCK:
            with db.connection_lock():
                return firearms_service.update_disposition(
                self._conn, self._log, firearm_id, status, date, to, address, amount, notes,
                extension_data=extension_data, before_save=self._before_save,
                )

    def delete_firearm(self, firearm_id, export_backup_first=False, extension_data=None):
        """Delete a firearm and its photo and document files. The log number
        is never reissued. If export_backup_first is set, an export zip is
        produced (with its own save dialog) before anything is deleted;
        cancelling that save dialog cancels the whole delete."""
        if export_backup_first:
            exported = self._export_single_backup_zip_internal(firearm_id)
            if not exported.get("ok") or exported.get("cancelled"):
                return exported
        with auto_backup.BACKUP_LOCK:
            with db.connection_lock():
                return firearms_service.delete_firearm(
                self._conn, self._window, self._log, firearm_id, False,
                extension_data=extension_data, before_save=self._before_save,
                )

    # --- photos -----------------------------------------------------------------
    def _import_photo_sources(self, firearm_id, row, cur, seq, has_primary, sources, written_paths):
        return photos_service._import_photo_sources(
            firearm_id, row, cur, seq, has_primary, sources, written_paths, self._log
        )

    def _photo_import_result(self, firearm_id, added, fail_counts):
        with db.connection_lock():
            return photos_service._photo_import_result(self._conn, firearm_id, added, fail_counts)

    def add_photos(self, firearm_id):
        """Opens a native multi-select file picker, copies each chosen image
        into photos\\ under the {lognum}_{seq} naming scheme, and inserts a
        row per photo. The first photo added becomes primary if none is set."""
        picked = photos_service.pick_photos(self._window, self._log)
        if not picked:
            return {"ok": True, "cancelled": True}
        with auto_backup.BACKUP_LOCK:
            with db.connection_lock():
                return photos_service.import_picked_photos(self._conn, self._log, firearm_id, picked)

    def add_photos_from_data(self, firearm_id, files):
        """Imports photos from raw bytes instead of a file path, for a
        browser drag-and-drop drop of image data. `files` is a list of
        {"name": <original filename>, "data": <base64-encoded contents>}
        dicts. Shares the naming scheme, sequence numbering, and
        first-photo-becomes-primary rule with add_photos via
        _import_photo_sources, so nothing can drift between the two."""
        with auto_backup.BACKUP_LOCK:
            with db.connection_lock():
                return photos_service.add_photos_from_data(self._conn, self._log, firearm_id, files)

    def delete_photo(self, photo_id):
        with auto_backup.BACKUP_LOCK:
            with db.connection_lock():
                return photos_service.delete_photo(self._conn, self._log, photo_id)

    def set_primary_photo(self, photo_id):
        with auto_backup.BACKUP_LOCK:
            with db.connection_lock():
                return photos_service.set_primary_photo(self._conn, self._log, photo_id)

    def get_photo_data(self, filename):
        """Returns a photo's bytes as a base64 data URI for in-app display.
        Images are stored next to the exe (not bundled), so this is the one
        reliable way to show them from a UI file that may itself be running
        out of a PyInstaller temp folder."""
        return photos_service.get_photo_data(self._log, filename)

    def save_photo_copy(self, photo_id):
        return photos_service.save_photo_copy(lambda: self._conn, self._window, self._log, photo_id)

    def _photo_with_data(self, p: dict) -> dict:
        return photos_service._photo_with_data(p)

    # --- attachments --------------------------------------------------------
    def _get_attachments(self, firearm_id) -> list:
        with db.connection_lock():
            return attachments_service._get_attachments(self._conn, firearm_id)

    def choose_attachments(self):
        """Step one of the two-step add flow: opens a native multi-select file
        picker (any file type) and reports back name/size/too_large for each
        chosen file, without copying anything yet."""
        return attachments_service.choose_attachments(self._window, self._log)

    def add_attachments(self, firearm_id, paths):
        """Copies the given file paths into attachments\\ verbatim (never
        opened, recompressed, or validated as images) under the
        {lognum}_{seq} naming scheme, and inserts a row per file with a
        default label built from the original filename."""
        with auto_backup.BACKUP_LOCK:
            with db.connection_lock():
                return attachments_service.add_attachments(self._conn, self._log, firearm_id, paths)

    def rename_attachment(self, attachment_id, new_label):
        with auto_backup.BACKUP_LOCK:
            with db.connection_lock():
                return attachments_service.rename_attachment(self._conn, self._log, attachment_id, new_label)

    def open_attachment(self, attachment_id):
        """Opens a document with the OS default handler. Falls back to
        revealing it in File Explorer if there's no associated program."""
        return attachments_service.open_attachment(lambda: self._conn, self._log, attachment_id)

    def delete_attachment(self, attachment_id):
        with auto_backup.BACKUP_LOCK:
            with db.connection_lock():
                return attachments_service.delete_attachment(self._conn, self._log, attachment_id)

    def save_attachment_copy(self, attachment_id):
        """Copies a document's original file out to a location the user
        picks, for use from the delete-document confirmation ('save a copy
        first') so a deletion is never the only chance to keep the file."""
        return attachments_service.save_attachment_copy(lambda: self._conn, self._window, self._log, attachment_id)

    # --- exports ------------------------------------------------------------
    def export_single_html(self, firearm_id):
        """Self-contained single-firearm export: one HTML file with photos
        embedded as base64 data URIs, so it can be opened or shared standalone."""
        return export_service.export_single_html(lambda: self._conn, self._window, self._log, firearm_id)

    def export_single_backup_zip(self, firearm_id):
        return self._export_single_backup_zip_internal(firearm_id)

    def _export_single_backup_zip_internal(self, firearm_id):
        """Zip containing the self-contained HTML plus the original photo
        files. Shared by the standalone export action and the delete flow's
        'Export a zip first' option."""
        return export_service._export_single_backup_zip_internal(lambda: self._conn, self._window, self._log, firearm_id)

    def export_full(self, photo_depth="primary"):
        """Full collection export: one zip with an all-firearms HTML report,
        a CSV of all fields, a photos\\ folder, and an attachments\\ folder.
        photo_depth controls how many photos per firearm are included:
        'primary', 'all', or 'none'. Documents have no depth selector and are
        always fully included; they're the point of the backup."""
        return export_service.export_full(lambda: self._conn, self._window, self._log, photo_depth)

    # --- backup ---------------------------------------------------------------
    def create_backup(self):
        """Complete, restorable archive: a safe SQLite copy of the database
        plus every photo and document file it references, with a manifest.
        Separate from the exports above, which are share/print output."""
        return backup_service.create_backup(lambda: self._conn, self._window, self._log)

    def request_automatic_backup(self):
        """Create a requested automatic backup for an embedding edition."""
        data_folder = paths.app_dir()
        schema_version = self._app_description.schema_version if self._app_description else config.SCHEMA_VERSION
        with auto_backup.BACKUP_LOCK:
            result = auto_backup.create_backup(
                self._conn, data_folder, schema_version, self._log, kind="requested"
            )
        return {"ok": result.ok, "status": result.status, "detail": result.detail, "warnings": list(result.warnings)}

    def get_backups_summary(self):
        try:
            data_folder = paths.app_dir()
            try:
                in_sync_folder = sync_folders.in_known_sync_folder([
                    os.path.realpath(data_folder),
                    os.path.realpath(os.path.join(data_folder, config.BACKUPS_DIRNAME)),
                ])
            except Exception as error:  # noqa: BLE001 - advice must never block the backup window
                self._log(f"Sync folder check failed ({describe_error(error)})")
                in_sync_folder = False
            saved = prefs.load_prefs(self._log)
            manual = saved.get("last_manual_backup")
            if not (isinstance(manual, dict) and isinstance(manual.get("path"), str)
                    and isinstance(manual.get("created_at"), str)):
                manual = None
            else:
                manual = {"path": manual["path"], "created_at": manual["created_at"],
                          "exists": os.path.isfile(manual["path"])}
            backups = auto_backup.list_backups(data_folder)
            folder = os.path.join(data_folder, config.BACKUPS_DIRNAME)
            total = 0
            matches = ((folder, lambda name: bool(auto_backup.BACKUP_FILENAME_RE.fullmatch(name)
                       or auto_backup.LIST_FILENAME_RE.fullmatch(name) or auto_backup.DETAILS_FILENAME_RE.fullmatch(name)
                       or launch_backup.BACKUP_FILENAME_RE.fullmatch(name))),
                       (os.path.join(folder, "files"), auto_backup.OBJECT_FILENAME_RE.fullmatch))
            for directory, matcher in matches:
                if os.path.isdir(directory):
                    for name in os.listdir(directory):
                        if matcher(name):
                            try:
                                total += os.path.getsize(os.path.join(directory, name))
                            except FileNotFoundError:
                                pass
            check_problems = launch_check.problems(self._log)
            messages = {
                "repair_failed": launch_check.REPAIR_FAILED_MESSAGE,
                "files_missing": launch_check.FILES_MISSING_MESSAGE,
                "unchecked": launch_check.UNCHECKED_MESSAGE,
            }
            listed_problems = [{"kind": cause, "message": messages[cause], "at": check_problems[cause]["at"]}
                               for cause in ("repair_failed", "files_missing", "unchecked")
                               if check_problems[cause] is not None]
            backup_problem = auto_backup.read_problem(self._log)
            if backup_problem is not None:
                listed_problems.append({"kind": "backup", "message": backup_problem["message"], "at": backup_problem["at"]})
            priority = ("repair_failed", "files_missing", "backup", "unchecked")
            problem = next((item for kind in priority for item in listed_problems if item["kind"] == kind), None)
            return {"manual": manual,
                    "automatic": {"last_created_at": backups[0].get("created_at") if backups else None,
                                  "count": len(backups), "bytes": total},
                    "problem": problem, "problems": listed_problems,
                    "advice": self.backup_damage_advice(),
                    "in_sync_folder": in_sync_folder}
        except Exception as error:  # noqa: BLE001 - status must always be safe for the window
            self._log(f"Backup details could not be read ({describe_error(error)})")
            return {"ok": False, "error": "Couldn't read the backup details."}

    def list_automatic_backups(self):
        try:
            return auto_backup.list_backups(paths.app_dir())
        except Exception as error:  # noqa: BLE001 - status must always be safe for the window
            self._log(f"Backup details could not be read ({describe_error(error)})")
            return {"ok": False, "error": "Couldn't read the backup details."}

    def delete_all_automatic_backups(self):
        if self._restore_staging:
            return {"ok": False, "error": "Finish or cancel the restore first."}
        result = auto_backup.delete_all(paths.app_dir(), self._log)
        if result.get("ok"):
            launch_check.clear_all_problems(self._log)
        return result

    def take_automatic_backup_now(self):
        data_folder = paths.app_dir()
        schema_version = self._app_description.schema_version if self._app_description else config.SCHEMA_VERSION
        try:
            with auto_backup.BACKUP_LOCK:
                result = auto_backup.create_backup(self._conn, data_folder, schema_version, self._log,
                                                   kind="automatic", force=True)
            if result.ok and auto_backup.check_backup_set(data_folder, result.name, schema_version).ok:
                return {"ok": True}
            self._log(f"Automatic backup now failed: {result.detail}")
            if result.ok:
                auto_backup.record_problem(auto_backup.FAILED_BACKUP_MESSAGE, self._log)
        except Exception as error:  # noqa: BLE001 - window action must not escape
            self._log(f"Automatic backup now failed ({describe_error(error)})")
        return {"ok": False, "error": "Couldn't take a new automatic backup. Your logbook is unchanged."}

    # --- restore ----------------------------------------------------------------
    def restore_pick(self):
        """Stage 1: native picker restricted to .zip, then unpacks and
        validates the chosen backup into a temp staging folder. Nothing is
        replaced yet; the UI shows a preview next. Holds the staging path
        on the Api until restore_commit or restore_cancel."""
        schema_version = (self._app_description.schema_version if self._app_description else config.SCHEMA_VERSION)
        result = restore_service.restore_pick(self._window, self._log, schema_version)
        if result.get("ok") and result.get("staging"):
            self._restore_staging = result["staging"]
            self._restore_automatic_name = None
            self.prepare_staged_restore(result, "zip")
        return result

    def prepare_staged_restore(self, preview, source):
        """Let an extension prepare the staged copy before the restore swap."""

    def restore_stage_automatic(self, name):
        """Stage a named automatic backup for the existing restore commit."""
        schema_version = self._app_description.schema_version if self._app_description else config.SCHEMA_VERSION
        staging = os.path.join(paths.app_dir(), f".sfl_zip_restore_stage-{uuid.uuid4().hex[:8]}")
        result = restore_service.stage_automatic_backup(paths.app_dir(), name, staging, self._log, schema_version)
        if result.get("ok") and result.get("staging"):
            self._restore_staging = staging
            self._restore_automatic_name = name
            self.prepare_staged_restore(result, "automatic")
        else:
            restore_service.discard_staging(staging, self._log)
        return result

    def restore_commit(self, extension_data=None):
        """Stage 3: replaces the live database, photos, and attachments
        with the staged backup's. The live connection is closed before the
        file swap and reopened after, on the original database if the swap
        was rolled back so the app is never left without a connection."""
        if not self._restore_staging:
            return {"ok": False, "error": "No backup is staged to restore."}
        staging = self._restore_staging
        self._restore_running = True
        extension_pending = False
        try:
            with auto_backup.BACKUP_LOCK:
                if os.path.exists(zip_restore_recovery.record_path(paths.app_dir())):
                    error = "A previous restore is still finishing. Restart the app, then try again."
                    self._log(f"restore_commit: {error}")
                    return {"ok": False, "error": error}
                schema_version = self._app_description.schema_version if self._app_description else config.SCHEMA_VERSION
                backup_failed = {"ok": False, "error": "Couldn't back up your current logbook first, so the restore was stopped. Nothing was changed."}
                if self._conn is None:
                    self._log("restore_commit: no open logbook to back up first; restore stopped")
                    return backup_failed
                before = auto_backup.create_backup(
                    self._conn, paths.app_dir(), schema_version, self._log, kind="before_restore", force=True,
                    protected={self._restore_automatic_name} if self._restore_automatic_name else (),
                )
                if not before.ok or not auto_backup.check_backup_set(paths.app_dir(), before.name, schema_version).ok:
                    return backup_failed
                before_name = before.name
                with db.connection_lock():
                    self.close_conn()
                    protected = tuple(name for name in (before_name, self._restore_automatic_name) if name)
                    result = restore_service.restore_commit(staging, self._log, protected)
                    extension_pending = bool(result.pop("extension_pending", False))
                    if result.get("recovery_required"):
                        platform_win._show_zip_restore_recovery_required_error(
                            paths.app_dir(), self._app_description.product_name if self._app_description else "Simple Firearm Logbook"
                        )
                        if self._window is not None:
                            app_window_service.request_close(
                                self._window, self._log,
                                "restore_commit: couldn't close window after recovery-required result",
                            )
                        return result
                    db_path = os.path.join(paths.app_dir(), config.DB_FILENAME)
                    try:
                        opener = self._app_description.open_database if self._app_description else db.open_db
                        schema_version = (self._app_description.schema_version if self._app_description else config.SCHEMA_VERSION)
                        self.set_conn(opener(db_path, schema_version))
                        pending = zip_restore_recovery.read_record(paths.app_dir())
                        if result.get("ok") and pending and pending.get("extension_pending"):
                            restorer = auto_backup.restore_extension_data if auto_backup._extension_data_restorer else None
                            completion = zip_restore_recovery.finish_extension_restore(
                                paths.app_dir(), pending, restorer, self._log
                            )
                            extension_pending = completion == "extension_pending"
                            if extension_pending:
                                result["extension_pending"] = True
                                result["extension_warning"] = EXTENSION_PENDING_WARNING
                        elif extension_pending:
                            self._log("restore_commit: extension data is pending; the restore record couldn't be read")
                            if auto_backup._extension_data_restorer:
                                result["extension_pending"] = True
                                result["extension_warning"] = EXTENSION_PENDING_WARNING
                    except Exception as e:
                        self._log(f"restore_commit: couldn't reopen the database ({describe_error(e)})")
                        if result.get("ok"):
                            result = {"ok": False, "error": "The restore finished but the app couldn't reopen the database. Restart the app."}
                    return result
        finally:
            # A failed restore leaves its staged copy behind, and a window
            # closed mid-restore skipped discarding it, so it goes here. The
            # next launch needs it while extension data is still pending.
            if not extension_pending:
                restore_service.discard_staging(staging, self._log)
            self._restore_staging = None
            self._restore_automatic_name = None
            self._restore_running = False

    def restore_cancel(self):
        """Discards a staged backup the user picked but didn't commit, so
        its temp folder doesn't linger."""
        if self._restore_staging:
            restore_service.discard_staging(self._restore_staging, self._log)
            self._restore_staging = None
        return {"ok": True}

    def close_restore(self):
        """Run once the window has closed: discards a restore preview the
        user left open. A restore that is still copying files in is left
        to finish, since deleting its staging folder would make it fail."""
        if self._restore_running:
            self._log("close_restore: a restore is still running, leaving its staging folder")
            return
        self.restore_cancel()

    # --- CSV import -----------------------------------------------------------
    def import_csv_pick(self):
        """Stage 1: native picker restricted to .csv, read as UTF-8 with a
        BOM tolerated (our own export and a plain spreadsheet "Save As CSV"
        both open cleanly), and parse into a header plus raw rows. Nothing
        touches the database here; the page shows a mapping step next."""
        extension_fields = (
            self._app_description.import_extension_fields if self._app_description else ()
        )
        return imports_service.import_csv_pick(self._window, self._log, extension_fields)

    def import_csv_preview(self, rows, mapping):
        """Stage 2: run every row through the shared validators and classify
        it as ok / duplicate-serial (soft warning) / error (specific reason
        and offending cell). Nothing touches the database except a read of
        existing serials, used only to flag duplicates."""
        extension_fields = (
            self._app_description.import_extension_fields if self._app_description else ()
        )
        with db.connection_lock():
            return imports_service.import_csv_preview(
                self._conn, self._log, rows, mapping, extension_fields
            )

    def import_csv_commit(self, records, extension_data=None):
        """Stage 3: import only the rows the user accepted, in a single
        transaction: all succeed or the whole import rolls back, so a
        half-import is impossible. Each row gets a fresh app-assigned log
        number; an imported Log Number column is never honored. The core
        ignores extension_data."""
        with auto_backup.BACKUP_LOCK:
            with db.connection_lock():
                return imports_service.import_csv_commit(
                    self._conn, self._log, records, before_save=self._before_save
                )

    # --- preferences (local file, not stored in the db) ----------------------
    def _load_theme(self) -> str:
        return settings_service._load_theme(self._log)

    def get_theme(self):
        return settings_service.get_theme(self._log)

    def save_theme(self, theme: str):
        return settings_service.save_theme(self._log, theme)

    def save_startup_check(self, on):
        return settings_service.save_startup_check(self._log, on)

    # --- misc bridge helpers --------------------------------------------------
    def open_url(self, url: str):
        """Open a link in the system browser, never by navigating the app window."""
        return settings_service.open_url(self._log, url)

    def open_readme(self):
        return readme_service.open_readme(self._log)

    def check_update(self):
        """Compare the latest published release to APP_VERSION. Quiet in the UI on
        failure (see _update_error_reason), but always logged when debug is on."""
        return settings_service.check_update(self._log)

    @staticmethod
    def _is_newer(latest: str, current: str) -> bool:
        return settings_service._is_newer(latest, current)

    # --- debug log --------------------------------------------------------------
    def set_debug(self, on: bool):
        was_enabled = self._debug_log.is_enabled()
        if not self._debug_log.set_enabled(on):
            return {"ok": False, "error": "Couldn't start debug logging."}
        if on and not was_enabled:
            self._log("Debug log started")
        return {"ok": True}

    def _log(self, msg):
        # Privacy rule for every call site: this app has no credentials, but
        # keep entries to ids, counts, and status words, not free-text notes
        # or personal details the user typed in.
        self._debug_log.log(msg)

    def log_page_event(self, name):
        if type(name) is str and name in _PAGE_LOG_EVENTS:
            self._log(f"Page event: {name}")
        else:
            self._log("Page event: unknown")

    def prune_debug_logs(self):
        self._debug_log.prune()
