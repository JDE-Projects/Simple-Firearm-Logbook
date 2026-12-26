"""Filesystem path helpers: where the app and its resources live, and safe
resolution of the relative filenames stored in the database for photos and
attachments (guards against path traversal)."""
import os
import sys

from sfl.config import ATTACHMENT_LABEL_MAX, ATTACHMENTS_DIRNAME, PHOTOS_DIRNAME

STORED_FILE_ERROR = "That file belongs to the app. Choose a different folder or file name."

_INVALID_FILENAME_CHARS = '<>:"/\\|?*'


def resource_path(rel: str) -> str:
    """Path to a package resource, working both from source and PyInstaller."""
    if getattr(sys, "frozen", False):
        return os.path.join(sys._MEIPASS, "resources", rel)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "resources", rel)


def app_dir() -> str:
    """Folder the app lives in: next to the .exe when frozen, else the script."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(sys.argv[0]))


def downloads_dir() -> str:
    """Return the user's Downloads folder when it is available."""
    try:
        from PySide6.QtCore import QStandardPaths

        directory = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        if directory and os.path.isdir(directory):
            return directory
    except Exception:
        pass
    directory = os.path.expanduser("~/Downloads")
    return directory if os.path.isdir(directory) else ""


def sanitize_filename(name: str) -> str:
    """Strip characters that Windows doesn't allow in file names."""
    cleaned = "".join(c for c in name if c not in _INVALID_FILENAME_CHARS)
    return cleaned.strip()


def _sanitize_attachment_label(raw: str) -> str:
    """Sanitize and cap a document's display label. Shared by the import
    default (built from the original filename) and rename_attachment."""
    return sanitize_filename(raw or "")[:ATTACHMENT_LABEL_MAX]


def _safe_resolve_path(base_dir: str, relative: str):
    """Resolve relative under base_dir to a full real path, refusing anything
    that would resolve outside base_dir (path traversal). Returns None on any
    failure or escape."""
    try:
        base = os.path.realpath(base_dir)
        full = os.path.realpath(os.path.join(base_dir, relative))
        if full != base and not full.startswith(base + os.sep):
            return None
        return full
    except Exception:
        return None


def _safe_photo_path(filename: str):
    """Resolve a photo's stored relative filename to a full path, refusing
    anything that would resolve outside the app folder (path traversal)."""
    return _safe_resolve_path(app_dir(), filename)


def _safe_attachment_path(filename: str):
    """Resolve a document's stored relative filename to a full path, refusing
    anything that would resolve outside the app folder (path traversal).
    Mirrors _safe_photo_path."""
    return _safe_resolve_path(app_dir(), filename)


def is_stored_file(path: str) -> bool:
    """True when path is an existing file anywhere inside the app's own photos
    or attachments folder, however the path to it is written."""
    if not os.path.isfile(path):
        return False
    folders = [os.path.join(app_dir(), name) for name in (PHOTOS_DIRNAME, ATTACHMENTS_DIRNAME)]
    folders = [folder for folder in folders if os.path.isdir(folder)]
    parent = os.path.dirname(os.path.realpath(path))
    while True:
        if any(os.path.samefile(parent, folder) for folder in folders):
            return True
        above = os.path.dirname(parent)
        if above == parent:
            return False
        parent = above


def _pref_path() -> str:
    return os.path.join(app_dir(), "simple_firearm_logbook.pref")
