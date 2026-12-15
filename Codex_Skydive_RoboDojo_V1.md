# Codex 任务｜用 Mac 上的 Skydive 操作 Ubuntu 上的 RoboDojo 双臂仿真

你是运行在 Ubuntu 主机上的 Codex。请在本机直接完成下面的工程实现、测试和交付。先检查已有环境，再开始编码。每阶段给出简短进展，继续完成所有能在 Ubuntu 侧验证的工作。最终用中文报告。

## 1. 第一版要回答的问题

Skydive 只看 Mac 浏览器上的三路 RGB、官方任务指令和机器人自身状态，能否通过点击方向、步长、旋转和夹爪按钮，让 RoboDojo 的双臂 ARX X5 完成指定物体抓取？

V1 交付阶段 1–4，采用 Mode A 增量控制。第一轮跑 `general_pickup`，单环境、单回合、固定种子。先由人通过同一网页验证控制链路，再用全新回合让 Skydive 独立尝试。目标是完成一次可复核的测试，模型抓取失败也要保留原始记录。

- Ubuntu 主机预计为 Ubuntu 22.04、RTX 4090 48 GB、Isaac Sim 5.1、Python 3.11。以本机检查和锁定版本的依赖为准。
- Mac 已有 ChatGPT 桌面客户端。Skydive 通过屏幕和鼠标操作网页。Mac 无需安装 Isaac Sim，无需额外的 GPT API、VLA 权重或代理模型。
- 只运行仿真。不要连接 JAKA、D405、ROS 真机驱动或真实控制器。不要写入或修改 `/home/ubuntu/BL/moveit`、Fast-RUA、已有抓取仿真及原有 Python 环境。
- 工作根目录为 `/home/ubuntu/BL/skydive`。先检查已有文件、Git 状态和适用的 AGENTS.md。保留用户已有改动。新增代码、配置、独立环境、资产和实验结果优先放在工作根目录下。已有兼容资产可只读复用。避免重复下载大型数据、全局升级驱动或覆盖系统依赖。

## 2. 实现路线

| 组件 | 位置与职责 |
| --- | --- |
| 仿真与评测 | Ubuntu 上的 RoboDojo、Isaac Sim、双臂 ARX X5。沿用原始任务、场景、步数、终止和计分 |
| 网页策略适配器 | 在项目专用 XPolicyLab 副本中新增 `policy/skydive_bridge/`，接入单回合评测循环 |
| 动作执行 | Ubuntu 端把点动转为抓取中心目标，复用现有位姿换算、cuRobo 规划和原生关节动作执行 |
| 通信 | Ubuntu 上的 `bridge/` 运行 FastAPI + WebSocket，提供静态网页、受限观测和命令通道 |
| 控制台 | `frontend/` 提供浏览器页面。Mac 只需打开页面，Ubuntu 本机也能用同一页面调试 |
| 结果 | `results/<run_id>/` 分开保存自动测试、人工和 Skydive 的记录 |

优先阅读 [RoboDojo](https://github.com/RoboDojo-Benchmark/RoboDojo)、[安装说明](https://robodojo-benchmark.com/doc/usage/install-and-download/)、[XPolicyLab 基础适配器](https://github.com/XPolicyLab/XPolicyLab/blob/main/policy/demo_policy/deploy.py)、[末端控制示例](https://github.com/XPolicyLab/XPolicyLab/tree/main/policy/GPT_6_Astra_Direct_EEF) 和 [RoboProbe 观测协议](https://github.com/RoboProbe/RoboProbe/blob/main/docs/llm_benchmark_protocol.md)。以检出的实际版本为准，记录提交号和资产版本。

### 阶段 1　先跑通官方仿真

1. 检查 GPU、显存、磁盘、驱动、已有 Isaac Sim、Isaac Lab、cuRobo、Python 环境、可用端口和局域网地址。先核实评测所需资产和下载量，只获取必要的机器人、场景、物体与布局。跳过训练数据、模型权重与全量演示集。
2. 将 RoboDojo 放在 `/home/ubuntu/BL/skydive/RoboDojo`。优先使用其配套的 `XPolicyLab/`、`third_party/IsaacLab/` 和 `third_party/curobo/`。若已有可用检出，先核对版本。检查安装脚本对子模块的更新行为，确认依赖版本后再新增适配器。XPolicyLab 策略服务、网页服务与仿真端如有 websockets 等版本冲突，分别建环境。RoboProbe 只用作代码参考，它也以 XPolicyLab 名称导入，避免包冲突。
3. 查看 `bash scripts/robodojo.sh doctor --help` 和 `bash scripts/robodojo.sh eval --help`，按当前版本执行检查。首轮使用 `general_pickup`、`arx_x5`、`seed=0`、`eval_num=1`、`num_envs=1`、`eval_batch=false`。核对加载的实际布局文件，种子与布局编号分别记入后台日志。
4. 启动无窗口仿真并保留相机渲染。确认能读到当轮具体任务文本、头部与左右腕三张不同的 RGB 图像、双臂实测状态。核对通道颜色、方向、左右对应、渲染延迟。核对当前版本的 `obs["instruction"]` 和 `obs["vision"][相机名]["color"]`。检查动作前后图像与状态是否同步，尤其留意相机画面滞后一帧。

**验收**　生成一份环境检查报告和一次真实 RoboDojo 初始化记录。如 GPU、网络、资产授权或依赖阻塞，保留准确报错与恢复命令，同时继续实现和测试通信、网页及离线适配器。模拟数据须显著标记为 MOCK，不能计入仿真成绩。

### 阶段 2　实现网页与仿真之间的通信

- Ubuntu 端从 `eval_one_episode(TASK_ENV, model_client)` 一类的当前版本入口接入。预先核实原始 `get_obs()`、`take_action()` 和 `is_episode_end()` 调用约定。网页等待放在评测客户端的独立通道。避免长期挂起原策略服务器的 `get_action` RPC。不要启动示例中的模型推理、计费 API 或 VLM 评分。
- 只有仿真主线程调用 Isaac 和 RoboDojo。独立 Web 进程或线程通过本机有界消息队列交换观测和命令。浏览器读取缓存，等候指令时不因刷新页面而反复调用 `get_obs()` 或写入重复录像帧。默认单控制端、至多一条在执行的动作。观测可丢弃过时帧，命令必须逐条确认。
- 首版用 WebSocket 传 JPEG 与状态即可。每组观测包含同一回合的 `episode_id` 和 `observation_id`。页面在三路图像与状态同步更新后才能再次操作。运动过程中可发中间画面，禁止并发追加动作。
- 发送前只提取白名单字段。显示当轮官方简短指令、三路 RGB、实测机器人状态、执行状态及动作历史。浏览器收到的 HTML、接口、WebSocket 和调试信息均不得包含深度、相机标定、物体真值位姿、分割掩码、布局文件、目标高亮、参考轨迹、即时奖励、得分或下一步提示。结束后可显示回合结束，详细成绩由 Ubuntu 单独保存。
- 默认仅监听 Ubuntu 的 `127.0.0.1:8000`，Mac 用 SSH 本地转发访问同源网页。若 SSH 不可用，可提供显式开启的可信局域网模式，绑定指定内网地址，使用随机会话凭据、来源校验和单控制端锁。不要自动改防火墙或向公网暴露服务。不要记录密钥。

Mac 连接示例，交付时根据实际用户名、地址和端口给出可复制命令。已有 SSH 服务时使用，无须另外开 Web 端口。

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18000:127.0.0.1:8000 ubuntu@<Ubuntu局域网IP>
```

保持隧道运行，Mac 浏览器打开 [控制台](http://127.0.0.1:18000/)。由用户在启动 Skydive 前完成登录或配对。

### 阶段 3　实现 Mode A 点动控制

制作单屏网页，适配 1440×900 和 1280×800。头部相机为主视图，两路腕部相机并列。任务文本、当前控制臂、步长和就绪状态始终可见。按钮大且位置固定，有清楚的文字和单位，状态更新不引起按钮跳动。靠点击完成全部操作，不依赖悬停或长按。

| 控件 | 行为 |
| --- | --- |
| Left / Right / Both | 清楚标示当前选择。Both 对双臂施加相同增量，任一侧规划失败则两侧均不执行 |
| X±、Y±、Z± | 世界坐标系平移。步长 1、5、10、20、50、100 mm |
| Roll±、Pitch±、Yaw± | 步长 1、5、15、30、90°。按所选 EEF 适配器的姿态约定转换，并在界面说明 |
| Open / Close | 单独控制选定夹爪，显示实际开合状态 |
| Execute | 默认选择动作后提交一次。显示待执行内容并防重复提交 |
| Stop / Give up | Stop 清空待执行指令并在可中断的动作步边界停下。Give up 结束此轮并记原因。重置和切换任务由 Ubuntu 评测端管理 |

一次已提交动作的协议示例。ID 由运行时生成，前后端共享同一份字段定义。

```json
{
  "episode_id": "ep-001",
  "observation_id": 12,
  "command_id": "cmd-013",
  "arm": "right",
  "action": "move_relative",
  "axis": "z",
  "delta_mm": 20
}
```

执行规则如下。

1. 网页从 `READY` 进入 `PLANNING`、`EXECUTING`，取得新的实测观测后恢复 `READY`。另外实现 `PAUSED`、`ENDED`、`ERROR`。只有 READY 接收运动命令，Stop 独立可用。拒绝跨回合、过期、重复、越界、非有限值和未经授权的输入。断连暂停，重连重新同步，不能重放旧动作。
2. 以最新实测抓取中心位姿为基准，毫米转米，按参考实现处理四元数顺序、角度、工具偏置和夹爪方向。未选中臂保持原有目标，平移和旋转不得误开夹爪。用现有 `pose.py` 或等价实现完成抓取点与法兰变换，偏置只换算一次。
3. 参考 XPolicyLab 的 `GPT_6_Astra_Direct_EEF` 实现，复用几何换算、规划与动作校验，把决策输入换成网页指令。使用 cuRobo 输出关节轨迹时配置 `action_type=joint`。按原生接口逐步提交并检查终止。不要跳写物体或机器人状态、瞬移、用真值吸附或写死抓取轨迹。
4. 评测器等候网页时不提交空动作、不推进物理步数。动作执行继续使用官方控制频率及步数预算。超时与断连单独记为基础设施事件。停止 Skydive 不保证自动取消 Ubuntu 上的已下发动作，因此另提供 Ubuntu 端停止命令。
5. 规划失败时显示简短原因和最新观测，不静默改成其他动作。执行结束仅表示本次指令结束，不得由网页自行判定任务成功。

**验收**　先用浏览器自动化和模拟后端检查状态机，再在真实 RoboDojo 环境内分别验证左右臂小幅平移、旋转、夹爪开合、未选臂保持、动作后画面更新。验证模型只收到白名单字段。测试等待期间步数不变、重复点击只执行一次、断连重连无重复运动、Stop 后无剩余轨迹继续执行。分别保存证据。

### 阶段 4　Mac 与 Skydive 联调

先让用户在 Mac 上人工测试连接和点动，再启动新的独立回合。Ubuntu 端应能一条命令启动并等待连接。没有 Mac 控制权时，完成所有 Ubuntu 本机验证，给出 Mac 侧操作步骤，把跨机和 Skydive 实测标为待验证。

在交付目录生成 `SKYDIVE_PROMPT.txt`，可按最终面板名称调整以下提示词。

> 只操作当前 RoboDojo 仿真网页。先阅读页面给出的任务指令，结合头部和两路腕部 RGB 画面以及夹爪状态，自主决定使用哪只手臂。选择手臂、步长与方向，再点击 Execute。每次只提交一条动作，等待 READY 和新画面后再判断。远处使用较大步长，靠近物体时缩小步长。按任务要求抓取并保持目标，任务结束后停止。判断无法继续时使用 Give up。不要切换应用、查看源码、使用终端、重置任务或索取提示。连接中断或状态不明时停止，等待人工处理。

首个回合使用 [general_pickup 官方任务](https://github.com/RoboDojo-Benchmark/RoboDojo/blob/main/task/RoboDojo/tasks/general_pickup.py)。按本轮指令识别目标，单独抓起它并抬高至少 10 cm，保持夹持。保留官方成功条件、实际步数限制和原始结果。人工操作、脚本验证、Skydive 自主测试分别标记。人工在自主回合中干预时单独标记，不能算独立成功。

## 3. 完工交付清单

- [ ] 生成 `README.md`、依赖与版本记录、可重复运行的安装和诊断脚本。给出真实绝对路径，说明哪些环境和资源已经复用。
- [ ] 提供一键启动、停止、重启单回合和查看结果的入口。默认只运行 `general_pickup` 一轮。实际执行并验证交付的命令。重跑时保留已有结果。
- [ ] 每轮保存运行配置、任务与实际布局、操作者类型、时间戳、网页命令、原生动作步数、规划结果、执行前后状态、异常与人工干预、三路关键帧或视频、原始计分文件及摘要。原始评分缺失时明确写明，不能补造。
- [ ] 提供中文 `MAC_QUICKSTART.md` 和 `SKYDIVE_PROMPT.txt`。写清实际 IP、隧道命令、网址、Skydive 屏幕录制与辅助功能权限、启动顺序、停止方法及常见错误。Mac 端仅展示控制页，避免其他信息进入模型视野。
- [ ] 输出验收表，分列离线测试、Ubuntu 真仿真、本机浏览器、Mac 人工联调和 Skydive 自主抓取。每项写明通过、失败或待验证，并附证据路径。说明尚未解决的问题和恢复入口。遇到具体阻塞时继续完成不依赖它的工作。

## 4. 后续实验规划

本轮只实现 V1。保留任务、种子、控制模式、运行编号和日志接口，方便下一阶段扩展。

- 阶段 5 增加 Mode B 绝对末端位姿控制和 Mode C 高层技能。读取物体真值的条件单独标为特权信息实验。
- 阶段 6 先在 `general_pickup`、`stack_blocks`、`stack_bowls`、`insert_tubes`、`make_toast` 各测 10 个布局，统计成功率、阶段得分、墙钟耗时、仿真步数、动作数与人工干预。最后再评估完整 42 × 50 回合的时间与使用额度。V1 不启动这些批次，不发布排行榜成绩。
