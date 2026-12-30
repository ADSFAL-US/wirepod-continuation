from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from app.system_metrics import SystemMonitor


def _write_meminfo(
    path: Path,
    total_kb: int,
    available_kb: int,
    *,
    swap_total_kb: int = 0,
    swap_free_kb: int = 0,
) -> None:
    path.write_text(
        f"MemTotal:       {total_kb} kB\n"
        f"MemFree:        {available_kb // 2} kB\n"
        f"MemAvailable:   {available_kb} kB\n"
        f"SwapTotal:      {swap_total_kb} kB\n"
        f"SwapFree:       {swap_free_kb} kB\n",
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


def test_memory_snapshot_breaks_down_wirepod_plugins_peak_and_swap(tmp_path: Path) -> None:
    meminfo = tmp_path / "meminfo"
    _write_meminfo(
        meminfo,
        total_kb=10 * 1024 * 1024,
        available_kb=6 * 1024 * 1024,
        swap_total_kb=1024 * 1024,
        swap_free_kb=256 * 1024,
    )
    disk_path = tmp_path / "disk"
    disk_path.mkdir()
    monitor = SystemMonitor(
        disk_path=disk_path,
        meminfo_path=meminfo,
        stat_path=tmp_path / "missing-stat",
        mounts_path=tmp_path / "missing-mounts",
    )

    snapshot = monitor.snapshot(
        reserved_build_bytes=0,
        active_builds=0,
        queued_builds=0,
        wirepod_memory_bytes=1024 * 1024 * 1024,
        plugin_memory_bytes=512 * 1024 * 1024,
        plugin_estimates={
            "plugin-a": 1024 * 1024 * 1024,
            "plugin-b": 1024 * 1024 * 1024,
        },
    )

    gib = 1024**3
    assert snapshot.memory.used_bytes == 4 * gib
    assert snapshot.memory.wirepod_bytes == 1 * gib
    assert snapshot.memory.other_bytes == 3 * gib
    assert snapshot.memory.plugin_estimated_bytes == 2 * gib
    assert snapshot.memory.predicted_peak_bytes == int(5.5 * gib)
    assert snapshot.memory.swap_total_bytes == 1 * gib
    assert snapshot.memory.swap_used_bytes == 768 * 1024 * 1024
    assert snapshot.memory.swap_free_bytes == 256 * 1024 * 1024
    assert snapshot.memory.swap_percent == 75.0


def test_disk_snapshot_lists_all_real_filesystems_without_duplicates(
    tmp_path: Path, monkeypatch
) -> None:
    disk_path = tmp_path / "disk"
    disk_path.mkdir()
    mounts = tmp_path / "mounts"
    mounts.write_text(
        "overlay / overlay rw,relatime 0 0\n"
        "proc /proc proc rw 0 0\n"
        "tmpfs /run tmpfs rw 0 0\n"
        "/dev/sda1 / ext4 rw 0 0\n"
        "/dev/sda1 /app/data ext4 rw 0 0\n"
        "/dev/sdc1 /app/plugins ext4 rw 0 0\n"
        "/dev/sdb1 /mnt/media ext4 rw 0 0\n",
        encoding="utf-8",
    )
    devices = {"/": 1, "/app/data": 1, "/app/plugins": 3, "/mnt/media": 2}

    def fake_stat(path: object) -> SimpleNamespace:
        key = str(path).replace("\\", "/")
        return SimpleNamespace(st_dev=devices[key])

    def fake_usage(path: object) -> SimpleNamespace:
        key = str(path).replace("\\", "/")
        total = 100 * 1024**3 if key != "/mnt/media" else 500 * 1024**3
        used = total // 2
        return SimpleNamespace(total=total, used=used, free=total - used)

    monkeypatch.setattr("app.system_metrics._stat_path", fake_stat)
    monkeypatch.setattr("app.system_metrics._disk_usage", fake_usage)
    monitor = SystemMonitor(
        disk_path=disk_path,
        meminfo_path=tmp_path / "missing-meminfo",
        stat_path=tmp_path / "missing-stat",
        mounts_path=mounts,
    )

    snapshot = monitor.snapshot(
        reserved_build_bytes=0,
        active_builds=0,
        queued_builds=0,
    )

    assert sorted(item.mountpoint for item in snapshot.disks) == ["/", "/mnt/media"]
    by_mount = {item.mountpoint: item for item in snapshot.disks}
    assert by_mount["/mnt/media"].device == "/dev/sdb1"
    assert by_mount["/mnt/media"].fstype == "ext4"
    assert by_mount["/mnt/media"].total_bytes == 500 * 1024**3
    assert snapshot.disk.mountpoint == "all"
    assert snapshot.disk.total_bytes == 600 * 1024**3
    assert snapshot.disk.used_bytes == 300 * 1024**3
    assert snapshot.disk.free_bytes == 300 * 1024**3
    assert snapshot.disk.percent == 50.0


def test_disk_snapshot_reads_host_mounts_when_host_root_is_mounted(
    tmp_path: Path, monkeypatch
) -> None:
    host_root = tmp_path / "host"
    (host_root / "proc" / "1").mkdir(parents=True)
    (host_root / "proc" / "1" / "mounts").write_text(
        "/dev/sda1 / ext4 rw 0 0\n"
        "/dev/sda1 /var/lib/docker ext4 rw 0 0\n"
        "/dev/sdb1 /mnt/data ext4 rw 0 0\n"
        "/dev/sdc1 /etc/hostname ext4 rw 0 0\n",
        encoding="utf-8",
    )
    gib = 1024**3

    def fake_stat(path: object) -> SimpleNamespace:
        text = str(path)
        if text.endswith("mnt\\data") or text.endswith("mnt/data"):
            return SimpleNamespace(st_dev=2)
        if text.endswith("etc\\hostname") or text.endswith("etc/hostname"):
            return SimpleNamespace(st_dev=3)
        return SimpleNamespace(st_dev=1)

    def fake_usage(path: object) -> SimpleNamespace:
        text = str(path)
        if text.endswith("mnt\\data") or text.endswith("mnt/data"):
            return SimpleNamespace(total=50 * gib, used=25 * gib, free=25 * gib)
        if text.endswith("etc\\hostname") or text.endswith("etc/hostname"):
            return SimpleNamespace(total=250 * gib, used=100 * gib, free=150 * gib)
        return SimpleNamespace(total=250 * gib, used=100 * gib, free=150 * gib)

    monkeypatch.setattr("app.system_metrics._stat_path", fake_stat)
    monkeypatch.setattr("app.system_metrics._is_mount", lambda _path: True)
    monkeypatch.setattr("app.system_metrics._disk_usage", fake_usage)
    disk_path = tmp_path / "container-disk"
    disk_path.mkdir()
    monitor = SystemMonitor(
        disk_path=disk_path,
        meminfo_path=tmp_path / "missing-meminfo",
        stat_path=tmp_path / "missing-stat",
        host_root=host_root,
    )

    snapshot = monitor.snapshot(
        reserved_build_bytes=0,
        active_builds=0,
        queued_builds=0,
    )

    assert sorted(item.mountpoint for item in snapshot.disks) == ["/", "/mnt/data"]
    assert snapshot.disk.mountpoint == "all"
    assert snapshot.disk.total_bytes == 300 * gib
    assert snapshot.disk.used_bytes == 125 * gib
    assert snapshot.disk.free_bytes == 175 * gib


def test_memory_snapshot_handles_missing_proc(tmp_path: Path) -> None:
    disk_path = tmp_path / "disk"
    disk_path.mkdir()
    monitor = SystemMonitor(
        disk_path=disk_path,
        meminfo_path=tmp_path / "missing-meminfo",
        stat_path=tmp_path / "missing-stat",
        mounts_path=tmp_path / "missing-mounts",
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
    assert len(snapshot.disks) == 1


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
        mounts_path=tmp_path / "missing-mounts",
    )
    monitor.cpu_percent()
    stat.write_text(
        "cpu  150 0 150 900 0 0 0 0 0 0\ncpu0 75 0 75 450 0 0 0 0 0 0\n",
        encoding="utf-8",
    )

    percent = monitor.cpu_percent()

    assert percent == 50.0
