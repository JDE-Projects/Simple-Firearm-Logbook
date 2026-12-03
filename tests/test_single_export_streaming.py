"""Regression coverage for streaming single-firearm HTML exports."""
import zipfile

import pytest

import simple_firearm_logbook as app
from sfl import paths, storage
from sfl.db import _firearm_row_to_dict
from sfl.render_html import _build_single_export_html
from sfl.services import export, photos


class _Dialog:
    def __init__(self, path):
        self.path = path

    def create_file_dialog(self, *args, **kwargs):
        return self.path


def _insert_firearm(conn):
    conn.execute(
        "INSERT INTO firearms (log_number, make, model, created_at, updated_at) "
        "VALUES ('00001', 'Glock', '19', '', '')"
    )
    return conn.execute("SELECT id FROM firearms WHERE log_number='00001'").fetchone()["id"]


def _insert_photo(conn, firearm_id, filename, seq, is_primary=False):
    conn.execute(
        "INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, ?, ?, ?)",
        (firearm_id, filename, seq, is_primary),
    )


def _single_export_data(tmp_path, monkeypatch, photo_count=2, missing=False):
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    conn = app.open_db(str(tmp_path / "test.db"))
    firearm_id = _insert_firearm(conn)
    for seq in range(1, photo_count + 1):
        filename = f"photos/00001_{seq}.jpg"
        _insert_photo(conn, firearm_id, filename, seq, seq == 1)
        (tmp_path / "photos").mkdir(exist_ok=True)
        (tmp_path / filename).write_bytes(b"\xff\xd8\xffphoto-" + str(seq).encode())
    if missing:
        _insert_photo(conn, firearm_id, "photos/missing.jpg", photo_count + 1)
    attachment = "attachments/00001_1.pdf"
    conn.execute(
        "INSERT INTO attachments (firearm_id, filename, label, seq, size_bytes) VALUES (?, ?, ?, 1, ?)",
        (firearm_id, attachment, "receipt.pdf", len(b"document")),
    )
    (tmp_path / "attachments").mkdir(exist_ok=True)
    (tmp_path / attachment).write_bytes(b"document")
    conn.commit()
    return conn, firearm_id


def _expected_html(conn, firearm_id):
    row = conn.execute("SELECT * FROM firearms WHERE id=?", (firearm_id,)).fetchone()
    firearm = _firearm_row_to_dict(row)
    photo_rows = photos._get_photos(conn, firearm_id)
    attachments = export._get_attachments(conn, firearm_id)
    return _build_single_export_html(
        firearm, [photos._photo_with_data(photo) for photo in photo_rows], attachments
    )


def test_single_html_export_bytes_unchanged(tmp_path, monkeypatch):
    conn, firearm_id = _single_export_data(tmp_path, monkeypatch, missing=True)
    try:
        expected = _expected_html(conn, firearm_id)
        expected_path = tmp_path / "expected.html"
        with open(expected_path, "w", encoding="utf-8") as out:
            out.write(expected)
        destination = tmp_path / "export.html"
        result = export.export_single_html(conn, _Dialog(str(destination)), lambda _: None, firearm_id)
        assert result["ok"], result
        written = destination.read_bytes()
        assert written == expected_path.read_bytes()
        assert written.decode("utf-8").count("Photo file missing") == 1
    finally:
        conn.close()


def test_single_zip_export_html_entry_unchanged(tmp_path, monkeypatch):
    conn, firearm_id = _single_export_data(tmp_path, monkeypatch, missing=True)
    try:
        expected = _expected_html(conn, firearm_id).encode("utf-8")
        destination = tmp_path / "export.zip"
        result = export._export_single_backup_zip_internal(conn, _Dialog(str(destination)), lambda _: None, firearm_id)
        assert result["ok"], result
        with zipfile.ZipFile(destination) as archive:
            assert archive.read("00001.html") == expected
            assert set(archive.namelist()) == {
                "00001.html", "00001_1.jpg", "00001_2.jpg", "attachments/00001_1.pdf",
            }
    finally:
        conn.close()


@pytest.mark.parametrize("action, suffix", [
    (export.export_single_html, ".html"),
    (export._export_single_backup_zip_internal, ".zip"),
])
def test_single_exports_read_one_photo_at_a_time(tmp_path, monkeypatch, action, suffix):
    conn, firearm_id = _single_export_data(tmp_path, monkeypatch, photo_count=3)
    events = []
    original_writer = export._write_single_export_html

    def photo_data_uri(photo):
        uri = f"data:test,{photo['seq']}"
        events.append(f"read {photo['seq']}")
        return uri

    class _TrackingOutput:
        def __init__(self, out):
            self.out = out

        def write(self, text):
            if "data:test," in text:
                events.append(f"write {text.split('data:test,', 1)[1][0]}")
            return self.out.write(text)

    def tracking_writer(out, firearm, photo_rows, attachments, photo_uri):
        return original_writer(_TrackingOutput(out), firearm, photo_rows, attachments, photo_uri)

    monkeypatch.setattr(export, "_photo_data_uri", photo_data_uri)
    monkeypatch.setattr(export, "_write_single_export_html", tracking_writer)
    try:
        result = action(conn, _Dialog(str(tmp_path / f"export{suffix}")), lambda _: None, firearm_id)
        assert result["ok"], result
        assert events == ["read 1", "write 1", "read 2", "write 2", "read 3", "write 3"]
    finally:
        conn.close()


def test_single_export_photo_read_failure_shows_missing(tmp_path, monkeypatch):
    conn, firearm_id = _single_export_data(tmp_path, monkeypatch)
    destination = tmp_path / "export.html"
    failing_path = str(tmp_path / "photos/00001_2.jpg")
    original_read_bytes = storage.current().read_bytes

    def fail_one_photo(path):
        if path == failing_path:
            raise OSError("unreadable")
        return original_read_bytes(path)

    monkeypatch.setattr(storage.current(), "read_bytes", fail_one_photo)
    try:
        result = export.export_single_html(conn, _Dialog(str(destination)), lambda _: None, firearm_id)
        assert result["ok"], result
        text = destination.read_text(encoding="utf-8")
        assert "00001_2.jpg<br><span>Photo file missing</span>" in text
        assert "data:image/jpeg;base64," in text
    finally:
        conn.close()


def test_build_single_export_html_unchanged():
    firearm = {
        "log_number": "00042", "make": "Acme", "model": "Model X", "firearm_type": "Pistol",
        "sub_type": "", "caliber": "9mm", "serial_number": "S<&", "acquisition_date": "2026-01-02",
        "acquired_from": "Shop", "purchase_price": "123.45", "estimated_value": "", "insured_value": "",
        "storage_location": "", "held_in_trust": False, "trust_name": "", "is_nfa": False,
        "nfa_form_type": "", "nfa_stamp_date": "", "disposition_status": "Owned",
        "disposition_date": "", "disposition_to": "", "disposition_address": "", "disposition_amount": "",
        "disposition_notes": "", "notes": "Line one\nLine <two>",
    }
    photos_with_data = [
        {"filename": "photos/first.jpg", "is_primary": True, "data_uri": "data:image/jpeg;base64,AAA"},
        {"filename": "photos/missing.png", "is_primary": False, "data_uri": None},
    ]
    attachments = [{"label": "Receipt <1>", "size_bytes": 1024}]
    expected = '''<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>00042 - Acme Model X</title>
<style>
* { box-sizing: border-box; }
body { font-family: Georgia, 'Times New Roman', serif; background:#f5f5f2; color:#1a1a1a; margin:0; padding:24px; }
.report { max-width: 900px; margin: 0 auto; }
h1 { font-size: 22px; margin-bottom:4px; }
.report-meta { color:#555; font-size:12px; margin-bottom:24px; }
.firearm-card { background:#ffffff; border:1px solid #ddd; border-radius:8px; padding:20px 24px; margin-bottom:24px; }
.identity-block h2 { margin:0 0 2px; font-size:19px; }
.log-num { color:#666; font-size:12.5px; margin-bottom:12px; font-family: 'Courier New', monospace; }
table.id-table { border-collapse: collapse; width:100%; margin-bottom: 6px; }
table.id-table th { text-align:left; width:180px; padding:4px 10px 4px 0; color:#555; font-size:12.5px; font-weight:600; vertical-align:top; }
table.id-table td { padding:4px 0; font-size:13px; vertical-align:top; }
.disposition-block { margin-top:16px; padding-top:14px; border-top:1px solid #ddd; }
.disposition-block h3 { margin:0 0 8px; font-size:14px; color:#a33; }
.notes-block { margin-top:16px; padding-top:14px; border-top:1px solid #ddd; }
.notes-block h3 { margin:0 0 6px; font-size:14px; }
.notes-block p { font-size:13px; line-height:1.5; white-space:pre-wrap; margin:0; }
.photo-block { margin-top:16px; padding-top:14px; border-top:1px solid #ddd; }
.photo-block h3 { margin:0 0 10px; font-size:14px; }
.photo-grid { display:grid; grid-template-columns: repeat(3, 1fr); gap:10px; }
.photo-item { border:1px solid #ddd; border-radius:6px; overflow:hidden; background:#fafafa; text-align:center; font-size:11px; color:#777; padding:6px; }
.photo-item img { width:100%; height:auto; display:block; border-radius:4px; }
.photo-item.missing { padding:24px 8px; }
.photo-item.primary { border-color:#b8935a; }
.document-block { margin-top:16px; padding-top:14px; border-top:1px solid #ddd; }
.document-block h3 { margin:0 0 8px; font-size:14px; }
.document-list { margin:0; padding-left:18px; font-size:13px; line-height:1.7; }
.doc-size { color:#777; font-size:12px; }

@media print {
  body { background:#ffffff !important; color:#111 !important; }
  .firearm-card { page-break-before: always; border:none; box-shadow:none; }
  .firearm-card:first-child { page-break-before: avoid; }
  .identity-block, .notes-block, .disposition-block, .photo-block, .document-block { break-inside: avoid; page-break-inside: avoid; }
  .photo-grid { grid-template-columns: repeat(2, 1fr) !important; }
  .photo-grid img { max-width: 260px !important; max-height: 260px !important; }
}
</style>
</head><body>
<div class="report">
<div class="firearm-card">
    <div class="identity-block">
      <h2>Acme Model X</h2>
      <div class="log-num">Log #00042</div>
      <table class="id-table">
        <tr><th>Type</th><td>Pistol</td></tr>
        <tr><th>Sub-Type</th><td>Not set</td></tr>
        <tr><th>Caliber</th><td>9mm</td></tr>
        <tr><th>Serial Number</th><td>S&lt;&amp;</td></tr>
        <tr><th>Acquisition Date</th><td>2026-01-02</td></tr>
        <tr><th>Acquired From</th><td>Shop</td></tr>
        <tr><th>Purchase Price</th><td>$123.45</td></tr>
        <tr><th>Estimated Value</th><td>Not set</td></tr>
        <tr><th>Insured Value</th><td>Not set</td></tr>
        <tr><th>Storage Location</th><td>Not set</td></tr>
       \x20
      </table>
    </div>
    <div class="notes-block"><h3>Notes</h3><p>Line one<br>Line &lt;two&gt;</p></div><div class="photo-block"><h3>Photos</h3><div class="photo-grid"><div class="photo-item primary"><img src="data:image/jpeg;base64,AAA" alt="Photo"></div><div class="photo-item missing">missing.png<br><span>Photo file missing</span></div></div></div><div class="document-block"><h3>Documents</h3><ul class="document-list"><li>Receipt &lt;1&gt; <span class="doc-size">(1 KB)</span></li></ul></div></div>
</div>
</body></html>'''
    assert _build_single_export_html(firearm, photos_with_data, attachments) == expected
