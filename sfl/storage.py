"""Replaceable persistence operations for an embedding app."""
import contextlib
import io
import os
import shutil
import sqlite3
import tempfile

from sfl.file_moves import replace_with_retry


def _fsync_file(path) -> None:
    with open(path, "rb+") as file:
        os.fsync(file.fileno())


class Storage:
    """Plain-file storage used when an embedding app does not supply its own."""

    def commit(self, conn) -> None:
        """Make pending database changes durable, or raise with conn at its last durable state."""
        conn.commit()

    def connect_file(self, path):
        """Open a database file that is not the live application connection."""
        return sqlite3.connect(path)

    def snapshot_db_bytes(self, conn) -> bytes:
        """Return complete, consistent bytes for the live database's current state."""
        fd, path = tempfile.mkstemp(suffix=".db", dir=tempfile.gettempdir())
        os.close(fd)
        try:
            target = sqlite3.connect(path)
            try:
                conn.backup(target)
            finally:
                target.close()
            with open(path, "rb") as file:
                return file.read()
        finally:
            if os.path.exists(path):
                os.remove(path)

    def read_bytes(self, full_path) -> bytes:
        """Return the plain bytes stored at full_path."""
        with open(full_path, "rb") as file:
            return file.read()

    def write_bytes(self, full_path, data: bytes) -> None:
        """Atomically replace full_path with data using a temporary file beside it."""
        folder = os.path.dirname(full_path) or "."
        fd, temporary_path = tempfile.mkstemp(dir=folder)
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(data)
            replace_with_retry(temporary_path, full_path)
        except Exception:
            if os.path.exists(temporary_path):
                os.remove(temporary_path)
            raise

    def remove(self, full_path) -> None:
        """Remove the stored file at full_path."""
        os.remove(full_path)

    def import_file(self, src_path, target_full_path) -> int:
        """Copy outside plain content into storage and return the stored byte count."""
        shutil.copy2(src_path, target_full_path)
        return os.path.getsize(target_full_path)

    def export_file(self, full_path, dest_path) -> None:
        """Copy stored plain content to a user-chosen destination, dated now
        so it sorts as a new file in the user's folder."""
        shutil.copy2(full_path, dest_path)
        os.utime(dest_path)

    def open_external(self, full_path) -> None:
        """Open stored content in the Windows default viewer."""
        os.startfile(full_path)

    def open_backup_writer(self, dest_path):
        """Return a writable binary stream for a backup archive."""
        return open(dest_path, "wb")

    def open_backup_reader(self, path):
        """Return a readable, seekable binary stream for a backup archive."""
        return open(path, "rb")

    def open_stored_reader(self, full_path):
        """Return a readable stream for stored content.

        Embedding storage implementations that transform complete files keep
        their existing read_bytes behavior through this fallback.
        """
        return io.BytesIO(self.read_bytes(full_path))

    @contextlib.contextmanager
    def stored_writer(self, full_path):
        """Yield a writable stream whose content replaces full_path only when
        the with block ends without an error. This fallback collects the
        content in memory and hands it to write_bytes, so an embedding
        storage that transforms complete files keeps that behavior."""
        buffer = io.BytesIO()
        yield buffer
        self.write_bytes(full_path, buffer.getvalue())

    @contextlib.contextmanager
    def db_snapshot_reader(self, conn):
        """Yield a readable, consistent snapshot of the live database. This
        fallback holds snapshot_db_bytes in memory and never writes it to a
        file, so an embedding storage's plain database bytes stay off disk."""
        yield io.BytesIO(self.snapshot_db_bytes(conn))

    def write_records_backup(self, conn, dest_path) -> None:
        """Write a durable, consistent records copy for an automatic backup."""
        target = sqlite3.connect(dest_path)
        try:
            conn.backup(target)
        finally:
            target.close()
        _fsync_file(dest_path)

    def backup_key_marker(self) -> str:
        """Return the marker needed to open backups written with the current key."""
        return ""

    def write_backup_details(self, path, data: bytes) -> None:
        """Write the key-protected automatic-backup details."""
        self.write_bytes(path, data)

    def read_backup_details(self, path, key_marker) -> bytes:
        """Read automatic-backup details or raise when the key does not match."""
        if key_marker != self.backup_key_marker():
            raise ValueError("backup key does not match")
        return self.read_bytes(path)

    @contextlib.contextmanager
    def open_records_backup(self, path, key_marker=None):
        """Open a records backup read-only for validation or restoration."""
        from sfl.services.launch_backup import database_uri

        conn = sqlite3.connect(database_uri(path, "ro"), uri=True, timeout=5.0)
        try:
            yield conn
        finally:
            conn.close()

    def restore_records_backup(self, src_path, dest_path, key_marker) -> None:
        """Write a records backup as the live-format database at dest_path."""
        shutil.copyfile(src_path, dest_path)
        _fsync_file(dest_path)

    def restore_stored_file(self, src_path, dest_path, key_marker) -> None:
        """Write a backed-up stored file in its live format at dest_path."""
        shutil.copyfile(src_path, dest_path)
        _fsync_file(dest_path)


class PlainFileStorage(Storage):
    """Plain-file storage, the default when an embedding app does not supply
    its own: stored files and database snapshots are copied in pieces."""

    def open_stored_reader(self, full_path):
        """Return the stored file opened for reading."""
        return open(full_path, "rb")

    @contextlib.contextmanager
    def stored_writer(self, full_path):
        """Write to a temporary file beside full_path and move it into place
        only when the with block ends without an error; on any failure the
        temporary file is removed and full_path is left untouched."""
        folder = os.path.dirname(full_path) or "."
        fd, temporary_path = tempfile.mkstemp(dir=folder)
        try:
            with os.fdopen(fd, "wb") as file:
                yield file
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary_path, full_path)
        except BaseException:
            if os.path.exists(temporary_path):
                os.remove(temporary_path)
            raise

    @contextlib.contextmanager
    def db_snapshot_reader(self, conn):
        """Yield a SQLite backup copy of conn from a temporary file, removed
        when the with block ends."""
        fd, path = tempfile.mkstemp(suffix=".db", dir=tempfile.gettempdir())
        os.close(fd)
        try:
            target = sqlite3.connect(path)
            try:
                conn.backup(target)
            finally:
                target.close()
            with open(path, "rb") as file:
                yield file
        finally:
            if os.path.exists(path):
                os.remove(path)


_installed = None


def install(storage) -> None:
    """Install the storage object used by the core."""
    global _installed
    _installed = storage


def current():
    """Return the installed storage object, or the default plain-file storage."""
    global _installed
    if _installed is None:
        _installed = PlainFileStorage()
    return _installed
