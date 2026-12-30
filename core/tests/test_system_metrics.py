from __future__ import annotations

from pathlib import Path

from app.system_metrics import SystemMonitor


def _write_meminfo(path: Path, total_kb: int, available_kb: int) -> None:
    path.write_text(
        f"MemTotal:       {total_kb} kB\n"
        f"MemFree:        {available_kb // 2} kB\n"
        f"MemAvailable:   {available_kb} kB\n",
        encoding="utf-8",
    )


def test_memory_snapshot_reads_meminfo_and_projects_build_peak(tmp_path: Path) -> None:
    meminfo = tmp_path / "meminfo"
    _write_meminfo(meminfo, total_kb=8_000_000, available_kb=2_000_000)
    disk_path = tmp_path / "disk"
    disk_path.mkdir()
    monitor = SystemMonitor(
        disk_path=disk_path,
        meminfo_path=meminfo,
        stat_path=tmp_path / "missing-stat",
    )

    assert monitor.available_memory_bytes() == 2_000_000 * 1024
    snapshot = monitor.snapshot(
        reserved_build_bytes=1024 * 1024 * 1024,
        active_builds=1,
        queued_builds=2,
    )

    total = 8_000_000 * 1024
    available = 2_000_000 * 1024
    used = total - available
    assert snapshot.memory.total_bytes == total
    assert snapshot.memory.available_bytes == available
    assert snapshot.memory.used_bytes == used
    assert snapshot.memory.predicted_peak_bytes == min(
        total, used + 1024 * 1024 * 1024
    )
    assert snapshot.memory.predicted_peak_bytes >= snapshot.memory.used_bytes
    assert 0 <= snapshot.memory.percent <= 100
    assert snapshot.disk.total_bytes > 0
    assert snapshot.active_builds == 1
    assert snapshot.queued_builds == 2
    assert snapshot.reserved_build_memory_bytes == 1024 * 1024 * 1024


def test_memory_snapshot_handles_missing_proc(tmp_path: Path) -> None:
    disk_path = tmp_path / "disk"
    disk_path.mkdir()
    monitor = SystemMonitor(
        disk_path=disk_path,
        meminfo_path=tmp_path / "missing-meminfo",
        stat_path=tmp_path / "missing-stat",
    )

    assert monitor.available_memory_bytes() == 0
    snapshot = monitor.snapshot(
        reserved_build_bytes=0,
        active_builds=0,
        queued_builds=0,
    )
    assert snapshot.memory.total_bytes == 0
    assert snapshot.memory.predicted_peak_bytes == 0
    assert snapshot.disk.total_bytes > 0


def test_cpu_percent_is_computed_from_proc_stat_deltas(tmp_path: Path) -> None:
    stat = tmp_path / "stat"
    stat.write_text(
        "cpu  100 0 100 800 0 0 0 0 0 0\ncpu0 50 0 50 400 0 0 0 0 0 0\n",
        encoding="utf-8",
    )
    monitor = SystemMonitor(
        disk_path=tmp_path,
        meminfo_path=tmp_path / "missing-meminfo",
        stat_path=stat,
    )
    monitor.cpu_percent()
    stat.write_text(
        "cpu  150 0 150 900 0 0 0 0 0 0\ncpu0 75 0 75 450 0 0 0 0 0 0\n",
        encoding="utf-8",
    )

    percent = monitor.cpu_percent()

    assert percent == 50.0
