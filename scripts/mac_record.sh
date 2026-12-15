#!/bin/bash
# Run explicitly in a Mac terminal. Compatible with the system Bash 3.2.
# There is no login agent. Only a matching, connected RoboDojo session is eligible.
set -uo pipefail
umask 077
export PATH=/usr/bin:/bin:/usr/sbin:/sbin

fail() { printf '%s\n' "$*" >&2; exit 1; }
[[ $(uname -s) == Darwin ]] || fail '请在 Mac 的终端运行。'
usage='用法  /bin/bash ~/skydive-record.sh [user@host] [--tunnel|--retry]'
host=${SKYDIVE_SSH:-}
if [[ $# -gt 0 && ${1:-} != --* ]]; then
  host=$1
  shift
fi
[[ $# -le 1 ]] || fail "$usage"
option=${1:-}
[[ $host =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9.-]*$ ]] ||
  fail '请指定 SSH 登录地址 user@host，或在 Mac 终端设置 SKYDIVE_SSH。'
case "$option" in
  ''|--tunnel|--retry) ;;
  *) fail "$usage" ;;
esac
base="$HOME/Skydive/test/general_pickup"
url=http://127.0.0.1:18000/health
# Validate before constructing the SSH command. HOME must expand on Ubuntu, not on Mac.
remote_root=${SKYDIVE_REMOTE_ROOT:-project/skydive2robot}
remote_root=${remote_root%/}
[[ $remote_root =~ ^/?[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$ &&
   /$remote_root/ != */../* && /$remote_root/ != */./* ]] ||
  fail 'SKYDIVE_REMOTE_ROOT 应为 Ubuntu 项目目录，路径只支持字母、数字、点、下划线、连字符和斜线。'
if [[ $remote_root != /* ]]; then remote_root='"$HOME"/'$remote_root; fi
program="/usr/bin/python3 -I -B -u $remote_root/scripts/mac_capture.py"
mkdir -p "$base" || exit 1
work=$(mktemp -d /tmp/skydive-rec.XXXXXXXX) || exit 1
socket="$work/ssh"
lock="$base/.watcher"
owned=0
camera='' run='' file='' watcher=''
connected=0
remote() {
  ssh -T -S "$socket" -o BatchMode=yes -o ConnectTimeout=5 -o ServerAliveInterval=4 \
    -o ServerAliveCountMax=2 "$host" "$program $*"
}

# Movie name, run ID, numeric size and digest are validated before interpolation.
send_movie() {
  local path=$1 rid name bytes digest receipt
  rid=$(basename "$(dirname "$path")")
  name=$(basename "$path")
  [[ $rid =~ ^real_[0-9]{8}_[0-9]{6}_[0-9a-f]{10}$ &&
     $name =~ ^mac_screen_[0-9]{8}_[0-9]{6}_[a-zA-Z0-9]{6}\.mov$ &&
     -s "$path" && ! -L "$path" && ! -L "$base/$rid" ]] || return 1
  bytes=$(wc -c <"$path" | tr -d '[:space:]') || return 1
  digest=$(shasum -a 256 <"$path" | awk '{print $1}') || return 1
  [[ $bytes =~ ^[0-9]+$ && $digest =~ ^[0-9a-f]{64}$ ]] || return 1
  receipt=$(remote receive "$rid" "$name" "$bytes" "$digest" <"$path") || return 1
  [[ $receipt == "SAVED $name" ]] || return 1
  printf '%s\n' "$receipt"
  printf '%s\n' "$digest" >"$path.sent"
}

finish_movie() {
  [[ -n $camera ]] || return 0
  local i code=0 name
  name=$(basename "$file")
  printf '\n' >&4
  exec 4>&-
  for ((i=0;i<250;i++)); do
    kill -0 "$camera" 2>/dev/null || break
    if [[ $i == 40 ]]; then kill -INT "$camera" 2>/dev/null || :; fi
    sleep .1
  done
  if kill -0 "$camera" 2>/dev/null; then
    printf '录制进程未正常退出，正在停止。请检查 %s\n' "$file" >&2
    kill -TERM "$camera" 2>/dev/null || :
    sleep 1
    kill -KILL "$camera" 2>/dev/null || :
  fi
  wait "$camera" || code=$?
  camera=''
  if [[ ! -s $file ]]; then
    remote signal "$run" "$name" error </dev/null || :
    printf '没有生成录像，请核对终端录屏权限。退出码 %s\n' "$code" >&2
    return 1
  fi
  printf 'Mac 已保存 %s\n' "$file"
  remote signal "$run" "$name" stopped </dev/null || :
  (send_movie "$file" || printf '同步未完成。保留本地文件，稍后可用 --retry 重传 %s\n' "$file" >&2) &
  run='' file=''
}

cleanup() {
  trap - EXIT
  trap '' HUP TERM INT
  finish_movie || :
  if [[ -n $watcher ]]; then
    kill "$watcher" 2>/dev/null || :
    exec 3<&-
  fi
  wait || :
  if [[ $connected == 1 ]]; then
    ssh -S "$socket" -O exit "$host" >/dev/null 2>&1 || :
  fi
  if [[ $owned == 1 ]]; then
    unlink "$lock/pid" 2>/dev/null || :
    rmdir "$lock" 2>/dev/null || :
  fi
  unlink "$work/control" 2>/dev/null || :
  unlink "$work/events" 2>/dev/null || :
  rmdir "$work" 2>/dev/null || :
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP

start_movie() {
  run=$1
  local name unique
  unique=$(uuidgen | cut -c 1-6) || exit 1
  name="mac_screen_$(date +%Y%m%d_%H%M%S)_$unique.mov"
  file="$base/$run/$name"
  [[ ! -L "$base/$run" && ! -e "$file" && ! -L "$file" ]] || exit 1
  mkdir -p "$base/$run" || exit 1
  # A private stdin prevents keystrokes in Terminal from terminating a take.
  exec 4<>"$work/control"
  (trap - INT TERM HUP; exec /usr/sbin/screencapture -v -D 1 -C -k "$file") <&4 4>&- 3<&- &
  camera=$!
  sleep 1
  kill -0 "$camera" 2>/dev/null || fail '录屏启动失败，检查终端权限后重试。'
  remote signal "$run" "$name" running </dev/null || fail '录屏状态连接断开。'
  printf '\n🔴 REC  %s  主屏幕 · 鼠标与点击 · 无声音。请确认 Mac 菜单栏出现录制图标。\n' "$run"
}

if [[ $option != --retry ]]; then
  mkdir "$lock" 2>/dev/null || fail "录屏助手已在运行。若上次异常退出，请核对 $lock/pid 。"
  owned=1
  printf '%s\n' "$$" >"$lock/pid"
  mkfifo "$work/control" "$work/events" || exit 1
  printf '只在 RoboDojo 控制页连接期间录制主屏幕，包括其他可见窗口和通知。录像保存在 Mac 并通过 SSH 同步至 %s。Ctrl+C 停止。\n' "$host"
  access=$(osascript -l JavaScript -e '
    ObjC.import("CoreGraphics");
    ["CGPreflightScreenCaptureAccess", "CGRequestScreenCaptureAccess"].forEach(function (name) {
      if (typeof $[name] !== "function") ObjC.bindFunction(name, ["bool", []]);
    });
    if (!$.CGPreflightScreenCaptureAccess()) $.CGRequestScreenCaptureAccess();
    Boolean($.CGPreflightScreenCaptureAccess());
  ') || fail '无法核对终端录屏权限，请检查 macOS 权限设置。'
  [[ $access == true || $access == 1 ]] || fail '请在「系统设置 → 隐私与安全性 → 屏幕与系统音频录制」中允许当前终端录屏。按 macOS 提示重启终端后重新运行。'
fi

# Authentication occurs before capture. Uploads reuse this private SSH connection.
if [[ $option == --tunnel ]]; then
  set -- -L 127.0.0.1:18000:127.0.0.1:8000
else
  set --
fi
ssh -M -S "$socket" -o ExitOnForwardFailure=yes -o ServerAliveInterval=4 -o ServerAliveCountMax=2 \
  -Nf "$@" "$host" || fail 'SSH 登录失败，或端口已被已有隧道占用。'
connected=1
if [[ $option == --retry ]]; then
  failures=0
  for path in "$base"/real_*/mac_screen_*.mov; do
    [[ -f $path && ! -f $path.sent ]] || continue
    send_movie "$path" || failures=1
  done
  exit "$failures"
fi
printf '等待 http://127.0.0.1:18000/ 上的 RoboDojo 控制页。请保持此终端打开。\n'
# Read a heartbeat even during idle periods. Fail closed on SSH loss or a stalled watcher.
ssh -T -n -S "$socket" -o BatchMode=yes "$host" "$program watch" >"$work/events" &
watcher=$!
exec 3<"$work/events"
while IFS= read -r -t 6 line <&3; do
  if [[ -n $camera ]] && ! kill -0 "$camera" 2>/dev/null; then
    fail 'Mac 录制已停止，自动助手也将退出。'
  fi
  next=''
  if [[ $line =~ ^ACTIVE\ (real_[0-9]{8}_[0-9]{6}_[0-9a-f]{10})$ ]]; then
    candidate=${BASH_REMATCH[1]}
    health=$(curl --noproxy '*' -fsS --max-time 2 "$url" 2>/dev/null) || health=''
    if [[ $health == *"\"episode_id\":\"$candidate\""* ]]; then next=$candidate; fi
  elif [[ $line != IDLE ]]; then
    fail '录屏服务状态异常，已停止。'
  fi
  if [[ $next != "$run" ]]; then
    finish_movie || exit 1
    if [[ -n $next ]]; then start_movie "$next"; else printf '等待下一回合。\n'; fi
  fi
done
fail '录屏连接中断，已停止。请检查 SSH 后重新启动。'
