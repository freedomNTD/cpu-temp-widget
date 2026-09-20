# -*- coding: utf-8 -*-
"""从普通权限重启"提权运行"的悬浮窗：借一次 UAC，在管理员上下文里先杀旧实例再启动。

用法（普通权限即可）:
    python restart_widget.py
会弹一次 UAC，点"是"即可。
"""
from __future__ import annotations

import base64
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "modern_widget.py")

# 管理员上下文里：杀 pythonw（旧实例）→ 重新启动
INNER = (
    "Get-Process pythonw -ErrorAction SilentlyContinue | Stop-Process -Force; "
    "Start-Sleep -Milliseconds 800; "
    f"Start-Process -FilePath 'pythonw.exe' -ArgumentList '\"{SCRIPT}\"'"
)


def main() -> int:
    print("请求管理员权限重启悬浮窗（UAC 请点『是』）...")
    # 内层命令用 base64 传，避免多层引号把路径吃掉
    inner_b64 = base64.b64encode(INNER.encode("utf-16-le")).decode("ascii")
    ps = (
        "Start-Process -FilePath 'powershell.exe' -Verb RunAs -WindowStyle Hidden "
        f"-ArgumentList '-NoProfile','-EncodedCommand','{inner_b64}'"
    )
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        print("提权失败或 UAC 被取消：", (r.stderr or "").strip()[:200])
        return 1

    for i in range(15):
        time.sleep(2)
        out = subprocess.run(["tasklist", "/fi", "IMAGENAME eq pythonw.exe"],
                             capture_output=True, text=True, errors="replace")
        if "pythonw.exe" in out.stdout:
            print(f"新实例已启动（{i * 2 + 2} 秒）")
            return 0
    print("2 分钟内没检测到 pythonw 进程，请手动双击 start_here.bat")
    return 1


if __name__ == "__main__":
    sys.exit(main())
