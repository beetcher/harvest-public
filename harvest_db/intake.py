"""Pick up new export downloads, keep a copy in Google Drive (order 009).

    python -m harvest_db.intake [--watch] [--dry-run] [--recipe PATH]

Looks in Downloads for a new ChatGPT export zip, shows it and asks y/N. On yes: checks free space, copies it
to "<Drive>/AI Session History/OpenAI/NNNN-chatgpt-YYYY-MM-DD-HHMM.zip", checks the copy's sha256, moves the
original into the inbox (data/inbox/) under the same name, and records it in ~/.harvest/intake.json with
status "waiting". Processing is a stub: the command is printed, not run. Nothing is ever overwritten or
deleted, apart from this run's own copy when a later step of the same pickup fails.

Google Drive is used through Drive for desktop in streaming mode (~/Library/CloudStorage/GoogleDrive-*/).
No API, no keys. Folder settings are in the recipe's [intake] section; each has an environment override.
"""

import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import tomllib

from harvest_db.import_zip import registered

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RECIPE = ROOT / "recipes" / "exchange-v1.toml"
PLATFORM_FOLDER = {"chatgpt": "OpenAI"}
CHATGPT_CONV = re.compile(r"^conversations-\d+\.json$")
STREAM_FIX = ('Open Google Drive > Settings > Google Drive > choose "Stream files", then run again. '
              "(This tool does not change Drive's settings.)")
DEFAULTS = {"downloads": "~/Downloads", "inbox": "data/inbox",
            "drive_root": "~/Library/CloudStorage/GoogleDrive-*/My Drive", "drive_folder": "AI Session History",
            "ledger": "~/.harvest/intake.json", "watch_seconds": 60, "spare_gb": 1}
ENV = {"downloads": "HARVEST_DOWNLOADS", "inbox": "HARVEST_INTAKE_INBOX", "drive_root": "HARVEST_DRIVE_ROOT",
       "ledger": "HARVEST_INTAKE_LEDGER"}


class Stop(Exception):
    """A problem that stops the run before any zip is touched."""


# --- settings --------------------------------------------------------------------------

def settings(recipe: str | Path | None = None) -> dict:
    p = Path(recipe).expanduser() if recipe else DEFAULT_RECIPE
    with open(p, "rb") as f:
        s = {**DEFAULTS, **tomllib.load(f).get("intake", {})}
    for key, var in ENV.items():
        if os.environ.get(var):
            s[key] = os.environ[var]
    for key in ("downloads", "inbox", "ledger"):
        path = Path(s[key]).expanduser()
        s[key] = path if path.is_absolute() else ROOT / path
    return s


def find_drive(s: dict) -> Path:
    """The one streamed Drive root, or Stop. Never prints the account name."""
    pattern = str(Path(s["drive_root"]).expanduser())
    found = [Path(m) for m in sorted(glob.glob(pattern)) if Path(m).is_dir()]
    if len(found) > 1:
        raise Stop(f"Found {len(found)} Google Drive accounts under ~/Library/CloudStorage. Set HARVEST_DRIVE_ROOT "
                   "to the one 'My Drive' folder to use, then run again. Nothing was touched.")
    if not found:
        if (Path.home() / "My Drive").is_dir():
            raise Stop("Google Drive looks mirrored (~/My Drive), not streamed. " + STREAM_FIX)
        raise Stop("Google Drive's streamed folder was not found under ~/Library/CloudStorage. " + STREAM_FIX)
    return found[0]


# --- zips --------------------------------------------------------------------------------

def _names(z: zipfile.ZipFile) -> set[str]:
    names = [n for n in z.namelist() if n and not n.endswith("/")]
    tops = {n.split("/", 1)[0] for n in names}
    if len(tops) == 1 and all("/" in n for n in names):
        cut = len(tops.pop()) + 1
        return {n[cut:] for n in names}
    return set(names)


def classify(path: Path) -> str:
    """chatgpt, claude, downloading (will not open) or other."""
    try:
        with zipfile.ZipFile(path) as z:
            names = _names(z)
    except (zipfile.BadZipFile, OSError):
        return "downloading"
    if "export_manifest.json" in names and any(CHATGPT_CONV.match(n) for n in names):
        return "chatgpt"
    if "conversations.json" in names and "users.json" in names:
        return "claude"
    return "other"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def local(ts: float) -> datetime:
    """A timestamp as this Mac's local time (pickup names use local time)."""
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone()


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1000
    return f"{n:.2f} GB"


# --- ledger ------------------------------------------------------------------------------

def load_ledger(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return json.loads(path.read_text()).get("entries", [])


def save_ledger(path: Path, entries: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"entries": entries}, indent=2) + "\n")
    tmp.replace(path)


def cache_report(entries: list[dict]) -> list[str]:
    """For each pickup, whether its Drive copy still takes local disk blocks."""
    lines = []
    for e in entries:
        p = Path(e["drive_path"])
        if not p.exists():
            lines.append(f"  {e['serial']}: Drive copy not found at its recorded place")
            continue
        held = p.stat().st_blocks * 512
        lines.append(f"  {e['serial']}: Drive copy holds {human(held)} on this disk" if held else
                     f"  {e['serial']}: Drive copy is not held on this disk")
    if any("holds" in line for line in lines):
        lines.append("  To free it: in Finder, right-click the file in Google Drive > Remove download.")
    return lines


# --- one pass ----------------------------------------------------------------------------

def ask_tty(prompt: str) -> bool:
    try:
        return input(prompt).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def run_once(s: dict, ask=ask_tty, dry_run: bool = False, clock=None, seen: dict | None = None,
             out=print, report_cache: bool = True) -> list[dict]:
    """One look in Downloads. Returns the ledger entries picked up in this pass.

    seen (used by --watch) remembers hashes and declined zips by (path, size, mtime) so a watch neither
    re-hashes nor re-asks about the same file."""
    seen = {} if seen is None else seen
    clock = clock or (lambda: local(time.time()))
    drive = find_drive(s)
    entries = load_ledger(s["ledger"])
    known = {e["sha256"]: e for e in entries}
    picked = []

    def once(key, line):
        if ("said", key, line) not in seen:
            seen[("said", key, line)] = True
            out(line)

    zips = sorted(p for p in s["downloads"].glob("*.zip") if p.is_file())
    for z in zips:
        st = z.stat()
        key = (str(z), st.st_size, st.st_mtime)
        kind = classify(z)
        if kind == "downloading":
            once(key, f"skip  {z.name}: will not open yet (still downloading?)")
            continue
        if kind == "claude":
            once(key, f"skip  {z.name}: a Claude export; Claude handling is not built yet, left where it is")
            continue
        if kind != "chatgpt":
            continue
        digest = seen.get(("sha", key)) or sha256(z)
        seen[("sha", key)] = digest
        if digest in known:
            once(key, f"known {z.name}: already picked up as {known[digest]['serial']}")
            continue
        reg = registered(digest)   # order 011: the importer's register too
        if reg and reg[1] == "done":
            once(key, f"known {z.name}: already imported (import {reg[0]}); left where it is")
            continue
        if seen.get(("declined", key)):
            continue
        when = clock()
        serial = f"{max([int(e['serial']) for e in entries] + [0]) + 1:04d}"
        new_name = f"{serial}-chatgpt-{when:%Y-%m-%d-%H%M}.zip"
        drive_dir = drive / s["drive_folder"] / PLATFORM_FOLDER["chatgpt"]
        out(f"new   {z.name}  {human(st.st_size)}  downloaded {local(st.st_mtime):%Y-%m-%d %H:%M}"
            f"  ->  {new_name}")
        if dry_run:
            out(f"      dry run: would copy to Drive {s['drive_folder']}/{PLATFORM_FOLDER['chatgpt']}/ and move to "
                f"{s['inbox']}")
            continue
        if not ask(f"Pick up {z.name} as {new_name}? [y/N] "):
            out("      left as it is")
            seen[("declined", key)] = True
            continue
        entry = pick_up(s, z, digest, st.st_size, serial, new_name, when, drive_dir, out)
        if entry:
            entries.append(entry)
            known[digest] = entry
            save_ledger(s["ledger"], entries)
            picked.append(entry)
            out(f"      recorded {serial} (waiting). Processing is not built yet; it would be:")
            out(f"      python -m harvest_db.import_zip {entry['inbox_path']}")
    if report_cache and entries:
        out("Drive copies on this disk:")
        for line in cache_report(entries):
            out(line)
    return picked


def pick_up(s, z: Path, digest, size, serial, new_name, when, drive_dir: Path, out) -> dict | None:
    """Space check, copy to Drive, verify, move to the inbox. On any failure the download stays put."""
    inbox = s["inbox"]
    inbox.mkdir(parents=True, exist_ok=True)
    drive_dst, inbox_dst = drive_dir / new_name, inbox / new_name
    for dst in (drive_dst, inbox_dst):
        if dst.exists():
            out(f"      stop: {dst.name} already exists in {dst.parent.name}/; nothing overwritten, download left")
            return None
    need = size + int(float(s["spare_gb"]) * 1e9)
    if inbox.stat().st_dev != z.parent.stat().st_dev:
        need += size                                   # the move to the inbox is a copy, not a rename
    free = shutil.disk_usage(z.parent).free
    if free < need:
        out(f"      stop: {human(free)} free, {human(need)} needed (Drive holds the file locally until it "
            "uploads). Download left where it was.")
        return None
    made_copy = False
    try:
        drive_dir.mkdir(parents=True, exist_ok=True)
        with open(z, "rb") as src, open(drive_dst, "xb") as dst:
            made_copy = True
            shutil.copyfileobj(src, dst, 1 << 20)
        if sha256(drive_dst) != digest:
            raise OSError("the Drive copy's sha256 does not match the download")
        out(f"      copied to Drive {s['drive_folder']}/{drive_dir.name}/{new_name} (sha256 checked)")
        shutil.move(str(z), str(inbox_dst))
    except OSError as e:
        out(f"      stop: {e}. Download left where it was.")
        if made_copy and drive_dst.exists():
            drive_dst.unlink()                         # only this run's own copy
        if inbox_dst.exists() and z.exists():
            inbox_dst.unlink()                         # a half-finished move across disks
        return None
    out(f"      moved to {inbox_dst}")
    return {"serial": serial, "platform": "chatgpt", "sha256": digest, "size": size, "original_name": z.name,
            "picked_up_at": when.isoformat(timespec="seconds"), "inbox_path": str(inbox_dst),
            "drive_path": str(drive_dst), "status": "waiting"}


# --- command -----------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m harvest_db.intake", description=__doc__.split("\n\n")[0])
    ap.add_argument("--watch", action="store_true", help="keep looking every watch_seconds until stopped")
    ap.add_argument("--dry-run", action="store_true", help="show what would happen; change nothing")
    ap.add_argument("--recipe", help="recipe file with an [intake] section")
    a = ap.parse_args(argv)
    s = settings(a.recipe)
    seen: dict = {}
    try:
        if not a.watch:
            run_once(s, dry_run=a.dry_run, seen=seen)
            return 0
        print(f"Watching {s['downloads']} every {s['watch_seconds']} seconds. Ctrl-C stops.")
        first = True
        while True:
            picked = run_once(s, dry_run=a.dry_run, seen=seen, report_cache=False)
            if first or picked:
                print("Drive copies on this disk:")
                for line in cache_report(load_ledger(s["ledger"])):
                    print(line)
            first = False
            time.sleep(int(s["watch_seconds"]))
    except Stop as e:
        print(f"stop: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nstopped")
        return 0


if __name__ == "__main__":
    sys.exit(main())
