from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import docker
from docker.errors import DockerException, NotFound

from .build_progress import BuildLogEvent
from .self_replace import replace_container

_STEP_RE = re.compile(r"^Step\s+(\d+)/(\d+)")
_BUILDKIT_STEP_RE = re.compile(r"^#\d+\s+\[\d+/\d+\]")
_DOWNLOAD_RE = re.compile(
    r"Downloading\s+.*?(\d+(?:\.\d+)?)\s*(kB|MB|GB)\s*/\s*(\d+(?:\.\d+)?)\s*(kB|MB|GB)",
    re.IGNORECASE,
)
_BUILDKIT_DOWNLOAD_RE = re.compile(
    r"^#\d+\s+.*?(\d+(?:\.\d+)?)\s*(kB|MB|GB)\s*/\s*(\d+(?:\.\d+)?)\s*(kB|MB|GB)",
    re.IGNORECASE,
)
_UNIT_BYTES = {"kb": 1024, "mb": 1024 * 1024, "gb": 1024 * 1024 * 1024}
_TRUTHY = {"1", "true", "yes", "on"}


class _BuildLogParser:
    def __init__(self) -> None:
        self._step_started = False
        self._buildkit_step_started = False
        self._last_download = 0

    def feed(self, line: str) -> list[BuildLogEvent]:
        events: list[BuildLogEvent] = []
        if _STEP_RE.match(line):
            if self._step_started:
                events.append(BuildLogEvent(layer_done=True))
            self._step_started = True
        elif _BUILDKIT_STEP_RE.match(line):
            if self._buildkit_step_started:
                events.append(BuildLogEvent(layer_done=True))
            self._buildkit_step_started = True
        match = _DOWNLOAD_RE.search(line) or _BUILDKIT_DOWNLOAD_RE.search(line)
        if match:
            current = float(match.group(1)) * _UNIT_BYTES[match.group(2).lower()]
            if current > self._last_download:
                events.append(BuildLogEvent(bytes_delta=int(current - self._last_download)))
            self._last_download = current
        return events

    def finish(self) -> list[BuildLogEvent]:
        if not self._step_started and not self._buildkit_step_started:
            return []
        self._step_started = False
        self._buildkit_step_started = False
        return [BuildLogEvent(layer_done=True)]


@dataclass(frozen=True)
class ContainerInfo:
    exists: bool
    running: bool
    status: str = "missing"


class DockerEngineError(Exception):
    pass


class ContainerEngine(Protocol):
    def ensure_network(self) -> None: ...

    def build_image(self, context_dir: Path, tag: str) -> None: ...

    def build_image_with_progress(
        self,
        context_dir: Path,
        tag: str,
        on_progress: Callable[[BuildLogEvent], None] | None = None,
    ) -> None: ...

    def prune_images(self) -> None: ...

    def replace_container(self, name: str, image: str) -> None: ...

    def run_container(
        self,
        name: str,
        image: str,
        network: str,
        env: dict[str, str],
        ports: dict[int, int],
        runtime: Any | None = None,
    ) -> None: ...

    def stop_container(self, name: str) -> None: ...

    def remove_container(self, name: str) -> None: ...

    def container_info(self, name: str) -> ContainerInfo: ...

    def containers_memory_usage(self, names: list[str]) -> dict[str, int]: ...


class DockerEngine:
    def __init__(
        self,
        network_name: str = "wirepod",
        *,
        use_buildkit: bool | None = None,
    ) -> None:
        self._network_name = network_name
        if use_buildkit is None:
            use_buildkit = (
                os.environ.get("WIREPOD_DOCKER_BUILDKIT", "").strip().lower()
                in _TRUTHY
            )
        self.use_buildkit = use_buildkit
        self._client: Any | None = None
        self._stats_lock = threading.Lock()
        self._stats_cache: dict[str, int] = {}
        self._stats_cached_at = 0.0
        self._stats_ttl = 3.0

    @property
    def client(self) -> Any:
        if self._client is None:
            self._client = docker.from_env()
        return self._client

    def ensure_network(self) -> None:
        try:
            self.client.networks.get(self._network_name)
        except NotFound:
            self.client.networks.create(self._network_name, driver="bridge", check_duplicate=True)
        except DockerException as exc:
            raise DockerEngineError(f"cannot access docker daemon: {exc}") from exc

    def build_image(self, context_dir: Path, tag: str) -> None:
        self.build_image_with_progress(context_dir, tag)

    def build_image_with_progress(
        self,
        context_dir: Path,
        tag: str,
        on_progress: Callable[[BuildLogEvent], None] | None = None,
    ) -> None:
        if self.use_buildkit:
            self._build_image_buildkit_cli(context_dir, tag, on_progress)
            return
        parser = _BuildLogParser()
        try:
            _, logs = self.client.images.build(path=str(context_dir), tag=tag, rm=True)
            for chunk in logs:
                if not isinstance(chunk, dict):
                    continue
                if "error" in chunk:
                    raise DockerEngineError(str(chunk["error"]))
                stream = chunk.get("stream")
                if not isinstance(stream, str):
                    continue
                for line in stream.splitlines():
                    for event in parser.feed(line):
                        if on_progress is not None:
                            on_progress(event)
            for event in parser.finish():
                if on_progress is not None:
                    on_progress(event)
        except DockerException as exc:
            raise DockerEngineError(f"build failed for {tag}: {exc}") from exc

    def _build_image_buildkit_cli(
        self,
        context_dir: Path,
        tag: str,
        on_progress: Callable[[BuildLogEvent], None] | None = None,
    ) -> None:
        docker_bin = shutil.which("docker") or "docker"
        command = [
            docker_bin,
            "buildx",
            "build",
            "--load",
            "--progress=plain",
        ]
        buildkit_dockerfile = context_dir / "Dockerfile.buildkit"
        if buildkit_dockerfile.is_file():
            command.extend(["-f", buildkit_dockerfile.name])
        command.extend(["-t", tag, str(context_dir)])
        env = {**os.environ, "DOCKER_BUILDKIT": "1"}
        parser = _BuildLogParser()
        output_tail: deque[str] = deque(maxlen=20)
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
            )
        except OSError as exc:
            raise DockerEngineError(
                f"build failed for {tag}: cannot run docker buildx: {exc}"
            ) from exc
        try:
            if process.stdout is not None:
                for raw_line in process.stdout:
                    line = raw_line.rstrip("\r\n")
                    if line:
                        output_tail.append(line)
                    for event in parser.feed(line):
                        if on_progress is not None:
                            on_progress(event)
            returncode = process.wait()
        except Exception:
            process.kill()
            raise
        if returncode != 0:
            tail = "\n".join(list(output_tail)[-10:]) or f"exit code {returncode}"
            raise DockerEngineError(f"build failed for {tag}: docker buildx: {tail}")
        for event in parser.finish():
            if on_progress is not None:
                on_progress(event)

    def prune_images(self) -> None:
        try:
            self.client.images.prune(filters={"dangling": True})
        except DockerException as exc:
            raise DockerEngineError(f"failed to prune dangling images: {exc}") from exc

    def replace_container(self, name: str, image: str) -> None:
        try:
            replace_container(self.client, name, image)
        except DockerException as exc:
            raise DockerEngineError(f"failed to replace container {name}: {exc}") from exc

    def run_container(
        self,
        name: str,
        image: str,
        network: str,
        env: dict[str, str],
        ports: dict[int, int],
        runtime: Any | None = None,
    ) -> None:
        self.remove_container(name)
        kwargs: dict[str, Any] = {
            "image": image,
            "name": name,
            "environment": env,
            "detach": True,
            "restart_policy": {"Name": "unless-stopped"},
            "labels": {"wirepod.plugin": name, "wirepod.managed": "true"},
        }
        volumes: dict[str, dict[str, str]] = {}
        if runtime is not None and getattr(runtime, "cache", False):
            volumes[f"wirepod-plugin-cache-{name}"] = {"bind": "/cache", "mode": "rw"}
        if runtime is not None and getattr(runtime, "network_mode", "bridge") == "host":
            kwargs["network_mode"] = "host"
            if getattr(runtime, "privileged", False):
                kwargs["privileged"] = True
            if getattr(runtime, "dbus", False):
                volumes["/run/dbus"] = {"bind": "/run/dbus", "mode": "ro"}
            devices = list(getattr(runtime, "devices", []) or [])
            if devices:
                kwargs["devices"] = devices
        else:
            kwargs["network"] = network
            kwargs["ports"] = {f"{container}/tcp": host for container, host in ports.items()}
        if volumes:
            kwargs["volumes"] = volumes
        try:
            self.client.containers.run(**kwargs)
        except DockerException as exc:
            raise DockerEngineError(f"failed to run container {name}: {exc}") from exc

    def stop_container(self, name: str) -> None:
        try:
            self.client.containers.get(name).stop(timeout=10)
        except NotFound:
            return
        except DockerException as exc:
            raise DockerEngineError(f"failed to stop container {name}: {exc}") from exc

    def remove_container(self, name: str) -> None:
        try:
            self.client.containers.get(name).remove(force=True)
        except NotFound:
            return
        except DockerException as exc:
            raise DockerEngineError(f"failed to remove container {name}: {exc}") from exc

    def container_info(self, name: str) -> ContainerInfo:
        try:
            container = self.client.containers.get(name)
        except NotFound:
            return ContainerInfo(exists=False, running=False)
        except DockerException as exc:
            raise DockerEngineError(f"failed to inspect container {name}: {exc}") from exc
        container.reload()
        status = str(container.status)
        return ContainerInfo(exists=True, running=status == "running", status=status)

    @staticmethod
    def _memory_usage_from_stats(stats: Any) -> int:
        if not isinstance(stats, dict):
            return 0
        memory_stats = stats.get("memory_stats")
        if not isinstance(memory_stats, dict):
            return 0
        usage = max(0, int(memory_stats.get("usage") or 0))
        detail = memory_stats.get("stats")
        if isinstance(detail, dict):
            cache = detail.get("inactive_file")
            if cache is None:
                cache = detail.get("cache")
            if isinstance(cache, int | float) and cache > 0 and usage > cache:
                usage -= int(cache)
        return max(0, usage)

    def containers_memory_usage(self, names: list[str]) -> dict[str, int]:
        unique_names = list(dict.fromkeys(name for name in names if name))
        if not unique_names:
            return {}
        now = time.monotonic()
        with self._stats_lock:
            if now - self._stats_cached_at < self._stats_ttl:
                cached = self._stats_cache
                if all(name in cached for name in unique_names):
                    return {name: cached.get(name, 0) for name in unique_names}
        usage: dict[str, int] = {}
        for name in unique_names:
            try:
                container = self.client.containers.get(name)
                stats = container.stats(stream=False, one_shot=True)
            except (NotFound, DockerException):
                usage[name] = 0
                continue
            usage[name] = self._memory_usage_from_stats(stats)
        with self._stats_lock:
            self._stats_cache = usage
            self._stats_cached_at = time.monotonic()
        return usage
