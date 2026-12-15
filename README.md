# ![skydive2robot · 双臂机器人浏览器控制台宣传插画](demo/skydive2robot.png)

**Skydive 通过浏览器操控仿真中的 ARX X5 双臂。** Ubuntu 运行 RoboDojo 的 `general_pickup`，Mac 通过 SSH 连接控制台。人和 Skydive 通过三路相机观察桌面，操作同一组按钮，既能单击微调，也能长按连续移动。项目仅用于仿真，无需连接实体机器人或配置模型 API 密钥。

[快速开始](#快速开始) · [RoboDojo 环境](control.md#准备仿真环境) · [Mac 连接与录屏](MAC_QUICKSTART.md) · [单击提示词](SKYDIVE_PROMPT_STEP.txt) · [长按提示词](SKYDIVE_PROMPT_HOLD.txt) · [验收记录](test/general_pickup/acceptance.json)

## 从网页看一次操作

[![RoboDojo 实际控制页，右臂 Z− 按钮按下，中央显示头部、左腕和右腕相机](demo/hold-control.png)](demo/fde08fd15042002084321fff6d429459.mp4)

**演示第 30 秒**，鼠标正按住右侧面板上的 **Z−**，右臂随之下降。中间上方的头部相机显示整张桌面，下方两路腕部相机帮助判断夹爪与目标的相对位置。截图仅裁去浏览器顶部。这组视频展示控制过程，未完成本轮抓取。

[观看控制台录屏](demo/fde08fd15042002084321fff6d429459.mp4) · [头部相机](demo/episode_0000000_cam_head_fail.mp4) · [右腕相机](demo/episode_0000000_cam_right_wrist_fail.mp4)

## 快速开始

### 1. 在 Ubuntu 验证网页

准备 Git、[uv](https://docs.astral.sh/uv/) 和浏览器。安装脚本用 Python 3.11 创建独立环境。先运行 MOCK，单机即可验证按钮和指令顺序，无需 GPU、RoboDojo 或 Mac。

```bash
mkdir -p "$HOME/project" && cd "$HOME/project"
git clone https://github.com/Hooraydaydayup/skydive2robot.git
cd skydive2robot
bash scripts/setup.sh
bash scripts/start.sh --operator human --scenario sequence --control-mode step
```

在 Ubuntu 打开[本地控制台](http://127.0.0.1:8000/)。先在左臂选 **20 mm** 并单击 **X+**，再在右臂选 **15°** 并单击 **Yaw+**。接着单击左臂 **Close**，最后在右臂选 **10 mm** 并单击 **Z−**。每次操作前等页面显示 **READY**。第四步结束后运行以下命令，结果中的 `reason` 应为 `sequence_pass`。

```bash
bash scripts/result.sh --latest
bash scripts/stop.sh
```

想试长按，可运行 `bash scripts/start.sh --operator human --scenario pickup --control-mode hold`，刷新同一页面。按住网页上的方向按钮移动，松手停止，单击 **Open** 或 **Close** 控制夹爪。试用后运行 `bash scripts/stop.sh` 释放端口。

### 2. 在 RoboDojo 运行抓取任务

先按[仿真环境说明](control.md#准备仿真环境)安装官方代码、子模块、资产和两个 Conda 环境。默认从 `$HOME/benchmark/RoboDojo` 读取资源，其他位置可设置 `ROBODOJO_SOURCE`。在项目根目录运行以下命令，先用人工模式检查画面。

```bash
bash scripts/prepare_real.sh
bash scripts/robodojo.sh --operator human --control-mode step
```

等终端显示 **READY** 后打开[本地控制台](http://127.0.0.1:8000/)，确认顶部是 **RoboDojo**。单击一个方向，检查中间画面和状态是否更新。点 **Give up** 并确认 **End episode** 可结束这轮检查。其他启动、停止和测试命令见 [control.md](control.md)。

### 3. 接入 Mac 上的 Skydive

在 Ubuntu 选择下表中的一个模式启动新回合。在 Mac 按[联调指南](MAC_QUICKSTART.md)设置 `SKYDIVE_SSH`、建立隧道并启动录屏助手，打开 [Mac 控制台](http://127.0.0.1:18000/)。确认 **REC** 和回合模式后，将对应提示词全文交给 Skydive。助手录制整个主屏幕，请先收起无关窗口与通知。

## 两种控制模式与 Skydive 提示词

| 控制模式 | Ubuntu 启动命令 | 给 Skydive 的提示词 |
|---|---|---|
| 1. 单击移动 Step | `bash scripts/robodojo.sh --operator skydive --control-mode step` | [复制单击版](SKYDIVE_PROMPT_STEP.txt) |
| 2. 长按移动 Hold | `bash scripts/robodojo.sh --operator skydive --control-mode hold` | [复制长按版](SKYDIVE_PROMPT_HOLD.txt) |

每轮选一个模式。确认网页顶部的 Step 或 Hold 后，把对应文件全文交给 Skydive。启动时，程序把本轮提示词保存为 `results/<run_id>/prompt.txt`，同时在 `manifest.json` 中记录文件名和 SHA-256。两种模式都在单臂操作时单击 Open 或 Close 开合夹爪。

1. **单击移动**。在左臂或右臂面板选距离或角度。每单击一次方向按钮就执行一次固定增量，按住不会连续移动。要让两臂同时动，先点 Pair actions，左右各选一个动作，核对后点 Execute。Clear 清除本侧选择。再次点 Pair actions 退出配对。
2. **长按移动**。按住对应面板的方向按钮持续移动或旋转，松手停止。双臂同步时点 Pair directions，各选一个方向后按住 Hold together，松手两臂都停。退出配对后可单击夹爪按钮。

两臂一起动时，先在同一状态规划两条独立路径，逐步合并为一次官方 `take_action`。短路径结束后保持其最后目标。任一侧规划失败或间距检查失败，整条配对指令都不走。

<details>
<summary>控制参数、双臂路径限制与无进展退出</summary>

双臂路径用 X5 各连杆的包围盒检查世界 X 中线，考虑腕部相机和手指行程。以单关节间隔最多 0.005 rad 采样，要求两侧几何各距中线至少 30 mm。它限制同时跨中线操作，无法验证所有动态碰撞、手持物体或单臂路径。不要据此推断真实设备安全性。

Step 默认 5 mm，每侧可直接选 1、5、10、20 mm。Travel 临时显示 50 和 100 mm。超过 10 mm 的平移只生效一次，之后回到 5 mm，不能 Repeat。Last Δ 为上一次操作的实测抓取中心位移。° from down 由现有姿态计算，水平为 90°，向下为 0°。开度显示 0% 时提示复核是否夹空，页面不会判定接触或强制禁止闭合。

完成平移后，若抓取中心到指令终点的距离超过 3 mm，或姿态变化超过 1.5°，会提示 drift 并禁用 Repeat。长按会结束该手势，不再发下一段。两项阈值是根据首轮记录设定的实验参数，检测发生在短段完成后，无法保证单段的实测位移。页面不使用物体深度、真值坐标或任务标签判定何时闭合。

平移以抓取中心计，单位 mm。姿态使用 wxyz，以垂直向下为参考。Pitch、Roll、Yaw 分别绕世界 X、Y、Z 轴，增量左乘 `normalize(q_delta ⊗ q_current)`，旋转时保持抓取中心。Hold 按住期间逐段重规划，每段目标 5 mm 或 5°。实际速度受规划、动作步数和渲染影响。松开、拖出按钮、失焦或隐藏页面会释放，已开始的原生步会执行完。120 ms 续期，500 ms 未续期触发暂停。Stop 或掉线清空未执行轨迹，Resume 后须重新输入。没有因估计剩余预算不足而强制结束的逻辑。

默认连续 16 次运动尝试未进入新的量化本体状态即退出，包括重复开合、往返及规划失败。Hold 按内部规划段统计。只看双臂位置、姿态、开度，不能识别所有无效探索。等待与网络重试不消耗仿真动作，不以空动作凑步数。

</details>

## 仿真与观测

启动器在 `runtime/RoboDojo` 准备隔离副本，链接本地资产、第三方依赖和本项目适配器。RoboDojoDemo 处理评测连接与重置，动作来自网页。仿真沿用官方物理、动作计数、判分与终止条件。

首个场景使用 seed 0、layout 0、单环境单回合、非批处理、关节接口。网页数据仅含任务、三路 RGB、机器人自身状态、会话控制与操作历史。实测手指关节开度是额外本体观测，已在配置和记录中标明。数值为按手指关节行程归一化的开度，夹持时可能大于 0。官方分数、步数、目标真值与标定不发到页面。

## 运动中看画面

Step 和 Hold 都在每个原生动作步后使用 RoboDojo 的实际观测。三路相机和本体读数一起刷新。网页显示 LIVE 和近期显示帧率，动作结束才更新 OBS 和 Last Δ 并允许下一次操作。网络较慢时只保留最新一组待发预览。松手或 Stop 后丢弃待显示的预览，用最终观测校准。只有一个原生步的动作只会看到最终画面。等待输入时仿真不推进，画面保持静止。

默认显示上限 30 FPS，可用 `--display-fps` 调整。物理步长 0.004 秒，控制及录像采样为每仿真秒 25 次。Ubuntu 本地 Chrome 实测右臂长按旋转 7.72 FPS，双臂长按平移 6.32 FPS，固定步长长旋转 9.11 FPS。按浏览器渲染回调中首末变化预览之间的实际时间计算，Mac 经 SSH 的表现以页面读数为准。两轮动作执行实时因子分别为 Hold 0.356 和 Step 0.363，按原生步数除以控制频率再除以执行墙钟时长计算，含动作期间采图，排除规划与思考。

## 验收与记录

仓库只收录 [demo/](demo/) 中的演示视频。可查看[验收摘要](test/general_pickup/acceptance.json)、[Mac 录屏脚本](scripts/mac_record.sh)和 [Ubuntu 录像接收与校验脚本](scripts/mac_capture.py)。其他视频、RoboDojo 源码与资产、Conda 环境、运行时副本和原始日志都留在本地。验收摘要中的 `results/` 和各回合录像路径对应实验机上的文件。

每轮单独写入 `results/<run_id>/`。manifest 记录操作者声明和观测约定，sim_config 记录场景哈希和时间参数，events 记录交互，commands 记录执行区间、控制前后状态和耗时，observations 仅存测量值和图像哈希。summary 为当前状态，evaluation 核对计数、依赖版本、录像和原始 `_result.json`。缺少官方文件时无成绩。三路相机 MP4 和 [Mac 助手](MAC_QUICKSTART.md) 自动同步的主屏幕 MOV 都保存在 `test/general_pickup/<run_id>/`。开启助手后，每次在默认端口连接人工或 Skydive 控制页时，请先确认 Mac 显示 REC。脚本、人工与 Skydive 分开记录，现场声明另存 attestation。

MOCK 的 sequence 检查四条网页指令，pickup 用合成方块检查抓取流程。它们不计算接触动力学和真实几何碰撞，无法代替 RoboDojo。历史 MOCK 的开度为合成值。
