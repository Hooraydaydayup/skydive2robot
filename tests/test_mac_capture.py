"""Only synthetic clips in ephemeral task folders. No controller access."""
import hashlib
from io import BytesIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import mac_capture as mac


RUN = "real_20261215_200001_1234567890"
MOV = "mac_screen_20261215_200001_Az19bc.mov"


def clip(root, color="blue", audio=False):
    path = root / "test/general_pickup" / ("source-" + color + ".mov")
    path.parent.mkdir(parents=True, exist_ok=True)
    sound = ["-f", "lavfi", "-i", "anullsrc", "-c:a", "aac"] if audio else []
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
                    "-i", f"color=c={color}:s=80x64:r=10", *sound,
                    "-c:v", "mpeg4", "-threads", "1", "-t", "0.3", path], check=True)
    return path.read_bytes()


class MacCaptureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        replace = patch.object(mac, "ROOT", self.root)
        replace.start()
        self.addCleanup(replace.stop)
        self.folder = self.root / "results" / RUN
        self.folder.mkdir(parents=True)
        self.target = self.root / "test/general_pickup" / RUN
        self.events = self.folder / "events.jsonl"
        self.meta()
        self.event("connected")

    def meta(self, status="READY", operator="skydive"):
        common = dict(backend="robodojo", operator=operator)
        (self.folder / "manifest.json").write_text(json.dumps(
            dict(common, run_id=RUN, task="general_pickup", port=8000)))
        (self.folder / "summary.json").write_text(json.dumps(
            dict(common, episode_id=RUN, scenario="general_pickup", status=status, connections=1)))

    def event(self, event):
        with self.events.open("a") as out:
            print(json.dumps(dict(event=event)), file=out)

    @patch.object(mac, "health")
    def test_watch_requires_live_controller(self, health):
        health.return_value = dict(backend="robodojo", episode_id=RUN, status="READY")
        self.event("stop")
        self.event("status")
        self.assertEqual(mac.current(8000), "ACTIVE " + RUN)
        self.assertEqual(mac.current(8001), "IDLE")
        self.meta("PAUSED", "human")
        self.assertEqual(mac.current(8000), "ACTIVE " + RUN)
        self.event("disconnected")
        self.event("status")
        self.assertEqual(mac.current(8000), "IDLE")
        self.event("connected")
        self.assertEqual(mac.current(8000), "ACTIVE " + RUN)
        self.meta("ENDED")
        self.assertEqual(mac.current(8000), "IDLE")
        self.meta(operator="script")
        self.assertEqual(mac.current(8000), "IDLE")
        self.meta()
        health.return_value["status"] = "ERROR"
        self.assertEqual(mac.current(8000), "IDLE")
        health.side_effect = TimeoutError()
        self.assertEqual(mac.current(8000), "IDLE")

    def test_signal_is_not_evidence_of_transfer(self):
        for state in ("running", "stopped", "running"):
            mac.signal(RUN, MOV, state)
        status = mac.data(self.folder / "mac_recorder.json")
        self.assertEqual(status["state"], "stopped")
        self.assertEqual(status["filename"], MOV)
        self.assertFalse((self.folder / "mac_screen.json").exists())
        with self.assertRaises(ValueError):
            mac.signal(RUN, MOV, "unknown")

    def send(self, payload, name=MOV, size=None, sha=None):
        mac.receive(RUN, name, len(payload) if size is None else size,
                    sha or hashlib.sha256(payload).hexdigest(), BytesIO(payload))

    def test_verified_idempotent_segments_no_overwrite(self):
        self.meta("ENDED")
        blue, green = clip(self.root), clip(self.root, "green")
        self.send(blue)
        self.send(blue)
        with self.assertRaises(ValueError):
            self.send(green)
        self.send(green, MOV.replace("Az19bc", "abcdef"))
        index = mac.data(self.folder / "mac_screen.json")
        self.assertEqual(len(index["segments"]), 2)
        first = index["segments"][0]
        self.assertFalse(first["audio"])
        self.assertEqual(first["width"], 80)
        self.assertGreater(first["duration_s"], 0)
        movie = self.root / first["path"]
        self.assertEqual(movie, self.target / MOV)
        self.assertEqual(movie.read_bytes(), blue)
        self.assertEqual(movie.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o700)

    def test_rejections_leave_no_unverified_clips(self):
        for kwargs in (dict(name="../" + MOV), dict(size=0), dict(size=1),
                       dict(size=4), dict(sha="a" * 64), {}):
            with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                self.send(b"bad", **kwargs)
        with self.assertRaises(ValueError):
            self.send(clip(self.root, audio=True))
        self.assertFalse(list(self.target.iterdir()))
        self.assertFalse((self.folder / "mac_screen.json").exists())
        self.meta(operator="script")
        with self.assertRaises(ValueError):
            self.send(b"bad")

    def test_reject_linked_folder_and_invalid_run(self):
        self.target.parent.mkdir(parents=True)
        self.target.symlink_to(self.folder)
        with self.assertRaises(ValueError):
            self.send(b"bad")
        with self.assertRaises(ValueError):
            mac.signal("real_../escape", MOV, "running")


if __name__ == "__main__":
    unittest.main()
