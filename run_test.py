# -*- coding: utf-8 -*-
"""跑一遍真实运行的悬浮窗并抓屏，确认在系统字体/真实硬件下显示正常。

会短暂弹出一个真实窗口（几秒后自动退出），并把截图写到 screenshots/run.png。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("CPU_TEMP_WIDGET_CONFIG", os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "screenshots"))

from PyQt5.QtCore import QTimer, Qt  # noqa: E402
from PyQt5.QtGui import QColor, QPainter, QPixmap  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

import modern_widget  # noqa: E402
from modern_widget import TempWidget, make_tray  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "screenshots", "run.png")


def main() -> int:
    modern_widget.save_config(dict(modern_widget.DEFAULTS))
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    w = TempWidget()
    w.show()
    tray = make_tray(app, w)
    tray.show()
    w.refresh()
    print("窗口:", w.width(), "x", w.height(), "位置:", w.x(), w.y())
    print("托盘可见:", tray.isVisible(), "| 提示:", tray.toolTip().replace("\n", " / "))

    def shot() -> None:
        s = w._stats
        print("真实读数: CPU %s° %s%% | GPU %s° %s%% %sW %sRPM | MEM %s%%"
              % (s.cpu_temp, s.cpu_load, s.gpu_temp, s.gpu_load, s.gpu_power,
                 s.gpu_fan, s.mem_load))
        print("历史点数:", len(w._hist_cpu), "| 动画值 cpu_temp =", w._anim.get("cpu_temp"))
        scr = QApplication.primaryScreen()
        pm = scr.grabWindow(0, max(0, w.x() - 24), max(0, w.y() - 24),
                            w.width() + 48, w.height() + 48)
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        pm.save(OUT)
        print("抓屏:", OUT, pm.width(), "x", pm.height())
        app.quit()

    QTimer.singleShot(5000, shot)
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
