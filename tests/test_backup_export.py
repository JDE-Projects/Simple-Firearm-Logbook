"""
Tests for sfl.services.backup._write_backup_zip.

Backup is a complete, restorable archive: a safe SQLite-backup-API copy of
the database plus every photo and document file it references, with a
manifest.json inventory. Covers the clean case (everything present, sizes
and hashes correct, db copy openable), the missing-file case (recorded in
the manifest, zip still produced), and the manifest's format/schema version
fields.

Also covers the extension step after each save dialog (full backup, single
firearm HTML export, single firearm export zip, collection export): the dialog
cannot enforce a file type, so a chosen name without the expected extension
gets it added, and a name that already ends in it is left alone. The
single firearm zip's save dialog suggests an export name, not a backup one.
A failed backup or export leaves the file it would have replaced untouched.
"""

import hashlib
import io
import json
import os
import sqlite3
import zipfile

import pytest

import simple_firearm_logbook as app
from sfl import paths, storage
from sfl.services import backup, export
from sfl.services.backup import _write_backup_zip


def _make_file(path, content=b"hello world"):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    with open(path, "wb") as f:
        f.write(content)
    return str(path)


def _insert_firearm(conn, log_number, make, model):
    conn.execute(
        "INSERT INTO firearms (log_number, make, model, created_at, updated_at) "
        "VALUES (?, ?, ?, datetime('now'), datetime('now'))",
        (log_number, make, model),
    )
    return conn.execute("SELECT id FROM firearms WHERE log_number=?", (log_number,)).fetchone()["id"]


def _insert_photo(conn, firearm_id, filename, seq=1, is_primary=1):
    conn.execute(
        "INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, ?, ?, ?)",
        (firearm_id, filename, seq, is_primary),
    )


def _insert_attachment(conn, firearm_id, filename, label, seq=1, size_bytes=0):
    conn.execute(
        "INSERT INTO attachments (firearm_id, filename, label, seq, size_bytes) VALUES (?, ?, ?, ?, ?)",
        (firearm_id, filename, label, seq, size_bytes),
    )


def _setup(tmp_path, monkeypatch):
    """Real db via open_db, app_dir routed into tmp_path, two firearms with
    a photo and an attachment created on disk at their stored paths."""
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    conn = app.open_db(str(tmp_path / "test.db"))

    fid1 = _insert_firearm(conn, "00001", "Glock", "19")
    fid2 = _insert_firearm(conn, "00002", "Sig", "P320")

    photo_filename = "photos/00001_1.jpg"
    _insert_photo(conn, fid1, photo_filename)
    photo_bytes = b"photo-bytes"
    _make_file(tmp_path / photo_filename, photo_bytes)

    doc_filename = "attachments/00002_1.pdf"
    _insert_attachment(conn, fid2, doc_filename, "receipt.pdf", size_bytes=len(b"doc-bytes"))
    doc_bytes = b"doc-bytes"
    _make_file(tmp_path / doc_filename, doc_bytes)

    conn.commit()
    return conn, photo_filename, doc_filename


def _log_collector():
    messages = []
    return messages, messages.append


def test_clean_backup_contains_manifest_db_and_files(tmp_path, monkeypatch):
    conn, photo_filename, doc_filename = _setup(tmp_path, monkeypatch)
    try:
        dest = tmp_path / "out" / "backup.zip"
        os.makedirs(dest.parent, exist_ok=True)
        _, log = _log_collector()

        result = _write_backup_zip(conn, str(dest), log)
        assert result["ok"], result
        assert result["missing"] == []
        assert result["counts"] == {"firearms": 2, "photos": 1, "attachments": 1}

        with zipfile.ZipFile(str(dest)) as zf:
            names = set(zf.namelist())
            assert "manifest.json" in names
            assert "simple_firearm_logbook.db" in names
            assert photo_filename in names
            assert doc_filename in names

            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            assert manifest["counts"] == {"firearms": 2, "photos": 1, "attachments": 1}
            assert manifest["missing"] == []

            inv_by_path = {e["path"]: e for e in manifest["inventory"]}
            db_bytes = zf.read("simple_firearm_logbook.db")
            assert inv_by_path["simple_firearm_logbook.db"]["size"] == len(db_bytes)
            assert inv_by_path["simple_firearm_logbook.db"]["sha256"] == hashlib.sha256(db_bytes).hexdigest()

            photo_bytes = zf.read(photo_filename)
            assert inv_by_path[photo_filename]["size"] == len(photo_bytes)
            assert inv_by_path[photo_filename]["sha256"] == hashlib.sha256(photo_bytes).hexdigest()

            # The db copy in the zip opens cleanly and has the same firearm rows.
            tmp_db = tmp_path / "restored.db"
            with open(tmp_db, "wb") as fh:
                fh.write(db_bytes)
            restored = sqlite3.connect(str(tmp_db))
            try:
                rows = restored.execute("SELECT make, model FROM firearms ORDER BY id").fetchall()
                assert rows == [("Glock", "19"), ("Sig", "P320")]
            finally:
                restored.close()
    finally:
        conn.close()


def test_missing_file_is_recorded_and_backup_still_produced(tmp_path, monkeypatch):
    conn, photo_filename, doc_filename = _setup(tmp_path, monkeypatch)
    try:
        os.remove(tmp_path / photo_filename)

        dest = tmp_path / "out" / "backup.zip"
        os.makedirs(dest.parent, exist_ok=True)
        messages, log = _log_collector()

        result = _write_backup_zip(conn, str(dest), log)
        assert result["ok"], result
        assert result["missing"] == [photo_filename]
        assert "Backup: referenced file missing on disk" in messages

        with zipfile.ZipFile(str(dest)) as zf:
            names = set(zf.namelist())
            assert photo_filename not in names
            assert doc_filename in names
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            assert manifest["missing"] == [photo_filename]
    finally:
        conn.close()


def test_manifest_format_and_schema_version(tmp_path, monkeypatch):
    conn, photo_filename, doc_filename = _setup(tmp_path, monkeypatch)
    try:
        dest = tmp_path / "out" / "backup.zip"
        os.makedirs(dest.parent, exist_ok=True)
        _, log = _log_collector()

        result = _write_backup_zip(conn, str(dest), log)
        assert result["ok"], result

        with zipfile.ZipFile(str(dest)) as zf:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["format_version"] == 1
        assert manifest["schema_version"] == conn.execute("PRAGMA user_version").fetchone()[0]
        assert manifest["app_version"] == app.APP_VERSION
    finally:
        conn.close()


def test_backup_streams_files_without_whole_file_reads(tmp_path, monkeypatch):
    conn, _, doc_filename = _setup(tmp_path, monkeypatch)
    document = b"a" * (3 * 1024 * 1024 + 7)
    (tmp_path / doc_filename).write_bytes(document)
    monkeypatch.setattr(storage.Storage, "read_bytes", lambda *args: (_ for _ in ()).throw(AssertionError()))
    monkeypatch.setattr(storage.Storage, "snapshot_db_bytes", lambda *args: (_ for _ in ()).throw(AssertionError()))
    try:
        archive = tmp_path / "backup.zip"
        result = _write_backup_zip(conn, str(archive), lambda _: None)
        assert result["ok"], result
        with zipfile.ZipFile(archive) as zipped:
            assert zipped.read(doc_filename) == document
            inventory = json.loads(zipped.read("manifest.json"))["inventory"]
        entry = next(item for item in inventory if item["path"] == doc_filename)
        assert entry == {"path": doc_filename, "size": len(document), "sha256": hashlib.sha256(document).hexdigest()}
    finally:
        conn.close()


def test_failed_mid_write_keeps_previous_backup(tmp_path, monkeypatch):
    conn, _, _ = _setup(tmp_path, monkeypatch)
    try:
        dest = tmp_path / "out" / "backup.zip"
        os.makedirs(dest.parent, exist_ok=True)
        dest.write_bytes(b"previous backup")

        def failing_reader(full_path):
            raise OSError("forced read failure")

        monkeypatch.setattr(storage.current(), "open_stored_reader", failing_reader)
        messages, log = _log_collector()

        result = _write_backup_zip(conn, str(dest), log)

        assert result == {"ok": False, "error": "Couldn't create the backup."}
        assert dest.read_bytes() == b"previous backup"
        assert sorted(os.listdir(dest.parent)) == ["backup.zip"]
        assert any("_write_backup_zip failed" in m for m in messages)
        assert not any(m.startswith("Backup created") for m in messages)
    finally:
        conn.close()


def test_failed_writer_close_keeps_previous_backup(tmp_path, monkeypatch):
    conn, _, _ = _setup(tmp_path, monkeypatch)
    try:
        dest = tmp_path / "out" / "backup.zip"
        os.makedirs(dest.parent, exist_ok=True)
        dest.write_bytes(b"previous backup")

        class FailingClose(io.BytesIO):
            failed = False

            def close(self):
                if not self.failed:
                    self.failed = True
                    raise OSError("forced close failure")
                super().close()

        monkeypatch.setattr(storage.current(), "open_backup_writer", lambda path: FailingClose())

        result = _write_backup_zip(conn, str(dest), lambda _: None)

        assert result["ok"] is False
        assert dest.read_bytes() == b"previous backup"
        assert sorted(os.listdir(dest.parent)) == ["backup.zip"]
    finally:
        conn.close()


def test_failed_final_move_keeps_previous_backup(tmp_path, monkeypatch):
    conn, _, _ = _setup(tmp_path, monkeypatch)
    try:
        dest = tmp_path / "out" / "backup.zip"
        os.makedirs(dest.parent, exist_ok=True)
        dest.write_bytes(b"previous backup")

        def failing_replace(src, dst):
            raise PermissionError("forced move failure")

        monkeypatch.setattr(backup.os, "replace", failing_replace)

        result = _write_backup_zip(conn, str(dest), lambda _: None)

        assert result["ok"] is False
        assert dest.read_bytes() == b"previous backup"
        assert sorted(os.listdir(dest.parent)) == ["backup.zip"]
    finally:
        conn.close()


def test_failed_temporary_file_close_leaves_nothing_behind(tmp_path, monkeypatch):
    conn, _, _ = _setup(tmp_path, monkeypatch)
    try:
        dest = tmp_path / "out" / "backup.zip"
        os.makedirs(dest.parent, exist_ok=True)
        dest.write_bytes(b"previous backup")
        real_close = os.close

        def failing_close(fd):
            monkeypatch.setattr(backup.os, "close", real_close)
            real_close(fd)
            raise OSError("forced close failure")

        monkeypatch.setattr(backup.os, "close", failing_close)

        result = _write_backup_zip(conn, str(dest), lambda _: None)

        assert result["ok"] is False
        assert dest.read_bytes() == b"previous backup"
        assert sorted(os.listdir(dest.parent)) == ["backup.zip"]
    finally:
        conn.close()


def test_successful_backup_replaces_previous_file(tmp_path, monkeypatch):
    conn, _, _ = _setup(tmp_path, monkeypatch)
    try:
        dest = tmp_path / "out" / "backup.zip"
        os.makedirs(dest.parent, exist_ok=True)
        dest.write_bytes(b"previous backup")

        result = _write_backup_zip(conn, str(dest), lambda _: None)

        assert result["ok"], result
        with zipfile.ZipFile(dest) as zf:
            assert "manifest.json" in zf.namelist()
        assert sorted(os.listdir(dest.parent)) == ["backup.zip"]
    finally:
        conn.close()


def test_export_zips_stream_files_without_whole_file_reads(tmp_path, monkeypatch):
    conn, photo_filename, doc_filename = _setup(tmp_path, monkeypatch)
    document = b"b" * (3 * 1024 * 1024 + 7)
    conn.execute("DELETE FROM photos")
    conn.commit()
    (tmp_path / photo_filename).unlink()
    (tmp_path / doc_filename).write_bytes(document)
    monkeypatch.setattr(storage.Storage, "read_bytes", lambda *args: (_ for _ in ()).throw(AssertionError()))
    try:
        firearm_id = conn.execute("SELECT id FROM firearms WHERE log_number='00002'").fetchone()[0]
        full_path = tmp_path / "full.zip"
        single_path = tmp_path / "single.zip"
        assert export.export_full(conn, _DialogReturning(str(full_path)), lambda _: None)["ok"]
        assert export._export_single_backup_zip_internal(
            conn, _DialogReturning(str(single_path)), lambda _: None, firearm_id
        )["ok"]
        with zipfile.ZipFile(full_path) as zipped:
            assert zipped.read(doc_filename) == document
        with zipfile.ZipFile(single_path) as zipped:
            assert zipped.read("attachments/00002_1.pdf") == document
    finally:
        conn.close()


_SAVE_ACTIONS = [
    pytest.param(lambda conn, window, log, fid: backup.create_backup(conn, window, log), ".zip", id="full-backup"),
    pytest.param(export.export_single_html, ".html", id="single-html"),
    pytest.param(export.export_single_backup_zip, ".zip", id="single-zip"),
    pytest.param(lambda conn, window, log, fid: export.export_full(conn, window, log), ".zip", id="collection-export"),
]


class _DialogReturning:
    def __init__(self, path):
        self.path = path

    def create_file_dialog(self, *args, **kwargs):
        return self.path


@pytest.mark.parametrize("action, ext", _SAVE_ACTIONS)
def test_save_adds_missing_extension(tmp_path, monkeypatch, action, ext):
    conn, _, _ = _setup(tmp_path, monkeypatch)
    try:
        fid = conn.execute("SELECT id FROM firearms WHERE log_number='00001'").fetchone()["id"]
        typed = tmp_path / "out" / "mysave"
        os.makedirs(typed.parent)
        _, log = _log_collector()
        r = action(conn, _DialogReturning(str(typed)), log, fid)
        assert r["ok"], r
        assert r["path"] == str(typed) + ext
        assert os.path.isfile(str(typed) + ext)
        assert not typed.exists()
    finally:
        conn.close()


@pytest.mark.parametrize("action, ext", _SAVE_ACTIONS)
def test_save_keeps_existing_extension_in_any_case(tmp_path, monkeypatch, action, ext):
    conn, _, _ = _setup(tmp_path, monkeypatch)
    try:
        fid = conn.execute("SELECT id FROM firearms WHERE log_number='00001'").fetchone()["id"]
        typed = tmp_path / "out" / ("mysave" + ext.upper())
        os.makedirs(typed.parent)
        _, log = _log_collector()
        r = action(conn, _DialogReturning(str(typed)), log, fid)
        assert r["ok"], r
        assert r["path"] == str(typed)
        assert typed.is_file()
        assert sorted(os.listdir(typed.parent)) == [typed.name]
    finally:
        conn.close()


_EXPORT_ACTIONS = _SAVE_ACTIONS[1:]


def _export_over_previous(tmp_path, conn, action, ext, log):
    """Runs an export onto an existing file and returns (result, that file)."""
    fid = conn.execute("SELECT id FROM firearms WHERE log_number='00001'").fetchone()["id"]
    dest = tmp_path / "out" / ("export" + ext)
    os.makedirs(dest.parent)
    dest.write_bytes(b"previous export")
    return action(conn, _DialogReturning(str(dest)), log, fid), dest


@pytest.mark.parametrize("action, ext", _EXPORT_ACTIONS)
def test_failed_mid_write_keeps_previous_export(tmp_path, monkeypatch, action, ext):
    conn, _, _ = _setup(tmp_path, monkeypatch)
    reached = []

    def failing_html(out, *args):
        out.write("partial")
        reached.append("html")
        raise OSError("forced write failure")

    def failing_reader(full_path):
        reached.append("reader")
        raise OSError("forced read failure")

    if ext == ".html":
        monkeypatch.setattr(export, "_write_single_export_html", failing_html)
    else:
        monkeypatch.setattr(storage.current(), "open_stored_reader", failing_reader)
    try:
        messages, log = _log_collector()
        result, dest = _export_over_previous(tmp_path, conn, action, ext, log)

        assert reached
        assert result["ok"] is False
        assert dest.read_bytes() == b"previous export"
        assert os.listdir(dest.parent) == [dest.name]
        assert any("failed" in m for m in messages)
    finally:
        conn.close()


@pytest.mark.parametrize("action, ext", _EXPORT_ACTIONS)
def test_failed_final_move_keeps_previous_export(tmp_path, monkeypatch, action, ext):
    conn, _, _ = _setup(tmp_path, monkeypatch)

    def failing_replace(src, dst):
        raise PermissionError("forced move failure")

    monkeypatch.setattr(export.os, "replace", failing_replace)
    try:
        result, dest = _export_over_previous(tmp_path, conn, action, ext, lambda _: None)

        assert result["ok"] is False
        assert dest.read_bytes() == b"previous export"
        assert os.listdir(dest.parent) == [dest.name]
    finally:
        conn.close()


@pytest.mark.parametrize("action, ext", _EXPORT_ACTIONS)
def test_successful_export_replaces_previous_file(tmp_path, monkeypatch, action, ext):
    conn, _, _ = _setup(tmp_path, monkeypatch)
    try:
        result, dest = _export_over_previous(tmp_path, conn, action, ext, lambda _: None)

        assert result["ok"], result
        if ext == ".zip":
            with zipfile.ZipFile(dest) as zf:
                assert zf.testzip() is None
        else:
            assert dest.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")
        assert os.listdir(dest.parent) == [dest.name]
    finally:
        conn.close()


def test_single_zip_suggests_export_file_name(tmp_path, monkeypatch):
    conn, _, _ = _setup(tmp_path, monkeypatch)
    seen = {}

    class Dialog:
        def create_file_dialog(self, *args, **kwargs):
            seen.update(kwargs)
            return None

    try:
        fid = conn.execute("SELECT id FROM firearms WHERE log_number='00001'").fetchone()["id"]
        r = export._export_single_backup_zip_internal(conn, Dialog(), lambda _: None, fid)
        assert r == {"ok": True, "cancelled": True}
        assert seen["save_filename"] == "00001 Glock 19 export.zip"
    finally:
        conn.close()
