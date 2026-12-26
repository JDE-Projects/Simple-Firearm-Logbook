"""Moving finished files into place when Windows briefly blocks the move."""
import os
import time


def replace_with_retry(src, dst, sleep=time.sleep):
    # Antivirus or an indexer can briefly hold a just-written file open on Windows.
    for delay in (0.1, 0.2, 0.3, 0.4, 0.5, 0.5):
        try:
            return os.replace(src, dst)
        except PermissionError as error:
            if getattr(error, "winerror", None) not in {5, 32, 33}:
                raise
            sleep(delay)
    return os.replace(src, dst)
