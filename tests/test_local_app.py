"""scripts/local_app.py, which refresh.bat runs, and refresh.bat itself."""

import importlib.util
import io
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("local_app", ROOT / "scripts" / "local_app.py")
la = importlib.util.module_from_spec(spec)
spec.loader.exec_module(la)


@pytest.fixture
def dist(tmp_path, monkeypatch):
    monkeypatch.setattr(la, "DIST", tmp_path / "dist")
    return tmp_path / "dist"


def pages(tmp_path, monkeypatch, names=("index.html", "assets/a.js")):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in names:
            z.writestr(n, n)
    (tmp_path / "ui.zip").write_bytes(buf.getvalue())
    monkeypatch.setattr(la, "UI_ZIP", (tmp_path / "ui.zip").as_uri())


def test_pages_are_downloaded_once_per_version(dist, tmp_path, monkeypatch):
    pages(tmp_path, monkeypatch)
    la.ensure_ui()
    assert (dist / "assets" / "a.js").exists()
    monkeypatch.setattr(la, "download_ui", lambda: pytest.fail("downloaded again"))
    la.ensure_ui()


def test_old_pages_are_used_when_offline(dist, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(la, "UI_ZIP", (tmp_path / "none.zip").as_uri())
    monkeypatch.setattr(la, "build_ui", lambda: False)
    with pytest.raises(SystemExit, match="internet"):
        la.ensure_ui()
    dist.mkdir()
    (dist / "index.html").write_text("old")
    la.ensure_ui()
    assert "last time" in capsys.readouterr().out


def test_a_wrong_download_does_not_replace_the_pages(dist, tmp_path, monkeypatch):
    pages(tmp_path, monkeypatch, names=("something.txt",))
    dist.mkdir()
    (dist / "index.html").write_text("old")
    assert la.download_ui() is False and (dist / "index.html").read_text() == "old"


def test_nothing_on_the_port(monkeypatch):
    monkeypatch.setattr(la, "PORT", 1)
    assert la.app_running() is False


def test_another_program_on_the_port(monkeypatch):
    monkeypatch.setattr(la, "call", lambda *a, **k: {"info": {"title": "Other"}})
    with pytest.raises(SystemExit, match="Another program"):
        la.app_running()


def test_failed_refresh_is_reported(monkeypatch, capsys):
    monkeypatch.setattr(la.time, "sleep", lambda s: None)
    replies = iter([{"id": "x"}, {"status": "running"}, {"status": "error", "error": "no net"}])
    monkeypatch.setattr(la, "call", lambda *a, **k: next(replies))
    assert la.refresh() is False
    assert "no net" in capsys.readouterr().out


def test_batch_file_has_windows_line_endings_and_plain_text():
    raw = (ROOT / "refresh.bat").read_bytes()
    assert raw.count(b"\n") == raw.count(b"\r\n") > 20
    raw.decode("ascii")
