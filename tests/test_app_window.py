from sfl.api import Api
from sfl.services.app_window import request_close


class FakeWindow:
    def __init__(self):
        self.destroy_calls = 0

    def destroy(self):
        self.destroy_calls += 1


def test_request_close_destroys_window():
    window = FakeWindow()

    assert request_close(window, lambda _message: None) == {"ok": True}
    assert window.destroy_calls == 1


def test_request_close_without_window():
    messages = []

    result = request_close(None, messages.append)

    assert result["ok"] is False
    assert result["error"]
    assert len(messages) == 1


def test_request_close_destroy_raises():
    class BrokenWindow:
        def destroy(self):
            raise RuntimeError("private exception text")

    messages = []
    result = request_close(BrokenWindow(), messages.append)

    assert result == {"ok": False, "error": "Couldn't close the application."}
    assert len(messages) == 1


def test_api_exit_app_uses_set_window():
    window = FakeWindow()
    api = Api()
    api.set_window(window)

    assert api.exit_app() == {"ok": True}
    assert window.destroy_calls == 1
