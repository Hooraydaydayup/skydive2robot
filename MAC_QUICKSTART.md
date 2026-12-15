# Mac 上用 Skydive 操作 RoboDojo

## 自动录屏与连接

Ubuntu 在 `/home/ubuntu/project/skydive2robot` 执行 `bash scripts/robodojo.sh --mac-pair`。若已有回合，沿用现有服务。单回合命令见 [control.md](control.md)。助手会为 Mac 上的 Skydive 和人工 RoboDojo 回合录制主屏幕、鼠标和点击，不录音。脚本验收和 MOCK 不触发录屏。请先收起无关窗口和通知，把控制页放在主屏幕上。

第一次使用或更新助手时，在 Mac 终端从 Ubuntu 复制脚本。下方示例使用 Wi-Fi，走有线连接时将地址换成 `192.168.51.201`。

```bash
scp ubuntu@192.168.1.100:/home/ubuntu/project/skydive2robot/scripts/mac_record.sh ~/skydive-record.sh
```

**已有 SSH 隧道**时，保留原终端，在 Mac 新终端执行以下命令。

```bash
/bin/bash ~/skydive-record.sh ubuntu@192.168.1.100
```

**以后新开会话**时，一条命令同时建立 SSH 隧道并启动自动录屏助手。

```bash
/bin/bash ~/skydive-record.sh ubuntu@192.168.1.100 --tunnel
```

首次登录核对主机指纹，下载和连接可能各需输入一次密码。按照 [Apple 说明](https://support.apple.com/zh-cn/guide/mac-help/mchld6aa7d23/mac)，在「系统设置 → 隐私与安全性 → 屏幕与系统音频录制」允许终端录屏。若系统要求，重启终端后重新运行。Skydive 的屏幕录制和辅助功能权限需独立授权。不要把密码发给 Skydive。地址变化时在 Ubuntu 执行 `bash scripts/doctor.sh`。不要将服务发布到公网。

打开[控制台](http://127.0.0.1:18000/)，等待终端显示 **🔴 REC** 并确认系统录制图标出现，再启动 Skydive。只保留一个控制页。助手每秒核对 Ubuntu 的控制连接和 Mac 本地隧道的回合编号。在控制页连接期间录制，包括等待操作及 PAUSED 的时间。主屏幕上出现的其他内容也会被录下。

ENDED、控制页断开、回合更换或连接丢失时停止录制。只要助手和 SSH 正常运行，下一轮连接会自动开始新录像，重连可能产生多段。助手不会随系统登录启动。可在对应终端按 Ctrl+C 退出。若使用了 `--tunnel`，它建立的转发也会关闭。

## 查看视频

每段录像先存到 Mac 的 `~/Skydive/test/general_pickup/<run_id>/mac_screen_*.mov`，结束后通过 SSH 自动同步到 Ubuntu 的 `/home/ubuntu/project/skydive2robot/test/general_pickup/<run_id>/`，与三路相机 MP4 放在一起。系统录屏使用真实经过时间，保留思考和等待。相机 MP4 使用仿真时间，两种录像的时长通常不同。

终端的 **REC** 代表录屏进程已启动，**SAVED** 代表 Ubuntu 已核对字节数、SHA-256、静音视频轨道与首段解码。Ubuntu 在 `results/<run_id>/mac_recorder.json` 中记录最新进程消息，在同一目录的 `mac_screen.json` 中列出已通过校验的文件。若同步失败，Mac 本地原片仍会保留。恢复网络后，在 Mac 执行以下命令重传未收到确认的录像。

```bash
/bin/bash ~/skydive-record.sh ubuntu@192.168.1.100 --retry
```

## 三个独立回合

1. **人工点动**。等 Ubuntu 显示 READY，在 Mac 打开[控制台](http://127.0.0.1:18000/)，只保留一个控制页。确认显示 RoboDojo、Manual、READY 和 OBS 001。手动在任一侧选 10 mm，单击 Y + 就会移动。等新画面和 READY。点 Give up 再确认 End episode，结束这次连接检查。这个回合单独存档，不计入两次自主抓取。
2. **单击移动 Step**。等下一轮 READY 后刷新同一网址，确认没有 Manual 字样，显示 Step 和 OBS 001。启动全新 Skydive 会话，只复制[单击移动提示词](SKYDIVE_PROMPT_STEP.txt)。每侧默认 5 mm，选好步长后单击方向就执行一步。Open 和 Close 也直接单击。双臂操作时点 Pair actions，两侧各选一个动作再点 Execute。Clear 清除本侧选择，再次点 Pair actions 返回单臂操作。
3. **长按移动 Hold**。上一轮显示 ENDED 时先停止 Skydive。待新的 READY 后再次刷新，确认显示 Hold 和 OBS 001。另开会话，只复制[长按移动提示词](SKYDIVE_PROMPT_HOLD.txt)。单臂按住相应面板的方向，双臂使用 Pair directions，各选方向后按住 Hold together。松手两侧都停。退出配对后 Open 和 Close 直接单击。

Ubuntu 启动 Skydive 抓取回合后会打印所选提示词的路径。可直接复制当轮 `results/<run_id>/prompt.txt` 的完整内容。每轮只使用一种控制方式和对应的一份提示词。

每次切换都重新启动仿真，旧页面不会自行控制下一轮。两轮间会有约一分钟的服务空档。若看不到 Ubuntu 终端，可稍候刷新同一网址，直到新一轮页面可用。无需重建隧道。若初次使用，按 Mac 客户端提示在隐私与安全性中启用屏幕录制和辅助功能权限。开始自主回合前收起其他应用，不显示终端、分数、示例轨迹或上一轮记录。不要代点、纠正或提供抓取策略。

## 停止与核验

单独测试长按时，在 Ubuntu 运行 `bash scripts/robodojo.sh --operator skydive --control-mode hold`。在 Mac 刷新原控制页，确认显示 Hold to move、READY 和 OBS 001。按住网页上的平移或旋转按钮，运动中观察 LIVE 和三路画面。显示的 FPS 来自当前浏览器。松开时正在执行的原生步会走完，等 READY 和 Last Δ 更新后再微调。静止时不消耗动作步，也不重复发送画面。

Stop 会丢弃尚未执行的轨迹。Resume 只恢复接收新命令。页面断连、失焦、移出长按按钮时会停止持续控制。若出现异常，停止 Skydive，必要时在 Ubuntu 运行 `bash scripts/robodojo.sh --stop`。确认不再使用隧道后在 Mac 的 SSH 终端按 Ctrl+C。

`BUSY` 通常表示已有控制页，关闭重复页面。连接失败时先确认回合是否初始化完毕、SSH 终端是否还在运行。若页面显示 MOCK，请检查 Ubuntu 端的服务类型。按 [启动与核验命令](control.md) 查看结果，分别报告两轮是否有人工提示、点击或接管。仅凭启动时的 operator 参数不能确认 Skydive 实际独立完成了操作。
