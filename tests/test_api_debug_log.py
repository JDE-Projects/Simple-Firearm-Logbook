import builtins
import json
import threading

from sfl import debug_log, paths
from sfl.api import Api
from sfl.services import auto_backup


class FakeWindow:
    def __init__(self):
        self.calls = []

    def evaluate_js(self, script):
        self.calls.append(script)


def wait_for_warnings(api):
    # Debug warnings are shown by a worker thread; wait until it is idle.
    api._debug_warning_queue.join()


def test_set_debug_creates_redacted_log(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    api = Api()

    assert api.set_debug(True) == {"ok": True}
    api._log(r"C:\Users\John\Documents\record.pdf")

    logs = list(tmp_path.glob("Debug_Log_*.txt"))
    assert len(logs) == 1
    contents = logs[0].read_text(encoding="utf-8")
    assert "Debug log started" in contents
    assert "John" not in contents
    assert r"C:\Users\<user>\Documents\record.pdf" in contents


def test_debug_warning_queues_then_flushes_and_uses_safe_javascript():
    api = Api()
    window = FakeWindow()
    api.set_window(window)
    message = 'A "quoted" warning\nwith a new line'

    api._on_debug_warning(message)
    assert window.calls == []

    api.flush_debug_warnings()
    wait_for_warnings(api)
    assert window.calls == [f"showDebugWarning({json.dumps(message)}, false);"]

    api._on_debug_warning("shown immediately")
    wait_for_warnings(api)
    assert window.calls[-1] == f"showDebugWarning({json.dumps('shown immediately')}, false);"


def test_launch_notices_queue_until_load_and_join_into_one_toast():
    api = Api()
    window = FakeWindow()
    api.set_window(window)

    api.add_launch_notice("first warning")
    api.add_launch_notice("second warning")
    assert window.calls == []

    api.flush_debug_warnings()

    assert window.calls == [f"showToast({json.dumps('first warning second warning')});"]


def test_debug_warning_while_logging_keeps_switch_on(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    api = Api()
    window = FakeWindow()
    api.set_window(window)
    api.flush_debug_warnings()
    assert api.set_debug(True) == {"ok": True}

    api._on_debug_warning("could not delete old log")
    wait_for_warnings(api)
    assert window.calls[-1].endswith(", true);")


def test_log_that_cannot_start_turns_switch_off(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    api = Api()
    window = FakeWindow()
    api.set_window(window)
    api.flush_debug_warnings()
    monkeypatch.setattr(api._debug_log, "_write_new_file", lambda path: None)

    result = api.set_debug(True)
    wait_for_warnings(api)

    assert result["ok"] is False
    assert api._debug_log.is_enabled() is False
    assert len(window.calls) == 1
    assert "could not create" in window.calls[0]
    assert window.calls[0].endswith(", false);")


def test_write_failure_turns_logging_off_and_warns(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    api = Api()
    window = FakeWindow()
    api.set_window(window)
    api.flush_debug_warnings()
    assert api.set_debug(True) == {"ok": True}

    real_open = builtins.open

    def fake_open(file, mode="r", *args, **kwargs):
        if "a" in mode:
            raise OSError("simulated disk failure")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(debug_log, "open", fake_open, raising=False)
    api._log("write failure")
    wait_for_warnings(api)
    assert api._debug_log.is_enabled() is False
    assert len(window.calls) == 1
    assert "Debug log: write failed" in window.calls[0]
    assert window.calls[0].endswith(", false);")


class BusyWindow:
    """A window whose thread is busy until released, as during a close."""

    def __init__(self):
        self.calls = []
        self.free = threading.Event()

    def evaluate_js(self, script):
        self.free.wait(timeout=10)
        self.calls.append(script)


def test_warning_during_backup_does_not_block_a_close():
    api = Api()
    window = BusyWindow()
    api.set_window(window)
    api.flush_debug_warnings()
    warned = threading.Event()

    def backup_that_warns():
        with auto_backup.BACKUP_LOCK:
            api._on_debug_warning("could not delete old log")
            warned.set()

    backup = threading.Thread(target=backup_that_warns, daemon=True)
    try:
        backup.start()
        assert warned.wait(timeout=5)
        # The window's thread, closing, needs the lock the backup held.
        got_lock = auto_backup.BACKUP_LOCK.acquire(timeout=5)
        assert got_lock
        auto_backup.BACKUP_LOCK.release()
    finally:
        window.free.set()
        backup.join(timeout=5)

    wait_for_warnings(api)
    assert window.calls == [f"showDebugWarning({json.dumps('could not delete old log')}, false);"]


def test_warnings_stay_in_order():
    api = Api()
    window = FakeWindow()
    api.set_window(window)
    api._on_debug_warning("first")
    api.flush_debug_warnings()
    api._on_debug_warning("second")
    api._on_debug_warning("third")
    wait_for_warnings(api)

    assert [json.loads(call.split("(", 1)[1].rsplit(",", 1)[0]) for call in window.calls] == [
        "first", "second", "third",
    ]


def test_internal_log_is_hidden_from_page(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    api = Api()
    assert api.set_debug(True) == {"ok": True}

    api._log("plain text")

    contents = next(tmp_path.glob("Debug_Log_*.txt")).read_text(encoding="utf-8")
    assert "plain text" in contents
    assert "_log" in Api.__dict__
    assert "log" not in Api.__dict__

