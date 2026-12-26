"""
Tests for document attachments in simple_firearm_logbook.py.

Documents mirror the photo plumbing (open_db table, Api methods, naming
scheme) but are copied in verbatim, never opened or recompressed, and carry
an editable display label separate from the stored filename. Covers:
  - open_db creates the attachments table on a fresh database, and adds it
    to an existing photos-only database on reopen (additive migration);
  - format_size formatting across bytes / KB / MB / GB;
  - the import default label (sanitized, capped basename) and
    rename_attachment's sanitize + cap + empty-rejection;
  - collision-free stored names across two attachments on the same firearm;
  - open_attachment: missing id, a missing file on disk (reported, not
    deleted), the OS-handler success path, and the Explorer-reveal fallback
    when there's no associated program.
"""

import os
import sqlite3
import time

import simple_firearm_logbook as app
from sfl import paths, storage
from sfl.services import attachments


def _api(tmp_path, monkeypatch):
    # Route the attachments folder into tmp_path instead of the real app
    # folder (app_dir() defaults to this repo's own directory when unfrozen).
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    conn = app.open_db(str(tmp_path / "test.db"))
    api = app.Api()
    api.set_conn(conn)
    return api


def _make_file(path, content=b"hello world"):
    import os

    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    with open(path, "wb") as f:
        f.write(content)
    return str(path)


# ─────────────────────────────────────────────────────────────
#  open_db: attachments table
# ─────────────────────────────────────────────────────────────
def test_fresh_database_gets_attachments_table(tmp_path):
    db_path = str(tmp_path / "fresh.db")
    conn = app.open_db(db_path)
    try:
        tables = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "attachments" in tables
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(attachments)")}
        assert {"id", "firearm_id", "filename", "label", "seq", "size_bytes"} <= cols
    finally:
        conn.close()


def test_photos_only_database_gets_attachments_table_on_reopen(tmp_path):
    # A database created before attachments existed: only firearms/photos/counters.
    db_path = str(tmp_path / "old.db")
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE firearms (id INTEGER PRIMARY KEY, log_number TEXT, make TEXT, model TEXT)"
    )
    conn.execute(
        "CREATE TABLE photos (id INTEGER PRIMARY KEY, firearm_id INTEGER, filename TEXT, "
        "seq INTEGER, is_primary INTEGER)"
    )
    conn.commit()
    conn.close()

    conn2 = app.open_db(db_path)
    try:
        tables = {
            r[0] for r in conn2.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "attachments" in tables
    finally:
        conn2.close()

    # SCHEMA_VERSION does not move for this additive change.
    assert app.SCHEMA_VERSION == 1


# ─────────────────────────────────────────────────────────────
#  format_size
# ─────────────────────────────────────────────────────────────
def test_format_size_bytes():
    assert app.format_size(0) == "0 B"
    assert app.format_size(512) == "512 B"


def test_format_size_kb():
    assert app.format_size(1024) == "1 KB"
    assert app.format_size(2048) == "2 KB"


def test_format_size_mb_has_one_decimal():
    assert app.format_size(1024 * 1024) == "1.0 MB"
    assert app.format_size(int(1.25 * 1024 * 1024)) == "1.2 MB"


def test_format_size_gb_has_one_decimal():
    assert app.format_size(3 * 1024 * 1024 * 1024) == "3.0 GB"
    assert app.format_size(int(3.4 * 1024 * 1024 * 1024)) == "3.4 GB"


# ─────────────────────────────────────────────────────────────
#  label handling
# ─────────────────────────────────────────────────────────────
def test_sanitize_attachment_label_strips_invalid_characters():
    assert app._sanitize_attachment_label('bad<name>.pdf') == "badname.pdf"


def test_sanitize_attachment_label_caps_length():
    long_name = "a" * (app.ATTACHMENT_LABEL_MAX + 50) + ".pdf"
    result = app._sanitize_attachment_label(long_name)
    assert len(result) == app.ATTACHMENT_LABEL_MAX


def test_sanitize_attachment_label_blank_input_returns_empty():
    assert app._sanitize_attachment_label("") == ""
    assert app._sanitize_attachment_label(None) == ""


def test_import_default_label_is_the_original_basename(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        src = _make_file(tmp_path / "src" / "receipt.pdf")
        r = api.add_attachments(fid, [src])
        assert r["ok"], r
        assert r["attachments"][0]["label"] == "receipt.pdf"
    finally:
        api.close_conn()


def test_import_default_label_is_capped_for_a_long_filename(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        # Windows itself won't allow the invalid-character set sanitize_filename
        # strips, but a very long filename is a real case the cap must handle.
        long_name = "a" * (app.ATTACHMENT_LABEL_MAX + 20) + ".pdf"
        src = _make_file(tmp_path / "src" / long_name)
        r = api.add_attachments(fid, [src])
        assert r["ok"], r
        assert len(r["attachments"][0]["label"]) == app.ATTACHMENT_LABEL_MAX
    finally:
        api.close_conn()


def test_rename_attachment_sanitizes_and_caps(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        src = _make_file(tmp_path / "src" / "receipt.pdf")
        added = api.add_attachments(fid, [src])
        attachment_id = added["attachments"][0]["id"]
        r = api.rename_attachment(attachment_id, 'new<name>*.pdf')
        assert r["ok"], r
        assert r["attachments"][0]["label"] == "newname.pdf"
    finally:
        api.close_conn()


def test_rename_attachment_rejects_empty_result(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        src = _make_file(tmp_path / "src" / "receipt.pdf")
        added = api.add_attachments(fid, [src])
        attachment_id = added["attachments"][0]["id"]
        r = api.rename_attachment(attachment_id, '<>:"/\\|?*')
        assert not r["ok"]
        assert r["error"] == "Enter a name."
    finally:
        api.close_conn()


# ─────────────────────────────────────────────────────────────
#  open_attachment
# ─────────────────────────────────────────────────────────────
def test_open_attachment_missing_id_returns_error(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        r = api.open_attachment(999)
        assert not r["ok"]
        assert r["error"] == "That document no longer exists."
    finally:
        api.close_conn()


def test_open_attachment_reports_missing_file_without_deleting_it(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        src = _make_file(tmp_path / "src" / "receipt.pdf")
        added = api.add_attachments(fid, [src])
        attachment_id = added["attachments"][0]["id"]
        stored_full = tmp_path / added["attachments"][0]["filename"]
        os.remove(stored_full)

        r = api.open_attachment(attachment_id)
        assert not r["ok"]
        assert r["missing"] is True
        assert r["label"] == "receipt.pdf"
        assert "receipt.pdf" in r["error"]
        # The row itself is untouched: the user removes it with Delete.
        assert api._conn.execute(
            "SELECT COUNT(*) FROM attachments WHERE id=?", (attachment_id,)
        ).fetchone()[0] == 1
    finally:
        api.close_conn()


def test_open_attachment_calls_startfile_on_success(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        src = _make_file(tmp_path / "src" / "receipt.pdf")
        added = api.add_attachments(fid, [src])
        attachment_id = added["attachments"][0]["id"]

        calls = []
        monkeypatch.setattr(app.os, "startfile", lambda path: calls.append(path), raising=False)
        r = api.open_attachment(attachment_id)
        assert r == {"ok": True}
        assert len(calls) == 1
    finally:
        api.close_conn()


def test_open_attachment_falls_back_to_explorer_when_no_handler(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        src = _make_file(tmp_path / "src" / "receipt.pdf")
        added = api.add_attachments(fid, [src])
        attachment_id = added["attachments"][0]["id"]

        def _raise(path):
            raise OSError("no associated application")
        monkeypatch.setattr(app.os, "startfile", _raise, raising=False)
        calls = []
        monkeypatch.setattr(app.subprocess, "run", lambda args: calls.append(args))

        r = api.open_attachment(attachment_id)
        assert r == {"ok": True, "revealed": True}
        assert len(calls) == 1
        assert calls[0][0] == "explorer"
        assert "/select," in calls[0]
    finally:
        api.close_conn()


def test_delete_attachment_warns_when_file_cannot_be_removed(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        firearm_id = api.create_firearm("Glock", "19")["firearm_id"]
        source = _make_file(tmp_path / "src" / "receipt.pdf")
        added = api.add_attachments(firearm_id, [source])
        attachment_id = added["attachments"][0]["id"]
        logs = []
        monkeypatch.setattr(
            attachments.os, "remove", lambda path: (_ for _ in ()).throw(OSError("locked"))
        )

        result = attachments.delete_attachment(api._conn, logs.append, attachment_id)

        assert result["ok"] is True
        assert result["attachments"] == []
        assert "warning" in result
        assert any("couldn't remove its file (OSError)" in message for message in logs)
    finally:
        api.close_conn()


def test_delete_attachment_has_no_warning_when_file_is_removed(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        firearm_id = api.create_firearm("Glock", "19")["firearm_id"]
        source = _make_file(tmp_path / "src" / "receipt.pdf")
        added = api.add_attachments(firearm_id, [source])
        attachment_id = added["attachments"][0]["id"]
        stored_path = tmp_path / added["attachments"][0]["filename"]

        result = attachments.delete_attachment(api._conn, lambda message: None, attachment_id)

        assert result == {"ok": True, "attachments": []}
        assert not stored_path.exists()
    finally:
        api.close_conn()


# ─────────────────────────────────────────────────────────────
#  stored-name collision-freedom
# ─────────────────────────────────────────────────────────────
def test_two_attachments_get_distinct_stored_names_with_extension_preserved(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        src1 = _make_file(tmp_path / "src" / "one.pdf", b"aaa")
        src2 = _make_file(tmp_path / "src" / "two.PDF", b"bbb")
        r = api.add_attachments(fid, [src1, src2])
        assert r["ok"], r
        assert r["added"] == 2
        rows = r["attachments"]
        assert len(rows) == 2
        filenames = [row["filename"] for row in rows]
        assert len(set(filenames)) == 2
        for name in filenames:
            assert name.startswith("attachments/")
            assert name.lower().endswith(".pdf")
    finally:
        api.close_conn()


# ─────────────────────────────────────────────────────────────
#  missing-file detection: _get_attachments / _attachment_stats
# ─────────────────────────────────────────────────────────────
def test_get_attachments_flags_missing_after_file_removed(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        src = _make_file(tmp_path / "src" / "receipt.pdf")
        added = api.add_attachments(fid, [src])
        row = added["attachments"][0]
        assert row["missing"] is False

        stored_full = tmp_path / row["filename"]
        os.remove(stored_full)

        refreshed = api._get_attachments(fid)
        assert refreshed[0]["missing"] is True
    finally:
        api.close_conn()


def test_list_firearms_reports_attachment_missing_count(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        src1 = _make_file(tmp_path / "src" / "one.pdf", b"aaa")
        src2 = _make_file(tmp_path / "src" / "two.pdf", b"bbb")
        added = api.add_attachments(fid, [src1, src2])
        assert added["added"] == 2

        stored_full = tmp_path / added["attachments"][0]["filename"]
        os.remove(stored_full)

        r = api.list_firearms()
        assert r["ok"], r
        firearm = next(f for f in r["firearms"] if f["id"] == fid)
        assert firearm["attachment_count"] == 2
        assert firearm["attachment_missing"] == 1
    finally:
        api.close_conn()


# ─────────────────────────────────────────────────────────────
#  save_attachment_copy
# ─────────────────────────────────────────────────────────────
def test_save_attachment_copy_reports_missing_without_opening_dialog(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        src = _make_file(tmp_path / "src" / "receipt.pdf")
        added = api.add_attachments(fid, [src])
        attachment_id = added["attachments"][0]["id"]
        os.remove(tmp_path / added["attachments"][0]["filename"])

        class _NoDialogWindow:
            def create_file_dialog(self, *args, **kwargs):
                raise AssertionError("dialog should not be opened when the file is missing")

        api._window = _NoDialogWindow()
        r = api.save_attachment_copy(attachment_id)
        assert r["ok"] is False
        assert r["missing"] is True
        assert "receipt.pdf" in r["error"]
    finally:
        api.close_conn()


def test_save_attachment_copy_writes_the_file_to_the_chosen_path(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        src = _make_file(tmp_path / "src" / "receipt.pdf", b"original-bytes")
        added = api.add_attachments(fid, [src])
        attachment_id = added["attachments"][0]["id"]

        target = tmp_path / "saved" / "receipt copy.pdf"
        os.makedirs(target.parent, exist_ok=True)

        class _StubWindow:
            def create_file_dialog(self, *args, **kwargs):
                return str(target)

        api._window = _StubWindow()
        r = api.save_attachment_copy(attachment_id)
        assert r["ok"], r
        assert r["path"] == str(target)
        assert target.exists()
        assert target.read_bytes() == b"original-bytes"
    finally:
        api.close_conn()


def test_save_attachment_copy_is_dated_when_saved(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        src = _make_file(tmp_path / "src" / "receipt.pdf", b"original-bytes")
        os.utime(src, (1_000_000, 1_000_000))
        added = api.add_attachments(fid, [src])["attachments"][0]
        target = tmp_path / "copy.pdf"

        class _StubWindow:
            def create_file_dialog(self, *args, **kwargs):
                return str(target)

        api._window = _StubWindow()
        assert api.save_attachment_copy(added["id"])["ok"]

        assert abs(time.time() - target.stat().st_mtime) < 60
        assert (tmp_path / added["filename"]).stat().st_mtime == 1_000_000
    finally:
        api.close_conn()


def test_save_attachment_copy_default_name_has_no_doubled_extension(tmp_path, monkeypatch):
    # The default label already carries the source extension, so the offered
    # save name must be "guide.md", never "guide.md.md".
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        src = _make_file(tmp_path / "src" / "guide.md", b"body")
        added = api.add_attachments(fid, [src])
        attachment_id = added["attachments"][0]["id"]

        captured = {}
        target = tmp_path / "saved" / "guide.md"
        os.makedirs(target.parent, exist_ok=True)

        class _CapturingWindow:
            def create_file_dialog(self, *args, **kwargs):
                captured["save_filename"] = kwargs.get("save_filename")
                return str(target)

        api._window = _CapturingWindow()
        r = api.save_attachment_copy(attachment_id)
        assert r["ok"], r
        assert captured["save_filename"] == "guide.md"
    finally:
        api.close_conn()


def test_save_attachment_copy_respects_a_user_chosen_extension(tmp_path, monkeypatch):
    # If the user names the copy with a different extension in the save
    # dialog, keep their name as typed instead of appending the original
    # extension and producing "notes.txt.pdf".
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        src = _make_file(tmp_path / "src" / "receipt.pdf", b"pdf-bytes")
        added = api.add_attachments(fid, [src])
        attachment_id = added["attachments"][0]["id"]

        target = tmp_path / "saved" / "notes.txt"
        os.makedirs(target.parent, exist_ok=True)

        class _StubWindow:
            def create_file_dialog(self, *args, **kwargs):
                return str(target)

        api._window = _StubWindow()
        r = api.save_attachment_copy(attachment_id)
        assert r["ok"], r
        assert r["path"] == str(target)
        assert target.exists()
        assert not (tmp_path / "saved" / "notes.txt.pdf").exists()
    finally:
        api.close_conn()


def test_save_attachment_copy_failure_keeps_previous_file(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        src = _make_file(tmp_path / "src" / "receipt.pdf", b"original-bytes")
        attachment_id = api.add_attachments(fid, [src])["attachments"][0]["id"]

        target = tmp_path / "saved" / "receipt.pdf"
        os.makedirs(target.parent)
        target.write_bytes(b"previous file")

        class _StubWindow:
            def create_file_dialog(self, *args, **kwargs):
                return str(target)

        def failing_copy(full_path, dest_path):
            with open(dest_path, "wb") as out:
                out.write(b"partial")
            raise OSError("forced copy failure")

        api._window = _StubWindow()
        monkeypatch.setattr(storage.current(), "export_file", failing_copy)

        assert api.save_attachment_copy(attachment_id)["ok"] is False
        assert target.read_bytes() == b"previous file"
        assert os.listdir(target.parent) == ["receipt.pdf"]
    finally:
        api.close_conn()


def test_save_attachment_copy_refuses_the_apps_own_stored_file(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    try:
        fid = api.create_firearm("Glock", "19")["firearm_id"]
        src = _make_file(tmp_path / "src" / "receipt.pdf", b"original-bytes")
        added = api.add_attachments(fid, [src])["attachments"][0]
        stored = tmp_path / added["filename"]
        os.utime(stored, (1_000_000_000, 1_000_000_000))

        class _StubWindow:
            def create_file_dialog(self, *args, **kwargs):
                return str(stored)

        api._window = _StubWindow()

        assert api.save_attachment_copy(added["id"]) == {"ok": False, "error": paths.STORED_FILE_ERROR}
        assert stored.read_bytes() == b"original-bytes"
        assert stored.stat().st_mtime == 1_000_000_000
    finally:
        api.close_conn()
