# -*- coding: utf-8 -*-
"""按当前界面风格重新生成 app.ico（多尺寸 ico，打包 exe 与快捷方式用）。

用法:
    python make_icon.py
产物: app.ico（同时写出一张 screenshots/icon_preview.png 便于核对）
"""
from __future__ import annotations

import os
import struct
import sys

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QPainter, QPixmap
from PyQt5.QtWidgets import QApplication

import modern_widget  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def pixmap_to_png_bytes(pix: QPixmap) -> bytes:
    from PyQt5.QtCore import QBuffer, QByteArray, QIODevice
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    pix.save(buf, "PNG")
    buf.close()
    return bytes(ba)


def write_ico(path: str, pixmaps: list) -> None:
    """手写 ICO 容器：每个尺寸存 PNG 数据（Vista 以后都支持）。"""
    images = [pixmap_to_png_bytes(p) for p in pixmaps]
    n = len(images)
    header = struct.pack("<HHH", 0, 1, n)
    offset = 6 + 16 * n
    entries, data = b"", b""
    for pix, img in zip(pixmaps, images):
        w = 0 if pix.width() >= 256 else pix.width()
        h = 0 if pix.height() >= 256 else pix.height()
        entries += struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(img), offset)
        offset += len(img)
        data += img
    with open(path, "wb") as f:
        f.write(header + entries + data)


def main() -> int:
    app = QApplication(sys.argv)
    sizes = (16, 24, 32, 48, 64, 128, 256)
    # 图标固定用 61℃ 的橙黄色档，静态图标看不出告警状态也无所谓
    pixmaps = [modern_widget.make_icon_pixmap(s, 61.0, "Segoe UI") for s in sizes]

    out = os.path.join(HERE, "app.ico")
    write_ico(out, pixmaps)
    print("已生成:", out, os.path.getsize(out), "字节，含尺寸", list(sizes))

    # 预览：把 64/128 放一起，垫底方便看透明边缘
    shot = QPixmap(260, 160)
    shot.fill(QColor(38, 44, 58))
    p = QPainter(shot)
    p.drawPixmap(20, 46, pixmaps[sizes.index(64)])
    p.drawPixmap(110, 16, pixmaps[sizes.index(128)])
    p.end()
    os.makedirs(os.path.join(HERE, "screenshots"), exist_ok=True)
    prev = os.path.join(HERE, "screenshots", "icon_preview.png")
    shot.save(prev)
    print("预览:", prev)
    return 0


if __name__ == "__main__":
    sys.exit(main())
