# -*- coding: utf-8 -*-
"""离屏渲染预览：不需要管理员权限、不读真实硬件，用合成数据把界面画成 PNG。

用法:
    python preview.py                # 输出全部场景
    python preview.py normal stress  # 只输出指定场景
"""
from __future__ import annotations

import math
import os
import random
import sys
import time

# 注意：这里故意不用 QT_QPA_PLATFORM=offscreen —— 离屏平台加载不到系统字体，
# 画出来只有图形没有文字。改为创建隐藏窗口后 render()，字体/DPI 与实际运行一致。
# 配置也写到临时目录，别动用户正在用的 config.json
os.environ.setdefault("CPU_TEMP_WIDGET_CONFIG", os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "screenshots"))

from PyQt5.QtCore import Qt, QTimer  # noqa: E402
from PyQt5.QtGui import QColor, QPainter, QPixmap  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

import temp_source  # noqa: E402
import modern_widget  # noqa: E402
from modern_widget import TempWidget  # noqa: E402

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "screenshots")

SCENARIOS = {
    # 日常轻载
    "normal": dict(cpu_temp=52.0, gpu_temp=38.0, cpu_load=11.0, gpu_load=6.0,
                   cpu_power=38.0, gpu_power=22.0, mem_load=42.0, cpu_freq=3900.0,
                   gpu_fan=0.0, mem_used_gb=13.4, mem_total_gb=32.0),
    # 满载：温度进黄/红区间，看配色是否够醒目
    "stress": dict(cpu_temp=88.0, gpu_temp=79.0, cpu_load=97.0, gpu_load=99.0,
                   cpu_power=156.0, gpu_power=171.0, mem_load=78.0, cpu_freq=5100.0,
                   gpu_fan=2180.0, mem_used_gb=24.9, mem_total_gb=32.0),
    # 传感器读不到（未提权 / HVCI 环境），检查 -- 与灰阶显示
    "nodata": dict(cpu_temp=None, gpu_temp=None, cpu_load=None, gpu_load=None,
                   cpu_power=None, gpu_power=None, mem_load=41.0, cpu_freq=None,
                   gpu_fan=None, mem_used_gb=13.1, mem_total_gb=32.0),
}


def synth_stats(**kw) -> temp_source.Stats:
    st = temp_source.Stats()
    core = kw.pop("cpu_temp", None)
    st.cpu_temp = core
    st.cpu_temp_max = None if core is None else round(core + 4.0, 1)
    st.cpu_cores = 6
    st.gpu_name = "NVIDIA GeForce RTX 5060 Ti"
    st.source = "lhm" if core is not None else "psutil"
    for k, v in kw.items():
        setattr(st, k, v)
    return st


def seed_history(w: TempWidget, cpu: float, gpu: float, n: int = 150) -> None:
    """造一段有起伏的温度历史，让曲线看起来是活的。

    cpu/gpu 传 None 表示该传感器读不到 —— 与真实运行时一致（refresh 里也会塞 None）。
    """
    random.seed(7)
    w._hist_cpu.clear()
    w._hist_gpu.clear()
    for i in range(n):
        t = i / max(1, n - 1)
        if cpu is not None:
            w._hist_cpu.append(round(cpu + 9 * math.sin(t * 6.1) * (0.35 + t) + random.uniform(-1.1, 1.1), 1))
        else:
            w._hist_cpu.append(None)
        if gpu is not None:
            w._hist_gpu.append(round(gpu + 7 * math.sin(t * 5.2 + 1.7) * (0.3 + t) + random.uniform(-0.9, 0.9), 1))
        else:
            w._hist_gpu.append(None)


def render(w: TempWidget, name: str) -> str:
    # 隐藏窗口也能被 render() 画出来（透明底 + 圆角卡片），且用的是真实系统字体
    w.setAttribute(Qt.WA_DontShowOnScreen, True)
    w.show()
    w._timer.stop()
    QApplication.processEvents()

    pm = QPixmap(w.width(), w.height())
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    w.render(p)
    p.end()
    w.hide()

    # 透明底导出后看不清卡片边界，垫一层接近桌面壁纸的底色
    out = QPixmap(w.width() + 40, w.height() + 40)
    out.fill(QColor(38, 44, 58))
    p = QPainter(out)
    p.drawPixmap(20, 20, pm)
    p.setPen(QColor(255, 255, 255, 30))
    p.drawRect(20, 20, pm.width() - 1, pm.height() - 1)
    p.end()

    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"{name}.png")
    out.save(path)
    print(f"{name}: {path}  ({out.width()}x{out.height()})")
    return path


def build(app: QApplication, scenario: str, mini: bool = False) -> TempWidget:
    cfg = SCENARIOS[scenario]
    # 每次从干净配置起，避免上一次预览（比如 mini 模式）留下的开关污染本次
    modern_widget.save_config(dict(modern_widget.DEFAULTS))
    w = TempWidget()
    if mini:
        w.set_mini(True)
    st = synth_stats(**cfg)
    w._stats = st
    w._targets.update({
        "cpu_temp": st.cpu_temp, "gpu_temp": st.gpu_temp, "cpu_load": st.cpu_load,
        "gpu_load": st.gpu_load, "cpu_power": st.cpu_power, "gpu_power": st.gpu_power,
        "mem_load": st.mem_load, "cpu_freq": st.cpu_freq,
    })
    seed_history(w, cfg["cpu_temp"], cfg["gpu_temp"])
    w._sync_rings()
    # 把动画推到目标值（真实运行时是 1 秒内平滑爬过去）
    for _ in range(60):
        w._step_anim()
    w._sync_rings()
    return w


def build_real(app: QApplication) -> TempWidget:
    """用本机真实传感器数据渲染（未提权时 CPU 温度会是 --，正好验证降级显示）。"""
    import temp_source
    modern_widget.save_config(dict(modern_widget.DEFAULTS))
    w = TempWidget()
    st = temp_source.get_stats()
    print("真实数据:", st)
    w._stats = st
    w._targets.update({
        "cpu_temp": st.cpu_temp, "gpu_temp": st.gpu_temp, "cpu_load": st.cpu_load,
        "gpu_load": st.gpu_load, "cpu_power": st.cpu_power, "gpu_power": st.gpu_power,
        "mem_load": st.mem_load, "cpu_freq": st.cpu_freq,
    })
    # 采样几秒，让曲线有真实起伏
    for _ in range(6):
        st2 = temp_source.get_stats()
        w._hist_cpu.append(st2.cpu_temp)
        w._hist_gpu.append(st2.gpu_temp)
        time.sleep(0.6)
    for _ in range(60):
        w._step_anim()
    w._sync_rings()
    return w


def main() -> int:
    app = QApplication(sys.argv)
    names = sys.argv[1:] or list(SCENARIOS.keys())
    for name in names:
        if name == "real":
            render(build_real(app), "real")
            continue
        if name not in SCENARIOS:
            print(f"未知场景: {name}", file=sys.stderr)
            continue
        w = build(app, name)
        render(w, name)
        if name == "normal":
            render(build(app, name, mini=True), "mini")
            render(build(app, "stress", mini=True), "mini_stress")
    return 0


if __name__ == "__main__":
    sys.exit(main())
