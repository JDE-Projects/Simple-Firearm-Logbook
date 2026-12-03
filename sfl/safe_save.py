"""Saving to a path the user chose without risking the file already there."""
import contextlib
import os
import tempfile

from sfl.debug_log import describe_error


@contextlib.contextmanager
def replace_when_complete(dest_path, log):
    """Yields the path of a temporary file in dest_path's folder, and moves it
    over dest_path only when the with block ends without an error. A failed
    save leaves any existing file at dest_path untouched."""
    folder = os.path.dirname(dest_path) or "."
    fd, temporary = tempfile.mkstemp(dir=folder, prefix=".SFL_Save_", suffix=".tmp")
    try:
        os.close(fd)
        yield temporary
        os.replace(temporary, dest_path)
        temporary = None
    finally:
        if temporary is not None:
            try:
                os.remove(temporary)
            except FileNotFoundError:
                pass
            except OSError as e:
                log(f"Temporary file not removed ({describe_error(e)})")
