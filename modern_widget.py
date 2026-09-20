"""硬件监控悬浮窗 · 现代界面版（Windows / PyQt5）。

在 temp_source.py 提供的数据之上重画整个界面：

  ┌───────────────────────────────┐
  │ ● 硬件监控               LHM  │   状态点颜色跟着 CPU 温度走
  │ ╱╲╱╲╱╲  57~79°               │   最近 2.5 分钟 CPU/GPU 温度曲线
  │                               │
  │    ╭────╮       ╭────╮        │   环形仪表：主值居中，副值在环下
  │    │ 58°│       │ 41°│        │   温度按阈值绿→黄→红
  │    ╰────╯       ╰────╯        │
  │     CPU           GPU         │
  │    12% 65W      30% 40W       │
  │    ╭────╮       ╭────╮        │
  │    │ 42%│       │3900│        │   内存 / CPU 频率
  │    ╰────╯       ╰────╯        │
  │     内存          频率         │
  │   13.4G 32G    6核 38W        │
  │ CPU均50° 峰58°  风扇1891RPM   │   底部统计
  └───────────────────────────────┘

特性：
- 无边框圆角玻璃卡片，置顶、可拖动，位置/透明度/刷新间隔/模式自动记忆
- 数值与弧线平滑过渡；温度、占用率按阈值变色；传感器读不到时显示 -- 而不是假绿
- 系统托盘图标实时显示 CPU 温度，右键菜单：迷你模式 / 鼠标穿透 / 透明度 /
  刷新间隔 / 开机自启（计划任务，无 UAC）/ 窗口置顶 / 重置位置
- 传感器对象按角色缓存，取数 ~200 ms，CPU 占用几乎为零
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from PyQt5.QtCore import QPoint, QPointF, QRectF, Qt, QTimer
from PyQt5.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QIcon,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt5.QtWidgets import (
    QAction,
    QActionGroup,
    QApplication,
    QMenu,
    QSystemTrayIcon,
    QWidget,
)

from temp_source import Stats, get_stats

log = logging.getLogger("cpu_temp_widget")

APP_NAME = "CpuTempWidget"
TRAY_HINT = "CPU 温度悬浮窗"

# ---- 阈值 / 量程 ----
CPU_WARN, CPU_HOT = 70.0, 85.0
GPU_WARN, GPU_HOT = 65.0, 80.0
CPU_TEMP_SCALE = 100.0
GPU_TEMP_SCALE = 100.0
LOAD_WARN, LOAD_HOT = 60.0, 90.0
MEM_WARN, MEM_HOT = 70.0, 90.0
FREQ_SCALE = 6000.0        # MHz，环满量程；CPU 频率超过它时量程自动上调

# ---- 配色 ----
COL_CARD_TOP = QColor(26, 30, 41)
COL_CARD_BOT = QColor(13, 15, 22)
COL_CARD_EDGE = QColor(255, 255, 255, 24)
COL_TITLE = QColor(214, 221, 235)
COL_SUB = QColor(132, 142, 162)
COL_FAINT = QColor(96, 105, 124)
COL_VAL = QColor(232, 237, 245)
COL_NONE = QColor(108, 116, 134)
COL_TRACK = QColor(255, 255, 255, 18)
COL_GOOD = QColor(72, 209, 138)
COL_WARN = QColor(248, 191, 71)
COL_HOT = QColor(246, 89, 79)
COL_ACCENT = QColor(112, 178, 255)

_QSS = """
QMenu {
    background-color: #171b26;
    color: #dfe5ef;
    border: 1px solid #2b3244;
    border-radius: 10px;
    padding: 6px;
}
QMenu::item {
    padding: 6px 22px 6px 22px;
    border-radius: 6px;
}
QMenu::item:selected { background-color: #2c3448; }
QMenu::separator { height: 1px; background: #2b3244; margin: 5px 8px; }
"""


# --------------------------------------------------------------------------- #
# 配置持久化
# --------------------------------------------------------------------------- #
def _config_dir() -> str:
    # 预览/测试脚本可用环境变量把配置写到别处，避免污染正在运行的实例
    override = os.environ.get("CPU_TEMP_WIDGET_CONFIG")
    if override:
        return override
    if getattr(sys, "frozen", False):
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, APP_NAME)
    return os.path.dirname(os.path.abspath(__file__))


CONFIG_PATH = os.path.join(_config_dir(), "config.json")

DEFAULTS: Dict[str, object] = {
    "x": None, "y": None, "interval_ms": 1000, "opacity": 1.0,
    "click_through": False, "mini": False, "topmost": True,
}


def load_config() -> Dict[str, object]:
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
    except Exception:
        pass
    return cfg


def save_config(cfg: Dict[str, object]) -> None:
    try:
        os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log.debug("保存配置失败: %s", e)


# --------------------------------------------------------------------------- #
# 绘图小工具
# --------------------------------------------------------------------------- #
def _with_alpha(color: QColor, alpha: float) -> QColor:
    c = QColor(color)
    c.setAlphaF(max(0.0, min(1.0, alpha * color.alphaF())))
    return c


def _mix(a: QColor, b: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor(
        int(a.red() + (b.red() - a.red()) * t),
        int(a.green() + (b.green() - a.green()) * t),
        int(a.blue() + (b.blue() - a.blue()) * t),
    )


def _pick_font(candidates: Tuple[str, ...], fallback: str = "Segoe UI") -> str:
    families = set(QFontDatabase().families())
    for name in candidates:
        if name in families:
            return name
    return fallback


def _ease(cur: Optional[float], target: Optional[float], k: float) -> Optional[float]:
    """指数平滑：让数值/弧线在两次取数之间平滑爬过去，而不是跳变。"""
    if target is None:
        return None
    if cur is None:
        return target
    if abs(cur - target) < 0.02:
        return target
    return cur + (target - cur) * k


def temp_color(temp: Optional[float], warn: float, hot: float) -> QColor:
    if temp is None:
        return COL_NONE
    if temp >= hot:
        return COL_HOT
    if temp >= warn:
        return COL_WARN
    return COL_GOOD


def load_color(load: Optional[float], warn: float = LOAD_WARN, hot: float = LOAD_HOT) -> QColor:
    if load is None:
        return COL_NONE
    if load >= hot:
        return COL_HOT
    if load >= warn:
        return COL_WARN
    return COL_GOOD


# --------------------------------------------------------------------------- #
# 环形仪表
# --------------------------------------------------------------------------- #
def make_icon_pixmap(size: int = 64, temp: Optional[float] = None,
                     font_family: str = "Segoe UI") -> QPixmap:
    """托盘/程序图标：圆环进度 + 中心温度数字，颜色随温度档位变化。"""
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing, True)
    col = temp_color(temp, CPU_WARN, CPU_HOT)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(24, 28, 38))
    p.drawEllipse(QRectF(size * 0.03, size * 0.03, size * 0.94, size * 0.94))

    pen = QPen(_with_alpha(col, 0.95), max(3.0, size * 0.072))
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    frac = 0.0 if temp is None else min(1.0, temp / 100.0)
    inset = size * 0.14
    p.drawArc(
        QRectF(inset, inset, size - inset * 2, size - inset * 2).toRect(),
        225 * 16, int(-270 * frac * 16),
    )

    p.setPen(QColor(232, 237, 245))
    p.setFont(QFont(font_family, int(size * 0.27), QFont.Bold))
    p.drawText(QRectF(0, 0, size, size), Qt.AlignCenter,
               "--" if temp is None else f"{temp:.0f}")
    p.end()
    return pix


@dataclass
class Ring:
    title: str = ""
    value: Optional[float] = None      # 环心大字（温度 / 占用 / 频率）
    unit: str = "°C"
    sub: List[Tuple[str, Optional[str], QColor]] = None  # 环下方两条副值
    color: QColor = None
    scale: float = 100.0
    frac: Optional[float] = None       # 环弧比例；None 时用 value/scale
    box: QRectF = None

    def display(self) -> str:
        """环心大字。频率过千换成 GHz（4.6 比 4569 好认得多）。"""
        if self.value is None:
            return "--"
        if self.unit == "MHz" and self.value >= 1000:
            return f"{self.value / 1000.0:.1f}"
        return f"{self.value:.0f}"


class RingView(QWidget):
    """整块界面都在一个 QWidget 里手绘，这里只负责算位置和画一个环。"""

    def __init__(self, ui: "TempWidget") -> None:
        super().__init__(ui)
        self.ui = ui
        self.ring = Ring()
        self.key = ""          # 对应 _anim 里的键，避免按下标取错数据
        self._hover = False

    # -- 几何：由 ui 统一分配 box
    def set_box(self, box: QRectF) -> None:
        self.ring.box = box

    def hits(self, pos: QPoint) -> bool:
        b = self.ring.box
        return bool(b) and b.contains(QPointF(pos))

    def paint(self, p: QPainter, value_shown: Optional[float], frac_shown: Optional[float],
              fade: float, hover: bool) -> None:
        r = self.ring
        box = r.box
        if box is None or box.width() <= 0:
            return

        d = min(box.width(), box.height())
        circle = QRectF(
            box.center().x() - d / 2, box.center().y() - d / 2, d, d
        )
        arc_w = max(5.0, d * 0.085)
        margin = arc_w / 2 + 1.5
        arc_rect = circle.adjusted(margin, margin, -margin, -margin)

        start = 225.0          # 从左下起画，顺时针 270°
        span_total = -270.0
        frac = 0.0 if frac_shown is None else max(0.0, min(1.0, frac_shown / r.scale))
        color = r.color or COL_VAL

        # 轨道
        pen = QPen(_with_alpha(COL_TRACK, fade), arc_w)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawArc(arc_rect, int(start * 16), int(span_total * 16))

        # 高亮数值时的外发光
        if hover and frac > 0.01:
            glow = QRadialGradient(circle.center(), d / 2)
            glow.setColorAt(0.0, _with_alpha(color, 0.0))
            glow.setColorAt(0.72, _with_alpha(color, 0.0))
            glow.setColorAt(1.0, _with_alpha(color, 0.16 * fade))
            p.setBrush(glow)
            p.setPen(Qt.NoPen)
            p.drawEllipse(circle)

        # 进度弧（带一点由深到亮的渐变）
        if frac > 0.003:
            grad = QLinearGradient(arc_rect.topLeft(), arc_rect.bottomRight())
            grad.setColorAt(0.0, _with_alpha(_mix(color, QColor(255, 255, 255), 0.18), fade))
            grad.setColorAt(1.0, _with_alpha(color, fade))
            pen = QPen(QBrush(grad), arc_w)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.drawArc(arc_rect, int(start * 16), int(span_total * frac * 16))

        # 环心主值（文字太宽时自动缩字号，保证不出环）
        ui = self.ui
        text = r.display()
        unit = "GHz" if (r.unit == "MHz" and r.value is not None and r.value >= 1000) else r.unit
        max_w = arc_rect.width() * 0.80
        pt = ui.f_display_pt
        while pt > 12:
            f_main = QFont(ui.f_display, pt, QFont.Bold)
            f_unit = QFont(ui.f_display, max(9, int(pt * 0.42)))
            if (QFontMetricsF(f_main).horizontalAdvance(text)
                    + QFontMetricsF(f_unit).horizontalAdvance(unit) + 2) <= max_w:
                break
            pt -= 2
        fm = QFontMetricsF(f_main)
        fmu = QFontMetricsF(f_unit)
        uw = (fmu.horizontalAdvance(unit) + 2) if unit else 0
        tw = fm.horizontalAdvance(text)
        total = tw + uw
        cy = circle.center().y()
        baseline_top = cy - fm.height() * 0.62
        p.setFont(f_main)
        p.setPen(_with_alpha(COL_VAL if r.value is not None else COL_NONE, fade))
        p.drawText(QPointF(circle.center().x() - total / 2, baseline_top + fm.ascent()), text)
        if unit:
            p.setFont(f_unit)
            p.setPen(_with_alpha(COL_SUB, fade))
            p.drawText(
                QPointF(circle.center().x() - total / 2 + tw + 2, baseline_top + fm.ascent() - 1),
                unit,
            )

        # 环下标题 + 副值（迷你模式的文字在环右侧，由 _paint_mini 统一画）
        if ui._mini:
            return
        p.setFont(QFont(ui.f_ui, ui.f_title_pt, QFont.DemiBold))
        p.setPen(_with_alpha(COL_TITLE, fade))
        p.drawText(QRectF(box.left(), box.bottom(), box.width(), 19),
                   Qt.AlignHCenter | Qt.AlignVCenter, r.title)
        if r.sub:
            f_sub = QFont(ui.f_ui, ui.f_sub_pt)
            fmx = QFontMetricsF(f_sub)
            p.setFont(f_sub)
            parts = [(label, val, col) for label, val, col in r.sub]
            gap = fmx.horizontalAdvance("   ")
            text_w = sum(fmx.horizontalAdvance(t) for _, t, _ in parts) + gap * max(0, len(parts) - 1)
            x = box.center().x() - text_w / 2
            y = box.bottom() + 20
            for i, (label, val, col) in enumerate(parts):
                if i:
                    p.setPen(_with_alpha(COL_FAINT, fade))
                    p.drawText(QPointF(x, y + fmx.ascent()), "   ")
                    x += gap
                if label:
                    p.setPen(_with_alpha(COL_FAINT, fade))
                    p.drawText(QPointF(x, y + fmx.ascent()), label)
                    x += fmx.horizontalAdvance(label)
                p.setPen(_with_alpha(col, fade))
                p.drawText(QPointF(x, y + fmx.ascent()), val)
                x += fmx.horizontalAdvance(val)


# --------------------------------------------------------------------------- #
# 主窗口
# --------------------------------------------------------------------------- #
class TempWidget(QWidget):
    # 尺寸整体放大过一版：原来的字号（主值 24pt / 副值 8pt）在实际桌面上偏小
    CARD_W = 380
    CARD_H = 592       # = 24 + 26 + 96 + 6 + 2×(130环+38文字+38行距) + 脚注
    PAD = 24
    HEADER_H = 26
    SPARK_H = 96
    RING_H = 130
    LABEL_H = 38          # 环下面"标题 + 副值"两行文字占的高度

    def __init__(self) -> None:
        super().__init__()
        self.cfg = load_config()
        self._stats = Stats()
        self._anim: Dict[str, Optional[float]] = {
            "cpu_temp": None, "gpu_temp": None, "cpu_load": None, "gpu_load": None,
            "cpu_power": None, "gpu_power": None, "mem_load": None, "cpu_freq": None,
        }
        self._targets: Dict[str, Optional[float]] = dict(self._anim)
        self._drag_offset: Optional[QPoint] = None
        self._press_pos: Optional[QPoint] = None
        self._click_through = bool(self.cfg.get("click_through"))
        self._mini = bool(self.cfg.get("mini"))
        self._topmost = bool(self.cfg.get("topmost", True))
        self._hover_idx: Optional[int] = None
        self._warned_no_temp = False
        self._last_icon_temp: Optional[float] = None
        self._last_mem_used: Optional[float] = None
        self._poll_count = 0

        # 历史曲线：最近 150 个采样点（约 2.5 分钟）
        self._hist_cpu: List[Optional[float]] = []
        self._hist_gpu: List[Optional[float]] = []
        self.HIST_MAX = 150

        self.f_display = _pick_font(("Segoe UI Variable Display", "Segoe UI"))
        self.f_ui = _pick_font(("Segoe UI Variable Text", "Segoe UI"))
        # 字号整体比第一版放大：主值 38pt、环标题 13pt、副值/脚注 12pt
        self.f_display_pt = 38
        self.f_title_pt = 13
        self.f_sub_pt = 12
        self.f_small_pt = 12

        self._init_window()
        self._build_rings()

        # 两个独立定时器：取数按用户设定的间隔，动画固定 30ms 一帧。
        # 合并成一个会互相拖累（取数耗时会顺延动画，动画帧也会推迟取数）。
        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll)
        self._poll_timer.start(self._interval_ms())

        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._tick_anim)
        self._anim_timer.start(30)

    def _interval_ms(self) -> int:
        return max(200, int(self.cfg.get("interval_ms", 1000)))

    # ------------------------------------------------------------------ 定时
    def _poll(self) -> None:
        """定时取数。异常必须自己兜住：PyQt5 里槽函数抛异常会直接终止进程。"""
        try:
            self._poll_count += 1
            self.refresh()
            if self._poll_count <= 5 or self._poll_count % 60 == 0:
                s = self._stats
                log.info("第 %d 次取数: CPU %s° %s%% | GPU %s° %s%% | 内存 %s%%",
                         self._poll_count, s.cpu_temp, s.cpu_load,
                         s.gpu_temp, s.gpu_load, s.mem_load)
        except Exception:
            log.exception("取数出错")

    def _tick_anim(self) -> None:
        try:
            if self._step_anim():
                self.update()
        except Exception:
            log.exception("动画刷新出错")

    # ------------------------------------------------------------------ 窗口
    def _init_window(self) -> None:
        flags = Qt.FramelessWindowHint | Qt.Tool
        if self._topmost:
            flags |= Qt.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setStyleSheet(_QSS)
        self.setWindowTitle(TRAY_HINT)

        self._apply_size()
        self._restore_pos()
        if self._click_through:
            self.setWindowFlags(self.windowFlags() | Qt.WindowTransparentForInput)

    def _apply_size(self) -> None:
        """高度按内容算，宽度固定；迷你模式只留两个温度环。"""
        if self._mini:
            w, h = 300, 268
        else:
            w, h = self.CARD_W, self.CARD_H
        self.setFixedSize(w, h)

    def _restore_pos(self) -> None:
        x, y = self.cfg.get("x"), self.cfg.get("y")
        screen = QApplication.primaryScreen().availableGeometry()
        if isinstance(x, int) and isinstance(y, int):
            # 屏幕拔插后别把窗口丢到屏幕外
            if screen.intersects(QRectF(x, y, self.width(), self.height()).toRect()):
                self.move(x, y)
                return
        self.move(screen.right() - self.width() - 28, screen.top() + 24)

    def _save_pos(self) -> None:
        self.cfg["x"], self.cfg["y"] = self.x(), self.y()
        save_config(self.cfg)

    # ------------------------------------------------------------- 环形区域
    def _build_rings(self) -> None:
        self.rings: Dict[str, RingView] = {}
        if self._mini:
            names = ("cpu", "gpu")
        else:
            names = ("cpu", "gpu", "mem", "freq")
        titles = {"cpu": "CPU", "gpu": "GPU", "mem": "内存", "freq": "频率"}
        keys = {"cpu": "cpu_temp", "gpu": "gpu_temp", "mem": "mem_load", "freq": "cpu_freq"}
        for name in names:
            v = RingView(self)
            v.key = keys[name]
            v.ring.title = titles[name]
            self.rings[name] = v
        self._layout_rings()

    def _layout_rings(self) -> None:
        card = QRectF(8, 8, self.width() - 16, self.height() - 16)
        names = list(self.rings.keys())
        if self._mini:
            # 迷你模式：环在左、文字在右，两行紧凑排列
            d = 96.0
            for i, name in enumerate(names):
                top = card.top() + 42 + i * (d + 20)
                self.rings[name].set_box(QRectF(card.left() + self.PAD, top, d, d))
            return

        gap_x = 12.0
        gap_y = 38.0        # 环下还有"标题 + 副值"两行文字
        top = card.top() + self.PAD + self.HEADER_H + self.SPARK_H + 6
        area_w = card.width() - self.PAD * 2
        cell_w = (area_w - gap_x) / 2
        for i, name in enumerate(names):
            r, c = divmod(i, 2)
            box = QRectF(
                card.left() + self.PAD + c * (cell_w + gap_x),
                top + r * (self.RING_H + self.LABEL_H + gap_y),
                cell_w,
                self.RING_H,
            )
            self.rings[name].set_box(box)

    # ------------------------------------------------------------------ 数据
    def refresh(self) -> None:
        st = get_stats()
        # 内存"已用容量"是慢传感器（10 次读一次），中间几次沿用上次的值，
        # 否则环下容量会一闪一闪
        if st.mem_used_gb is None:
            st.mem_used_gb = self._last_mem_used
        else:
            self._last_mem_used = st.mem_used_gb
        self._stats = st
        t = self._targets
        t["cpu_temp"] = st.cpu_temp
        t["gpu_temp"] = st.gpu_temp
        t["cpu_load"] = st.cpu_load
        t["gpu_load"] = st.gpu_load
        t["cpu_power"] = st.cpu_power
        t["gpu_power"] = st.gpu_power
        t["mem_load"] = st.mem_load
        t["cpu_freq"] = st.cpu_freq

        self._hist_cpu.append(st.cpu_temp)
        self._hist_gpu.append(st.gpu_temp)
        if len(self._hist_cpu) > self.HIST_MAX:
            self._hist_cpu.pop(0)
            self._hist_gpu.pop(0)

        self._sync_rings()
        self._update_tray_tip()
        if st.cpu_temp is None and not self._warned_no_temp:
            self._warned_no_temp = True
            log.warning("读不到 CPU 温度。请以管理员身份启动；内核隔离（HVCI）环境需安装 PawnIO。")
        self.update()

    def set_stats(self, stats: Stats) -> None:
        """兼容旧接口：直接喂一份数据（预览脚本用）。"""
        self._targets.update({
            "cpu_temp": stats.cpu_temp, "gpu_temp": stats.gpu_temp,
            "cpu_load": stats.cpu_load, "gpu_load": stats.gpu_load,
            "cpu_power": stats.cpu_power, "gpu_power": stats.gpu_power,
            "mem_load": stats.mem_load, "cpu_freq": stats.cpu_freq,
        })
        self._stats = stats
        self._sync_rings()
        self.update()

    def _step_anim(self) -> bool:
        """推进动画。返回 True 表示还有变化需要重绘。"""
        changed = False
        for key, target in self._targets.items():
            new = _ease(self._anim.get(key), target, 0.22)
            if new != self._anim.get(key):
                self._anim[key] = new
                changed = True
        return changed

    def _fmt_val(self, key: str, decimals: int = 0, drop_zero: bool = False) -> Optional[str]:
        """取平滑后的显示值（动画中间值）。

        drop_zero 用于功率这类"读不到就是 0"的传感器：0 显示出来反而误导。
        """
        v = self._anim.get(key)
        if v is None:
            return None
        if drop_zero and v < 0.5:
            return None
        return f"{v:.{decimals}f}"

    def _sync_rings(self) -> None:
        """把平滑后的数值写进各环（颜色、中心大字、副值、量程）。"""
        s = self._stats
        r = self.rings
        cpu_t = self._anim.get("cpu_temp")
        gpu_t = self._anim.get("gpu_temp")
        freq_scale = FREQ_SCALE
        freq_v = self._anim.get("cpu_freq")
        if freq_v and freq_v > freq_scale:
            freq_scale = float(int(freq_v / 1000 + 1) * 1000)

        if "cpu" in r:
            ring = r["cpu"].ring
            ring.value = cpu_t
            ring.unit = "°C"
            # 没读到温度时不画绿弧，避免显示成"一切正常"
            ring.color = temp_color(s.cpu_temp, CPU_WARN, CPU_HOT) if cpu_t is not None else COL_NONE
            ring.scale = CPU_TEMP_SCALE
            ring.sub = self._sub_pair(
                self._fmt_val("cpu_load"), "%", load_color(s.cpu_load),
                self._fmt_val("cpu_power", drop_zero=True), "W", COL_SUB,
            )
        if "gpu" in r:
            ring = r["gpu"].ring
            ring.value = gpu_t
            ring.unit = "°C"
            ring.color = temp_color(s.gpu_temp, GPU_WARN, GPU_HOT) if gpu_t is not None else COL_NONE
            ring.scale = GPU_TEMP_SCALE
            ring.sub = self._sub_pair(
                self._fmt_val("gpu_load"), "%", load_color(s.gpu_load),
                self._fmt_val("gpu_power", drop_zero=True), "W", COL_SUB,
            )
        if "mem" in r:
            ring = r["mem"].ring
            ring.value = self._anim.get("mem_load")
            ring.unit = "%"
            ring.color = load_color(s.mem_load, MEM_WARN, MEM_HOT) if ring.value is not None else COL_NONE
            ring.scale = 100.0
            used = f"{s.mem_used_gb:.1f}G" if s.mem_used_gb else None
            total = f"{s.mem_total_gb:.0f}G" if s.mem_total_gb else None
            ring.sub = self._sub_pair(used, "", COL_SUB, total, "", COL_FAINT)
        if "freq" in r:
            ring = r["freq"].ring
            ring.value = self._anim.get("cpu_freq")
            ring.unit = "MHz"
            ring.color = COL_ACCENT if ring.value is not None else COL_NONE
            ring.scale = freq_scale
            cores = f"{s.cpu_cores}核" if s.cpu_cores else None
            ring.sub = self._sub_pair(
                cores, "", COL_SUB,
                self._fmt_val("cpu_power", drop_zero=True), "W", COL_SUB,
            )

    @staticmethod
    def _sub_pair(v1: Optional[str], u1: str, c1: QColor,
                  v2: Optional[str], u2: str, c2: QColor) -> List[Tuple[str, Optional[str], QColor]]:
        """环下副值统一成两段，缺值直接不显示该段。"""
        items: List[Tuple[str, Optional[str], QColor]] = []
        if v1 is not None:
            items.append(("", v1 + u1, c1))
        if v2 is not None:
            items.append(("", v2 + u2, c2))
        return items

    # ------------------------------------------------------------------ 绘制
    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)

        fade = float(self.cfg.get("opacity", 1.0))
        p.setOpacity(fade)

        w, h = self.width(), self.height()
        card = QRectF(8, 8, w - 16, h - 16)
        self._paint_card(p, card)

        if self._mini:
            self._paint_mini(p, card, fade)
        else:
            self._paint_header(p, card, fade)
            self._paint_spark(p, card, fade)

        for i, view in enumerate(self.rings.values()):
            key = view.key
            view.paint(p, self._anim.get(key), self._anim.get(key), fade, self._hover_idx == i)

        if not self._mini:
            self._paint_footer(p, card, fade)

    def _paint_card(self, p: QPainter, card: QRectF) -> None:
        """暗色玻璃卡片：外发光 + 竖向渐变 + 顶部高光 + 细边框。"""
        radius = 22.0

        # 外发光：卡片外侧一圈极淡的亮边，让悬浮窗从桌面上"浮"起来
        for i, (spread, alpha) in enumerate(((6.0, 7), (3.0, 11))):
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(120, 170, 255, alpha), spread))
            p.drawRoundedRect(card.adjusted(-spread / 2, -spread / 2, spread / 2, spread / 2),
                              radius + spread / 2, radius + spread / 2)

        grad = QLinearGradient(card.topLeft(), card.bottomLeft())
        grad.setColorAt(0.0, COL_CARD_TOP)
        grad.setColorAt(1.0, COL_CARD_BOT)
        p.setBrush(QBrush(grad))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(card, radius, radius)

        # 顶部一道高光，模拟玻璃反光
        hl = QLinearGradient(card.topLeft(), QPointF(card.left(), card.top() + 120))
        hl.setColorAt(0.0, QColor(255, 255, 255, 20))
        hl.setColorAt(1.0, QColor(255, 255, 255, 0))
        clip = QPainterPath()
        clip.addRoundedRect(card, radius, radius)
        p.save()
        p.setClipPath(clip)
        p.setBrush(QBrush(hl))
        p.drawRect(QRectF(card.left(), card.top(), card.width(), 120))
        p.restore()

        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(COL_CARD_EDGE, 1.2))
        p.drawRoundedRect(card.adjusted(0.6, 0.6, -0.6, -0.6), radius, radius)

    def _paint_header(self, p: QPainter, card: QRectF, fade: float) -> None:
        y = card.top() + self.PAD
        # 状态点：颜色跟着 CPU 温度，温度越高越亮
        cpu = self._stats.cpu_temp
        col = temp_color(cpu, CPU_WARN, CPU_HOT) if cpu is not None else COL_NONE
        r = 4.6
        cx, cy = card.left() + self.PAD + r, y + 11
        glow = QRadialGradient(QPointF(cx, cy), r * 3.6)
        glow.setColorAt(0.0, _with_alpha(col, 0.5))
        glow.setColorAt(1.0, _with_alpha(col, 0.0))
        p.setPen(Qt.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QPointF(cx, cy), r * 3.6, r * 3.6)
        p.setBrush(_with_alpha(col, 0.95))
        p.drawEllipse(QPointF(cx, cy), r, r)

        p.setFont(QFont(self.f_ui, 16, QFont.DemiBold))
        p.setPen(_with_alpha(COL_TITLE, fade))
        p.drawText(
            QRectF(cx + 15, y - 1, card.width() - self.PAD * 2 - 15, 24),
            Qt.AlignLeft | Qt.AlignVCenter, "硬件监控",
        )

        # 右侧后端标识
        src = {"lhm": "LHM", "psutil": "基础", "": "读取中"}.get(self._stats.source, "")
        if src:
            p.setFont(QFont(self.f_ui, self.f_small_pt))
            p.setPen(_with_alpha(COL_FAINT, fade))
            p.drawText(
                QRectF(card.right() - self.PAD - 90, y, 90, 24),
                Qt.AlignRight | Qt.AlignVCenter, src,
            )

    # -- 温度趋势曲线
    def _paint_spark(self, p: QPainter, card: QRectF, fade: float) -> None:
        box = QRectF(
            card.left() + self.PAD, card.top() + self.PAD + self.HEADER_H,
            card.width() - self.PAD * 2, self.SPARK_H - 10,
        )
        p.setPen(Qt.NoPen)
        p.setBrush(_with_alpha(QColor(255, 255, 255, 10), fade))
        p.drawRoundedRect(box, 14, 14)

        # 两条极淡的参考横线，让空曲线区不至于太空
        p.setPen(QPen(_with_alpha(QColor(255, 255, 255, 12), fade), 1))
        for k in (0.28, 0.72):
            yy = box.top() + box.height() * k
            p.drawLine(QPointF(box.left() + 10, yy), QPointF(box.right() - 10, yy))

        inner = box.adjusted(10, 9, -10, -9)
        self._draw_series(p, inner, self._hist_gpu, temp_color(self._stats.gpu_temp, GPU_WARN, GPU_HOT), 0.10, fade)
        self._draw_series(p, inner, self._hist_cpu, temp_color(self._stats.cpu_temp, CPU_WARN, CPU_HOT), 0.16, fade)

        # 右上角标出当前纵轴范围：数据平直时曲线是一条线，没有范围标注会看不出量纲
        vals = [v for v in (self._hist_cpu + self._hist_gpu) if v is not None]
        if vals:
            lo, hi = self._series_range(vals)
            label = f"{lo:.0f}~{hi:.0f}°"
            f_chip = QFont(self.f_ui, self.f_small_pt)
            p.setFont(f_chip)
            fm = QFontMetricsF(f_chip)
            w = fm.horizontalAdvance(label) + 14
            chip = QRectF(box.right() - w - 7, box.top() + 7, w, 20)
            p.setPen(Qt.NoPen)
            p.setBrush(_with_alpha(QColor(11, 13, 19, 215), fade))
            p.drawRoundedRect(chip, 10, 10)
            p.setPen(_with_alpha(COL_SUB, fade))
            p.drawText(chip, Qt.AlignCenter, label)

    @staticmethod
    def _series_range(vals: List[float]) -> Tuple[float, float]:
        """纵轴范围：数据本身起伏小时给一个最小跨度，免得曲线变成一条死线。"""
        lo, hi = min(vals), max(vals)
        if hi - lo < 16.0:
            mid = (lo + hi) / 2
            lo, hi = mid - 8.0, mid + 8.0
        return lo - 3.0, hi + 3.0

    @staticmethod
    def _resample(hist: List[Optional[float]], target: int) -> List[Tuple[int, float]]:
        """把历史序列降采样到 target 个点（取区间平均），曲线不会因点数增长而变糊。"""
        pts = [(i, v) for i, v in enumerate(hist) if v is not None]
        if len(pts) <= target:
            return pts
        out: List[Tuple[int, float]] = []
        step = len(pts) / target
        for k in range(target):
            a, b = int(k * step), max(int(k * step) + 1, int((k + 1) * step))
            chunk = pts[a:b]
            if not chunk:
                continue
            out.append((chunk[-1][0], sum(v for _, v in chunk) / len(chunk)))
        return out

    def _draw_series(self, p: QPainter, box: QRectF, hist: List[Optional[float]],
                     color: QColor, fill_alpha: float, fade: float) -> None:
        pts = self._resample(hist, 80)
        if len(pts) < 2:
            return
        # 与右上角范围标注用同一套算法，保证曲线和图注一致
        lo, hi = self._series_range([v for _, v in pts])
        n = max(2, len(hist) - 1)

        def pt(i: int, v: float) -> QPointF:
            x = box.left() + box.width() * (i / n)
            y = box.bottom() - box.height() * ((v - lo) / (hi - lo))
            return QPointF(x, min(box.bottom(), max(box.top(), y)))

        line = QPainterPath()
        first = pt(*pts[0])
        line.moveTo(first)
        for i, v in pts[1:]:
            line.lineTo(pt(i, v))
        area = QPainterPath(line)
        area.lineTo(QPointF(pt(*pts[-1]).x(), box.bottom()))
        area.lineTo(QPointF(first.x(), box.bottom()))
        area.closeSubpath()

        fill = QLinearGradient(box.topLeft(), box.bottomLeft())
        fill.setColorAt(0.0, _with_alpha(color, fill_alpha * fade))
        fill.setColorAt(1.0, _with_alpha(color, 0.0))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(fill))
        p.drawPath(area)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(_with_alpha(color, 0.9), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(line)

    def _paint_mini(self, p: QPainter, card: QRectF, fade: float) -> None:
        """迷你模式：标题 + 两行「环 + 文字」。"""
        cpu = self._stats.cpu_temp
        col = temp_color(cpu, CPU_WARN, CPU_HOT)
        r = 3.4
        cx, cy = card.left() + self.PAD + r, card.top() + 16
        p.setPen(Qt.NoPen)
        p.setBrush(_with_alpha(col, 0.95))
        p.drawEllipse(QPointF(cx, cy), r, r)
        p.setFont(QFont(self.f_ui, 10, QFont.DemiBold))
        p.setPen(_with_alpha(COL_TITLE, fade))
        p.drawText(QRectF(cx + 11, card.top() + 7, 140, 18),
                   Qt.AlignLeft | Qt.AlignVCenter, "温度")

        src = {"lhm": "LHM", "psutil": "基础"}.get(self._stats.source, "")
        if src:
            p.setFont(QFont(self.f_ui, self.f_small_pt))
            p.setPen(_with_alpha(COL_FAINT, fade))
            p.drawText(QRectF(card.right() - self.PAD - 60, card.top() + 7, 60, 18),
                       Qt.AlignRight | Qt.AlignVCenter, src)

        # 两行正文：左侧环显示温度大字，右侧标题 + 占用/功率
        for i, name in enumerate(("cpu", "gpu")):
            view = self.rings.get(name)
            if view is None or view.ring.box is None:
                continue
            box = view.ring.box
            tx = box.right() + 18
            tw = card.right() - self.PAD - tx
            top = box.center().y() - 30
            ring = view.ring

            p.setFont(QFont(self.f_ui, 14, QFont.DemiBold))
            p.setPen(_with_alpha(COL_TITLE, fade))
            p.drawText(QRectF(tx, top, tw, 22), Qt.AlignLeft | Qt.AlignVCenter, ring.title)

            sub = "   ".join(t for _, t, _ in (ring.sub or []) if t)
            if sub:
                p.setFont(QFont(self.f_ui, self.f_sub_pt))
                p.setPen(_with_alpha(COL_SUB, fade))
                p.drawText(QRectF(tx, top + 24, tw, 20), Qt.AlignLeft | Qt.AlignVCenter, sub)

            if i == 0:
                y = box.bottom() + 14
                p.setPen(QPen(_with_alpha(QColor(255, 255, 255, 16), fade), 1))
                p.drawLine(QPointF(card.left() + self.PAD, y),
                           QPointF(card.right() - self.PAD, y))

    def _paint_footer(self, p: QPainter, card: QRectF, fade: float) -> None:
        y = card.bottom() - self.PAD - 16
        font = QFont(self.f_ui, self.f_sub_pt)
        p.setFont(font)
        fm = QFontMetricsF(font)
        x = card.left() + self.PAD

        # 有 CPU 就统计 CPU，否则退回 GPU（CPU 传感器读不到时这里不至于空着）
        # 阈值也跟着用对应硬件的，否则 GPU 68° 会被按 CPU 的 70℃ 门槛标成绿色
        if [v for v in self._hist_cpu if v is not None]:
            label, hist, warn, hot = "CPU", [v for v in self._hist_cpu if v is not None], CPU_WARN, CPU_HOT
        else:
            label, hist = "GPU", [v for v in self._hist_gpu if v is not None]
            warn, hot = GPU_WARN, GPU_HOT

        segs = []
        if hist:
            segs.append((f"{label}均", f"{sum(hist) / len(hist):.0f}°", COL_SUB))
            segs.append(("峰", f"{max(hist):.0f}°", temp_color(max(hist), warn, hot)))
        if self._stats.gpu_fan:
            segs.append(("风扇", f"{self._stats.gpu_fan:.0f}RPM", COL_SUB))
        if not segs:
            return

        # 右对齐：左下角留给环的投影，视觉重心往中间收
        gap_w = fm.horizontalAdvance("   ")
        total_w = sum(fm.horizontalAdvance(l) + fm.horizontalAdvance(v) for l, v, _ in segs) \
            + gap_w * (len(segs) - 1)
        x = card.right() - self.PAD - total_w
        for i, (label, val, col) in enumerate(segs):
            if i:
                x += gap_w
            p.setPen(_with_alpha(COL_FAINT, fade))
            p.drawText(QPointF(x, y + fm.ascent()), label)
            x += fm.horizontalAdvance(label)
            p.setPen(_with_alpha(col, fade))
            p.drawText(QPointF(x, y + fm.ascent()), val)
            x += fm.horizontalAdvance(val)

    # --------------------------------------------------------------- 交互
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_offset = event.globalPos() - self.frameGeometry().topLeft()
            self._press_pos = event.globalPos()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPos() - self._drag_offset)
            event.accept()
            return
        # 悬停高亮
        idx = self._hit_ring(event.pos())
        if idx != self._hover_idx:
            self._hover_idx = idx
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and self._press_pos is not None:
            if (event.globalPos() - self._press_pos).manhattanLength() > 3:
                self._save_pos()
        self._drag_offset = None
        self._press_pos = None
        event.accept()

    def leaveEvent(self, event) -> None:
        if self._hover_idx is not None:
            self._hover_idx = None
            self.update()

    def _hit_ring(self, pos: QPoint) -> Optional[int]:
        for i, view in enumerate(self.rings.values()):
            if view.hits(pos):
                return i
        return None

    # --------------------------------------------------------------- 托盘
    def _dyn_icon(self) -> QIcon:
        """托盘图标：随 CPU 温度变色，中间显示温度数字。"""
        return QIcon(make_icon_pixmap(64, self._stats.cpu_temp, self.f_display))

    def _update_tray_tip(self) -> None:
        tray = getattr(self, "_tray", None)
        if tray is None:
            return
        s = self._stats
        cpu = "--" if s.cpu_temp is None else f"{s.cpu_temp:.0f}°C"
        gpu = "--" if s.gpu_temp is None else f"{s.gpu_temp:.0f}°C"
        tray.setToolTip(f"{TRAY_HINT}\nCPU {cpu}   GPU {gpu}")
        temp = s.cpu_temp
        if temp is None and self._last_icon_temp is not None:
            tray.setIcon(self._dyn_icon())
            self._last_icon_temp = None
        elif temp is not None and (
            self._last_icon_temp is None or abs(temp - self._last_icon_temp) >= 1.0
        ):
            tray.setIcon(self._dyn_icon())
            self._last_icon_temp = temp

    # --------------------------------------------------------- 菜单动作
    def toggle_click_through(self) -> None:
        self.set_click_through(not self._click_through)

    def set_click_through(self, enabled: bool) -> None:
        self._click_through = enabled
        self.cfg["click_through"] = enabled
        flags = self.windowFlags()
        if enabled:
            flags |= Qt.WindowTransparentForInput
        else:
            flags &= ~Qt.WindowTransparentForInput
        self.setWindowFlags(flags)
        self.show()
        save_config(self.cfg)

    def set_opacity(self, value: float) -> None:
        self.cfg["opacity"] = float(value)
        save_config(self.cfg)
        self.update()

    def set_interval(self, ms: int) -> None:
        self.cfg["interval_ms"] = int(ms)
        self._poll_timer.start(self._interval_ms())
        save_config(self.cfg)

    def set_mini(self, enabled: bool) -> None:
        self._mini = bool(enabled)
        self.cfg["mini"] = bool(enabled)
        old = self.geometry()
        self._apply_size()
        self._build_rings()
        self.move(old.x(), old.y())
        save_config(self.cfg)
        self.update()

    def reset_position(self) -> None:
        self.cfg["x"] = self.cfg["y"] = None
        self._restore_pos()
        self._save_pos()

    def _set_topmost(self, enabled: bool) -> None:
        self._topmost = enabled
        self.cfg["topmost"] = enabled
        flags = self.windowFlags()
        if enabled:
            flags |= Qt.WindowStaysOnTopHint
        else:
            flags &= ~Qt.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.show()
        save_config(self.cfg)

    # 开机自启：用计划任务以最高权限直接启动，避免每次登录弹 UAC
    TASK_NAME = "CpuTempWidget"

    @staticmethod
    def _launch_command() -> str:
        if getattr(sys, "frozen", False):
            return f'"{os.path.abspath(sys.executable)}"'
        # 用 pythonw.exe 启动，避免开机时弹一个黑色控制台
        pyw = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "pythonw.exe")
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "modern_widget.py")
        exe = pyw if os.path.exists(pyw) else sys.executable
        return f'"{exe}" "{script}"'

    def autostart_enabled(self) -> bool:
        try:
            out = subprocess.run(
                ["schtasks", "/Query", "/TN", self.TASK_NAME],
                capture_output=True, text=True, timeout=10,
                errors="replace",   # 中文系统下 schtasks 输出是 GBK，不能按 UTF-8 硬解
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return out.returncode == 0
        except Exception:
            return False

    def set_autostart(self, enabled: bool) -> bool:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            if enabled:
                out = subprocess.run(
                    ["schtasks", "/Create", "/F", "/SC", "ONLOGON", "/RL", "HIGHEST",
                     "/TN", self.TASK_NAME, "/TR", self._launch_command()],
                    capture_output=True, text=True, timeout=20,
                    errors="replace", creationflags=flags,
                )
            else:
                out = subprocess.run(
                    ["schtasks", "/Delete", "/F", "/TN", self.TASK_NAME],
                    capture_output=True, text=True, timeout=20,
                    errors="replace", creationflags=flags,
                )
            ok = out.returncode == 0
            if not ok:
                log.warning("计划任务操作失败: %s %s", out.stdout, out.stderr)
            return ok
        except Exception as e:
            log.warning("计划任务操作异常: %s", e)
            return False

    def build_menu(self) -> QMenu:
        menu = QMenu()
        menu.setStyleSheet(_QSS)

        act_show = QAction("显示 / 隐藏", menu)
        act_show.triggered.connect(lambda: self.hide() if self.isVisible() else self.show())
        menu.addAction(act_show)

        act_mini = QAction("迷你模式（只看温度）", menu)
        act_mini.setCheckable(True)
        act_mini.setChecked(self._mini)
        act_mini.triggered.connect(lambda c: self.set_mini(c))
        menu.addAction(act_mini)

        menu.addSeparator()

        act_ct = QAction("鼠标穿透", menu)
        act_ct.setCheckable(True)
        act_ct.setChecked(self._click_through)
        act_ct.triggered.connect(lambda c: self.set_click_through(c))
        menu.addAction(act_ct)
        if self._click_through:
            tip = QAction("（穿透中：从托盘菜单关掉）", menu)
            tip.setEnabled(False)
            menu.addAction(tip)

        act_top = QAction("窗口置顶", menu)
        act_top.setCheckable(True)
        act_top.setChecked(self._topmost)
        act_top.triggered.connect(lambda c: self._set_topmost(c))
        menu.addAction(act_top)

        # 透明度
        op_menu = menu.addMenu("透明度")
        op_group = QActionGroup(op_menu)
        cur_op = float(self.cfg.get("opacity", 1.0))
        for label, val in (("100%", 1.0), ("90%", 0.9), ("75%", 0.75), ("60%", 0.6)):
            a = QAction(label, op_menu)
            a.setCheckable(True)
            a.setChecked(abs(val - cur_op) < 0.01)
            a.triggered.connect(lambda _c, v=val: self.set_opacity(v))
            op_group.addAction(a)
            op_menu.addAction(a)

        # 刷新间隔
        iv_menu = menu.addMenu("刷新间隔")
        iv_group = QActionGroup(iv_menu)
        cur_iv = int(self.cfg.get("interval_ms", 1000))
        for label, val in (("0.5 秒", 500), ("1 秒", 1000), ("2 秒", 2000), ("5 秒", 5000)):
            a = QAction(label, iv_menu)
            a.setCheckable(True)
            a.setChecked(val == cur_iv)
            a.triggered.connect(lambda _c, v=val: self.set_interval(v))
            iv_group.addAction(a)
            iv_menu.addAction(a)

        act_auto = QAction("开机自启", menu)
        act_auto.setCheckable(True)
        act_auto.setChecked(self.autostart_enabled())
        act_auto.triggered.connect(lambda c: self.set_autostart(c))
        menu.addAction(act_auto)

        act_reset = QAction("重置窗口位置", menu)
        act_reset.triggered.connect(self.reset_position)
        menu.addAction(act_reset)

        menu.addSeparator()
        act_quit = QAction("退出", menu)
        act_quit.triggered.connect(QApplication.quit)
        menu.addAction(act_quit)
        return menu

    def contextMenuEvent(self, event) -> None:
        self.build_menu().exec_(event.globalPos())


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def make_tray(app: QApplication, widget: TempWidget) -> QSystemTrayIcon:
    tray = QSystemTrayIcon(widget._dyn_icon(), app)
    tray.setToolTip(TRAY_HINT)
    tray.setContextMenu(widget.build_menu())

    def on_activated(reason) -> None:
        # 菜单里的勾选项会变，所以每次重建；位置放在鼠标旁边
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            widget.build_menu().exec_(QCursor.pos())

    tray.activated.connect(on_activated)
    widget._tray = tray
    return tray


def main() -> int:
    """命令行参数：--mini 以迷你模式启动（只看 CPU/GPU 温度）。"""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    try:
        log_dir = (os.path.dirname(os.path.abspath(sys.executable))
                   if getattr(sys, "frozen", False)
                   else os.path.dirname(os.path.abspath(__file__)))
        fh = logging.FileHandler(os.path.join(log_dir, "run.log"), encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        logging.getLogger().addHandler(fh)
    except Exception:
        pass

    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(APP_NAME)

    widget = TempWidget()
    if "--mini" in sys.argv[1:]:
        widget.set_mini(True)
    widget.show()
    tray = make_tray(app, widget)
    tray.show()
    # 首次取数（要枚举硬件，可能 1~2 秒）放到窗口显示之后，避免开窗卡顿
    QTimer.singleShot(0, widget.refresh)

    log.info("硬件监控悬浮窗（现代界面）已启动")
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
