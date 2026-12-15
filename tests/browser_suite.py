"""Exercise the shipped CLI, HTTP and click path without taking over an operator run."""
import json
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def run(work, *args, ok=True):
    cmd = ["bash", "scripts/" + args[0] + ".sh", *args[1:]]
    result = subprocess.run(cmd, cwd=work, capture_output=True, text=True, timeout=50)
    if (result.returncode == 0) != ok:
        raise RuntimeError(f"{cmd} exit {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result.stdout


def check(work):
    for module in ("bridge", "mock", "frontend", "scripts"):
        shutil.copytree(ROOT / module, work / module, ignore=shutil.ignore_patterns("__pycache__"))
    (work / "tests").mkdir()
    shutil.copy2(ROOT / "tests/browser.cjs", work / "tests")
    (work / ".venv").symlink_to(ROOT / ".venv")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])
    reports = []
    try:
        for i, (name, flags) in enumerate((("failure", []), ("timeout", []), ("pickup", ["--interrupt"]),
                                            ("pickup", ["--dual"]), ("sequence", []), ("pickup", []))):
            run(work, "restart" if i else "start", "--operator", "script", "--port", port,
                "--scenario", name, "--control-mode", "step")
            original = json.loads(run(work, "result", "--latest"))
            if not i:
                run(work, "start", "--port", port, ok=False)
                run(work, "restart", "--scenario", "invalid", ok=False)
                run(work, "restart", "--backend", "robodojo", ok=False)
                assert original["episode_id"] in run(work, "doctor")
            response = json.loads(run(work, "browser_test", *flags))
            final = json.loads(run(work, "result", original["episode_id"]))
            assert final["episode_id"] == response["run_id"] == original["episode_id"]
            assert final["official_score"] is None
            if name == "sequence":
                run(work, "attest", final["episode_id"], "--confirm-mac-skydive",
                    "--intervention", "independent", ok=False)
            response["reason"] = final["reason"]
            response["status"] = "passed"
            print(name, response["tests"], "passed", flush=True)
            reports.append(response)
        run(work, "restart")
        fresh = json.loads(run(work, "result", "--latest"))
        assert fresh["operator"] == "script" and fresh["scenario"] == "pickup"
        assert fresh["episode_id"] != reports[-1]["run_id"] and fresh["attempts"] == 0
        assert json.loads(run(work, "result", reports[-1]["run_id"]))["reason"] == "mock_pickup"
    finally:
        run(work, "stop")
    return reports


if __name__ == "__main__":
    test = ROOT / "test/general_pickup"
    test.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=test) as folder:
        result = check(Path(folder))
    (test / "browser_checks.json").write_text(json.dumps(result, indent=2) + "\n")
