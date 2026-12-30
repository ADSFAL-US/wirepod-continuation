from __future__ import annotations

import threading
import time
from dataclasses import dataclass

MIB = 1024 * 1024


@dataclass(frozen=True)
class BuildLogEvent:
    bytes_delta: int = 0
    layer_done: bool = False


@dataclass(frozen=True)
class BuildProgressSnapshot:
    plugin: str
    active: bool = False
    bytes_total: int = 0
    bytes_done: int = 0
    bytes_left: int = 0
    layers_total: int = 0
    layers_done: int = 0
    layers_left: int = 0
    speed_mbps: float = 0.0


class BuildProgressTracker:
    def __init__(
        self,
        plugin: str,
        *,
        bytes_total: int = 0,
        layers_total: int = 0,
        now: float | None = None,
    ) -> None:
        self._plugin = plugin
        self._bytes_total = max(0, int(bytes_total))
        self._layers_total = max(0, int(layers_total))
        self._bytes_done = 0
        self._layers_done = 0
        self._saw_bytes_event = False
        self._active = True
        self._lock = threading.Lock()
        self._started = now if now is not None else time.monotonic()

    def apply(self, event: BuildLogEvent) -> None:
        with self._lock:
            if event.bytes_delta > 0:
                self._saw_bytes_event = True
                self._bytes_done += int(event.bytes_delta)
            if event.layer_done and self._layers_total > 0:
                self._layers_done = min(self._layers_total, self._layers_done + 1)
            self._clamp_locked()

    def mark_complete(self) -> None:
        with self._lock:
            if self._bytes_total > 0:
                self._bytes_done = self._bytes_total
            if self._layers_total > 0:
                self._layers_done = self._layers_total
            self._active = False

    def mark_failed(self) -> None:
        with self._lock:
            self._active = False

    def _clamp_locked(self) -> None:
        if self._bytes_total > 0:
            self._bytes_done = min(self._bytes_total, self._bytes_done)
            if (
                self._layers_total > 0
                and not self._saw_bytes_event
            ):
                expected = int(self._bytes_total * self._layers_done / self._layers_total)
                self._bytes_done = max(self._bytes_done, expected)
        if self._layers_total > 0:
            self._layers_done = min(self._layers_total, self._layers_done)

    def snapshot(self) -> BuildProgressSnapshot:
        with self._lock:
            elapsed = max(0.0, time.monotonic() - self._started)
            speed = 0.0
            if elapsed >= 0.05 and self._bytes_done > 0:
                speed = self._bytes_done / elapsed / MIB
            bytes_left = max(0, self._bytes_total - self._bytes_done)
            layers_left = max(0, self._layers_total - self._layers_done)
            if self._bytes_total == 0:
                bytes_left = 0
            if self._layers_total == 0:
                layers_left = 0
            return BuildProgressSnapshot(
                plugin=self._plugin,
                active=self._active,
                bytes_total=self._bytes_total,
                bytes_done=self._bytes_done,
                bytes_left=bytes_left,
                layers_total=self._layers_total,
                layers_done=self._layers_done,
                layers_left=layers_left,
                speed_mbps=round(speed, 3),
            )
