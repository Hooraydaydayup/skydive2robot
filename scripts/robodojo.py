"""Foreground supervisor for one local RoboDojo episode and its web bridge."""
import argparse
import fcntl
import http.client
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime"
PYTHON = ROOT / ".venv/bin/python"
HOST = "127.0.0.1"
stopping = 0


def options():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--stop", action="store_true", help="Interrupt only this project's running supervisor")
    parser.add_argument("--control-mode", choices=("step", "hold"), default="step")
    parser.add_argument("--mac-pair", action="store_true",
                        help="Start a human connection check, then fresh Skydive step and hold runs")
    parser.add_argument("--operator", choices=("human", "script", "skydive"), default="human")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--display-fps", type=int, default=30)
    parser.add_argument("--no-progress-limit", type=int, default=16)
    parser.add_argument("--end-grace", type=int, default=12, help="Seconds to show ENDED after simulator exit")
    parser.add_argument("--startup-timeout", type=int, default=600, help="Startup deadline in seconds")
    args = parser.parse_args()
    if args.mac_pair and (args.operator != "human" or args.control_mode != "step"):
        parser.error("--mac-pair selects the operator and control mode for each run")
    if not (1 <= args.port <= 65535 and 1 <= args.display_fps <= 120 and
            1 <= args.no_progress_limit <= 1000 and args.end_grace >= 0 and args.startup_timeout > 0):
        parser.error("Invalid port, FPS, episode limit or timeout")
    return args


def request_stop(signum, _frame):
    global stopping
    stopping = signum


def wait_for(condition, seconds, error):
    deadline = time.monotonic() + seconds
    while not stopping:
        if condition():
            return
        if time.monotonic() >= deadline:
            raise RuntimeError(error)
        time.sleep(.2)
    raise InterruptedError("收到停止信号")


def launch(cmd, log, **kwargs):
    with log.open("xb") as stream:
        return subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=stream,
                                stderr=subprocess.STDOUT, start_new_session=True, **kwargs)


def exited(child):
    # Leave the session leader unreaped until cleanup. This pins the group ID
    # while terminating any surviving grandchildren of the simulator shell.
    return os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None


def cleanup(child):
    if child is None:
        return
    if not exited(child):
        os.killpg(child.pid, signal.SIGTERM)
        deadline = time.monotonic() + 8
        while not exited(child) and time.monotonic() < deadline:
            time.sleep(.1)
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    child.wait()


def live_simulator_exists():
    # Also recognize earlier manually launched simulate.sh processes.
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if (proc / "comm").read_text().strip() not in ("bash", "simulate.sh"):
                continue
            argv = (proc / "cmdline").read_bytes().split(b"\0")
            if len(argv) < 2 or not argv[1].endswith(b"simulate.sh"):
                continue
            cwd = (proc / "cwd").resolve()
            if (cwd / os.fsdecode(argv[1])).resolve() == ROOT / "scripts/simulate.sh" or cwd == RUNTIME / "RoboDojo":
                return True
        except OSError:
            continue
    return False


def healthy(port, run_id):
    conn = http.client.HTTPConnection(HOST, port, timeout=.5)
    try:
        conn.request("GET", "/health")
        data = json.loads(conn.getresponse().read(2048))
        return data.get("episode_id") == run_id and data.get("backend") == "robodojo"
    except (OSError, http.client.HTTPException, ValueError, AttributeError):
        return False
    finally:
        conn.close()


def run(args, lock, reservation):
    run_id = time.strftime("real_%Y%m%d_%H%M%S_") + secrets.token_hex(5)
    folder = ROOT / "results" / run_id
    folder.mkdir(parents=True)
    sock = RUNTIME / (run_id + ".sock")
    print(f"{args.operator} {args.control_mode}  RoboDojo general_pickup  {run_id}\n{folder}")
    prep = sim = web = None
    deadline = time.monotonic() + args.startup_timeout

    def ready():
        if exited(sim):
            raise RuntimeError(f"仿真初始化失败，请查看 {folder}/sim.log 和 policy.log")
        if web is None:
            return sock.is_socket()
        if exited(web):
            raise RuntimeError(f"网页初始化失败，请查看 {folder}/server.log")
        return healthy(args.port, run_id)

    try:
        prep = launch(["bash", "scripts/prepare_real.sh"], folder / "prepare.log")
        wait_for(lambda: exited(prep), args.startup_timeout, "准备环境超时")
        preparation = prep.wait()
        prep = None
        if preparation:
            raise RuntimeError(f"准备环境失败，请查看 {folder}/prepare.log")
        sim = launch(["bash", "scripts/simulate.sh", run_id], folder / "sim.log",
                     pass_fds=(lock.fileno(),))
        wait_for(ready, deadline - time.monotonic(), "仿真启动超时")
        reservation.close()
        web = launch([PYTHON, "-m", "bridge.server", "--backend", "robodojo",
                      "--run-id", run_id, "--control-mode", args.control_mode, "--operator", args.operator, "--scenario", "pickup",
                      "--port", str(args.port), "--display-fps", str(args.display_fps),
                      "--no-progress-limit", str(args.no_progress_limit)], folder / "server.log")
        wait_for(ready, deadline - time.monotonic(), "网页启动超时")
        print(f"READY  http://{HOST}:{args.port}/  {args.operator}  Ctrl-C 停止")
        if args.operator == "skydive":
            print(f"Skydive 提示词  {args.control_mode}  {folder / 'prompt.txt'}")
        while not exited(sim):
            if stopping:
                raise InterruptedError("收到停止信号")
            if exited(web):
                raise RuntimeError(f"网页服务意外退出，请查看 {folder}/server.log")
            time.sleep(.25)
        status = os.waitid(os.P_PID, sim.pid, os.WEXITED | os.WNOWAIT)
        if status.si_code != os.CLD_EXITED or status.si_status:
            raise RuntimeError(f"仿真异常退出，请查看 {folder}/sim.log")
        print(f"仿真已退出，控制页将在 {args.end_grace} 秒后关闭")
        until = time.monotonic() + args.end_grace
        while not stopping and not exited(web) and time.monotonic() < until:
            time.sleep(.2)
    finally:
        try:
            if sim is not None and not exited(sim):
                (folder / "interrupt").touch()
        finally:
            cleanup(web)
            cleanup(sim)
            cleanup(prep)
        sock.unlink(missing_ok=True)
        if sim is not None:
            result = subprocess.run([PYTHON, "scripts/collect_result.py", run_id], cwd=ROOT)
            if result.returncode and sys.exc_info()[0] is None:
                raise RuntimeError(f"未能收集仿真结果，请查看 {folder}")


def stop_running():
    with (RUNTIME / "robodojo.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.seek(0)
            value = lock.read().strip()
            if not value.isdecimal() or int(value) < 2:
                raise RuntimeError("无法核对服务进程，请使用启动终端的 Ctrl+C")
            pid = int(value)
            descriptor = os.pidfd_open(pid)
            try:
                proc = Path(f"/proc/{pid}")
                argv = (proc / "cmdline").read_bytes().split(b"\0")
                if (proc.stat().st_uid != os.getuid() or (proc / "cwd").resolve() != ROOT or
                        argv[:5] != [b".venv/bin/python", b"-I", b"-B", b"-u", b"scripts/robodojo.py"]):
                    raise RuntimeError("进程身份不符，未发送停止信号")
                signal.pidfd_send_signal(descriptor, signal.SIGINT)
                print("已请求中止 RoboDojo 及尚未开始的后续回合")
            finally:
                os.close(descriptor)
        else:
            print("未运行 RoboDojo 服务")


def main():
    args = options()
    os.umask(0o077)
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, request_stop)
    RUNTIME.mkdir(exist_ok=True)
    if args.stop:
        return stop_running()
    schedule = ([("human", "step"), ("skydive", "step"), ("skydive", "hold")]
                if args.mac_pair else [(args.operator, args.control_mode)])
    with (RUNTIME / "robodojo.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("已有 RoboDojo 回合运行") from None
        lock.truncate(0)
        lock.write(str(os.getpid()))
        lock.flush()
        for args.operator, args.control_mode in schedule:
            if stopping:
                break
            with socket.socket() as reservation:
                reservation.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    reservation.bind((HOST, args.port))
                except OSError as exc:
                    raise RuntimeError(f"无法使用 {HOST}:{args.port}，请检查 MOCK 或指定其他 --port。{exc}") from None
                if live_simulator_exists():
                    raise RuntimeError("已有手动启动的 RoboDojo 回合运行")
                run(args, lock, reservation)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(128 + stopping if stopping else 1)
