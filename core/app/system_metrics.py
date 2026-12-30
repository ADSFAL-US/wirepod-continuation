from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path
from typing import Any

from .schemas import CpuMetrics, DiskMetrics, MemoryMetrics, SystemMetrics

KIB = 1024
MIB = 1024 * 1024
PSEUDO_FILESYSTEMS = {
    "autofs",
    "bpf",
    "cgroup",
    "cgroup2",
    "configfs",
    "debugfs",
    "devpts",
    "devtmpfs",
    "fusectl",
    "hugetlbfs",
    "mqueue",
    "nsfs",
    "proc",
    "pstore",
    "ramfs",
    "rpc_pipefs",
    "securityfs",
    "sysfs",
    "tmpfs",
    "tracefs",
}


def parse_meminfo_values(text: str) -> dict[str, int]:
    values: dict[str, int] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, raw = line.split(":", 1)
        parts = raw.strip().split()
        if not parts:
            continue
        try:
            values[key.strip()] = int(parts[0]) * KIB
        except ValueError:
            continue
    return values


def parse_meminfo(text: str) -> tuple[int, int]:
    values = parse_meminfo_values(text)
    total = values.get("MemTotal", 0)
    if "MemAvailable" in values:
        available = values["MemAvailable"]
    else:
        available = values.get("MemFree", 0) + values.get("Buffers", 0) + values.get("Cached", 0)
    return max(0, total), max(0, available)


def parse_cpu_times(text: str) -> tuple[int, int] | None:
    for line in text.splitlines():
        if not line.startswith("cpu "):
            continue
        parts = line.split()[1:]
        if len(parts) < 4:
            return None
        try:
            values = [int(part) for part in parts]
        except ValueError:
            return None
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        return sum(values), idle
    return None


def _stat_path(path: Path) -> os.stat_result:
    return os.stat(path)


def _disk_usage(path: Path) -> Any:
    return shutil.disk_usage(path)


def _is_mount(path: Path) -> bool:
    return os.path.ismount(path)


def _unescape_mount(value: str) -> str:
    return (
        value.replace("\\040", " ")
        .replace("\\011", "\t")
        .replace("\\012", "\n")
        .replace("\\134", "\\")
    )


class SystemMonitor:
    def __init__(
        self,
        *,
        disk_path: Path,
        meminfo_path: Path = Path("/proc/meminfo"),
        stat_path: Path = Path("/proc/stat"),
        mounts_path: Path = Path("/proc/mounts"),
        host_root: Path | None = None,
    ) -> None:
        self._disk_path = disk_path
        self._meminfo_path = meminfo_path
        self._stat_path = stat_path
        self._mounts_path = mounts_path
        self._host_root = host_root
        self._lock = threading.Lock()
        self._previous_cpu: tuple[int, int] | None = None

    def _read_memory(self) -> dict[str, int]:
        try:
            text = self._meminfo_path.read_text(encoding="utf-8")
        except OSError:
            return {}
        return parse_meminfo_values(text)

    def available_memory_bytes(self) -> int:
        values = self._read_memory()
        total = values.get("MemTotal", 0)
        if total <= 0:
            return 0
        if "MemAvailable" in values:
            available = values["MemAvailable"]
        else:
            available = (
                values.get("MemFree", 0)
                + values.get("Buffers", 0)
                + values.get("Cached", 0)
            )
        return min(total, max(0, available))

    def cpu_percent(self) -> float:
        try:
            text = self._stat_path.read_text(encoding="utf-8")
        except OSError:
            return 0.0
        current = parse_cpu_times(text)
        if current is None:
            return 0.0
        with self._lock:
            previous = self._previous_cpu
            self._previous_cpu = current
        if previous is None:
            return 0.0
        total_delta = current[0] - previous[0]
        idle_delta = current[1] - previous[1]
        if total_delta <= 0:
            return 0.0
        busy_delta = max(0, total_delta - idle_delta)
        return round(min(100.0, busy_delta / total_delta * 100.0), 1)

    @staticmethod
    def _usage_to_disk(
        usage: Any,
        *,
        mountpoint: str,
        device: str,
        fstype: str,
    ) -> DiskMetrics:
        total = int(usage.total)
        used = int(usage.used)
        free = int(usage.free)
        percent = round(used / total * 100.0, 1) if total > 0 else 0.0
        return DiskMetrics(
            mountpoint=mountpoint,
            device=device,
            fstype=fstype,
            total_bytes=total,
            used_bytes=used,
            free_bytes=free,
            percent=percent,
        )

    def _disk_snapshots(self) -> list[DiskMetrics]:
        disks: list[DiskMetrics] = []
        seen_devices: set[int] = set()
        seen_usage: set[tuple[int, int, int]] = set()
        host_root = (
            self._host_root
            if self._host_root is not None and self._host_root.is_dir()
            else None
        )
        if host_root is not None:
            mount_candidates = [
                host_root / "proc" / "1" / "mounts",
                host_root / "proc" / "mounts",
            ]
        else:
            mount_candidates = [self._mounts_path]
        mounts_text = ""
        for mounts_path in mount_candidates:
            try:
                mounts_text = mounts_path.read_text(encoding="utf-8")
                break
            except OSError:
                continue
        for line in mounts_text.splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            device = _unescape_mount(parts[0])
            mountpoint = _unescape_mount(parts[1])
            fstype = parts[2]
            if fstype in PSEUDO_FILESYSTEMS:
                continue
            if host_root is not None:
                if mountpoint == "/":
                    target = host_root
                else:
                    target = host_root / mountpoint.lstrip("/")
                    if not _is_mount(target):
                        continue
            else:
                target = Path(mountpoint)
            try:
                stat_result = _stat_path(target)
                usage = _disk_usage(target)
            except OSError:
                continue
            if usage.total <= 0:
                continue
            usage_key = (int(usage.total), int(usage.used), int(usage.free))
            if usage_key in seen_usage:
                continue
            st_dev = getattr(stat_result, "st_dev", None)
            if isinstance(st_dev, int):
                if st_dev in seen_devices:
                    continue
                seen_devices.add(st_dev)
            seen_usage.add(usage_key)
            disks.append(
                self._usage_to_disk(
                    usage,
                    mountpoint=mountpoint,
                    device=device,
                    fstype=fstype,
                )
            )
        if disks:
            return disks
        try:
            usage = _disk_usage(self._disk_path)
        except OSError:
            return [DiskMetrics()]
        return [
            self._usage_to_disk(
                usage,
                mountpoint=str(self._disk_path),
                device="",
                fstype="",
            )
        ]

    def snapshot(
        self,
        *,
        reserved_build_bytes: int = 0,
        active_builds: int = 0,
        queued_builds: int = 0,
        wirepod_memory_bytes: int = 0,
        plugin_memory_bytes: int = 0,
        plugin_estimates: dict[str, int] | None = None,
    ) -> SystemMetrics:
        values = self._read_memory()
        total_memory = max(0, values.get("MemTotal", 0))
        if total_memory > 0:
            if "MemAvailable" in values:
                available = values["MemAvailable"]
            else:
                available = (
                    values.get("MemFree", 0)
                    + values.get("Buffers", 0)
                    + values.get("Cached", 0)
                )
            available = min(total_memory, max(0, available))
            used = max(0, total_memory - available)
            memory_percent = round(used / total_memory * 100.0, 1)
        else:
            available = 0
            used = 0
            memory_percent = 0.0
        wirepod = min(used, max(0, int(wirepod_memory_bytes)))
        other = max(0, used - wirepod)
        plugin_actual = min(wirepod, max(0, int(plugin_memory_bytes)))
        core_chipper_actual = max(0, wirepod - plugin_actual)
        estimated_plugins = sum(
            max(0, int(amount)) for amount in (plugin_estimates or {}).values()
        )
        plugin_peak = max(plugin_actual, estimated_plugins)
        reserved = max(0, int(reserved_build_bytes))
        if total_memory > 0:
            predicted_peak = min(
                total_memory,
                other + core_chipper_actual + plugin_peak + reserved,
            )
            predicted_peak_percent = round(predicted_peak / total_memory * 100.0, 1)
        else:
            predicted_peak = 0
            predicted_peak_percent = 0.0
        swap_total = max(0, values.get("SwapTotal", 0))
        swap_free = min(swap_total, max(0, values.get("SwapFree", 0)))
        swap_used = max(0, swap_total - swap_free)
        swap_percent = round(swap_used / swap_total * 100.0, 1) if swap_total > 0 else 0.0
        disks = self._disk_snapshots()
        if disks:
            total_disk = sum(item.total_bytes for item in disks)
            used_disk = sum(item.used_bytes for item in disks)
            free_disk = sum(item.free_bytes for item in disks)
            disk_percent = (
                round(used_disk / total_disk * 100.0, 1) if total_disk > 0 else 0.0
            )
            aggregate_disk = DiskMetrics(
                mountpoint="all",
                total_bytes=total_disk,
                used_bytes=used_disk,
                free_bytes=free_disk,
                percent=disk_percent,
            )
        else:
            aggregate_disk = DiskMetrics()
        return SystemMetrics(
            cpu=CpuMetrics(percent=self.cpu_percent(), cores=_cpu_cores()),
            memory=MemoryMetrics(
                total_bytes=total_memory,
                used_bytes=used,
                available_bytes=available,
                percent=memory_percent,
                wirepod_bytes=wirepod,
                other_bytes=other,
                plugin_estimated_bytes=estimated_plugins,
                predicted_peak_bytes=predicted_peak,
                predicted_peak_percent=predicted_peak_percent,
                swap_total_bytes=swap_total,
                swap_used_bytes=swap_used,
                swap_free_bytes=swap_free,
                swap_percent=swap_percent,
            ),
            disk=aggregate_disk,
            disks=disks,
            active_builds=max(0, int(active_builds)),
            queued_builds=max(0, int(queued_builds)),
            reserved_build_memory_bytes=reserved,
        )


def _cpu_cores() -> int:
    count = os.cpu_count() or 1
    return max(1, count)
