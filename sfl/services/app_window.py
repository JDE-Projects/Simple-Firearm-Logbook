"""Application-window actions that must follow pywebview's close path."""
from sfl.debug_log import describe_error


def request_close(window, log):
    """Ask pywebview to close through its normal window-destroy path."""
    if window is None:
        log("exit_app failed: no application window")
        return {"ok": False, "error": "The application window is not available."}
    try:
        window.destroy()
    except Exception as error:
        log(f"exit_app failed ({describe_error(error)})")
        return {"ok": False, "error": "Couldn't close the application."}
    return {"ok": True}
