from __future__ import annotations

import shutil
import threading
from pathlib import Path

from .schemas import CpuMetrics, DiskMetrics, MemoryMetrics, SystemMetrics

KIB = 1024
MIB = 1024 * 1024


def parse_meminfo(text: str) -> tuple[int, int]:
    values: dict[str, int] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, raw = line.split(":", 1)
        parts = raw.strip().split()
        if not parts:
            continue
        try:
            values[key.strip()] = int(parts[0])
        except ValueError:
            continue
    total = values.get("MemTotal", 0) * KIB
    if "MemAvailable" in values:
        available = values["MemAvailable"] * KIB
    else:
        available = (
            values.get("MemFree", 0)
            + values.get("Buffers", 0)
            + values.get("Cached", 0)
        ) * KIB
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


class SystemMonitor:
    def __init__(
        self,
        *,
        disk_path: Path,
        meminfo_path: Path = Path("/proc/meminfo"),
        stat_path: Path = Path("/proc/stat"),
    ) -> None:
        self._disk_path = disk_path
        self._meminfo_path = meminfo_path
        self._stat_path = stat_path
        self._lock = threading.Lock()
        self._previous_cpu: tuple[int, int] | None = None

    def _read_memory(self) -> tuple[int, int]:
        try:
            text = self._meminfo_path.read_text(encoding="utf-8")
        except OSError:
            return 0, 0
        return parse_meminfo(text)

    def available_memory_bytes(self) -> int:
        total, available = self._read_memory()
        if total <= 0:
            return 0
        return min(total, available)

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

    def _disk_snapshot(self) -> DiskMetrics:
        path = self._disk_path
        try:
            usage = shutil.disk_usage(path)
        except OSError:
            return DiskMetrics()
        total = int(usage.total)
        used = int(usage.used)
        free = int(usage.free)
        percent = round(used / total * 100.0, 1) if total > 0 else 0.0
        return DiskMetrics(
            total_bytes=total,
            used_bytes=used,
            free_bytes=free,
            percent=percent,
        )

    def snapshot(
        self,
        *,
        reserved_build_bytes: int = 0,
        active_builds: int = 0,
        queued_builds: int = 0,
    ) -> SystemMetrics:
        total_memory, available = self._read_memory()
        if total_memory > 0:
            available = min(total_memory, available)
            used = max(0, total_memory - available)
            memory_percent = round(used / total_memory * 100.0, 1)
        else:
            available = 0
            used = 0
            memory_percent = 0.0
        reserved = max(0, int(reserved_build_bytes))
        if total_memory > 0:
            predicted_peak = min(total_memory, used + reserved)
            predicted_peak_percent = round(predicted_peak / total_memory * 100.0, 1)
        else:
            predicted_peak = 0
            predicted_peak_percent = 0.0
        return SystemMetrics(
            cpu=CpuMetrics(percent=self.cpu_percent(), cores=_cpu_cores()),
            memory=MemoryMetrics(
                total_bytes=total_memory,
                used_bytes=used,
                available_bytes=available,
                percent=memory_percent,
                predicted_peak_bytes=predicted_peak,
                predicted_peak_percent=predicted_peak_percent,
            ),
            disk=self._disk_snapshot(),
            active_builds=max(0, int(active_builds)),
            queued_builds=max(0, int(queued_builds)),
            reserved_build_memory_bytes=reserved,
        )


def _cpu_cores() -> int:
    try:
        import os

        count = os.cpu_count() or 1
    except Exception:
        count = 1
    return max(1, count)
