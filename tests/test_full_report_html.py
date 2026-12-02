"""The full export report header counts firearms in plain singular or plural."""
import pytest

import simple_firearm_logbook as app
from sfl import paths
from sfl.db import _firearm_row_to_dict
from sfl.render_html import _build_full_report_html


def _firearms(tmp_path, monkeypatch, count):
    monkeypatch.setattr(paths, "app_dir", lambda: str(tmp_path))
    conn = app.open_db(str(tmp_path / "test.db"))
    for i in range(count):
        conn.execute(
            "INSERT INTO firearms (log_number, make, model, created_at, updated_at) "
            "VALUES (?, 'Glock', '19', '', '')",
            (f"{i + 1:05d}",),
        )
    rows = conn.execute("SELECT * FROM firearms ORDER BY id").fetchall()
    conn.close()
    return [_firearm_row_to_dict(r) for r in rows]


@pytest.mark.parametrize("count, expected", [
    (0, "0 firearms</div>"),
    (1, "1 firearm</div>"),
    (3, "3 firearms</div>"),
])
def test_report_header_firearm_count(tmp_path, monkeypatch, count, expected):
    firearms = _firearms(tmp_path, monkeypatch, count)
    html = _build_full_report_html(firearms, {}, {})
    assert expected in html
    assert "firearm(s)" not in html
