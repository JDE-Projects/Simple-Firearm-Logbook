"""
Tests for sfl.services.restore: inspect_backup (unpack + validate a backup
zip) and restore_commit (the actual file swap). Backups used here are
produced by sfl.services.backup._write_backup_zip itself, so these tests
exercise the real round trip: write a backup, then read it back.

Covers a clean backup passing inspection, the two hard blocks (a manifest
format/schema version newer than this build understands, and a missing or
corrupt database), a soft warning for an altered photo (allowed, not
blocked), a full restore_commit round trip replacing one logbook with
another, and a rollback when the swap fails partway through.
"""

import contextlib
import json
import errno
import os
import sqlite3
import zipfile

import pytest

import sfl.services.restore as restore_mod
import simple_firearm_logbook as app
from sfl import config, db, paths, platform_win, storage
from sfl.api import EXTENSION_PENDING_WARNING
from sfl.services.backup import _write_backup_zip
from sfl.services import auto_backup, zip_restore_recovery
from sfl.services.restore import inspect_backup, restore_commit
from sfl.utils import sha256_hex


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


def _log_collector():
    messages = []
    return messages, messages.append


def _build_backup(tmp_path, monkeypatch, source_dir, dest_zip, log_numbers=(("00001", "Glock", "19"),)):
    """Builds a small logbook under source_dir and backs it up to dest_zip
    using the real _write_backup_zip. Returns (photo_filename, doc_filename)."""
    monkeypatch.setattr(paths, "app_dir", lambda: str(source_dir))
    conn = app.open_db(str(source_dir / config.DB_FILENAME))
    fid = None
    for log_number, make, model in log_numbers:
        fid = _insert_firearm(conn, log_number, make, model)
    photo_filename = f"{config.PHOTOS_DIRNAME}/00001_1.jpg"
    _insert_photo(conn, fid, photo_filename)
    _make_file(source_dir / photo_filename, b"photo-bytes")
    doc_filename = f"{config.ATTACHMENTS_DIRNAME}/00001_1.pdf"
    _insert_attachment(conn, fid, doc_filename, "receipt.pdf", size_bytes=9)
    _make_file(source_dir / doc_filename, b"doc-bytes")
    conn.commit()

    _, log = _log_collector()
    result = _write_backup_zip(conn, str(dest_zip), log)
    assert result["ok"], result
    conn.close()
    return photo_filename, doc_filename


def _load_manifest(zip_path):
    with zipfile.ZipFile(str(zip_path)) as zf:
        return json.loads(zf.read("manifest.json").decode("utf-8"))


def _rewrite_zip(zip_path, mutator):
    """Reads every entry out of zip_path, lets mutator(entries dict of
    name -> bytes) edit them in place, and rewrites the zip with the result."""
    with zipfile.ZipFile(str(zip_path)) as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    mutator(entries)
    with zipfile.ZipFile(str(zip_path), "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def test_clean_backup_inspects_ok_not_blocked(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    dest_zip = tmp_path / "backup.zip"
    source_dir.mkdir()
    _build_backup(tmp_path, monkeypatch, source_dir, dest_zip)

    staging = tmp_path / "staging"
    _, log = _log_collector()
    preview = inspect_backup(str(dest_zip), str(staging), log)

    assert preview["ok"], preview
    assert preview["blocked"] is False
    assert preview["integrity_ok"] is True
    assert preview["integrity_warnings"] == []
    assert preview["incomplete"] is False
    assert preview["counts"] == {"firearms": 1, "photos": 1, "attachments": 1}
    assert preview["app_version"] == app.APP_VERSION
    assert preview["created_at"]


def test_restore_pick_returns_file_name(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    backup = tmp_path / "my logbook.zip"
    _build_backup(tmp_path, monkeypatch, source_dir, backup)
    monkeypatch.setattr(paths, "app_dir", lambda: str(source_dir))

    class Window:
        def create_file_dialog(self, *_args, **_kwargs):
            return str(backup)

    result = restore_mod.restore_pick(Window(), lambda _: None)

    assert result["ok"] is True
    assert result["file_name"] == backup.name
    restore_mod._cleanup_path(result["staging"], lambda _: None)


def test_restore_pick_cancel_has_no_file_name():
    class Window:
        def create_file_dialog(self, *_args, **_kwargs):
            return None

    assert restore_mod.restore_pick(Window(), lambda _: None) == {"ok": True, "cancelled": True}


def test_restore_streams_without_whole_file_writes(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    dest_zip = tmp_path / "backup.zip"
    _, doc_filename = _build_backup(tmp_path, monkeypatch, source_dir, dest_zip)
    document = b"streamed" * (512 * 1024)
    conn = app.open_db(str(source_dir / config.DB_FILENAME))
    try:
        (source_dir / doc_filename).write_bytes(document)
        assert _write_backup_zip(conn, str(dest_zip), lambda _: None)["ok"]
    finally:
        conn.close()
    monkeypatch.setattr(storage.Storage, "write_bytes", lambda *args: (_ for _ in ()).throw(AssertionError()))
    staging = tmp_path / "staging"
    preview = inspect_backup(str(dest_zip), str(staging), lambda _: None)
    assert preview["ok"] and preview["integrity_ok"], preview
    assert (staging / doc_filename).read_bytes() == document


def test_restore_refuses_backup_larger_than_free_space(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    archive = tmp_path / "backup.zip"
    _build_backup(tmp_path, monkeypatch, source_dir, archive)
    monkeypatch.setattr(restore_mod.shutil, "disk_usage", lambda path: type("Usage", (), {"free": 1})())
    staging = tmp_path / "staging"
    preview = inspect_backup(str(archive), str(staging), lambda _: None)
    assert preview == {"ok": False, "error": restore_mod.DISK_SPACE_ERROR}
    assert not list(staging.iterdir())


def test_restore_refuses_too_many_members_before_reading_the_zip(tmp_path, monkeypatch):
    archive = tmp_path / "backup.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("one", b"1")
        zipped.writestr("two", b"2")
    monkeypatch.setattr(restore_mod, "MAX_BACKUP_MEMBERS", 1)
    monkeypatch.setattr(restore_mod.zipfile, "ZipFile", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError()))
    staging = tmp_path / "staging"
    preview = inspect_backup(str(archive), str(staging), lambda _: None)
    assert preview == {"ok": False, "error": "That backup file looks corrupted or unsafe."}
    assert not staging.exists()


def test_restore_refuses_oversized_manifest(tmp_path, monkeypatch):
    archive = tmp_path / "backup.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("manifest.json", b"{}")
    monkeypatch.setattr(restore_mod, "MAX_MANIFEST_BYTES", 1)
    staging = tmp_path / "staging"
    preview = inspect_backup(str(archive), str(staging), lambda _: None)
    assert preview == {"ok": False, "error": "That backup file looks corrupted or unsafe."}
    assert not staging.exists()


@pytest.mark.parametrize("member_name", [
    ".sfl_extension_data",
    ".SFL_EXTENSION_DATA",
    f"{config.PHOTOS_DIRNAME}/../.sfl_extension_data",
])
def test_restore_refuses_planted_extension_data_member(tmp_path, monkeypatch, member_name):
    source_dir = tmp_path / "source"
    dest_zip = tmp_path / "backup.zip"
    source_dir.mkdir()
    _build_backup(tmp_path, monkeypatch, source_dir, dest_zip)
    assert "extension_data" not in _load_manifest(dest_zip)
    _rewrite_zip(dest_zip, lambda entries: entries.__setitem__(member_name, b"planted"))

    staging = tmp_path / "staging"
    messages, log = _log_collector()
    preview = inspect_backup(str(dest_zip), str(staging), log)

    assert preview == {"ok": False, "error": "That backup file looks corrupted or unsafe."}
    assert not staging.exists()
    assert any("extension data file" in message for message in messages)


def test_restore_disk_full_during_extraction_reports_space(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    archive = tmp_path / "backup.zip"
    _build_backup(tmp_path, monkeypatch, source_dir, archive)

    class FullDiskStorage(storage.PlainFileStorage):
        def stored_writer(self, full_path):
            @contextlib.contextmanager
            def fail():
                raise OSError(errno.ENOSPC, "disk full")
                yield
            return fail()

    storage.install(FullDiskStorage())
    try:
        preview = inspect_backup(str(archive), str(tmp_path / "staging"), lambda _: None)
        assert preview == {"ok": False, "error": restore_mod.DISK_SPACE_ERROR}
    finally:
        storage.install(None)


def test_restore_tampered_document_still_flagged_with_streaming(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    archive = tmp_path / "backup.zip"
    _, doc_filename = _build_backup(tmp_path, monkeypatch, source_dir, archive)

    def tamper(entries):
        entries[doc_filename] = b"tampered-document"

    _rewrite_zip(archive, tamper)
    staging = tmp_path / "staging"
    preview = inspect_backup(str(archive), str(staging), lambda _: None)
    assert preview["ok"] and preview["integrity_warnings"], preview
    assert not (staging / doc_filename).exists()


def test_newer_schema_version_blocks(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    dest_zip = tmp_path / "backup.zip"
    source_dir.mkdir()
    _build_backup(tmp_path, monkeypatch, source_dir, dest_zip)

    def bump_schema(entries):
        manifest = json.loads(entries["manifest.json"].decode("utf-8"))
        manifest["schema_version"] = config.SCHEMA_VERSION + 1
        entries["manifest.json"] = json.dumps(manifest).encode("utf-8")

    _rewrite_zip(dest_zip, bump_schema)

    staging = tmp_path / "staging"
    _, log = _log_collector()
    preview = inspect_backup(str(dest_zip), str(staging), log)

    assert preview["ok"], preview
    assert preview["blocked"] is True
    assert preview["block_reason"]


@pytest.mark.parametrize("manifest_schema_version", [config.SCHEMA_VERSION, config.SCHEMA_VERSION + 1])
def test_pro_backup_newer_schema_has_pro_block_reason(tmp_path, monkeypatch, manifest_schema_version):
    source_dir = tmp_path / "source"
    dest_zip = tmp_path / "backup.zip"
    source_dir.mkdir()
    _build_backup(tmp_path, monkeypatch, source_dir, dest_zip)

    def stamp_pro(entries):
        db_path = tmp_path / "staged.db"
        db_path.write_bytes(entries[config.DB_FILENAME])
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA user_version = 2")
        conn.execute(f"PRAGMA application_id = {config.PRO_APPLICATION_ID}")
        conn.commit()
        conn.close()
        entries[config.DB_FILENAME] = db_path.read_bytes()
        manifest = json.loads(entries["manifest.json"].decode("utf-8"))
        manifest["schema_version"] = manifest_schema_version
        for item in manifest["inventory"]:
            if item["path"] == config.DB_FILENAME:
                item["size"] = len(entries[config.DB_FILENAME])
                item["sha256"] = sha256_hex(entries[config.DB_FILENAME])
        entries["manifest.json"] = json.dumps(manifest).encode("utf-8")

    _rewrite_zip(dest_zip, stamp_pro)

    _, log = _log_collector()
    preview = inspect_backup(str(dest_zip), str(tmp_path / "staging"), log)

    assert preview["blocked"] is True
    assert preview["block_reason"] == (
        "This backup was made by Simple Firearm Logbook Pro. Restore it in "
        "Simple Firearm Logbook Pro."
    )


def test_plain_newer_backup_keeps_existing_block_reason(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    dest_zip = tmp_path / "backup.zip"
    source_dir.mkdir()
    _build_backup(tmp_path, monkeypatch, source_dir, dest_zip)

    def bump_schema(entries):
        db_path = tmp_path / "staged.db"
        db_path.write_bytes(entries[config.DB_FILENAME])
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
        conn.close()
        entries[config.DB_FILENAME] = db_path.read_bytes()
        manifest = json.loads(entries["manifest.json"].decode("utf-8"))
        for item in manifest["inventory"]:
            if item["path"] == config.DB_FILENAME:
                item["size"] = len(entries[config.DB_FILENAME])
                item["sha256"] = sha256_hex(entries[config.DB_FILENAME])
        entries["manifest.json"] = json.dumps(manifest).encode("utf-8")

    _rewrite_zip(dest_zip, bump_schema)

    _, log = _log_collector()
    preview = inspect_backup(str(dest_zip), str(tmp_path / "staging"), log)

    assert preview["blocked"] is True
    assert preview["block_reason"] == (
        "This backup was made by a newer version of the app. Update the app to restore it."
    )


def test_schema_version_is_checked_against_the_supplied_version(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    dest_zip = tmp_path / "backup.zip"
    source_dir.mkdir()
    _build_backup(tmp_path, monkeypatch, source_dir, dest_zip)

    def bump_schema(entries):
        manifest = json.loads(entries["manifest.json"].decode("utf-8"))
        manifest["schema_version"] = 2
        entries["manifest.json"] = json.dumps(manifest).encode("utf-8")

    _rewrite_zip(dest_zip, bump_schema)
    _, log = _log_collector()
    blocked = inspect_backup(str(dest_zip), str(tmp_path / "blocked"), log, schema_version=1)
    accepted = inspect_backup(str(dest_zip), str(tmp_path / "accepted"), log, schema_version=2)
    assert blocked["blocked"] is True
    assert accepted["blocked"] is False


def _allow_before_restore_backup(api, monkeypatch):
    """Give api an open logbook and a Pre-restore backup that succeeds,
    for tests about later steps of restore_commit."""
    api.set_conn(sqlite3.connect(":memory:"))
    monkeypatch.setattr(auto_backup, "create_backup",
                        lambda *args, **kwargs: auto_backup.BackupResult(True, "saved", "ok", name="before"))
    monkeypatch.setattr(auto_backup, "check_backup_set", lambda *args: auto_backup.BackupResult(True, "saved", "ok"))


def test_api_uses_description_schema_version_and_opener(tmp_path, monkeypatch):
    api = app.Api()
    _allow_before_restore_backup(api, monkeypatch)
    calls = {}

    class Description:
        schema_version = 7

        @staticmethod
        def open_database(path, schema_version):
            calls["opened"] = (path, schema_version)
            return app.open_db(path, schema_version)

    api.set_app_description(Description())
    def fake_pick(window, log, schema_version):
        calls["picked"] = schema_version
        return {"ok": True}

    monkeypatch.setattr(restore_mod, "restore_pick", fake_pick)
    assert api.restore_pick()["ok"]
    assert calls["picked"] == 7
    api._restore_staging = str(tmp_path / "staging")
    monkeypatch.setattr(restore_mod, "restore_commit", lambda staging, log, protected_backups=(): {"ok": True})
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    assert api.restore_commit(extension_data={"ignored": True})["ok"]
    assert calls["opened"] == (os.path.join(str(tmp_path), config.DB_FILENAME), 7)
    api.close_conn()


def test_api_recovery_required_skips_reopen_and_survives_missing_or_broken_window(tmp_path, monkeypatch):
    api = app.Api()
    _allow_before_restore_backup(api, monkeypatch)
    api._restore_staging = str(tmp_path / ".sfl_zip_restore_stage-a1b2c3d4")
    api._window = None
    shown = []
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(restore_mod, "restore_commit", lambda staging, log, protected_backups=(): {"ok": False, "recovery_required": True})
    monkeypatch.setattr(platform_win, "_show_zip_restore_recovery_required_error", lambda *args: shown.append(args))
    monkeypatch.setattr(restore_mod, "discard_staging", lambda *args: None)
    assert api.restore_commit()["recovery_required"] is True
    assert shown == [(str(tmp_path), "Simple Firearm Logbook")]

    class BrokenWindow:
        def destroy(self):
            raise RuntimeError("closed already")

    api._restore_staging = str(tmp_path / ".sfl_zip_restore_stage-a1b2c3d4")
    api._window = BrokenWindow()
    messages = []
    api._log = messages.append
    assert api.restore_commit()["recovery_required"] is True
    assert any(message.startswith("restore_commit: couldn't close window after recovery-required result")
               and "closed already" not in message for message in messages)


def test_api_recovery_required_closes_window_only_after_the_page_call_ends(tmp_path, monkeypatch):
    import threading

    class FakeWindow:
        def __init__(self):
            self.destroyed = threading.Event()
            self.destroy_calls = 0

        def destroy(self):
            self.destroy_calls += 1
            self.destroyed.set()

    api = app.Api()
    _allow_before_restore_backup(api, monkeypatch)
    api._restore_staging = str(tmp_path / ".sfl_zip_restore_stage-a1b2c3d4")
    window = FakeWindow()
    api._window = window
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(restore_mod, "restore_commit", lambda staging, log, protected_backups=(): {"ok": False, "recovery_required": True})
    monkeypatch.setattr(platform_win, "_show_zip_restore_recovery_required_error", lambda *args: None)
    monkeypatch.setattr(restore_mod, "discard_staging", lambda *args: None)
    seen = {}

    def page_call():
        # pywebview runs each page call on its own thread, then hands the
        # result back to the page on that same thread. The window must stay
        # open until that hand-back is over.
        seen["result"] = api.restore_commit()
        seen["destroyed_during_hand_back"] = window.destroyed.wait(0.3)

    thread = threading.Thread(target=page_call)
    thread.start()
    thread.join(5)
    assert not thread.is_alive()
    assert seen["result"]["recovery_required"] is True
    assert seen["destroyed_during_hand_back"] is False
    assert window.destroyed.wait(5)
    assert window.destroy_calls == 1


def test_restore_commit_returns_success_when_swapped_cleanup_is_pending(tmp_path, monkeypatch):
    live = tmp_path / "live"
    live.mkdir()
    monkeypatch.setattr(paths, "app_dir", lambda: str(live))
    staging = live / ".sfl_zip_restore_stage-a1b2c3d4"
    staging.mkdir()
    _database = app.open_db
    old = _database(str(live / config.DB_FILENAME))
    _insert_firearm(old, "00001", "Old", "One")
    old.commit()
    old.close()
    new = _database(str(staging / config.DB_FILENAME))
    _insert_firearm(new, "00001", "New", "One")
    new.commit()
    new.close()
    monkeypatch.setattr(zip_restore_recovery, "complete_swapped", lambda *args: "cleanup_pending")
    result = restore_commit(str(staging), lambda _: None)
    assert result["ok"] is True
    assert result["counts"]["firearms"] == 1
    assert os.path.exists(zip_restore_recovery.record_path(str(live)))


def _crash_restore_tree(folder, monkeypatch, *, live_parts=("photos", "attachments"), staged_parts=("photos", "attachments"), journal=False):
    monkeypatch.setattr(paths, "app_dir", lambda: str(folder))
    staging = folder / ".sfl_zip_restore_stage-a1b2c3d4"
    staging.mkdir()
    for root, make in ((folder, "old"), (staging, "new")):
        conn = app.open_db(str(root / config.DB_FILENAME))
        _insert_firearm(conn, "00001", make, "model")
        conn.commit()
        conn.close()
    for name, filename, contents in (("photos", "photo.jpg", b"photo"), ("attachments", "doc.pdf", b"document")):
        dirname = config.PHOTOS_DIRNAME if name == "photos" else config.ATTACHMENTS_DIRNAME
        if name in live_parts:
            _make_file(folder / dirname / filename, b"old-" + contents)
        if name in staged_parts:
            _make_file(staging / dirname / filename, b"new-" + contents)
    if journal:
        (folder / (config.DB_FILENAME + "-journal")).write_bytes(b"old-journal")
    return staging


def _crash_restore_contents(folder):
    conn = sqlite3.connect(folder / config.DB_FILENAME)
    try:
        make = conn.execute("SELECT make FROM firearms").fetchone()[0]
    finally:
        conn.close()
    return (
        make,
        (folder / config.PHOTOS_DIRNAME / "photo.jpg").read_bytes(),
        (folder / config.ATTACHMENTS_DIRNAME / "doc.pdf").read_bytes(),
    )


@pytest.mark.parametrize("move_number", range(1, 7))
def test_commit_crash_after_each_move_leaves_old_or_new_set(tmp_path, monkeypatch, move_number):
    staging = _crash_restore_tree(tmp_path, monkeypatch)
    original_replace = os.replace
    moves = 0

    def crash_after_move(source, destination, *args, **kwargs):
        nonlocal moves
        result = original_replace(source, destination, *args, **kwargs)
        if os.path.basename(str(source)) in {config.DB_FILENAME, config.PHOTOS_DIRNAME, config.ATTACHMENTS_DIRNAME}:
            moves += 1
            if moves == move_number:
                raise KeyboardInterrupt
        return result

    monkeypatch.setattr(restore_mod.os, "replace", crash_after_move)
    with pytest.raises(KeyboardInterrupt):
        restore_commit(str(staging), lambda _: None)
    monkeypatch.setattr(restore_mod.os, "replace", original_replace)

    assert zip_restore_recovery.recover(str(tmp_path), lambda _: None) == "undone"
    assert _crash_restore_contents(tmp_path) == ("old", b"old-photo", b"old-document")
    assert not staging.exists()
    assert not list(tmp_path.glob(".sfl_zip_restore_aside-*"))
    assert not os.path.exists(zip_restore_recovery.record_path(str(tmp_path)))


def test_commit_crash_after_swapped_record_leaves_new_set(tmp_path, monkeypatch):
    staging = _crash_restore_tree(tmp_path, monkeypatch)
    original_write_record = zip_restore_recovery.write_record

    def crash_after_swapped(folder, record):
        original_write_record(folder, record)
        if record["stage"] == "swapped":
            raise KeyboardInterrupt

    monkeypatch.setattr(zip_restore_recovery, "write_record", crash_after_swapped)
    with pytest.raises(KeyboardInterrupt):
        restore_commit(str(staging), lambda _: None)
    monkeypatch.setattr(zip_restore_recovery, "write_record", original_write_record)

    assert zip_restore_recovery.recover(str(tmp_path), lambda _: None) == "finished"
    assert _crash_restore_contents(tmp_path) == ("new", b"new-photo", b"new-document")
    assert not staging.exists()
    assert not list(tmp_path.glob(".sfl_zip_restore_aside-*"))
    assert not os.path.exists(zip_restore_recovery.record_path(str(tmp_path)))


@pytest.mark.parametrize("after_write", [False, True])
def test_commit_crash_while_writing_prepared_record(tmp_path, monkeypatch, after_write):
    staging = _crash_restore_tree(tmp_path, monkeypatch)
    original_replace = os.replace
    record = zip_restore_recovery.record_path(str(tmp_path))

    def crash_writing_record(source, destination, *args, **kwargs):
        if str(destination) == record and not after_write:
            raise KeyboardInterrupt
        result = original_replace(source, destination, *args, **kwargs)
        if str(destination) == record and after_write:
            raise KeyboardInterrupt
        return result

    monkeypatch.setattr(restore_mod.os, "replace", crash_writing_record)
    with pytest.raises(KeyboardInterrupt):
        restore_commit(str(staging), lambda _: None)
    monkeypatch.setattr(restore_mod.os, "replace", original_replace)

    expected = "undone" if after_write else "none"
    assert zip_restore_recovery.recover(str(tmp_path), lambda _: None) == expected
    assert _crash_restore_contents(tmp_path) == ("old", b"old-photo", b"old-document")


def test_backup_adds_a_part_the_logbook_lacked(tmp_path, monkeypatch):
    staging = _crash_restore_tree(tmp_path, monkeypatch, live_parts=("photos",))
    original_replace = os.replace

    def crash_after_attachments_move(source, destination, *args, **kwargs):
        result = original_replace(source, destination, *args, **kwargs)
        if os.path.basename(str(source)) == config.ATTACHMENTS_DIRNAME and str(source).startswith(str(staging)):
            raise KeyboardInterrupt
        return result

    monkeypatch.setattr(restore_mod.os, "replace", crash_after_attachments_move)
    with pytest.raises(KeyboardInterrupt):
        restore_commit(str(staging), lambda _: None)
    monkeypatch.setattr(restore_mod.os, "replace", original_replace)

    original_delete = zip_restore_recovery._delete

    def check_rollback_before_staging_cleanup(path):
        if str(path) == str(staging) and (staging / config.ATTACHMENTS_DIRNAME).exists():
            assert zip_restore_recovery.read_record(str(tmp_path))["stage"] == "rolled_back"
        return original_delete(path)

    monkeypatch.setattr(zip_restore_recovery, "_delete", check_rollback_before_staging_cleanup)
    assert zip_restore_recovery.recover(str(tmp_path), lambda _: None) == "undone"
    assert not (tmp_path / config.ATTACHMENTS_DIRNAME).exists()
    assert not staging.exists()


def test_backup_lacks_a_part_the_logbook_had(tmp_path, monkeypatch):
    complete = tmp_path / "complete"
    complete.mkdir()
    staging = _crash_restore_tree(complete, monkeypatch, staged_parts=("attachments",))
    assert restore_commit(str(staging), lambda _: None)["ok"]
    assert not (complete / config.PHOTOS_DIRNAME).exists()

    interrupted = tmp_path / "interrupted"
    interrupted.mkdir()
    staging = _crash_restore_tree(interrupted, monkeypatch, staged_parts=("attachments",))
    original_replace = os.replace

    def crash_after_live_photos_aside(source, destination, *args, **kwargs):
        result = original_replace(source, destination, *args, **kwargs)
        if os.path.basename(str(source)) == config.PHOTOS_DIRNAME and "sfl_zip_restore_aside-" in str(destination):
            raise KeyboardInterrupt
        return result

    monkeypatch.setattr(restore_mod.os, "replace", crash_after_live_photos_aside)
    with pytest.raises(KeyboardInterrupt):
        restore_commit(str(staging), lambda _: None)
    monkeypatch.setattr(restore_mod.os, "replace", original_replace)
    assert zip_restore_recovery.recover(str(interrupted), lambda _: None) == "undone"
    assert (interrupted / config.PHOTOS_DIRNAME / "photo.jpg").read_bytes() == b"old-photo"


def test_leftover_journal_moves_with_the_database(tmp_path, monkeypatch):
    complete = tmp_path / "complete"
    complete.mkdir()
    staging = _crash_restore_tree(complete, monkeypatch, journal=True)
    assert restore_commit(str(staging), lambda _: None)["ok"]
    assert not (complete / (config.DB_FILENAME + "-journal")).exists()

    interrupted = tmp_path / "interrupted"
    interrupted.mkdir()
    staging = _crash_restore_tree(interrupted, monkeypatch, journal=True)
    original_replace = os.replace

    def crash_after_journal_aside(source, destination, *args, **kwargs):
        result = original_replace(source, destination, *args, **kwargs)
        if os.path.basename(str(source)) == config.DB_FILENAME + "-journal":
            raise KeyboardInterrupt
        return result

    monkeypatch.setattr(restore_mod.os, "replace", crash_after_journal_aside)
    with pytest.raises(KeyboardInterrupt):
        restore_commit(str(staging), lambda _: None)
    monkeypatch.setattr(restore_mod.os, "replace", original_replace)
    assert zip_restore_recovery.recover(str(interrupted), lambda _: None) == "undone"
    assert (interrupted / (config.DB_FILENAME + "-journal")).read_bytes() == b"old-journal"


def test_commit_undo_with_failed_cleanup_reports_unchanged(tmp_path, monkeypatch):
    staging = _crash_restore_tree(tmp_path, monkeypatch)
    original_replace = os.replace

    def fail_database_move_in(source, destination, *args, **kwargs):
        if str(source) == str(staging / config.DB_FILENAME):
            raise OSError("simulated move-in failure")
        return original_replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(restore_mod.os, "replace", fail_database_move_in)
    monkeypatch.setattr(zip_restore_recovery, "_delete", lambda path: False)
    result = restore_commit(str(staging), lambda _: None)
    monkeypatch.undo()

    assert result.get("recovery_required") is not True
    assert "not changed" in result["error"]
    assert _crash_restore_contents(tmp_path) == ("old", b"old-photo", b"old-document")
    assert zip_restore_recovery.read_record(str(tmp_path))["stage"] == "rolled_back"
    assert zip_restore_recovery.recover(str(tmp_path), lambda _: None) == "undone"
    assert not staging.exists()


def test_restore_commit_retries_a_held_live_database_move(tmp_path, monkeypatch):
    staging = _crash_restore_tree(tmp_path, monkeypatch)
    original_retry = zip_restore_recovery.replace_with_retry
    original_replace = zip_restore_recovery.os.replace
    attempts = 0

    def without_wait(src, dst):
        return original_retry(src, dst, sleep=lambda _: None)

    def held_once(src, dst):
        nonlocal attempts
        if str(src) == str(tmp_path / config.DB_FILENAME):
            attempts += 1
            if attempts == 1:
                raise PermissionError(13, "file is held open", None, 32)
        return original_replace(src, dst)

    monkeypatch.setattr(zip_restore_recovery, "replace_with_retry", without_wait)
    monkeypatch.setattr(zip_restore_recovery.os, "replace", held_once)

    result = restore_commit(str(staging), lambda _: None)

    assert result["ok"] is True
    assert attempts == 2
    assert _crash_restore_contents(tmp_path) == ("new", b"new-photo", b"new-document")


def test_restore_commit_rolls_back_when_a_move_remains_held(tmp_path, monkeypatch):
    staging = _crash_restore_tree(tmp_path, monkeypatch)
    original_retry = zip_restore_recovery.replace_with_retry
    original_replace = zip_restore_recovery.os.replace

    def without_wait(src, dst):
        return original_retry(src, dst, sleep=lambda _: None)

    def always_held(src, dst):
        if str(src) == str(staging / config.DB_FILENAME):
            raise PermissionError(13, "file is held open", None, 32)
        return original_replace(src, dst)

    monkeypatch.setattr(zip_restore_recovery, "replace_with_retry", without_wait)
    monkeypatch.setattr(zip_restore_recovery.os, "replace", always_held)

    result = restore_commit(str(staging), lambda _: None)

    assert result == {"ok": False, "error": "Couldn't restore the backup. Your logbook was not changed."}
    assert _crash_restore_contents(tmp_path) == ("old", b"old-photo", b"old-document")


def test_api_finally_keeps_a_recorded_staging_folder(tmp_path, monkeypatch):
    staging = tmp_path / ".sfl_zip_restore_stage-a1b2c3d4"
    staging.mkdir()
    aside = tmp_path / ".sfl_zip_restore_aside-a1b2c3d4"
    aside.mkdir()
    record = zip_restore_recovery.make_record(str(tmp_path), str(staging))
    zip_restore_recovery.write_record(str(tmp_path), record)
    api = app.Api()
    api._restore_staging = str(staging)
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    assert api.restore_commit() == {
        "ok": False,
        "error": "A previous restore is still finishing. Restart the app, then try again.",
    }
    assert staging.exists()

    preview = tmp_path / ".sfl_zip_restore_stage-b1c2d3e4"
    preview.mkdir()
    api._restore_staging = str(preview)
    assert api.restore_cancel() == {"ok": True}
    assert not preview.exists()


def test_newer_format_version_blocks(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    dest_zip = tmp_path / "backup.zip"
    source_dir.mkdir()
    _build_backup(tmp_path, monkeypatch, source_dir, dest_zip)

    def bump_format(entries):
        manifest = json.loads(entries["manifest.json"].decode("utf-8"))
        manifest["format_version"] = 2
        entries["manifest.json"] = json.dumps(manifest).encode("utf-8")

    _rewrite_zip(dest_zip, bump_format)

    staging = tmp_path / "staging"
    _, log = _log_collector()
    preview = inspect_backup(str(dest_zip), str(staging), log)

    assert preview["ok"], preview
    assert preview["blocked"] is True
    assert preview["block_reason"]


def test_missing_database_in_zip_hard_blocks(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    dest_zip = tmp_path / "backup.zip"
    source_dir.mkdir()
    _build_backup(tmp_path, monkeypatch, source_dir, dest_zip)

    def drop_db(entries):
        del entries[config.DB_FILENAME]

    _rewrite_zip(dest_zip, drop_db)

    staging = tmp_path / "staging"
    _, log = _log_collector()
    preview = inspect_backup(str(dest_zip), str(staging), log)

    assert preview["ok"], preview
    assert preview["blocked"] is True
    assert preview["integrity_ok"] is False


def test_database_absent_and_unlisted_hard_blocks(tmp_path, monkeypatch):
    # A tampered backup: the db is dropped from the zip AND from the manifest
    # inventory, so the inventory loop never flags it. The restore must still
    # refuse, and inspect_backup must not conjure an empty db by connecting.
    source_dir = tmp_path / "source"
    dest_zip = tmp_path / "backup.zip"
    source_dir.mkdir()
    _build_backup(tmp_path, monkeypatch, source_dir, dest_zip)

    def strip_db(entries):
        del entries[config.DB_FILENAME]
        manifest = json.loads(entries["manifest.json"].decode("utf-8"))
        manifest["inventory"] = [
            item for item in manifest["inventory"] if item["path"] != config.DB_FILENAME
        ]
        entries["manifest.json"] = json.dumps(manifest).encode("utf-8")

    _rewrite_zip(dest_zip, strip_db)

    staging = tmp_path / "staging"
    _, log = _log_collector()
    preview = inspect_backup(str(dest_zip), str(staging), log)

    assert preview["ok"], preview
    assert preview["blocked"] is True
    assert preview["integrity_ok"] is False
    assert not os.path.isfile(str(staging / config.DB_FILENAME))


def test_corrupt_database_with_matching_hash_hard_blocks(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    dest_zip = tmp_path / "backup.zip"
    source_dir.mkdir()
    _build_backup(tmp_path, monkeypatch, source_dir, dest_zip)

    import hashlib

    def corrupt_db(entries):
        garbage = b"not a real sqlite database"
        entries[config.DB_FILENAME] = garbage
        manifest = json.loads(entries["manifest.json"].decode("utf-8"))
        for item in manifest["inventory"]:
            if item["path"] == config.DB_FILENAME:
                item["size"] = len(garbage)
                item["sha256"] = hashlib.sha256(garbage).hexdigest()
        entries["manifest.json"] = json.dumps(manifest).encode("utf-8")

    _rewrite_zip(dest_zip, corrupt_db)

    staging = tmp_path / "staging"
    _, log = _log_collector()
    preview = inspect_backup(str(dest_zip), str(staging), log)

    assert preview["ok"], preview
    assert preview["blocked"] is True
    assert preview["integrity_ok"] is False


def test_altered_photo_is_soft_warning_not_blocked(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    dest_zip = tmp_path / "backup.zip"
    source_dir.mkdir()
    photo_filename, _ = _build_backup(tmp_path, monkeypatch, source_dir, dest_zip)

    def corrupt_photo(entries):
        entries[photo_filename] = b"different-bytes"

    _rewrite_zip(dest_zip, corrupt_photo)

    staging = tmp_path / "staging"
    _, log = _log_collector()
    preview = inspect_backup(str(dest_zip), str(staging), log)

    assert preview["ok"], preview
    assert preview["blocked"] is False
    assert preview["integrity_warnings"], preview


def test_restore_commit_round_trip_replaces_logbook(tmp_path, monkeypatch):
    # Backup logbook B under its own folder.
    source_dir = tmp_path / "source_b"
    source_dir.mkdir()
    dest_zip = tmp_path / "backup_b.zip"
    _build_backup(
        tmp_path, monkeypatch, source_dir, dest_zip,
        log_numbers=(("00001", "Sig", "P320"),),
    )

    # Live logbook A, a completely separate folder/dataset.
    live_dir = tmp_path / "live_a"
    live_dir.mkdir()
    monkeypatch.setattr(paths, "app_dir", lambda: str(live_dir))
    conn_a = app.open_db(str(live_dir / config.DB_FILENAME))
    _insert_firearm(conn_a, "00001", "Ruger", "10/22")
    conn_a.commit()
    conn_a.close()

    staging = live_dir / ".sfl_zip_restore_stage-a1b2c3d4"
    _, log = _log_collector()
    preview = inspect_backup(str(dest_zip), str(staging), log)
    assert preview["ok"] and not preview["blocked"], preview

    result = restore_commit(str(staging), log)
    assert result["ok"], result
    assert result["counts"]["firearms"] == 1

    restored = sqlite3.connect(str(live_dir / config.DB_FILENAME))
    try:
        rows = restored.execute("SELECT make, model FROM firearms").fetchall()
        assert rows == [("Sig", "P320")]
    finally:
        restored.close()

    assert (live_dir / config.PHOTOS_DIRNAME / "00001_1.jpg").exists()
    assert not staging.exists()


def test_tampered_photo_is_truly_skipped_not_restored(tmp_path, monkeypatch):
    # A photo whose bytes no longer match its manifest hash must not make it
    # into the restored logbook, even though the surrounding photos/ folder
    # is moved into place wholesale.
    source_dir = tmp_path / "source"
    dest_zip = tmp_path / "backup.zip"
    source_dir.mkdir()
    good_photo, _ = _build_backup(tmp_path, monkeypatch, source_dir, dest_zip)

    import hashlib

    def add_second_photo(entries):
        bad_photo = f"{config.PHOTOS_DIRNAME}/00001_2.jpg"
        entries[bad_photo] = b"original-bytes"
        manifest = json.loads(entries["manifest.json"].decode("utf-8"))
        manifest["inventory"].append({
            "path": bad_photo,
            "size": len(b"original-bytes"),
            "sha256": hashlib.sha256(b"original-bytes").hexdigest(),
        })
        entries["manifest.json"] = json.dumps(manifest).encode("utf-8")

    _rewrite_zip(dest_zip, add_second_photo)

    def tamper_second_photo(entries):
        entries[f"{config.PHOTOS_DIRNAME}/00001_2.jpg"] = b"tampered-bytes"

    _rewrite_zip(dest_zip, tamper_second_photo)

    live_dir = tmp_path / "live_a"
    live_dir.mkdir()
    monkeypatch.setattr(paths, "app_dir", lambda: str(live_dir))

    staging = live_dir / ".sfl_zip_restore_stage-a1b2c3d4"
    _, log = _log_collector()
    preview = inspect_backup(str(dest_zip), str(staging), log)
    assert preview["ok"] and not preview["blocked"], preview
    assert preview["integrity_warnings"], preview

    result = restore_commit(str(staging), log)
    assert result["ok"], result

    assert (live_dir / good_photo).exists()
    assert not (live_dir / config.PHOTOS_DIRNAME / "00001_2.jpg").exists()


def test_restore_commit_rolls_back_on_failure(tmp_path, monkeypatch):
    live_dir = tmp_path / "live_a"
    live_dir.mkdir()
    monkeypatch.setattr(paths, "app_dir", lambda: str(live_dir))
    conn_a = app.open_db(str(live_dir / config.DB_FILENAME))
    _insert_firearm(conn_a, "00001", "Ruger", "10/22")
    conn_a.commit()
    conn_a.close()

    staging = live_dir / ".sfl_zip_restore_stage-a1b2c3d4"
    staging.mkdir()
    staged_db_path = staging / config.DB_FILENAME
    staged_conn = app.open_db(str(staged_db_path))
    _insert_firearm(staged_conn, "00001", "Sig", "P320")
    staged_conn.commit()
    staged_conn.close()

    orig_replace = os.replace

    def failing_replace(src, dst, *a, **kw):
        if os.path.abspath(str(src)) == os.path.abspath(str(staged_db_path)):
            raise OSError("simulated failure moving staged db into place")
        return orig_replace(src, dst, *a, **kw)

    monkeypatch.setattr(restore_mod.os, "replace", failing_replace)

    _, log = _log_collector()
    result = restore_commit(str(staging), log)

    assert result["ok"] is False
    assert "not changed" in result["error"]

    restored = sqlite3.connect(str(live_dir / config.DB_FILENAME))
    try:
        rows = restored.execute("SELECT make, model FROM firearms").fetchall()
        assert rows == [("Ruger", "10/22")]
    finally:
        restored.close()


def test_restore_commit_reports_and_reconnects_when_aside_folder_fails(tmp_path, monkeypatch):
    live_dir = tmp_path / "live_a"
    live_dir.mkdir()
    monkeypatch.setattr(paths, "app_dir", lambda: str(live_dir))
    conn_a = app.open_db(str(live_dir / config.DB_FILENAME))
    _insert_firearm(conn_a, "00001", "Ruger", "10/22")
    conn_a.commit()
    conn_a.close()

    staging = live_dir / ".sfl_zip_restore_stage-a1b2c3d4"
    staging.mkdir()
    staged_conn = app.open_db(str(staging / config.DB_FILENAME))
    _insert_firearm(staged_conn, "00001", "Sig", "P320")
    staged_conn.commit()
    staged_conn.close()

    original_mkdir = os.mkdir

    def failing_mkdir(path, *args, **kwargs):
        if "sfl_zip_restore_aside-" in str(path):
            raise PermissionError("simulated: folder creation denied")
        return original_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(restore_mod.os, "mkdir", failing_mkdir)

    result = restore_commit(str(staging), lambda _: None)

    assert result["ok"] is False
    assert "not changed" in result["error"]
    assert (live_dir / config.DB_FILENAME).is_file()


def test_restore_commit_keeps_originals_when_rollback_fails_setting_aside(tmp_path, monkeypatch):
    live_dir = tmp_path / "live"
    live_dir.mkdir()
    monkeypatch.setattr(paths, "app_dir", lambda: str(live_dir))
    conn = app.open_db(str(live_dir / config.DB_FILENAME))
    _insert_firearm(conn, "00001", "Ruger", "10/22")
    conn.commit()
    conn.close()
    (live_dir / config.PHOTOS_DIRNAME).mkdir()
    original_photo = live_dir / config.PHOTOS_DIRNAME / "original.jpg"
    original_photo.write_bytes(b"original")

    staging = live_dir / ".sfl_zip_restore_stage-a1b2c3d4"
    staging.mkdir()
    staged_conn = app.open_db(str(staging / config.DB_FILENAME))
    staged_conn.close()

    original_replace = os.replace

    def fail_setting_aside_and_move_back(src, dst, *args, **kwargs):
        if os.path.abspath(str(src)) == os.path.abspath(str(live_dir / config.PHOTOS_DIRNAME)):
            raise OSError("simulated setting-aside failure")
        if os.path.basename(str(src)) == config.DB_FILENAME and "sfl_zip_restore_aside-" in str(src):
            raise OSError("simulated move-back failure")
        return original_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(restore_mod.os, "replace", fail_setting_aside_and_move_back)
    logs, log = _log_collector()
    result = restore_commit(str(staging), log)

    assert result["ok"] is False
    assert result["recovery_required"] is True
    assert original_photo.read_bytes() == b"original"
    assert (staging / config.DB_FILENAME).is_file()
    assert (live_dir / ".sfl_zip_restore_aside-a1b2c3d4" / config.DB_FILENAME).is_file()
    assert os.path.exists(live_dir / "simple_firearm_logbook.zip_restore.json")


def test_restore_commit_keeps_originals_when_rollback_fails_moving_backup_in(tmp_path, monkeypatch):
    live_dir = tmp_path / "live"
    live_dir.mkdir()
    monkeypatch.setattr(paths, "app_dir", lambda: str(live_dir))
    conn = app.open_db(str(live_dir / config.DB_FILENAME))
    _insert_firearm(conn, "00001", "Ruger", "10/22")
    conn.commit()
    conn.close()

    staging = live_dir / ".sfl_zip_restore_stage-a1b2c3d4"
    staging.mkdir()
    staged_db = staging / config.DB_FILENAME
    staged_conn = app.open_db(str(staged_db))
    staged_conn.close()

    original_replace = os.replace

    def fail_backup_and_move_back(src, dst, *args, **kwargs):
        if os.path.abspath(str(src)) == os.path.abspath(str(staged_db)):
            raise OSError("simulated backup move failure")
        if os.path.basename(str(src)) == config.DB_FILENAME and "sfl_zip_restore_aside-" in str(src):
            raise OSError("simulated move-back failure")
        return original_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(restore_mod.os, "replace", fail_backup_and_move_back)
    logs, log = _log_collector()
    result = restore_commit(str(staging), log)

    assert result["ok"] is False
    assert result["recovery_required"] is True
    assert staged_db.is_file()
    assert (live_dir / ".sfl_zip_restore_aside-a1b2c3d4" / config.DB_FILENAME).is_file()
    assert os.path.exists(live_dir / "simple_firearm_logbook.zip_restore.json")


def test_restore_commit_keeps_originals_when_a_partial_restore_cannot_be_cleared(tmp_path, monkeypatch):
    live_dir = tmp_path / "live"
    live_dir.mkdir()
    monkeypatch.setattr(paths, "app_dir", lambda: str(live_dir))
    conn = app.open_db(str(live_dir / config.DB_FILENAME))
    _insert_firearm(conn, "00001", "Ruger", "10/22")
    conn.commit()
    conn.close()
    (live_dir / config.PHOTOS_DIRNAME).mkdir()
    (live_dir / config.PHOTOS_DIRNAME / "original.jpg").write_bytes(b"original")

    staging = live_dir / ".sfl_zip_restore_stage-a1b2c3d4"
    staging.mkdir()
    staged_conn = app.open_db(str(staging / config.DB_FILENAME))
    staged_conn.close()
    (staging / config.PHOTOS_DIRNAME).mkdir()
    (staging / config.PHOTOS_DIRNAME / "backup.jpg").write_bytes(b"backup")
    (staging / config.ATTACHMENTS_DIRNAME).mkdir()

    original_replace = os.replace

    def fail_attachments_move(src, dst, *args, **kwargs):
        if os.path.basename(str(src)) == config.ATTACHMENTS_DIRNAME and "sfl_zip_restore_stage-" in str(src):
            raise OSError("simulated backup move failure")
        if os.path.basename(str(src)) == config.PHOTOS_DIRNAME and "sfl_zip_restore_aside-" in str(src):
            raise OSError("simulated partial restore rollback failure")
        return original_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(restore_mod.os, "replace", fail_attachments_move)
    logs, log = _log_collector()
    result = restore_commit(str(staging), log)

    assert result["ok"] is False
    assert result["recovery_required"] is True
    assert (staging / config.PHOTOS_DIRNAME / "backup.jpg").read_bytes() == b"backup"
    assert (live_dir / ".sfl_zip_restore_aside-a1b2c3d4" / config.PHOTOS_DIRNAME / "original.jpg").read_bytes() == b"original"
    assert (staging / config.ATTACHMENTS_DIRNAME).is_dir()


def _make_staging(temp_dir, name, age_seconds, now):
    folder = temp_dir / name
    _make_file(folder / "logbook.db", b"private")
    os.utime(folder, (now - age_seconds, now - age_seconds))
    return folder


def test_sweep_removes_only_old_restore_folders(tmp_path):
    now = 1_000_000.0
    old = _make_staging(tmp_path, "sfl_restore_old", restore_mod.STALE_STAGING_SECONDS + 60, now)
    recent = _make_staging(tmp_path, "sfl_restore_recent", 60, now)
    other = _make_staging(tmp_path, "other_app_old", restore_mod.STALE_STAGING_SECONDS + 60, now)
    stray_file = tmp_path / "sfl_restore_file"
    stray_file.write_bytes(b"x")
    os.utime(stray_file, (0, 0))

    restore_mod.sweep_stale_staging(lambda msg: None, temp_dir=str(tmp_path), now=now)

    assert not old.exists()
    assert recent.exists()
    assert other.exists()
    assert stray_file.exists()


def test_sweep_logs_a_folder_it_cannot_delete(tmp_path, monkeypatch):
    now = 1_000_000.0
    _make_staging(tmp_path, "sfl_restore_locked", restore_mod.STALE_STAGING_SECONDS + 60, now)

    def fail(path):
        raise PermissionError("in use")

    monkeypatch.setattr(restore_mod.shutil, "rmtree", fail)
    logged = []

    restore_mod.sweep_stale_staging(logged.append, temp_dir=str(tmp_path), now=now)

    assert len(logged) == 1
    assert "cleanup failed (PermissionError)" in logged[0]


def test_sweep_logs_when_temp_folder_cannot_be_read(tmp_path):
    logged = []

    restore_mod.sweep_stale_staging(logged.append, temp_dir=str(tmp_path / "missing"))

    assert len(logged) == 1
    assert "couldn't scan" in logged[0]


def test_close_restore_discards_an_open_preview(tmp_path):
    api = app.Api()
    staging = tmp_path / "sfl_restore_preview"
    _make_file(staging / "logbook.db", b"private")
    api._restore_staging = str(staging)

    api.close_restore()

    assert not staging.exists()
    assert api._restore_staging is None


def test_close_restore_leaves_a_running_restore_alone(tmp_path):
    api = app.Api()
    staging = tmp_path / "sfl_restore_running"
    _make_file(staging / "logbook.db", b"private")
    api._restore_staging = str(staging)
    api._restore_running = True

    api.close_restore()

    assert staging.exists()
    assert api._restore_staging == str(staging)


def test_restore_commit_clears_running_flag_even_when_it_raises(tmp_path, monkeypatch):
    api = app.Api()
    _allow_before_restore_backup(api, monkeypatch)
    api._restore_staging = str(tmp_path / "staging")
    seen = []

    def boom(staging, log, protected_backups=()):
        seen.append(api._restore_running)
        raise RuntimeError("swap failed")

    monkeypatch.setattr(restore_mod, "restore_commit", boom)

    with pytest.raises(RuntimeError):
        api.restore_commit()

    assert seen == [True]
    assert api._restore_running is False


def test_restore_failing_after_window_closed_still_discards_staging(tmp_path, monkeypatch):
    api = app.Api()
    staging = tmp_path / "sfl_restore_closing"
    _make_file(staging / "logbook.db", b"private")
    api._restore_staging = str(staging)

    def close_then_fail(staging_dir, log, protected_backups=()):
        api.close_restore()  # the window closes while the restore runs
        assert os.path.isdir(staging_dir)
        return {"ok": False, "error": "Couldn't restore the backup."}

    monkeypatch.setattr(restore_mod, "restore_commit", close_then_fail)
    monkeypatch.setattr("sfl.db.open_db", lambda *a, **kw: None)

    assert api.restore_commit()["ok"] is False

    assert not staging.exists()
    assert api._restore_staging is None


def test_restore_cancel_logs_a_staging_folder_it_cannot_delete(tmp_path, monkeypatch):
    api = app.Api()
    staging = tmp_path / "sfl_restore_locked"
    _make_file(staging / "logbook.db", b"private")
    api._restore_staging = str(staging)
    logged = []
    monkeypatch.setattr(api, "_log", logged.append)
    monkeypatch.setattr(restore_mod.shutil, "rmtree", lambda path: (_ for _ in ()).throw(PermissionError("in use")))

    assert api.restore_cancel() == {"ok": True}

    assert len(logged) == 1 and "cleanup failed (PermissionError)" in logged[0]
    assert api._restore_staging is None


LOCKED_BACKUP_ERROR = (
    "This backup is locked by Simple Firearm Logbook Pro's password protection. "
    "Restore it in Simple Firearm Logbook Pro."
)


def test_pro_locked_backup_names_where_it_restores(tmp_path):
    locked = tmp_path / "locked.zip"
    locked.write_bytes(b"SFLPBACK" + b"\x01" * 100)
    staging = tmp_path / "staging"
    staging.mkdir()
    messages, log = _log_collector()

    preview = inspect_backup(str(locked), str(staging), log)

    assert preview == {"ok": False, "error": LOCKED_BACKUP_ERROR}
    assert list(staging.iterdir()) == []


@pytest.mark.parametrize("contents", [b"", b"SFLP", b"not a backup at all"])
def test_other_non_zip_files_keep_the_invalid_backup_message(tmp_path, contents):
    bad = tmp_path / "bad.zip"
    bad.write_bytes(contents)
    staging = tmp_path / "staging"
    staging.mkdir()
    messages, log = _log_collector()

    preview = inspect_backup(str(bad), str(staging), log)

    assert preview == {"ok": False, "error": "That doesn't look like a valid backup file."}


def test_1c_1_extension_completion_persists_before_cleanup(tmp_path):
    staging = tmp_path / ".sfl_zip_restore_stage-a1b2c3d4"
    aside = tmp_path / ".sfl_zip_restore_aside-a1b2c3d4"
    staging.mkdir()
    aside.mkdir()
    _make_file(staging / ".sfl_extension_data", b"extension")
    record = zip_restore_recovery.make_record(str(tmp_path), str(staging))
    record.update(stage="swapped", extension_pending=True)
    zip_restore_recovery.write_record(str(tmp_path), record)
    seen = []

    def restorer(data, restore_id):
        persisted = zip_restore_recovery.read_record(str(tmp_path))
        seen.append((data, restore_id, persisted["extension_pending"]))

    assert zip_restore_recovery.finish_extension_restore(str(tmp_path), record, restorer, lambda _: None) == "cleaned"
    assert seen == [(b"extension", record["restore_id"], True)]
    assert not staging.exists()
    assert not (tmp_path / zip_restore_recovery.RECORD_FILENAME).exists()


def test_1c_automatic_stage_restores_records_and_both_file_types(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    conn = db.open_db(str(source / config.DB_FILENAME))
    try:
        firearm_id = _insert_firearm(conn, "1", "Saved", "Model")
        _make_file(source / "photos" / "one.jpg", b"photo")
        _make_file(source / "attachments" / "one.pdf", b"document")
        conn.execute("INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, 'photos/one.jpg', 1, 1)", (firearm_id,))
        conn.execute("INSERT INTO attachments (firearm_id, filename, label, seq, size_bytes) VALUES (?, 'attachments/one.pdf', 'one', 1, 8)", (firearm_id,))
        conn.commit()
        saved = auto_backup.create_backup(conn, str(source), config.SCHEMA_VERSION, lambda _: None)
    finally:
        conn.close()
    staging = source / ".sfl_zip_restore_stage-a1b2c3d4"
    preview = restore_mod.stage_automatic_backup(str(source), saved.name, str(staging), lambda _: None, config.SCHEMA_VERSION)
    assert preview["ok"] and preview["counts"] == {"firearms": 1, "photos": 1, "attachments": 1}
    assert (staging / "photos" / "one.jpg").read_bytes() == b"photo"
    assert (staging / "attachments" / "one.pdf").read_bytes() == b"document"


def test_automatic_old_layout_backup_restores_without_attachment_count_error(tmp_path, v132_layout, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    path, photo = v132_layout(source)
    conn = sqlite3.connect(path)
    try:
        saved = auto_backup.create_backup(conn, str(source), config.SCHEMA_VERSION, lambda _: None)
    finally:
        conn.close()
    live = tmp_path / "live"
    live.mkdir()
    monkeypatch.setattr(paths, "app_dir", lambda: str(live))
    staging = live / ".sfl_zip_restore_stage-a1b2c3d4"
    messages, log = _log_collector()

    preview = restore_mod.stage_automatic_backup(str(source), saved.name, str(staging), log, config.SCHEMA_VERSION)
    result = restore_commit(str(staging), log)

    assert preview["ok"]
    assert result == {"ok": True, "counts": {"firearms": 1, "photos": 1, "attachments": 0}}
    restored = sqlite3.connect(live / config.DB_FILENAME)
    try:
        assert restored.execute("SELECT make, model FROM firearms").fetchone() == ("Old", "Layout")
    finally:
        restored.close()
    assert (live / "photos" / "old.jpg").read_bytes() == photo.read_bytes()
    assert not any("couldn't read counts" in message for message in messages)


def test_stage_automatic_backup_holds_backup_lock(tmp_path, monkeypatch):
    source, conn, saved = _automatic_backup(tmp_path)
    try:
        seen = []
        current = storage.current()
        original = current.restore_stored_file

        def restore_stored_file(*args):
            seen.append(auto_backup.BACKUP_LOCK._is_owned())
            return original(*args)

        monkeypatch.setattr(current, "restore_stored_file", restore_stored_file)
        preview = restore_mod.stage_automatic_backup(str(source), saved.name, str(source / "stage"), lambda _: None, config.SCHEMA_VERSION)

        assert preview["ok"]
        assert seen == [True]
    finally:
        conn.close()


def test_1c_automatic_stage_skips_a_missing_object_with_warning(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    conn = db.open_db(str(source / config.DB_FILENAME))
    try:
        firearm_id = _insert_firearm(conn, "1", "Saved", "Model")
        _make_file(source / "photos" / "one.jpg", b"photo")
        conn.execute("INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, 'photos/one.jpg', 1, 1)", (firearm_id,))
        conn.commit()
        saved = auto_backup.create_backup(conn, str(source), config.SCHEMA_VERSION, lambda _: None)
    finally:
        conn.close()
    payload = auto_backup._read_list(str(source / "backups" / auto_backup._list_name(saved.name)))
    (source / "backups" / payload["files"][0]["object"]).unlink()
    staging = source / ".sfl_zip_restore_stage-a1b2c3d4"
    preview = restore_mod.stage_automatic_backup(str(source), saved.name, str(staging), lambda _: None, config.SCHEMA_VERSION)
    assert preview["ok"] and preview["integrity_warnings"]
    assert not (staging / "photos" / "one.jpg").exists()


def test_1c_extension_failure_stays_pending_with_the_same_restore_id(tmp_path):
    staging = tmp_path / ".sfl_zip_restore_stage-a1b2c3d4"
    (tmp_path / ".sfl_zip_restore_aside-a1b2c3d4").mkdir()
    staging.mkdir()
    _make_file(staging / ".sfl_extension_data", b"extension")
    record = zip_restore_recovery.make_record(str(tmp_path), str(staging))
    record.update(stage="swapped", extension_pending=True)
    zip_restore_recovery.write_record(str(tmp_path), record)

    def broken(_data, _restore_id):
        raise RuntimeError("not ready")

    assert zip_restore_recovery.recover(str(tmp_path), lambda _: None) == "extension_pending"
    assert zip_restore_recovery.finish_extension_restore(str(tmp_path), record, broken, lambda _: None) == "extension_pending"
    assert zip_restore_recovery.read_record(str(tmp_path))["restore_id"] == record["restore_id"]


def test_1c_automatic_stage_rejects_unsafe_stored_filename(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    conn = db.open_db(str(source / config.DB_FILENAME))
    try:
        firearm_id = _insert_firearm(conn, "1", "Saved", "Model")
        _make_file(source / "photos" / "one.jpg", b"photo")
        conn.execute("INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, 'photos/one.jpg', 1, 1)", (firearm_id,))
        conn.commit()
        saved = auto_backup.create_backup(conn, str(source), config.SCHEMA_VERSION, lambda _: None)
    finally:
        conn.close()
    list_path = source / "backups" / auto_backup._list_name(saved.name)
    payload = auto_backup._read_list(str(list_path))
    payload["files"][0]["stored_filename"] = "../outside.jpg"
    list_path.write_text(json.dumps(payload), encoding="utf-8")
    staging = source / ".sfl_zip_restore_stage-a1b2c3d4"
    result = restore_mod.stage_automatic_backup(str(source), saved.name, str(staging), lambda _: None, config.SCHEMA_VERSION)
    assert result == {"ok": False, "error": "That backup file looks corrupted or unsafe."}
    assert not (source / "outside.jpg").exists()


def _automatic_backup(tmp_path, *, photo=True, attachment=False):
    source = tmp_path / "source"
    source.mkdir()
    conn = db.open_db(str(source / config.DB_FILENAME))
    firearm_id = _insert_firearm(conn, "1", "Saved", "Model")
    if photo:
        _make_file(source / "photos" / "one.jpg", b"photo")
        _insert_photo(conn, firearm_id, "photos/one.jpg")
    if attachment:
        _make_file(source / "attachments" / "one.pdf", b"document")
        _insert_attachment(conn, firearm_id, "attachments/one.pdf", "one", size_bytes=8)
    conn.commit()
    saved = auto_backup.create_backup(conn, str(source), config.SCHEMA_VERSION, lambda _: None)
    return source, conn, saved


def _refresh_records_fingerprint(source, name):
    path = source / "backups" / auto_backup._list_name(name)
    payload = auto_backup._read_list(str(path))
    payload["records"]["file_sha256"] = auto_backup._hash_path(source / "backups" / name)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_1c_7_wrong_content_object_warns_and_stages_rest(tmp_path):
    source, conn, saved = _automatic_backup(tmp_path, photo=True, attachment=True)
    try:
        payload = auto_backup._read_list(str(source / "backups" / auto_backup._list_name(saved.name)))
        (source / "backups" / payload["files"][0]["object"]).write_bytes(b"wrong")
        preview = restore_mod.stage_automatic_backup(str(source), saved.name, str(source / "stage"), lambda _: None, config.SCHEMA_VERSION)
        assert preview["ok"] and preview["integrity_warnings"]
        assert not (source / "stage" / "photos" / "one.jpg").exists()
        assert (source / "stage" / "attachments" / "one.pdf").read_bytes() == b"document"
    finally:
        conn.close()


def test_1c_9_records_fingerprint_mismatch_blocks_staging(tmp_path):
    source, conn, saved = _automatic_backup(tmp_path)
    try:
        with open(source / "backups" / saved.name, "ab") as file:
            file.write(b"changed")
        result = restore_mod.stage_automatic_backup(str(source), saved.name, str(source / "stage"), lambda _: None, config.SCHEMA_VERSION)
        assert result == {"ok": False, "error": "That backup is damaged and can't be restored."}
        assert not (source / "stage").exists()
    finally:
        conn.close()


def test_1c_10_absolute_stored_filename_is_refused(tmp_path):
    source, conn, saved = _automatic_backup(tmp_path)
    try:
        list_path = source / "backups" / auto_backup._list_name(saved.name)
        payload = auto_backup._read_list(str(list_path))
        payload["files"][0]["stored_filename"] = os.path.abspath(str(tmp_path / "outside.jpg"))
        list_path.write_text(json.dumps(payload), encoding="utf-8")
        result = restore_mod.stage_automatic_backup(str(source), saved.name, str(source / "stage"), lambda _: None, config.SCHEMA_VERSION)
        assert result == {"ok": False, "error": "That backup file looks corrupted or unsafe."}
        assert not (tmp_path / "outside.jpg").exists()
    finally:
        conn.close()


def test_1c_11_insufficient_space_leaves_no_staging(tmp_path, monkeypatch):
    source, conn, saved = _automatic_backup(tmp_path)
    try:
        monkeypatch.setattr(restore_mod.shutil, "disk_usage", lambda _: type("Usage", (), {"free": 0})())
        stage = source / "stage"
        assert restore_mod.stage_automatic_backup(str(source), saved.name, str(stage), lambda _: None, config.SCHEMA_VERSION) == {"ok": False, "error": restore_mod.DISK_SPACE_ERROR}
        assert not stage.exists()
    finally:
        conn.close()


@pytest.mark.parametrize("change", ["schema", "pro"])
def test_1c_12_newer_schema_and_pro_database_are_blocked(tmp_path, change):
    source, conn, saved = _automatic_backup(tmp_path)
    try:
        backup_db = source / "backups" / saved.name
        backup_conn = sqlite3.connect(backup_db)
        if change == "schema":
            backup_conn.execute(f"PRAGMA user_version = {config.SCHEMA_VERSION + 1}")
        else:
            backup_conn.execute(f"PRAGMA application_id = {config.PRO_APPLICATION_ID}")
        backup_conn.commit()
        backup_conn.close()
        _refresh_records_fingerprint(source, saved.name)
        preview = restore_mod.stage_automatic_backup(str(source), saved.name, str(source / f"stage-{change}"), lambda _: None, config.SCHEMA_VERSION)
        assert preview["ok"] and preview["blocked"]
        expected = "newer version" if change == "schema" else "Simple Firearm Logbook Pro"
        assert expected in preview["block_reason"]
    finally:
        conn.close()


def test_1c_13_automatic_stage_then_commit_restores_live_data(tmp_path, monkeypatch):
    source, conn, saved = _automatic_backup(tmp_path)
    api = app.Api()
    api.set_conn(conn)
    monkeypatch.setattr(paths, "app_dir", lambda: str(source))
    conn.execute("UPDATE firearms SET make = 'Changed'")
    conn.commit()
    assert api.restore_stage_automatic(saved.name)["ok"]
    assert api.restore_commit()["ok"]
    assert api._conn.execute("SELECT make FROM firearms").fetchone()[0] == "Saved"
    api.close_conn()


def test_1c_14_commit_makes_checked_before_restore_backup(tmp_path, monkeypatch):
    source, conn, saved = _automatic_backup(tmp_path)
    api = app.Api()
    api.set_conn(conn)
    monkeypatch.setattr(paths, "app_dir", lambda: str(source))
    conn.execute("UPDATE firearms SET make = 'Live'")
    conn.commit()
    assert api.restore_stage_automatic(saved.name)["ok"]
    assert api.restore_commit()["ok"]
    before = next(item for item in auto_backup.list_backups(str(source)) if item["kind"] == "before_restore")
    with storage.current().open_records_backup(str(source / "backups" / before["name"]), "") as backup_conn:
        assert backup_conn.execute("SELECT make FROM firearms").fetchone()[0] == "Live"
    api.close_conn()


def test_1c_15_failed_before_restore_backup_stops_without_changing_live_data(tmp_path, monkeypatch):
    source, conn, saved = _automatic_backup(tmp_path)
    api = app.Api()
    api.set_conn(conn)
    api._restore_staging = str(source / "stage")
    monkeypatch.setattr(paths, "app_dir", lambda: str(source))
    called = []
    monkeypatch.setattr(restore_mod, "restore_commit", lambda *args: called.append(args))
    monkeypatch.setattr(auto_backup, "create_backup", lambda *args, **kwargs: auto_backup.BackupResult(False, "failed", "no"))
    expected = "Couldn't back up your current logbook first, so the restore was stopped. Nothing was changed."
    assert api.restore_commit() == {"ok": False, "error": expected}
    assert api._conn.execute("SELECT make FROM firearms").fetchone()[0] == "Saved" and not called
    api._restore_staging = str(source / "stage")
    monkeypatch.setattr(auto_backup, "create_backup", lambda *args, **kwargs: auto_backup.BackupResult(True, "saved", "ok", name=saved.name))
    monkeypatch.setattr(auto_backup, "check_backup_set", lambda *args: auto_backup.BackupResult(False, "failed", "no"))
    assert api.restore_commit() == {"ok": False, "error": expected}
    assert api._conn.execute("SELECT make FROM firearms").fetchone()[0] == "Saved" and not called
    api.close_conn()


def test_1c_16_live_recovery_record_protects_named_backups(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    names = []
    for number in range(12):
        name = f"SFL_Auto_202001{number + 1:02d}-000000-{number:04x}.db"
        names.append(name)
        payload = {"format_version": 1, "created_at": f"2020-01-{number + 1:02d}T00:00:00+00:00", "kind": "automatic", "app_version": "x", "schema_version": 1, "records": {"name": name, "snapshot_sha256": "0" * 64, "file_sha256": "0" * 64}, "files": [], "details": {"name": name.replace(".db", ".details"), "size": 2}, "key_marker": ""}
        (folder / payload["details"]["name"]).write_bytes(b"{}")
        (folder / name.replace(".db", ".json")).write_text(json.dumps(payload), encoding="utf-8")
    staging = tmp_path / ".sfl_zip_restore_stage-a1b2c3d4"
    staging.mkdir()
    record = zip_restore_recovery.make_record(str(tmp_path), str(staging))
    record["protected_backups"] = names[:2]
    zip_restore_recovery.write_record(str(tmp_path), record)
    assert auto_backup.cleanup(str(tmp_path), lambda _: None).ok
    assert all((folder / auto_backup._list_name(name)).exists() for name in names[:2])
    (tmp_path / zip_restore_recovery.RECORD_FILENAME).unlink()
    assert auto_backup.cleanup(str(tmp_path), lambda _: None).ok
    assert not all((folder / auto_backup._list_name(name)).exists() for name in names[:2])


def test_1c_19_manual_zip_round_trip_restores_extension_data(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    destination = tmp_path / "backup.zip"
    auto_backup.set_extension_data_provider(lambda: b"extension")
    _build_backup(tmp_path, monkeypatch, source, destination)
    live = tmp_path / "live"
    live.mkdir()
    monkeypatch.setattr(paths, "app_dir", lambda: str(live))
    staging = live / ".sfl_zip_restore_stage-a1b2c3d4"
    assert inspect_backup(str(destination), str(staging), lambda _: None)["ok"]
    assert restore_commit(str(staging), lambda _: None)["ok"]
    record = zip_restore_recovery.read_record(str(live))
    restored = []
    auto_backup.set_extension_data_restorer(lambda data, restore_id: restored.append((data, restore_id)))
    assert zip_restore_recovery.finish_extension_restore(str(live), record, auto_backup.restore_extension_data, lambda _: None) == "cleaned"
    assert restored == [(b"extension", record["restore_id"])]


def test_1c_20_staging_seam_receives_zip_and_automatic_sources(tmp_path, monkeypatch):
    api = app.Api()
    calls = []
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(api, "prepare_staged_restore", lambda preview, source: calls.append((preview, source)))
    monkeypatch.setattr(restore_mod, "restore_pick", lambda *args: {"ok": True, "staging": "zip-stage"})
    monkeypatch.setattr(restore_mod, "stage_automatic_backup", lambda *args: {"ok": True, "staging": "auto-stage"})
    assert api.restore_pick()["ok"]
    assert api.restore_stage_automatic("SFL_Auto_20260101-000000-abcd.db")["ok"]
    assert calls == [({"ok": True, "staging": "zip-stage"}, "zip"), ({"ok": True, "staging": "auto-stage"}, "automatic")]


def test_1c_23_no_open_logbook_stops_restore_without_backup(tmp_path, monkeypatch):
    api = app.Api()
    api._restore_staging = str(tmp_path / ".sfl_zip_restore_stage-a1b2c3d4")
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    called = []
    monkeypatch.setattr(restore_mod, "restore_commit", lambda *args: called.append(args))
    monkeypatch.setattr(auto_backup, "create_backup", lambda *args, **kwargs: pytest.fail("backup must not run"))
    expected = "Couldn't back up your current logbook first, so the restore was stopped. Nothing was changed."
    assert api.restore_commit() == {"ok": False, "error": expected}
    assert not called


def test_1c_22_existing_restore_record_stops_commit_before_backup(tmp_path, monkeypatch):
    api = app.Api()
    api._restore_staging = str(tmp_path / ".sfl_zip_restore_stage-a1b2c3d4")
    staging = tmp_path / ".sfl_zip_restore_stage-a1b2c3d4"
    staging.mkdir()
    record = zip_restore_recovery.make_record(str(tmp_path), str(staging))
    record["extension_pending"] = True
    zip_restore_recovery.write_record(str(tmp_path), record)
    logs = []
    api._log = logs.append
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(auto_backup, "create_backup", lambda *args, **kwargs: pytest.fail("backup must not run"))
    expected = "A previous restore is still finishing. Restart the app, then try again."
    assert api.restore_commit() == {"ok": False, "error": expected}
    assert zip_restore_recovery.read_record(str(tmp_path)) == record
    assert not (tmp_path / "backups").exists()
    assert logs == [f"restore_commit: {expected}"]


def test_failed_restore_with_unreadable_record_keeps_what_recovery_needs(tmp_path, monkeypatch):
    staging = _crash_restore_tree(tmp_path, monkeypatch)
    api = app.Api()
    _allow_before_restore_backup(api, monkeypatch)
    api._restore_staging = str(staging)
    api._window = None
    messages = []
    api._log = messages.append
    monkeypatch.setattr(platform_win, "_show_zip_restore_recovery_required_error", lambda *args: None)
    record_file = zip_restore_recovery.record_path(str(tmp_path))
    original_replace = os.replace

    def fail_photos_move_in(source, destination, *args, **kwargs):
        if str(source) == str(staging / config.PHOTOS_DIRNAME):
            raise OSError("simulated move-in failure")
        return original_replace(source, destination, *args, **kwargs)

    def record_read_blocked(path, mode="r", **kwargs):
        if str(path) == record_file and mode == "r":
            raise PermissionError(13, "file is held open", None, 32)
        return open(path, mode, **kwargs)

    with monkeypatch.context() as blocked:
        blocked.setattr(os, "replace", fail_photos_move_in)
        blocked.setattr(zip_restore_recovery, "open", record_read_blocked, raising=False)
        result = api.restore_commit()

    assert result["recovery_required"] is True
    assert staging.is_dir()
    assert any("kept the working folder" in message for message in messages)
    assert zip_restore_recovery.recover(str(tmp_path), lambda _: None) == "undone"
    assert _crash_restore_contents(tmp_path) == ("old", b"old-photo", b"old-document")
    assert not staging.exists()


def test_unsaved_extension_completion_reports_pending_with_the_database_open(tmp_path, monkeypatch):
    staging = _crash_restore_tree(tmp_path, monkeypatch)
    _make_file(staging / restore_mod.EXTENSION_DATA_FILENAME, b"extension")
    api = app.Api()
    _allow_before_restore_backup(api, monkeypatch)
    api._restore_staging = str(staging)
    calls = []
    auto_backup.set_extension_data_restorer(lambda data, restore_id: calls.append((data, restore_id)))
    original_write = zip_restore_recovery.write_record

    def completion_not_saved(folder, record):
        if record["stage"] == "swapped" and not record["extension_pending"]:
            raise PermissionError(13, "file is held open", None, 5)
        original_write(folder, record)

    try:
        with monkeypatch.context() as blocked:
            blocked.setattr(zip_restore_recovery, "write_record", completion_not_saved)
            result = api.restore_commit()

        assert result["ok"] is True
        assert result["extension_pending"] is True
        assert result["extension_warning"] == EXTENSION_PENDING_WARNING
        assert api._conn.execute("SELECT make FROM firearms").fetchone()[0] == "new"
        assert staging.is_dir()
        # The next launch applies the same bytes again and finishes.
        record = zip_restore_recovery.read_record(str(tmp_path))
        assert zip_restore_recovery.recover(str(tmp_path), lambda _: None) == "extension_pending"
        assert zip_restore_recovery.finish_extension_restore(
            str(tmp_path), record, auto_backup.restore_extension_data, lambda _: None) == "cleaned"
        assert calls == [(b"extension", record["restore_id"])] * 2
        assert not staging.exists()
    finally:
        auto_backup.set_extension_data_restorer(None)
        api.close_conn()


def test_unreadable_record_after_a_restore_reports_the_extension_as_pending(tmp_path, monkeypatch):
    staging = _crash_restore_tree(tmp_path, monkeypatch)
    _make_file(staging / restore_mod.EXTENSION_DATA_FILENAME, b"extension")
    api = app.Api()
    _allow_before_restore_backup(api, monkeypatch)
    api._restore_staging = str(staging)
    calls = []
    auto_backup.set_extension_data_restorer(lambda data, restore_id: calls.append(data))
    try:
        with monkeypatch.context() as blocked:
            blocked.setattr(zip_restore_recovery, "read_record", lambda folder: None)
            # Even the check that the record exists fails, so nothing but the
            # restore's own result says the staged data is still needed.
            blocked.setattr(restore_mod.os.path, "lexists", lambda path: False)
            result = api.restore_commit()

        assert result["ok"] is True
        assert result["extension_pending"] is True
        assert result["extension_warning"] == EXTENSION_PENDING_WARNING
        assert calls == []
        assert staging.is_dir()
        record = zip_restore_recovery.read_record(str(tmp_path))
        assert zip_restore_recovery.recover(str(tmp_path), lambda _: None) == "extension_pending"
        assert zip_restore_recovery.finish_extension_restore(
            str(tmp_path), record, auto_backup.restore_extension_data, lambda _: None) == "cleaned"
        assert calls == [b"extension"]
        assert not staging.exists()
    finally:
        auto_backup.set_extension_data_restorer(None)
        api.close_conn()


def test_finished_extension_restore_reports_nothing_pending(tmp_path, monkeypatch):
    staging = _crash_restore_tree(tmp_path, monkeypatch)
    _make_file(staging / restore_mod.EXTENSION_DATA_FILENAME, b"extension")
    api = app.Api()
    _allow_before_restore_backup(api, monkeypatch)
    api._restore_staging = str(staging)
    auto_backup.set_extension_data_restorer(lambda data, restore_id: None)
    try:
        result = api.restore_commit()
        assert result["ok"] is True
        assert "extension_pending" not in result
        assert "extension_warning" not in result
        assert not staging.exists()
        assert not os.path.exists(zip_restore_recovery.record_path(str(tmp_path)))
    finally:
        auto_backup.set_extension_data_restorer(None)
        api.close_conn()
