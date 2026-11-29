"""Open the README shipped beside the application."""
import os

from sfl.debug_log import describe_error
from sfl.paths import app_dir


def open_readme(log):
    """Open the shipped README with the Windows default app."""
    path = os.path.join(app_dir(), "README.txt")
    if not os.path.isfile(path):
        log("View README: README.txt not found in the app folder")
        return {"ok": False, "error": "The README file isn't in the app folder."}
    try:
        os.startfile(path)
    except OSError as error:
        log(f"View README failed ({describe_error(error)})")
        return {"ok": False, "error": "Couldn't open the README file."}
    log("View README opened")
    return {"ok": True}
