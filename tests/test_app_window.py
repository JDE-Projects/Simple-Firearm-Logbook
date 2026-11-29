import threading

from sfl.api import Api
from sfl.services.app_window import request_close


class FakeWindow:
    def __init__(self):
        self.destroy_calls = 0
        self.destroyed = threading.Event()

    def destroy(self):
        self.destroy_calls += 1
        self.destroyed.set()


def run_as_bridge_call(func, after_return=None):
    """Run func on its own thread, the way pywebview runs a page call, and
    optionally keep that thread alive after func returns (the hand-back of
    the result to the page). Returns func's result once the thread ends."""
    result = {}

    def bridge():
        result["value"] = func()
        if after_return is not None:
            after_return()

    thread = threading.Thread(target=bridge)
    thread.start()
    thread.join(5)
    assert not thread.is_alive()
    return result["value"]


def test_request_close_from_main_thread_destroys_at_once():
    window = FakeWindow()

    assert request_close(window, lambda _message: None) == {"ok": True}
    assert window.destroy_calls == 1


def test_request_close_destroys_only_after_bridge_call_ends():
    window = FakeWindow()
    hand_back_seen = {}

    def hand_back():
        # The result is still being handed to the page: the window must
        # still be open.
        hand_back_seen["destroyed"] = window.destroyed.wait(0.3)

    result = run_as_bridge_call(lambda: request_close(window, lambda _message: None), hand_back)

    assert result == {"ok": True}
    assert hand_back_seen["destroyed"] is False
    assert window.destroyed.wait(5)
    assert window.destroy_calls == 1


def test_request_close_without_window():
    messages = []

    result = request_close(None, messages.append)

    assert result["ok"] is False
    assert result["error"]
    assert len(messages) == 1


def test_request_close_destroy_raises_from_main_thread():
    class BrokenWindow:
        def destroy(self):
            raise RuntimeError("private exception text")

    messages = []
    result = request_close(BrokenWindow(), messages.append)

    assert result == {"ok": False, "error": "Couldn't close the application."}
    assert len(messages) == 1
    assert "private exception text" not in messages[0]


def test_request_close_destroy_raises_after_bridge_call_is_logged():
    attempted = threading.Event()

    class BrokenWindow:
        def destroy(self):
            attempted.set()
            raise RuntimeError("private exception text")

    messages = []
    result = run_as_bridge_call(lambda: request_close(BrokenWindow(), messages.append))

    assert result == {"ok": True}
    assert attempted.wait(5)
    for _ in range(50):
        if messages:
            break
        threading.Event().wait(0.02)
    assert len(messages) == 1
    assert messages[0].startswith("exit_app failed")
    assert "private exception text" not in messages[0]


def test_api_exit_app_uses_set_window():
    window = FakeWindow()
    api = Api()
    api.set_window(window)

    assert run_as_bridge_call(api.exit_app) == {"ok": True}
    assert window.destroyed.wait(5)
    assert window.destroy_calls == 1
