"""硬件监控数据源（基于嵌入式 LibreHardwareMonitor 库）。

通过 pythonnet 直接调用 LibreHardwareMonitorLib.dll 读取 CPU/GPU/内存传感器。
需要本进程以管理员身份运行，否则传感器 Value 为 None。

WMI / psutil 作为兜底（仅 CPU 温度、占用率、内存）。

首次读取时按「角色」把需要的传感器对象缓存下来，之后每帧只更新这些对象，
避免遍历全部传感器（部分平台 update 一次多达几百毫秒，做不到秒级刷新）。
"""
from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

log = logging.getLogger(__name__)


def _resource_dir() -> str:
    """返回资源根目录。

    - PyInstaller 单文件打包后：资源解压到 sys._MEIPASS
    - 普通 Python 运行：使用本文件所在目录
    """
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return base
    return os.path.dirname(os.path.abspath(__file__))


_LHM_DIR = os.path.join(_resource_dir(), "LibreHardwareMonitor")
_LHM_DLL = os.path.join(_LHM_DIR, "LibreHardwareMonitorLib.dll")

_computer = None
_computer_tried = False
_roles: Optional[Dict[str, Any]] = None
_read_count = 0
# 内存"已用容量"这类 Data 传感器每次读取都要重新枚举内存条，比较慢，
# 每 REFRESH_SLOW_EVERY 次刷新读一次就够了（占用率传感器很便宜，每次都读）。
SLOW_EVERY = 10


@dataclass
class Stats:
    """一行刷新采集到的全部指标。None 表示该项未取到。"""
    cpu_temp: Optional[float] = None     # CPU Package 温度 ℃
    cpu_load: Optional[float] = None     # CPU 总占用率 %
    cpu_power: Optional[float] = None    # CPU Package 功率 W
    cpu_freq: Optional[float] = None     # CPU 平均频率 MHz
    cpu_cores: Optional[int] = None      # 核心数（工具提示用）
    cpu_temp_max: Optional[float] = None # 单个核心最高温度（工具提示用）
    gpu_temp: Optional[float] = None     # GPU Core 温度 ℃
    gpu_load: Optional[float] = None     # GPU Core 占用率 %
    gpu_power: Optional[float] = None    # GPU 功率 W
    gpu_fan: Optional[float] = None      # GPU 风扇转速 RPM
    gpu_name: str = ""                   # GPU 名称（工具提示用）
    mem_load: Optional[float] = None     # 内存占用率 %
    mem_used_gb: Optional[float] = None  # 已用内存 GB
    mem_total_gb: Optional[float] = None # 总内存 GB
    source: str = ""                     # 本次数据来自哪个后端，便于排查


def _get_computer():
    """初始化并返回嵌入的 LHM Computer 实例。失败返回 None。"""
    global _computer, _computer_tried
    if _computer_tried:
        return _computer
    _computer_tried = True

    if not os.path.exists(_LHM_DLL):
        log.warning("LHM 库不存在: %s", _LHM_DLL)
        return None

    try:
        import clr  # type: ignore
        clr.AddReference(_LHM_DLL)
        from LibreHardwareMonitor.Hardware import Computer  # type: ignore

        c = Computer()
        c.IsCpuEnabled = True
        c.IsGpuEnabled = True
        c.IsMemoryEnabled = True
        c.IsMotherboardEnabled = False
        c.IsStorageEnabled = False
        c.IsBatteryEnabled = False
        c.IsNetworkEnabled = False
        c.IsControllerEnabled = False
        c.IsPsuEnabled = False
        c.Open()
        _computer = c
        # 预热：LHM 部分传感器首次 Update 后值仍为 None，需要几次刷新才稳定
        try:
            import time as _time
            for _ in range(2):
                for hw in c.Hardware:
                    hw.Update()
                _time.sleep(0.3)
        except Exception:
            pass
        log.info("已加载嵌入式 LibreHardwareMonitor 库")
        return c
    except Exception as e:
        log.warning("加载 LibreHardwareMonitor 库失败: %s", e)
        return None


def _stype(s) -> str:
    return str(s.SensorType)


def _sname(s) -> str:
    return str(s.Name or "")


def _val(s) -> Optional[float]:
    """读一个传感器当前值；值为 None 时先更新所属硬件再读一次。

    缓存过的传感器对象只要值没变旧，LHM 会直接返回上次的读数，
    因此这里不会每次都触发完整刷新。
    """
    try:
        v = s.Value
        if v is not None:
            return float(v)
        target = s.Hardware
        if target is not None:
            target.Update()
        v = s.Value
        return float(v) if v is not None else None
    except Exception:
        return None


def _build_roles(c) -> Dict[str, Any]:
    """扫描一次硬件树，把需要的传感器对象按角色缓存下来。

    采用「按硬件类型分组 + 启发式选值」的通用策略，不依赖具体型号命名，
    自动兼容 Intel/AMD、独显/核显/APU、桌面/笔记本等不同配置：
      CPU 温度: 优先封装温度（package/tctl），否则收集核心温度取最大值
                （排除 "distance to tjmax"，那不是真实温度）
      CPU 功率: 优先 package，否则取所有功率读数中的最大值
      CPU 占用: 优先 "total"，否则各核心平均
      CPU 频率: 优先有效频率，否则平均核心频率
      GPU: 支持多块，取温度最高的那块；每项优先 "core"，否则最高读数
      内存: 认 Memory 类型硬件，排除虚拟内存组；总容量读 Data["Total Memory"]
    """
    roles: Dict[str, Any] = {
        "cpu_temp": [], "cpu_loads": [], "cpu_total_load": None,
        "cpu_powers": [], "cpu_freqs": [], "cores": 0,
        "gpus": [], "mem_load": [], "mem_used": [], "mem_total": None,
    }

    for hw in c.Hardware:
        htype = str(hw.HardwareType)
        is_cpu = "Cpu" in htype
        is_gpu = "Gpu" in htype
        is_mem = "Memory" in htype and "Virtual" not in htype and "Total" not in htype

        sensors = list(hw.Sensors)
        for sub in hw.SubHardware:
            sensors.extend(sub.Sensors)

        # 每块 GPU 一个独立容器；温度/占用/功率/风扇来自同一块卡
        ginfo = None
        if is_gpu:
            ginfo = {
                "name": str(getattr(hw, "Name", "") or ""),
                "temp": [], "load": [], "power": [], "fan": [],
            }
            roles["gpus"].append(ginfo)

        for s in sensors:
            t = _stype(s)
            lname = _sname(s).lower()

            if is_cpu:
                if t == "Temperature":
                    if "distance" in lname:
                        continue
                    roles["cpu_temp"].append(s)
                elif t == "Load":
                    if "total" in lname:
                        roles["cpu_total_load"] = s
                    else:
                        roles["cpu_loads"].append(s)
                elif t == "Power":
                    roles["cpu_powers"].append(s)
                elif t == "Clock":
                    if "bus" not in lname and "pci" not in lname:
                        roles["cpu_freqs"].append(s)
            elif is_gpu and ginfo is not None:
                if t == "Temperature":
                    ginfo["temp"].append(s)
                elif t == "Load":
                    ginfo["load"].append((0 if "core" in lname else 1, s))
                elif t == "Power":
                    ginfo["power"].append(s)
                elif t == "Fan":
                    ginfo["fan"].append(s)
            elif is_mem:
                if t == "Load" and "memory" in lname:
                    roles["mem_load"].append(s)
                elif t == "Data" and "used" in lname:
                    roles["mem_used"].append(s)

        if is_mem and roles["mem_total"] is None:
            try:
                data = getattr(hw, "Data", None)
                if data is not None and "Total Memory" in data:
                    # LHM 这里给的是 GB（与 Memory Used 同单位）
                    roles["mem_total"] = float(data["Total Memory"])
            except Exception:
                pass

        if is_cpu:
            try:
                roles["cores"] = len(list(getattr(hw, "SubHardware", []) or []))
            except Exception:
                roles["cores"] = 0

    # 每块 GPU 的占用候选按「core 优先」排序
    for g in roles["gpus"]:
        g["load"].sort(key=lambda x: x[0])
    log.info(
        "传感器就绪: CPU 温度 %d / 占用 %d / 功率 %d / 频率 %d, GPU %d 块",
        len(roles["cpu_temp"]), len(roles["cpu_loads"]) + (1 if roles["cpu_total_load"] else 0),
        len(roles["cpu_powers"]), len(roles["cpu_freqs"]), len(roles["gpus"]),
    )
    return roles


def _first(values: List[float]) -> Optional[float]:
    return values[0] if values else None


def _read_embedded() -> Stats:
    """从嵌入的 LHM 库一次性读取所有指标（使用缓存好的传感器对象）。"""
    global _roles, _read_count
    st = Stats()
    c = _get_computer()
    if c is None:
        return st

    try:
        if _roles is None:
            _roles = _build_roles(c)
        r = _roles
        read_slow = (_read_count % SLOW_EVERY) == 0
        _read_count += 1

        # ---- CPU ----
        temps = [v for v in (_val(s) for s in r["cpu_temp"]) if v is not None]
        if temps:
            st.cpu_temp_max = round(max(temps), 1)
            # 优先封装温度，取不到就退化为最高核心温度
            pkg = [
                v for s, v in zip(r["cpu_temp"], temps)
                if any(k in _sname(s).lower() for k in ("package", "tctl", "tdie"))
            ]
            st.cpu_temp = round(pkg[0], 1) if pkg else st.cpu_temp_max
        if r["cpu_total_load"] is not None:
            st.cpu_load = _val(r["cpu_total_load"])
        if st.cpu_load is None:
            loads = [v for v in (_val(s) for s in r["cpu_loads"]) if v is not None]
            if loads:
                st.cpu_load = round(sum(loads) / len(loads), 1)
        if st.cpu_load is not None:
            st.cpu_load = round(st.cpu_load, 1)

        powers = [v for v in (_val(s) for s in r["cpu_powers"]) if v is not None]
        if powers:
            st.cpu_power = round(max(powers), 1)

        freqs = [v for v in (_val(s) for s in r["cpu_freqs"]) if v is not None]
        if freqs:
            st.cpu_freq = round(max(freqs) if len(freqs) == 1 else sum(freqs) / len(freqs), 0)
        st.cpu_cores = r["cores"] or None

        # ---- GPU（多块取温度最高者显示）----
        best_temp = None
        for g in r["gpus"]:
            gt = [v for v in (_val(s) for s in g["temp"]) if v is not None]
            g_max = max(gt) if gt else None
            if g_max is not None and (best_temp is None or g_max > best_temp):
                best_temp = g_max
                load = _first([v for v in (_val(s) for _, s in g["load"]) if v is not None])
                pw = [v for v in (_val(s) for s in g["power"]) if v is not None]
                fan = [v for v in (_val(s) for s in g["fan"]) if v is not None]
                st.gpu_temp = round(g_max, 1)
                st.gpu_load = round(load, 1) if load is not None else None
                st.gpu_power = round(max(pw), 1) if pw else None
                st.gpu_fan = round(max(fan), 0) if fan else None
                st.gpu_name = g["name"]
        if st.gpu_temp is None and r["gpus"]:
            # 温度读不到（如未装 PawnIO/内核隔离）时，用第一块卡补齐占用/功率
            g = r["gpus"][0]
            load = _first([v for v in (_val(s) for _, s in g["load"]) if v is not None])
            pw = [v for v in (_val(s) for s in g["power"]) if v is not None]
            st.gpu_load = round(load, 1) if load is not None else None
            st.gpu_power = round(max(pw), 1) if pw else None
            st.gpu_name = g["name"]

        # ---- 内存 ----
        # 注意：LHM 的 Data 值单位是 GB（不是字节）
        loads = [v for v in (_val(s) for s in r["mem_load"]) if v is not None]
        used = [v for v in (_val(s) for s in r["mem_used"]) if v is not None] if read_slow else []
        total_gb = r["mem_total"]
        if total_gb:
            st.mem_total_gb = round(total_gb, 1)
        if used:
            st.mem_used_gb = round(max(used), 1)
        if loads:
            st.mem_load = round(max(loads), 1)
        if st.mem_load is None and st.mem_used_gb and st.mem_total_gb:
            st.mem_load = round(st.mem_used_gb / st.mem_total_gb * 100, 1)

        if any(v is not None for v in (
            st.cpu_temp, st.cpu_load, st.cpu_power, st.gpu_temp,
            st.gpu_load, st.gpu_power, st.mem_load,
        )):
            st.source = "lhm"
    except Exception as e:
        log.warning("嵌入式 LHM 读取异常: %s", e)
    return st


# -------- 兜底：WMI / psutil（仅 CPU 温度） --------

def _via_wmi_cpu_temp() -> Optional[float]:
    try:
        import wmi  # type: ignore
    except Exception:
        return None
    for ns in (r"ROOT\Hardware", r"ROOT\LibreHardwareMonitor", r"ROOT\OpenHardwareMonitor", r"ROOT\HWiNFO"):
        try:
            c = wmi.WMI(namespace=ns)
            sensors = c.Sensor(Type="Temperature")
        except Exception:
            continue
        if not sensors:
            continue
        cpu = []
        for s in sensors:
            name = (s.Name or "").lower()
            parent = (s.Parent or "").lower()
            value = getattr(s, "Value", None)
            if value is None:
                continue
            if "package" in name or "cpu" in name or "cpu" in parent or "/amd" in parent or "/intelcpu" in parent:
                cpu.append(float(value))
        if cpu:
            return round(sum(cpu) / len(cpu), 1)
    return None


def _via_psutil() -> Stats:
    """psutil 兜底：CPU 温度读不到时尝试，内存/占用率总能读到。"""
    st = Stats()
    try:
        import psutil  # type: ignore
    except Exception:
        return st
    try:
        vm = psutil.virtual_memory()
        st.mem_load = round(vm.percent, 1)
        st.mem_total_gb = round(vm.total / (1024 ** 3), 1)
        st.mem_used_gb = round(vm.used / (1024 ** 3), 1)
    except Exception:
        pass
    try:
        st.cpu_load = round(psutil.cpu_percent(interval=None), 1)
        st.cpu_cores = psutil.cpu_count(logical=True)
        st.cpu_freq = round(psutil.cpu_freq().current, 0)
    except Exception:
        pass
    try:
        temps = psutil.sensors_temperatures()  # type: ignore[attr-defined]
    except Exception:
        temps = None
    if temps:
        for name, entries in temps.items():
            if ("cpu" in name.lower() or "core" in name.lower()) and entries:
                st.cpu_temp = round(float(entries[0].current), 1)
                break
    st.source = "psutil"
    return st


def get_stats() -> Stats:
    """返回当前全部硬件指标。优先嵌入式 LHM，兜底 WMI/psutil。"""
    st = _read_embedded()
    # 若 LHM 没读到 CPU 温度，兜底
    if st.cpu_temp is None:
        st.cpu_temp = _via_wmi_cpu_temp()
    # 内存容量/核心数等非传感器信息偶尔取不到，用 psutil 补齐
    if st.mem_total_gb is None or st.cpu_cores is None:
        try:
            import psutil  # type: ignore
            if st.mem_total_gb is None:
                vm = psutil.virtual_memory()
                st.mem_total_gb = round(vm.total / (1024 ** 3), 1)
                if st.mem_load is not None:
                    st.mem_used_gb = round(vm.total * st.mem_load / 100 / (1024 ** 3), 1)
            if st.cpu_cores is None:
                st.cpu_cores = psutil.cpu_count(logical=True)
        except Exception:
            pass
    # 若 LHM 整体不可用（全是 None），用 psutil 补内存/CPU 占用
    if all(v is None for v in (
        st.cpu_temp, st.cpu_load, st.cpu_power,
        st.gpu_temp, st.gpu_load, st.gpu_power, st.mem_load,
    )):
        st = _via_psutil()
    return st


# 向后兼容：旧接口只返回 CPU 温度
def get_cpu_temp() -> Optional[float]:
    return get_stats().cpu_temp


if __name__ == "__main__":
    s = get_stats()
    print(s)
