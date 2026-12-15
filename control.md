# Skydive2Robot 启动与停止

在 Ubuntu 执行。网页仅绑定回环地址，默认 `127.0.0.1:8000`。Mac 端按 [联调与自动录屏](MAC_QUICKSTART.md) 连接。切换后端前需结束占用同一端口的服务。

## RoboDojo

```bash
cd /home/ubuntu/project/skydive2robot
bash scripts/robodojo.sh --mac-pair
```

上面一条命令依次运行人工点动检查、Skydive 单击移动、Skydive 长按移动。每个回合单独启动、保存和清理。前一轮出现 ENDED 后停止当前操作者，等终端下一条 READY 再刷新网页。初始化通常需要几十秒。中途出现基础设施错误会停止序列。

Mac 已安装录屏助手且没有其他隧道时，在 Mac 终端用 `/bin/bash ~/skydive-record.sh ubuntu@192.168.1.100 --tunnel` 同时建立默认转发和录屏连接。若已有隧道，省略 `--tunnel`。控制页连接后确认 Mac 出现 REC 和系统录制图标，再让操作者开始。默认匹配 Ubuntu 8000 和 Mac 18000 端口。保持助手运行即可覆盖连续回合。

单次运行可选用以下任一命令。

```bash
bash scripts/robodojo.sh --operator human --control-mode step
bash scripts/robodojo.sh --operator skydive --control-mode step
bash scripts/robodojo.sh --operator skydive --control-mode hold
```

| 模式 | 单臂控制 | 双臂同步 | Skydive 提示词 |
|---|---|---|---|
| `step` 单击移动 | 选择步长后单击方向，立即执行一步 | 点 Pair actions，每臂选一项再点 Execute | [单击版](SKYDIVE_PROMPT_STEP.txt) |
| `hold` 长按移动 | 按住移动或旋转，松手停止 | 点 Pair directions，每臂选方向，按住 Hold together | [长按版](SKYDIVE_PROMPT_HOLD.txt) |

默认单臂时，两种模式的 Open 和 Close 都只需单击。每次 Skydive 抓取回合按启动模式自动复制相应提示词到 `results/<run_id>/prompt.txt`，来源和摘要保存在 `manifest.json` 的 `prompt_source` 和 `prompt_sha256`。在 Mac 上复制对应文本到新的 Skydive 会话。

可用 `--port 8000`、`--no-progress-limit 16`、`--display-fps 30`、`--startup-timeout 600`、`--end-grace 12` 调整端口、无进展阈值、浏览器提交帧上限、启动超时与回合结束后保留页面的秒数。物理步长与控制频率沿用官方配置。30 FPS 仅为上限。

网页 Stop 在原生步边界中断并暂停。Resume 恢复接收新动作。Give up 二次确认后结束本轮并由官方收尾。在 Ubuntu 前台按 Ctrl+C 或在另一终端执行停止命令会中止整个服务及后续回合，可能没有官方成绩。

```bash
bash scripts/robodojo.sh --stop
```

用 `curl -fsS http://127.0.0.1:8000/health` 可在服务就绪期间查状态。按实际 run_id 查记录或补充现场声明。只有由 Mac 上的 Skydive 操作的回合才使用 attest。人工介入用 assisted 替换 independent。

```bash
bash scripts/result.sh <run_id>
bash scripts/attest.sh <run_id> --confirm-mac-skydive --intervention independent
.venv/bin/python scripts/summarize_pickup.py <单臂抓取的run_id>
```

单臂统计把首次闭合前的水平移动和旋转计为 align，向下计为 descend，夹爪计为 close 或 open，闭合后上升计为 lift，其他调整计为 transport。分段只用于分析动作开销，不参与计分。

在 Ubuntu 执行 `/usr/bin/python3 -I -B -u scripts/mac_capture.py watch --once` 可检查当前回合是否允许录屏。ACTIVE 只表示已连接符合条件的控制页。用 `bash scripts/result.sh <run_id>` 查看最新 Mac 进程消息和已校验的屏幕分段，另列于 `mac_screen`。三路仿真视频和评分照常独立归档，录屏上传可晚于官方评测完成。

## MOCK

```bash
bash scripts/doctor.sh
bash scripts/start.sh --operator skydive --scenario sequence --control-mode step
bash scripts/result.sh --latest
bash scripts/restart.sh --operator human --scenario pickup --control-mode hold
bash scripts/stop.sh
```

start、restart、stop 和 result 的 --latest 选项只管理 MOCK。restart 无参数沿用上次配置，传参时其余选项按默认值。模拟故障可用 `--scenario failure` 或 `--scenario timeout`。MOCK 可设置 `--step-ms 55` 与 `--max-steps 200`。

## 回归验证

```bash
.venv/bin/python -m unittest discover -s tests -v
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PWD/runtime/RoboDojo:$PWD/runtime/RoboDojo/XPolicyLab" /home/ubuntu/miniconda3/envs/RoboDojo/bin/python -m unittest tests.test_robot -v
.venv/bin/python -m tests.wire --idle 60
.venv/bin/python -m tests.browser_suite
node tests/test_controls.cjs
```

XPolicyLab 单测需已运行过 `bash scripts/prepare_real.sh`。浏览器测试需要本机 Chrome、Node 与 Playwright。真实按钮检查需单独启动 `bash scripts/robodojo.sh --operator script --control-mode step --port 18081`，在另一终端执行 `node tests/real_dual.cjs <run_id>`，再以 hold 模式新开回合复测。使用本机打包环境时，设置以下变量。

```bash
export NODE_HOME="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/node"
export NODE_PATH="$NODE_HOME/node_modules"
export PATH="$NODE_HOME/bin:$PATH"
```

验证连续画面时，在独立的脚本回合执行以下命令。第二条在另一终端运行，使用启动时输出的回合 ID。将 hold 改为 step 可测试固定步长。每个脚本使用一个全新回合。

```bash
bash scripts/robodojo.sh --operator script --control-mode hold --port 18081 --end-grace 6
node tests/real_stream.cjs <run_id>
```

`results/<run_id>/stream_check.json` 记录运动时三路已解码图像在浏览器渲染回调中的变化次数、头部画面显示帧率、松手或 Stop 到界面稳定的时延，以及 Resume 后是否静止。仅统计实际变化的预览帧。官方录像的 25 FPS 使用仿真时间，浏览器显示使用墙钟时间。

真实按钮检查只接管 script 回合，以 Give up 主动结束。保留官方失败结果，单列为控制功能检查。独立抓取观察可用 `node tests/real_buttons.cjs <run_id>`，输入 `right y 10` 等操作，在 Step 中数值指毫米或度，在 Hold 中为有符号的鼠标按住毫秒数。脚本不内置目标位置或抓取动作序列。
