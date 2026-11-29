import inspect
import os

from sfl.api import Api
from sfl.services import readme


def test_open_readme_opens_fixed_path(monkeypatch, tmp_path):
    path = tmp_path / "README.txt"
    path.write_text("README", encoding="utf-8")
    opened = []
    monkeypatch.setattr(readme, "app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(readme.os, "startfile", opened.append)

    assert readme.open_readme(lambda _: None) == {"ok": True}
    assert opened == [os.path.join(tmp_path, "README.txt")]


def test_open_readme_missing_file(monkeypatch, tmp_path):
    logs = []
    opened = []
    monkeypatch.setattr(readme, "app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(readme.os, "startfile", opened.append)

    result = readme.open_readme(logs.append)

    assert result == {"ok": False, "error": "The README file isn't in the app folder."}
    assert opened == []
    assert logs == ["View README: README.txt not found in the app folder"]


def test_open_readme_open_fails(monkeypatch, tmp_path):
    path = tmp_path / "README.txt"
    path.write_text("README", encoding="utf-8")
    logs = []
    monkeypatch.setattr(readme, "app_dir", lambda: str(tmp_path))

    def fail(_):
        raise OSError(5, "Access is denied", str(path))

    monkeypatch.setattr(readme.os, "startfile", fail)

    result = readme.open_readme(logs.append)

    assert result == {"ok": False, "error": "Couldn't open the README file."}
    assert len(logs) == 1
    assert str(tmp_path) not in logs[0]


def test_api_open_readme_takes_no_path():
    assert tuple(inspect.signature(Api.open_readme).parameters) == ("self",)


def test_readme_network_paragraph_names_startup_setting():
    readme_text = os.path.join(os.path.dirname(os.path.dirname(__file__)), "README.md")
    with open(readme_text, encoding="utf-8") as readme_file:
        lines = readme_file.read().splitlines()
    network_line = next(line for line in lines if line.startswith("- **Network use.**"))

    assert "Check for updates at startup" in network_line
    assert "Help > Check for updates" in network_line
    assert not any("bottom bar" in line for line in lines)
