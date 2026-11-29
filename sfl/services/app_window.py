"""Application-window actions that must follow pywebview's close path."""
import threading

from sfl.debug_log import describe_error


def request_close(window, log, failure_log="exit_app failed"):
    """Close the window through pywebview's normal destroy path, once the
    calling bridge call has finished. failure_log starts the debug log line
    written when the window is missing or the destroy fails.

    pywebview runs each page call on its own thread and, after the call
    returns, hands the result back to the page and waits for the page to
    take it, with no time limit. Destroying the window while that hand-back
    is still pending can leave the waiting thread stuck forever, and Python
    will not exit while it is alive. So the destroy waits, on a background
    thread, until the calling thread has ended. When called from the main
    thread there is no hand-back to wait for, so the destroy runs at once.
    """
    if window is None:
        log(f"{failure_log}: no application window")
        return {"ok": False, "error": "The application window is not available."}
    caller = threading.current_thread()
    if caller is threading.main_thread():
        return _destroy(window, log, failure_log)

    def destroy_after_caller():
        caller.join()
        _destroy(window, log, failure_log)

    threading.Thread(target=destroy_after_caller, name="close-after-reply", daemon=True).start()
    return {"ok": True}


def _destroy(window, log, failure_log):
    """Destroy the window; a failure is logged, and the window stays open."""
    try:
        window.destroy()
    except Exception as error:
        log(f"{failure_log} ({describe_error(error)})")
        return {"ok": False, "error": "Couldn't close the application."}
    return {"ok": True}
