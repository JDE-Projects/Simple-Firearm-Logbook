"""Configurable application startup for the package and embedding apps."""
import ctypes
import json
import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import webview

from sfl import config, platform_win, startup
from sfl.api import Api
from sfl.db import open_db
from sfl.debug_log import describe_error
from sfl.paths import app_dir, resource_path
from sfl.remote_debug import strip_remote_debugging
from sfl.services import auto_backup, launch_check, launch_restore, zip_restore_recovery
from sfl.services import settings as settings_service
from sfl.storage import PlainFileStorage, Storage
from sfl.storage import install as install_storage

# Links shown in the About window, as (label, https address) pairs. An
# embedding app can supply its own or an empty tuple for none.
DEFAULT_ABOUT_LINKS = (
    ("Website", "https://jde-projects.com"),
    ("GitHub", "https://github.com/JDE-Projects/Simple-Firearm-Logbook"),
    ("Buy me a coffee", "https://ko-fi.com/jdeprojects"),
)


@dataclass(frozen=True)
class AppDescription:
    """Values an embedding app supplies to identify and start the logbook."""

    product_name: str
    app_id: str
    single_instance_name: str
    version: str
    update_owner: str
    update_repo: str
    update_link: str
    themes: tuple = ("dark", "light")
    about_links: tuple = DEFAULT_ABOUT_LINKS
    api_class: type = Api
    open_database: Callable = open_db
    prepare_database: Callable = startup.prepare_database
    schema_version: int = config.SCHEMA_VERSION
    extension_script: str | None = None
    extension_stylesheet: str | None = None
    import_extension_fields: tuple = ()
    storage: Storage = field(default_factory=PlainFileStorage)


DEFAULT_APP_DESCRIPTION = AppDescription(
    product_name="Simple Firearm Logbook",
    app_id="JDEProjects.SimpleFirearmLogbook",
    single_instance_name="JDE_SimpleFirearmLogbook_SingleInstance",
    version=config.APP_VERSION,
    update_owner="JDE-Projects",
    update_repo="Simple-Firearm-Logbook",
    update_link="https://github.com/JDE-Projects/Simple-Firearm-Logbook/blob/main/README.md#updating",
)


# Guards the hand-off between the first backup finishing and a close request.
_FIRST_BACKUP_LOCK = threading.Lock()


def _set_backing_up_overlay(win, show, text=None):
    """Update the cover from a worker thread, never from a window event."""
    script = f"setBackingUpOverlay({json.dumps(show)}, {json.dumps(text)});"
    try:
        win.evaluate_js(script)
    except Exception:  # noqa: BLE001, S110 - a backup still protects the logbook.
        pass


def _backup_progress(win, state, first_backup, working_text="Backing up your photos and documents..."):
    """Return a throttled copy-progress callback for the backing-up cover."""
    last_sent = 0.0

    def progress(copied, total):
        nonlocal last_sent
        state["copied"], state["total"] = copied, total
        now = time.monotonic()
        if copied != total and now - last_sent < 0.1:
            return
        last_sent = now
        if not total:
            return
        if first_backup:
            prefix = "Finishing the backup, then closing..." if state.get("close_requested") else working_text
        else:
            prefix = "Backing up..."
        _set_backing_up_overlay(win, True, f"{prefix} {copied} of {total}")

    return progress


def _record_failed_backup_once(api):
    problem = auto_backup.read_problem(api._log)
    if problem is None or problem.get("message") != auto_backup.FAILED_BACKUP_MESSAGE:
        auto_backup.record_problem(auto_backup.FAILED_BACKUP_MESSAGE, api._log)


def _run_first_backup(win, api, folder, description, state):
    """Take the deferred first backup without letting worker errors escape."""
    state["running"] = True
    _set_backing_up_overlay(win, True, "Backing up your photos and documents...")
    notice = None
    try:
        existing_names = {item["name"] for item in auto_backup.list_backups(folder)}
        with auto_backup.BACKUP_LOCK:
            result = auto_backup.create_backup(
                api._conn, folder, description.schema_version, api._log, kind="automatic",
                progress=_backup_progress(win, state, True),
            )
        if result.ok:
            notices = startup._finish_launch_backup(
                api, folder, description.schema_version, existing_names, result
            )
            notice = notices[0] if notices else None
        else:
            api._log(f"Launch backup failed: {result.detail}")
            _record_failed_backup_once(api)
            notice = startup.launch_backup_failed_notice(folder)
    except Exception as error:  # noqa: BLE001 - launch must survive backup trouble.
        api._log(f"Launch backup failed ({describe_error(error)})")
        _record_failed_backup_once(api)
        notice = startup.launch_backup_failed_notice(folder)
    finally:
        # Ending the run and reading a close request happen together, so a
        # close clicked as the backup finishes is never lost.
        with _FIRST_BACKUP_LOCK:
            state["running"] = False
            close_requested = bool(state.get("close_requested"))
        if not close_requested:
            _set_backing_up_overlay(win, False)
    if notice is not None:
        api.add_launch_notice(notice)
    if close_requested:
        # The cover stays up until the window closes.
        state["resume_close"]()


def _run_launch_backup_check(win, api, folder, description, state):
    """Run the cancellable verifier without letting worker errors affect launch."""
    try:
        def before_backup():
            if state["cancel"].is_set() or state.get("close_requested"):
                return False
            state["phase"] = "repair"
            _set_backing_up_overlay(win, True, launch_check.REPAIR_COVER_TEXT)
            return True

        launch_check.run(api, folder, description.schema_version, state["cancel"], before_backup,
                         _backup_progress(win, state, True, launch_check.REPAIR_COVER_TEXT))
    except Exception as error:  # noqa: BLE001 - launch must survive backup-check trouble.
        api._log(f"Launch backup check failed ({describe_error(error)})")
    finally:
        with _FIRST_BACKUP_LOCK:
            state["running"] = False
            close_requested = bool(state.get("close_requested"))
        if not close_requested:
            _set_backing_up_overlay(win, False)
        if close_requested:
            state["resume_close"]()


def _make_close_handler(win, api, folder, description, first_backup_state=None):
    """Create the window close handler that saves changed logbooks first."""
    close_state = {"allowed": False, "running": False}
    first_backup_state = first_backup_state or {"running": False}

    def _on_window_closing():
        with _FIRST_BACKUP_LOCK:
            cancel = first_backup_state.get("cancel")
            if cancel is not None:
                cancel.set()
        platform_win._save_geometry(win, api._log)
        if close_state["allowed"]:
            return True
        with _FIRST_BACKUP_LOCK:
            waiting = bool(first_backup_state.get("running"))
            first_request = waiting and not first_backup_state.get("close_requested")
            if waiting:
                first_backup_state["close_requested"] = True
        if waiting:
            if first_request:
                if first_backup_state.get("phase") == "check":
                    text = "Finishing the backup check, then closing..."
                else:
                    text = ("Finishing the backup, then closing..."
                            if not first_backup_state.get("total") else
                            f"Finishing the backup, then closing... {first_backup_state.get('copied', 0)} of {first_backup_state['total']}")
                threading.Thread(
                    target=lambda: _set_backing_up_overlay(win, True, text),
                    name="first-backup-close-cover", daemon=True,
                ).start()
            return False
        if close_state["running"]:
            return False
        try:
            # With no committed backup there is nothing to compare against,
            # so close always takes one.
            with auto_backup.BACKUP_LOCK:
                if auto_backup.has_backup(folder, api._log) and not auto_backup.has_changes(api._conn, folder, api._log):
                    return True
        except Exception as error:  # noqa: BLE001 - the worker records a normal backup failure.
            api._log(f"Close backup change check failed ({describe_error(error)})")
        close_state["running"] = True

        def _finish_close_backup():
            # evaluate_js waits for the window's thread, which is busy running
            # this closing handler; calling it from the handler never returns.
            try:
                _set_backing_up_overlay(win, True, "Backing up...")
            except Exception:  # noqa: BLE001, S110 - the backup still protects the logbook.
                pass
            try:
                with auto_backup.BACKUP_LOCK:
                    result = auto_backup.create_backup(
                        api._conn, folder, description.schema_version, api._log, kind="automatic",
                        progress=_backup_progress(win, {}, False),
                    )
                if not result.ok:
                    api._log(f"Close backup failed: {result.detail}")
            except Exception as error:  # noqa: BLE001 - a close must never be trapped by backup trouble.
                api._log(f"Close backup failed ({describe_error(error)})")
                auto_backup.record_problem(auto_backup.FAILED_BACKUP_MESSAGE, api._log)
            finally:
                close_state["allowed"] = True
                try:
                    win.destroy()
                except Exception as error:  # noqa: BLE001 - leave the window available if close fails.
                    close_state["allowed"] = False
                    close_state["running"] = False
                    api._log(f"Close backup could not close the window ({describe_error(error)})")

        threading.Thread(target=_finish_close_backup, name="automatic-close-backup", daemon=True).start()
        return False

    def _resume_close():
        if _on_window_closing():
            try:
                win.destroy()
            except Exception as error:  # noqa: BLE001 - leave the window available if close fails.
                api._log(f"Close backup could not close the window ({describe_error(error)})")

    first_backup_state["resume_close"] = _resume_close
    return _on_window_closing


def _make_page_loaded_handler(win, api, folder, description, prepared, first_backup_state):
    """Show waiting notices, then start a deferred first backup once."""

    def _on_page_loaded():
        api.flush_debug_warnings()
        # An edition's own prepare step may return a result without the field.
        if not getattr(prepared, "first_backup_pending", False) and not getattr(api, "_launch_backup_saved", False):
            with _FIRST_BACKUP_LOCK:
                if first_backup_state.get("started"):
                    return
                first_backup_state["started"] = True
                first_backup_state["running"] = True
                first_backup_state["cancel"] = threading.Event()
                first_backup_state["phase"] = "check"
            threading.Thread(
                target=_run_launch_backup_check, args=(win, api, folder, description, first_backup_state),
                name="launch-backup-check", daemon=True,
            ).start()
            return
        if not getattr(prepared, "first_backup_pending", False):
            return
        with _FIRST_BACKUP_LOCK:
            if first_backup_state.get("started"):
                return
            first_backup_state["started"] = True
            # Marked running before the thread starts, so a close clicked in
            # between waits for the backup instead of racing it.
            first_backup_state["running"] = True
        threading.Thread(
            target=_run_first_backup, args=(win, api, folder, description, first_backup_state),
            name="first-automatic-backup", daemon=True,
        ).start()

    return _on_page_loaded


def _finish_pending_extension_restore(api, folder):
    """Replay extension restore bytes only after the live database is open."""
    pending = zip_restore_recovery.read_record(folder)
    if pending is None:
        # Launch recovery just read this record, so it is blocked, not gone.
        api._log("Restore extension data is pending; the restore record couldn't be read")
        return "extension_pending"
    restorer = auto_backup.restore_extension_data if auto_backup._extension_data_restorer else None
    return zip_restore_recovery.finish_extension_restore(folder, pending, restorer, api._log)


def run(description: AppDescription | None = None) -> None:
    """Start the logbook using the supplied application description."""
    # Stops Qt leaving an empty %LOCALAPPDATA%\<exe name>\cache\qtpipelinecache-*
    # folder the uninstaller never removes. Must run before the window is created.
    os.environ.setdefault("QT_DISABLE_SHADER_DISK_CACHE", "1")
    strip_remote_debugging(os.environ, sys.argv, getattr(sys, "frozen", False))
    description = description or DEFAULT_APP_DESCRIPTION
    install_storage(description.storage)
    config.APP_VERSION = description.version
    config.GITHUB_OWNER = description.update_owner
    config.GITHUB_REPO = description.update_repo
    settings_service.set_allowed_themes(description.themes)

    # Use the Windows certificate store for TLS instead of the bundled CA list,
    # so antivirus/network filters that inject their own root cert (common on
    # managed laptops) don't break the update check. Runs before the Api object
    # exists, so there's no logger yet to record a fallback; if truststore is
    # missing or fails, urllib silently keeps using its default bundled CA list.
    try:
        import truststore
        truststore.inject_into_ssl()
    except Exception:  # noqa: BLE001, S110 - preserve the existing TLS fallback.
        pass

    if not platform_win._acquire_single_instance(description.single_instance_name):
        if platform_win._focus_existing_window(description.product_name):
            sys.exit(0)
        platform_win._show_already_running_error(app_dir(), description.product_name)
        sys.exit(1)

    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(description.app_id)
        except Exception:  # noqa: BLE001, S110 - app identity is best effort.
            pass

    folder = app_dir()
    if not platform_win._writable_check(folder):
        platform_win._show_write_error(folder, description.product_name)
        sys.exit(1)
    if not platform_win._acquire_folder_lock(folder):
        platform_win._show_already_running_error(folder, description.product_name)
        sys.exit(1)

    api = description.api_class()
    api.set_app_description(description)
    api.prune_debug_logs()
    db_path = os.path.join(folder, config.DB_FILENAME)
    if os.path.exists(zip_restore_recovery.record_path(folder)) and os.path.exists(launch_restore._record_path(db_path)):
        zip_recovery = "stopped"
    else:
        try:
            zip_recovery = zip_restore_recovery.recover(folder, api._log)
        except Exception as error:
            api._log(f"ZIP restore recovery stopped unexpectedly ({describe_error(error)})")
            zip_recovery = "stopped"
    if zip_recovery == "stopped":
        platform_win._show_zip_restore_stopped_error(folder, description.product_name)
        sys.exit(1)
    if zip_recovery == "finished":
        api.add_launch_notice("The backup restore that was interrupted has finished.")
    elif zip_recovery == "undone":
        api.add_launch_notice("The backup restore that was interrupted was undone. Your logbook is as it was before.")
    elif zip_recovery == "cleanup_pending":
        api._log("ZIP restore recovery: live data is correct; leftover cleanup will retry next launch")
        api.add_launch_notice("Some leftover files from an interrupted backup restore couldn't be removed from the data folder yet. The app will try again next time it opens.")
    elif zip_recovery == "extension_pending":
        api._log("ZIP restore recovery: extension data will be replayed after the database opens")
    prepared = description.prepare_database(api, db_path, description.schema_version)
    if prepared.outcome != "ready":
        if prepared.message is not None:
            platform_win._show_database_message_error(prepared.message, description.product_name)
        elif prepared.outcome == "unavailable":
            platform_win._show_database_unavailable_error(db_path, description.product_name)
        elif prepared.outcome == "damaged":
            platform_win._show_database_damaged_error(db_path, description.product_name)
        elif prepared.outcome == "damaged_no_backup":
            platform_win._show_damaged_no_backup_error(db_path, os.path.join(folder, config.BACKUPS_DIRNAME), description.product_name)
        elif prepared.outcome == "restore_failed":
            platform_win._show_restore_failed_error(db_path, description.product_name)
        elif prepared.outcome == "restore_stopped":
            platform_win._show_restore_stopped_error(folder, description.product_name)
        elif prepared.outcome == "encrypted":
            platform_win._show_encrypted_database_error(description.product_name)
        elif prepared.outcome == "pro_stamped":
            platform_win._show_newer_schema_error(description.product_name, True)
        elif prepared.outcome == "newer":
            platform_win._show_newer_schema_error(description.product_name, False)
        elif prepared.outcome == "upgrade_blocked":
            failure_kind, detail = getattr(api, "_launch_backup_failure", None) or ("", "")
            platform_win._show_upgrade_blocked_error(
                os.path.join(folder, config.BACKUPS_DIRNAME), description.product_name,
                failure_kind=failure_kind, detail=detail,
            )
        else:
            platform_win._show_database_unavailable_error(db_path, description.product_name)
        sys.exit(1)

    api.set_conn(prepared.conn)
    if zip_recovery == "extension_pending":
        completion = _finish_pending_extension_restore(api, folder)
        if completion == "extension_pending":
            api.add_launch_notice("Your logbook was restored, but the extension's details will be retried next time it opens.")
    if prepared.restore_notice is not None:
        platform_win._show_restore_complete_info(prepared.restore_notice, description.product_name)
        launch_restore.clear_record(api, db_path)
    for notice in prepared.notices:
        api.add_launch_notice(notice)
    win = webview.create_window(
        description.product_name,
        url=resource_path("simple_firearm_logbook-UI.html"),
        js_api=api,
        width=1280,
        height=820,
        min_size=(1000, 680),
        background_color="#0a0e14",
    )
    api.set_window(win)
    win.events.shown += lambda: platform_win._restore_geometry(win, api._log)
    first_backup_state = {"running": False, "close_requested": False, "copied": 0, "total": 0}
    win.events.loaded += _make_page_loaded_handler(win, api, folder, description, prepared, first_backup_state)
    win.events.closing += _make_close_handler(win, api, folder, description, first_backup_state)
    try:
        webview.start(gui="qt", icon=resource_path("simple_firearm_logbook.png"))
    except TypeError:
        webview.start(gui="qt")
    api.close_restore()
    api.close_conn()
