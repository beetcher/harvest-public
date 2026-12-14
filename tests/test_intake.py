"""Order 009: harvest_db.intake on made-up zips in temporary folders standing in for Downloads, the inbox and
a streamed Google Drive. No real chat content; nothing outside tmp_path is touched."""

import json
import zipfile
from datetime import datetime, timezone

import pytest

from harvest_db import intake

WHEN = datetime(2026, 12, 12, 16, 55, tzinfo=timezone.utc)


def make_zip(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return path


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    downloads = home / "Downloads"
    drive_root = home / "Library" / "CloudStorage" / "GoogleDrive-someone" / "My Drive"
    for d in (downloads, drive_root):
        d.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("HARVEST_DOWNLOADS", str(downloads))
    monkeypatch.setenv("HARVEST_INTAKE_INBOX", str(tmp_path / "inbox"))
    monkeypatch.setenv("HARVEST_DRIVE_ROOT", str(home / "Library" / "CloudStorage" / "GoogleDrive-*" / "My Drive"))
    monkeypatch.setenv("HARVEST_INTAKE_LEDGER", str(home / ".harvest" / "intake.json"))
    make_zip(downloads / "abc123-2026-12-04.zip", {"conversations-000.json": "[]", "export_manifest.json": "{}",
                                                   "file-x.dat": "made-up bytes"})
    make_zip(downloads / "claude-data.zip", {"conversations.json": "[]", "users.json": "[]"})
    (downloads / "half.zip").write_bytes(b"PK\x03\x04 not finished")
    make_zip(downloads / "photos.zip", {"a.txt": "not an export"})
    return {"home": home, "downloads": downloads, "drive": drive_root / "AI Session History" / "OpenAI",
            "inbox": tmp_path / "inbox", "ledger": home / ".harvest" / "intake.json", "s": intake.settings()}


def run(env, answer=True, **kw):
    lines = []
    picked = intake.run_once(env["s"], ask=lambda _: answer, clock=lambda: WHEN, out=lines.append, **kw)
    return picked, "\n".join(lines)


def listing(env):
    return {k: sorted(p.name for p in env[k].glob("*")) if env[k].exists() else []
            for k in ("downloads", "drive", "inbox")}


def test_pickup_copies_verifies_moves_records(env):
    original = (env["downloads"] / "abc123-2026-12-04.zip").read_bytes()
    picked, out = run(env)
    name = "0001-chatgpt-2026-12-12-1655.zip"
    assert [e["serial"] for e in picked] == ["0001"]
    assert (env["drive"] / name).read_bytes() == original
    assert (env["inbox"] / name).read_bytes() == original
    assert listing(env)["downloads"] == ["claude-data.zip", "half.zip", "photos.zip"]   # left where they are
    entry = json.loads(env["ledger"].read_text())["entries"][0]
    assert entry["status"] == "waiting" and entry["original_name"] == "abc123-2026-12-04.zip"
    assert entry["size"] == len(original) and entry["drive_path"].endswith(name)
    assert "Claude export" in out and "still downloading" in out and "photos.zip" not in out
    assert "python -m harvest_db.import_zip" in out and "Drive copies on this disk" in out

    picked, out = run(env)                                       # second run: nothing new
    assert picked == [] and "known" not in out
    (env["downloads"] / "again.zip").write_bytes((env["inbox"] / name).read_bytes())
    picked, out = run(env)                                       # same bytes downloaded again: known
    assert picked == [] and "already picked up as 0001" in out
    assert "again.zip" in listing(env)["downloads"]


def test_no_and_dry_run_change_nothing(env):
    before = listing(env)
    assert run(env, answer=False)[0] == []
    assert run(env, dry_run=True)[0] == []
    assert listing(env) == before and not env["ledger"].exists()


def test_serial_counts_up_and_never_overwrites(env):
    run(env)
    make_zip(env["downloads"] / "def456.zip", {"conversations-000.json": "[1]", "export_manifest.json": "{}"})
    (env["drive"] / "0002-chatgpt-2026-12-12-1655.zip").write_bytes(b"someone else's file")
    picked, out = run(env)
    assert picked == [] and "already exists" in out
    assert (env["downloads"] / "def456.zip").exists()
    assert (env["drive"] / "0002-chatgpt-2026-12-12-1655.zip").read_bytes() == b"someone else's file"
    (env["drive"] / "0002-chatgpt-2026-12-12-1655.zip").rename(env["drive"] / "moved-aside.zip")
    picked, _ = run(env)
    assert [e["serial"] for e in picked] == ["0002"]


def test_low_space_leaves_download(env, monkeypatch):
    monkeypatch.setattr(intake.shutil, "disk_usage", lambda p: type("U", (), {"free": 10})())
    picked, out = run(env)
    assert picked == [] and "needed" in out
    assert (env["downloads"] / "abc123-2026-12-04.zip").exists() and listing(env)["drive"] == []


def test_drive_missing_mirrored_or_two_accounts_stops(env):
    cloud = env["home"] / "Library" / "CloudStorage"
    (cloud / "GoogleDrive-other" / "My Drive").mkdir(parents=True)
    with pytest.raises(intake.Stop, match="2 Google Drive accounts"):
        run(env)
    for d in sorted(cloud.glob("GoogleDrive-*/My Drive")):
        d.rename(d.parent / "gone")
    with pytest.raises(intake.Stop, match="Stream files"):
        run(env)
    (env["home"] / "My Drive").mkdir()
    with pytest.raises(intake.Stop, match="mirrored"):
        run(env)
    assert (env["downloads"] / "abc123-2026-12-04.zip").exists() and not env["ledger"].exists()


def test_zip_already_imported_is_known(env, tmp_path, monkeypatch):
    """Order 011: intake asks the importer's register too, so an imported zip is never picked up again."""
    from harvest_db import db
    monkeypatch.setenv("HARVEST_DB", str(tmp_path / "lib" / "harvest.db"))
    c = db.connect(db.db_path())
    c.execute("INSERT INTO imports (platform, source_path, source_sha256, importer_version, status) "
              "VALUES ('chatgpt', 'x.zip', ?, 't', 'done')", (intake.sha256(env["downloads"] / "abc123-2026-12-04.zip"),))
    c.commit()
    c.close()
    picked, out = run(env)
    assert picked == [] and "already imported (import 1)" in out
    assert "abc123-2026-12-04.zip" in listing(env)["downloads"]
