# CPU/GPU 温度桌面悬浮窗

一个轻量的 Windows 桌面悬浮窗，实时显示 CPU / GPU / 内存的硬件监控信息。

界面是一张无边框半透明玻璃卡片：**四个环形仪表 + 温度趋势曲线 + 底部统计**，
数值带平滑过渡动画，温度/占用按阈值变色，传感器读不到时显示 `--` 而不是假装正常。

```
┌───────────────────────────────┐
│ ● 硬件监控               LHM  │
│ ╱╲╱╲╱╲  57~79°               │  最近 2.5 分钟 CPU/GPU 温度
│    ╭────╮       ╭────╮        │
│    │ 58°│       │ 41°│        │  温度环（绿 → 黄 → 红）
│    ╰────╯       ╰────╯        │
│     CPU           GPU         │
│    12% 65W      30% 40W       │  占用率 / 功率
│    ╭────╮       ╭────╮        │
│    │ 42%│       │3900│        │  内存占用 / CPU 频率
│    ╰────╯       ╰────╯        │
│     内存          频率         │
│   13.4G 32G    6核 38W        │
│ CPU均50° 峰58°  风扇1891RPM   │
└───────────────────────────────┘
```

## 界面预览

| 日常轻载 | 满载告警 |
|---|---|
| ![normal](screenshots/normal.png) | ![stress](screenshots/stress.png) |

| 迷你模式（只看两个温度） | CPU 温度读不到时的降级显示 |
|---|---|
| ![mini](screenshots/mini.png) | ![real](screenshots/real.png) |

## 特性

- **环形仪表**：CPU/GPU 温度、内存占用、CPU 频率；环下副值是占用率与功率
- **温度趋势曲线**：最近 150 个采样点（默认 1 秒一次 ≈ 2.5 分钟），右上角标出纵轴范围
- **阈值配色**：CPU 70/85℃、GPU 65/80℃ 由绿转黄转红；占用率 60/90% 同理
- **平滑动画**：数值和弧线在两次采样之间插值过渡，不会跳字
- **迷你模式**：右键菜单切换，缩成两行紧凑布局，只占一小块屏幕
- **托盘图标**：实时显示 CPU 温度数字，颜色随温度档位变化
- **右键菜单**：显示/隐藏、迷你模式、鼠标穿透、窗口置顶、透明度、刷新间隔、
  开机自启（计划任务，登录时不弹 UAC）、重置窗口位置、退出
- **位置与偏好自动记忆**：写在 `config.json`，多屏拔插后不会把窗口丢到屏幕外
- **通用传感器识别**：不依赖具体型号命名，Intel/AMD、独显/核显/APU 都能识别

## 工作原理

内置 `LibreHardwareMonitorLib.dll`（在 `LibreHardwareMonitor/` 目录，未纳入 git），
通过 pythonnet 直接调用读取 CPU/GPU/内存传感器。

**读取 CPU 温度/功率需要管理员权限**，因此启动时会弹 UAC，请点「是」。
只有管理员身份运行才能读到 CPU 温度（否则温度显示 `--`，占用率/内存仍正常）。

实测（本机 i7-14700KF + RTX 3080，未提权）：
```
GPU 68°C / 1% / 85.6W / 1885 RPM      ← GPU 类指标无需提权即可读
CPU 占用 3.6%                          ← 占用率可读
CPU 温度 / 功率                        ← None（需要管理员 + HVCI 兼容驱动）
内存 56.1%  26.7G / 47.8G
```

## 使用

### 桌面快捷方式 / 批处理（推荐）

双击 **`start_here.bat`**（或 `start_modern.bat`）→ UAC 点「是」→ 悬浮窗启动。
想要一开机就是小小的两行温度，用 **`start_modern.bat mini`**。

也可以给桌面快捷方式传参数：目标填
`...\start_modern.bat mini`。

### 命令行

```bash
cd cpu-temp-widget
# 提权启动（PowerShell，能读到 CPU 温度）：
Start-Process pythonw -ArgumentList '"modern_widget.py"' -Verb RunAs

# 普通启动（不提权，只能读到 GPU 温度/占用率/内存）：
pythonw modern_widget.py
pythonw modern_widget.py --mini
```

### 操作

- 左键拖动移动位置（松手即记住）
- 右键菜单：迷你模式 / 鼠标穿透 / 透明度 / 刷新间隔 / 开机自启 / 退出
- 托盘图标左键点一下就弹同一个菜单
- 开了「鼠标穿透」后窗口不再接收鼠标，只能从**托盘菜单**关掉

## 文件说明

| 文件 | 作用 |
|------|------|
| `modern_widget.py` | **新版界面**：现代卡片 + 环形仪表 + 趋势曲线（主程序） |
| `temp_source.py` | 数据层：嵌入式 LHM 库读取 CPU/GPU/内存/风扇 |
| `cpu_temp_widget.py` | 旧版界面（三行文字），保留可用 |
| `preview.py` | 开发用：用合成数据把界面渲染成 PNG，不需要管理员权限 |
| `make_icon.py` | 按界面风格生成 `app.ico` |
| `run_test.py` | 开发用：真机跑一遍并抓屏，确认显示正常 |
| `download_lhm.py` | 下载 LHM 库到 `LibreHardwareMonitor/` |
| `modern_widget.spec` | 新版打包配置（PyInstaller） |
| `config.json` | 运行时生成：窗口位置、透明度、模式等偏好 |
| `run.log` | 运行日志（排查用） |

## 首次使用

```bash
# 1) 依赖
pip install -r requirements.txt

# 2) 下载内置的 LibreHardwareMonitor 库（约 12 MB，不在 git 里）
python download_lhm.py

# 3) 跑起来（管理员）
start_here.bat
```

## 打包成 exe

```bash
python make_icon.py                              # 生成图标
pip install pyinstaller
pyinstaller modern_widget.spec --noconfirm --clean
```

产物在 `dist/CPU温度悬浮窗.exe`（约 46 MB，单文件，无需 Python 环境）。
双击即弹 UAC，点「是」后以管理员身份运行；可单独拷到其它 Win10/11 机器使用。
（想要旧界面的 exe 就改用 `cpu_temp_widget.spec`。）

## 常见问题

**温度显示 `--`，只有占用率和内存有数？**
没提权，或系统开了内核隔离。见下一节。

**想改成默认就迷你/透明？**
右键菜单里改一次即可，会记进 `config.json`。也可直接编辑该文件：

```json
{ "mini": true, "opacity": 0.85, "interval_ms": 2000 }
```

**阈值想改？**
`modern_widget.py` 顶部：`CPU_WARN / CPU_HOT`、`GPU_WARN / GPU_HOT`、
`LOAD_WARN / LOAD_HOT`、`MEM_WARN / MEM_HOT`。

## Windows 11 24H2 / 内核隔离（HVCI）注意事项

LHM 默认用 WinRing0 内核驱动读 CPU 温度/功率，而 WinRing0 在微软「易受攻击驱动阻止列表」里，
**开启内核隔离（内存完整性，HVCI）的 Win11 24H2 会直接禁止它加载**——此时即使以管理员运行，
CPU 温度/功率也读不到（占用率、内存、GPU 等用户态数据仍正常）。

解决办法（二选一，推荐前者）：

1. **安装 PawnIO**（微软签名、HVCI 兼容），LHM 0.9.5+ 检测到它会自动优先使用：
   ```bash
   curl -LO https://github.com/namazso/PawnIO.Setup/releases/latest/download/PawnIO_setup.exe
   PawnIO_setup.exe -install -silent
   ```
2. 或关闭「Windows 安全中心 → 设备安全性 → 内核隔离 → 内存完整性」并重启（安全性降低，不推荐）。

## 兜底说明

若嵌入式 LHM 库不可用（如移动到其它机器未带 `LibreHardwareMonitor/` 目录），
程序会自动降级：WMI（需单独运行 LHM/OHM 并发布）→ psutil（仅内存/CPU 占用，
此时界面右上角标注变为「基础」）。

## 许可

本项目以 [MITNC-1.0（MIT + NO CLAUDE 许可）](LICENSE) 发布：对除 Anthropic 及其关联方（含 Claude）外的所有人保持完整 MIT 权利（含商用）。
