"""Exercise the Mac Bash workflow on Linux with fake device, permission, and SSH.
Use the real receiver with a tiny synthetic clip inside a temporary project.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "scripts"
ACTUAL_ID = "real_20261215_000000_abcdef1234"


class MacRecordingTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        bins = self.root / "scripts"
        bins.mkdir()
        self.run_dir = self.root / "results" / ACTUAL_ID
        self.run_dir.mkdir(parents=True)
        cfg = {"backend":"robodojo", "operator":"skydive", "task":"general_pickup",
               "scenario":"general_pickup", "run_id":ACTUAL_ID, "episode_id":ACTUAL_ID}
        for key in ("summary", "manifest"):
            (self.run_dir / (key+".json")).write_text(json.dumps(cfg))
        self.env = {**os.environ, "HOME":str(self.root), "RID":ACTUAL_ID, "BASH_COMPAT":"3.2",
                    "SKYDIVE_SSH":"", "SKYDIVE_REMOTE_ROOT":""}
        shutil.copyfile(SOURCE/"mac_capture.py", bins/"mac_capture.py")
        script = (SOURCE/"mac_record.sh").read_text()
        self.helper = bins/"mac_record.sh"
        self.helper.write_text(script.replace("PATH=/usr/bin", 'PATH="$HOME/scripts":/usr/bin')
            .replace("/usr/sbin/screencapture", "fake-screen")
            .replace("/tmp/skydive-rec.",str(self.root)+"/tmp.")
            .replace("sleep 1\n", "sleep .15\n"))
        def fake(name, body):
            exe = bins/name
            exe.write_text("#!/bin/bash\n"+body)
            exe.chmod(0o700)
        fake("uname", "echo Darwin")
        fake("osascript", 'echo "${PERMISSION:-true}"')
        fake("curl", """printf '{"episode_id":"%s"}' "${LOCAL_ID:-$RID}" """)
        fake("fake-screen", """
echo "$*" >>"$HOME/captures"
[[ "$1 $2 $3 $4 $5" == '-v -D 1 -C -k' ]] || exit 2
read -r finish || exit 3
cp "$HOME/fixture.mov" "$6"
""")
        fake("ssh", """
echo "$*" >>"$HOME/ssh_calls"
case "$*" in
  *'mac_capture.py watch')
    if [[ -n "$WATCH_ONLY" ]]; then exit 1; fi
    echo IDLE
    echo "ACTIVE $RID"
    echo "ACTIVE $RID"
    sleep .6
    if [[ -n "$END_EARLY" ]]; then exit 1; fi
    echo IDLE
    sleep .6
    echo "ACTIVE $RID"
    sleep .6
    echo IDLE
    ;;
  *mac_capture.py*)
    set -- ${!#}
    shift 5
    if [[ "$1" == receive && -n "$DROP" ]]; then exit 1; fi
    exec /usr/bin/python3 -I -B -u "$HOME/scripts/mac_capture.py" "$@"
    ;;
esac
""")

    def invoke(self, *args, host="operator@sim.local", **env):
        address = [host] if host else []
        return subprocess.run(["/bin/bash",self.helper,*address,*args],
                              env={**self.env,**env}, capture_output=True, text=True, timeout=18)

    def test_default_and_custom_ssh_paths(self):
        for host, directory, expected_host, expected_path in (
            ("operator@sim.local", "", "operator@sim.local", '"$HOME"/project/skydive2robot'),
            (None, "src/robots/", "dev@station.local", '"$HOME"/src/robots'),
            (None, "/srv/team/lab-1", "dev@station.local", "/srv/team/lab-1"),
        ):
            with self.subTest(directory=directory):
                proc=self.invoke("--tunnel", host=host, SKYDIVE_SSH="dev@station.local",
                                 SKYDIVE_REMOTE_ROOT=directory, WATCH_ONLY="1")
                self.assertIn("连接中断", proc.stderr, proc)
                calls=(self.root/"ssh_calls").read_text().splitlines()
                self.assertIn("127.0.0.1:18000:127.0.0.1:8000", calls[-3])
                self.assertIn(f"{expected_host} /usr/bin/python3 -I -B -u "
                              f"{expected_path}/scripts/mac_capture.py watch",calls[-2])

    def test_invalid_destination_fails_before_capture(self):
        for host, directory in ((None,""),("-remote",""),("user@example.local;echo",""),
                                ("user@sim","../src"),("user@sim","/home/dev/../src"),
                                ("user@sim","xx;echo"),("user@sim","$HOME/project")):
            with self.subTest(host=host, directory=directory):
                proc=self.invoke("--tunnel", host=host, SKYDIVE_REMOTE_ROOT=directory)
                self.assertNotEqual(proc.returncode,0,proc)
                self.assertFalse((self.root/"captures").exists())
                self.assertFalse((self.root/"ssh_calls").exists())

    def test_no_permission_no_capture(self):
        proc=self.invoke(PERMISSION="false")
        self.assertNotEqual(proc.returncode,0)
        self.assertIn("隐私与安全性",proc.stderr)
        self.assertFalse((self.root/"captures").exists())

    def test_other_tunnel_no_capture(self):
        proc=self.invoke(LOCAL_ID="unrelated")
        self.assertIn("连接中断", proc.stderr)
        self.assertFalse((self.root/"captures").exists())

    def fixture(self):
        subprocess.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i",
                        "color=c=blue:s=64x48:d=0.25","-an","-c:v","mpeg4",
                        self.root/"fixture.mov"],check=True,timeout=10)

    def test_heartbeat_loss_while_recording(self):
        self.fixture()
        proc=self.invoke(END_EARLY="yes")
        self.assertNotEqual(proc.returncode,0)
        self.assertIn("连接中断",proc.stderr,proc)
        self.assertEqual(proc.stdout.count("SAVED "),1,proc)
        self.assertEqual(json.loads((self.run_dir/"mac_recorder.json").read_text())["state"],"stopped")
        self.assertEqual(json.loads((self.run_dir/"mac_screen.json").read_text())["episode_id"],ACTUAL_ID)
        self.assertFalse((self.root/"Skydive/test/general_pickup/.watcher").exists())

    def test_split_stop_verify_and_retry(self):
        self.fixture()
        proc=self.invoke("--tunnel",DROP="1")
        # End-of-stream simulates losing the SSH watcher. Capture must stop.
        self.assertIn("连接中断",proc.stderr,proc)
        self.assertEqual(proc.stdout.count("REC "),2,proc)
        self.assertEqual(proc.stderr.count("--retry"),2,proc)
        self.assertEqual(json.loads((self.run_dir/"mac_recorder.json").read_text())["state"],"stopped")
        self.assertFalse((self.run_dir/"mac_screen.json").exists())
        retry=self.invoke("--retry")
        self.assertEqual(retry.returncode,0,retry)
        self.assertEqual(retry.stdout.count("SAVED "),2,retry)
        self.assertEqual(self.invoke("--retry").stdout,"")
        record=json.loads((self.run_dir/"mac_screen.json").read_text())
        self.assertEqual(len(record["segments"]),2)
        for seg in record["segments"]:
            self.assertEqual((self.root/seg["path"]).read_bytes(),(self.root/"fixture.mov").read_bytes())
        self.assertEqual(len((self.root/"captures").read_text().splitlines()),2)
