"""Local launcher for the MOCK bridge. Uses Ubuntu's stdlib even before venv setup."""

import argparse
import fcntl
import http.client
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / ".venv/bin/python"
RUNTIME = ROOT / "runtime"
STATE = RUNTIME / "server.json"
LAST = RUNTIME / "last.json"
RESULTS = ROOT / "results"
HOST = "127.0.0.1"
ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")


def read(path):
    return json.loads(path.read_text()) if path.exists() else {}


def save(path, record):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record) + "\n")
    tmp.replace(path)


def command(record):
    return [str(PYTHON), "-m", "bridge.server", *record["args"], "--run-id", record["run_id"]]


def start_ticks(pid):
    # Field 22, after stripping PID and the parenthesized process name.
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]


def check_instance(record, stop=False):
    """Pin the process before checking its identity, including across PID reuse."""
    if not record:
        return False
    pid = record["pid"]
    if type(pid) is not int or pid <= 1:
        raise ValueError("无效的服务 PID")
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return False
    try:
        proc = Path(f"/proc/{pid}")
        try:
            argv = os.fsdecode((proc / "cmdline").read_bytes()).rstrip("\0")
            if not argv or start_ticks(pid) != record["start_ticks"]:
                return False  # exited, zombie, or PID already reused
            if (proc.stat().st_uid != os.getuid() or (proc / "cwd").resolve() != ROOT
                    or argv.split("\0") != command(record)):
                raise RuntimeError(f"PID {pid} 身份不符，未发送信号。请核对 {STATE}")
        except FileNotFoundError:
            return False
        if stop:
            signal.pidfd_send_signal(fd, signal.SIGTERM)
            if not select.select([fd], [], [], 12)[0]:
                raise RuntimeError(f"PID {pid} 未在 12 秒内退出，保留状态，未强制结束")
        return True
    except ProcessLookupError:
        return False
    finally:
        os.close(fd)


def health(record):
    conn = http.client.HTTPConnection(HOST, record["port"], timeout=0.6)
    try:
        conn.request("GET", "/health")
        response = conn.getresponse()
        data = json.loads(response.read(8192))
        if (response.status == 200 and isinstance(data, dict)
                and data.get("backend") == "mock" and data.get("episode_id") == record["run_id"]):
            return data.get("status")
    except (OSError, ValueError, http.client.HTTPException):
        pass
    finally:
        conn.close()
    return None


def check_port(port):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((HOST, port))
        sock.listen(1)


def start(args, port):
    check_port(port)
    run_id = time.strftime("%Y%m%d_%H%M%S_") + secrets.token_hex(5)
    folder = RESULTS / run_id
    folder.mkdir(parents=True, exist_ok=False)
    log = folder / "server.log"
    record = {"run_id": run_id, "port": port, "args": args}
    with log.open("xb") as stream:
        child = subprocess.Popen(
            command(record), cwd=ROOT, start_new_session=True,
            stdout=stream, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONNOUSERSITE": "1"},
        )
    try:
        record.update(pid=child.pid, start_ticks=start_ticks(child.pid))
        save(STATE, record)
        deadline = time.monotonic() + 15
        while child.poll() is None and time.monotonic() < deadline:
            if (folder / "summary.json").is_file() and health(record):
                save(LAST, {"run_id": run_id, "args": args})
                print(f"MOCK  http://{HOST}:{port}/  pid={child.pid}  run_id={run_id}\n{folder}")
                return
            time.sleep(0.1)
        raise RuntimeError(f"启动失败或健康检查超时，请查看 {log}")
    except BaseException:
        # This is our own unreaped child, never a PID recovered from disk.
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=12)
        STATE.unlink(missing_ok=True)
        raise


def run_files(run_id):
    if not ID.fullmatch(run_id):
        raise ValueError("无效的 run_id")
    folder = RESULTS / run_id
    summary, attestation = folder / "summary.json", folder / "attestation.json"
    if summary.resolve() != summary or attestation.resolve() != attestation:
        raise ValueError("结果路径不能经过符号链接")
    data = json.loads(summary.read_text())
    if data.get("episode_id") != run_id:
        raise ValueError("回合编号与汇总文件不符")
    return data, attestation


def result(run_id):
    if run_id is None:
        run_id = read(LAST).get("run_id")
    if not run_id:
        raise RuntimeError("还没有可查看的回合")
    summary, path = run_files(run_id)
    if summary.get("backend") == "robodojo":
        evaluation = read(path.parent / "evaluation.json")
        summary["evaluation"] = evaluation or None
        if summary.get("operator") in ("human", "skydive"):
            # A movie may arrive later than the official evaluation, or in segments.
            report = read(path.parent / "mac_recorder.json")
            index = read(path.parent / "mac_screen.json")
            if index and index.get("episode_id") != run_id:
                raise ValueError("屏幕录像编号与回合不符")
            summary["mac_screen"] = {
                "last_process_report": report or None,
                "verified_segments": index.get("segments", []),
            }
    if path.exists():
        declaration = read(path)
        if declaration.get("episode_id") != run_id:
            raise ValueError("回合编号与操作者声明不符")
        summary["operator_attestation"] = declaration
    print(json.dumps(summary, indent=2, ensure_ascii=False))


def attest(run_id, intervention):
    summary, path = run_files(run_id)
    if summary.get("backend") not in ("mock", "robodojo") or summary.get("operator") != "skydive":
        raise ValueError("只能为以 --operator skydive 启动的回合添加声明")
    if summary.get("status") not in ("ENDED", "ERROR") or not summary.get("connections"):
        raise ValueError("回合须已终止并有网页连接记录")
    declaration = {
        "episode_id": run_id, "source": "human_declaration",
        "operator": "skydive", "platform": "macOS",
        "intervention": intervention, "human_intervention": intervention == "assisted",
        "attested_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    # Publish a complete declaration just once, even under concurrent invocations.
    with tempfile.NamedTemporaryFile("w", dir=path.parent) as tmp:
        json.dump(declaration, tmp, indent=2)
        tmp.write("\n")
        tmp.flush()
        try:
            os.link(tmp.name, path)
        except FileExistsError:
            raise ValueError("该回合已有声明，不能覆盖") from None
    print(f"已记录 Mac Skydive 操作声明  {intervention}  {path}")


def lan_addresses():
    try:
        interfaces = json.loads(subprocess.check_output(
            ["ip", "-j", "-d", "-4", "address", "show", "up", "scope", "global"],
            stderr=subprocess.DEVNULL,
        ))
    except (OSError, subprocess.CalledProcessError, ValueError):
        return
    for item in interfaces:
        if item.get("operstate") != "UP" or item.get("link_type") != "ether":
            continue
        if item.get("linkinfo", {}).get("info_kind") in ("bridge", "veth"):
            continue
        for addr in item.get("addr_info", []):
            ip = ipaddress.IPv4Address(addr["local"])
            if ip.is_private and not (ip.is_link_local or ip.is_loopback):
                yield item["ifname"], str(ip)


def doctor(port):
    record = read(STATE)
    running = check_instance(record)
    port = port or (record["port"] if running else 8000)
    print(f"MOCK  {ROOT}\nPython  {PYTHON}", flush=True)
    ok = PYTHON.is_file()
    if ok:
        probe = (
            "from importlib.metadata import version\n"
            "import fastapi, uvicorn, websockets, PIL, numpy\n"
            "for p in ('fastapi','uvicorn','websockets','Pillow','numpy'): print(p,version(p))"
        )
        ok = subprocess.run([PYTHON, "-I", "-B", "-c", probe], cwd=ROOT).returncode == 0
    else:
        print("缺少项目 .venv")
    if running:
        status = health(record)
        print(f"服务 {record['run_id']}  PID {record['pid']}  {status or '健康检查失败'}")
        ok = ok and bool(status)
    else:
        print("服务未启动")
    if not running or port != record["port"]:
        try:
            check_port(port)
        except OSError as exc:
            print(f"{HOST}:{port} 无法监听  {exc}")
            ok = False
        else:
            print(f"{HOST}:{port} 可用")
    else:
        print(f"{HOST}:{port} 正在使用")
    user = pwd.getpwuid(os.getuid()).pw_name
    for interface, ip in list(lan_addresses()) or [("未检测到局域网接口", "<Ubuntu局域网IP>")]:
        print(f"# Mac · {interface}")
        print(f"ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18000:{HOST}:{port} {user}@{ip}")
    print("Mac  http://127.0.0.1:18000/")
    return 0 if ok else 1


def bounded_int(maximum):
    def parse(text):
        value = int(text)
        if not 1 <= value <= maximum:
            raise argparse.ArgumentTypeError(f"数值应在 1 到 {maximum} 之间")
        return value
    return parse


def main(action, argv):
    parser = argparse.ArgumentParser(prog=f"scripts/{action}.sh", allow_abbrev=False)
    if action == "result":
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--latest", action="store_true")
        group.add_argument("run_id", nargs="?")
        return result(parser.parse_args(argv).run_id)
    if action == "attest":
        parser.add_argument("run_id")
        parser.add_argument("--confirm-mac-skydive", action="store_true", required=True,
                            help="本人确认实际由 Mac 上的 Skydive 操作该回合")
        parser.add_argument("--intervention", choices=["independent", "assisted"], required=True,
                            help="independent 表示无人干预，assisted 表示有人工干预。声明仅能提交一次。")
        options = parser.parse_args(argv)
        return attest(options.run_id, options.intervention)
    if action != "stop":
        parser.add_argument("--port", type=bounded_int(65535), default=None if action == "doctor" else 8000)
    if action in ("start", "restart"):
        parser.add_argument("--backend", choices=["mock"], default="mock")
        parser.add_argument("--control-mode", choices=("step", "hold"), default="step")
        parser.add_argument("--operator", choices=["human", "script", "skydive"], default="human")
        # Mirror bridge.server.options() so a bad replacement never stops a live episode.
        parser.add_argument("--scenario", choices=["pickup", "sequence", "failure", "timeout"], default="pickup")
        parser.add_argument("--max-steps", type=bounded_int(10000), default=200)
        parser.add_argument("--step-ms", type=bounded_int(2000), default=55)
        parser.add_argument("--display-fps", type=bounded_int(120), default=30)
        parser.add_argument("--no-progress-limit", type=bounded_int(1000), default=16)
        parser.epilog = "restart 不带参数时沿用上次配置。"
    if action == "doctor":
        return doctor(parser.parse_args(argv).port)

    RUNTIME.mkdir(exist_ok=True)
    with (RUNTIME / "control.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        record = read(STATE)
        if action == "stop":
            parser.parse_args(argv)
        else:
            if action == "restart" and not argv:
                argv = record.get("args") or read(LAST).get("args", [])
            options = parser.parse_args(argv)
            if not PYTHON.is_file():
                raise RuntimeError(f"未找到 {PYTHON}")
            args = []
            for key, value in vars(options).items():
                args.extend(["--" + key.replace("_", "-"), str(value)])
            if action == "restart" and record.get("port") != options.port:
                check_port(options.port)
        if action == "start" and check_instance(record):
            raise RuntimeError(f"已有服务运行中  run_id={record['run_id']}  port={record['port']}")
        if action in ("stop", "restart"):
            stopped = check_instance(record, stop=True)
            STATE.unlink(missing_ok=True)
            print(f"已停止 {record['run_id']}" if stopped else "没有运行中的服务")
        if action != "stop":
            start(args, options.port)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        sys.exit(main(sys.argv[1], sys.argv[2:]))
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError) as error:
        sys.exit(f"错误  {error}")
