"""Read the active controller state and archive silent screen recordings over SSH."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
ACTIVE = {"READY", "PLANNING", "EXECUTING", "OBSERVATION_SYNC", "PAUSED"}
STATES = ("running", "stopped", "error")
NAME = re.compile(r"mac_screen_[0-9]{8}_[0-9]{6}_[a-zA-Z0-9]{6}\.mov")


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def data(path):
    if path.is_symlink():
        raise ValueError("Linked record")
    record = json.loads(path.read_bytes())
    if not isinstance(record, dict):
        raise ValueError("Invalid record")
    return record


def episode(run_id, name=None):
    if not re.fullmatch(r"real_[A-Za-z0-9_]{1,80}", run_id) or (name is not None and not NAME.fullmatch(name)):
        raise ValueError("Invalid run or filename")
    folder = ROOT / "results" / run_id
    if folder.resolve() != folder:
        raise ValueError("Linked episode")
    m, s = data(folder / "manifest.json"), data(folder / "summary.json")
    if not (m.get("run_id") == s.get("episode_id") == run_id
            and m.get("backend") == s.get("backend") == "robodojo"
            and m.get("operator") == s.get("operator") in ("human", "skydive")
            and m.get("task") == s.get("scenario") == "general_pickup"):
        raise ValueError("Not a manual or Skydive RoboDojo episode")
    return folder, m, s


def health(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=.7)
    try:
        conn.request("GET", "/health")
        reply = conn.getresponse()
        if reply.status != 200:
            raise ValueError("Unavailable")
        return json.loads(reply.read(2048))
    finally:
        conn.close()


def current(port):
    try:
        h = health(port)
        if not isinstance(h, dict) or h.get("backend") != "robodojo" or h.get("status") not in ACTIVE:
            return "IDLE"
        rid = h["episode_id"]
        folder, m, s = episode(rid)
        if m["port"] != port or s.get("status") not in ACTIVE:
            return "IDLE"
        # The summary's connections field counts past visits as well as live ones.
        events = folder / "events.jsonl"
        if not events.is_symlink():
            for raw in reversed(events.read_bytes().splitlines()):
                event = json.loads(raw).get("event")
                if event in ("connected", "disconnected"):
                    return f"ACTIVE {rid}" if event == "connected" else "IDLE"
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
        pass
    return "IDLE"


@contextmanager
def locked(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def save(path, record):
    if path.is_symlink():
        raise ValueError("Linked record")
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        new = Path(tmp) / path.name
        new.write_text(json.dumps(record, indent=2, allow_nan=False) + "\n")
        new.chmod(0o600)
        new.replace(path)


def signal(run_id, name, state):
    folder, _, _ = episode(run_id, name)
    if state not in STATES:
        raise ValueError("Invalid recorder state")
    path = folder / "mac_recorder.json"
    with locked(folder):
        # An asynchronous process-start notification can arrive after its stop.
        if path.exists():
            prev = data(path)
            if prev["filename"] == name and prev["state"] in ("stopped", "error") and state == "running":
                return
        save(path, dict(utc=utc(), filename=name, state=state))


def inspect_movie(path):
    # Decode the first packets too. A container header alone is insufficient.
    raw = subprocess.check_output([
        "ffprobe", "-v", "error", "-protocol_whitelist", "file", "-f", "mov",
        "-read_intervals", "%+#60", "-show_frames", "-show_entries",
        "stream=codec_type,codec_name,width,height,avg_frame_rate:format=duration:frame=media_type",
        "-of", "json", path], stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    info = json.loads(raw)
    video = [s for s in info["streams"] if s["codec_type"] == "video"]
    duration = float(info["format"]["duration"])
    if (len(video) != 1 or any(s["codec_type"] == "audio" for s in info["streams"])
            or not any(f.get("media_type") == "video" for f in info.get("frames", []))
            or not math.isfinite(duration) or duration <= 0):
        raise ValueError("Expected decodable silent screen video")
    return dict(duration_s=duration, audio=False, **video[0])


def digest(path):
    d = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            d.update(block)
    return d.hexdigest()


def receive(run_id, name, size, sha, stream):
    folder, _, _ = episode(run_id, name)
    if size <= 0 or not re.fullmatch("[0-9a-f]{64}", sha):
        raise ValueError("Invalid transfer")
    target = ROOT / "test/general_pickup" / run_id
    if target.resolve() != target:
        raise ValueError("Linked media folder")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    target.chmod(0o700)
    final = target / name
    index = folder / "mac_screen.json"
    with tempfile.TemporaryDirectory(dir=target) as tmp:
        pending = Path(tmp) / name
        remaining, checksum = size, hashlib.sha256()
        with pending.open("xb") as movie:
            os.fchmod(movie.fileno(), 0o600)
            while remaining:
                chunk = stream.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise ValueError("Incomplete upload")
                checksum.update(chunk)
                movie.write(chunk)
                remaining -= len(chunk)
            if stream.read(1) or checksum.hexdigest() != sha:
                raise ValueError("Size or checksum mismatch")
        item = dict(path=str(final.relative_to(ROOT)), bytes=size, sha256=sha,
                    received_utc=utc(), **inspect_movie(pending))
        with locked(folder):
            record = data(index) if index.exists() else dict(episode_id=run_id, segments=[])
            if record["episode_id"] != run_id:
                raise ValueError("Episode mismatch")
            prior = next((s for s in record["segments"] if s["path"] == item["path"]), None)
            if prior is not None and prior["sha256"] != sha:
                raise ValueError("Conflicting segment")
            if final.is_symlink():
                raise ValueError("Linked media file")
            if final.exists():
                if not final.is_file() or final.stat().st_size != size or digest(final) != sha:
                    raise ValueError("Existing recording differs")
            else:
                os.link(pending, final)  # Publish the validated bytes, never overwrite.
            if prior is None:
                record["segments"].append(item)
                save(index, record)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    watch = modes.add_parser("watch")
    watch.add_argument("--port", type=int, default=8000)
    watch.add_argument("--once", action="store_true")
    notice, upload = modes.add_parser("signal"), modes.add_parser("receive")
    for cmd in (notice, upload):
        cmd.add_argument("run_id")
        cmd.add_argument("filename")
    notice.add_argument("state", choices=STATES)
    upload.add_argument("size", type=int)
    upload.add_argument("sha256")
    args = parser.parse_args()
    if args.action == "watch":
        if not 1 <= args.port <= 65535:
            parser.error("Invalid port")
        while True:
            print(current(args.port), flush=True)
            if args.once:
                return
            time.sleep(1)
    elif args.action == "signal":
        signal(args.run_id, args.filename, args.state)
    else:
        receive(args.run_id, args.filename, args.size, args.sha256, sys.stdin.buffer)
        print("SAVED", args.filename)


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        sys.exit(f"Mac recording error: {exc}")
