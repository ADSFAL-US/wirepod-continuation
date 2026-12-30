from __future__ import annotations

import logging
import queue
import threading
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from .build_progress import BuildProgressSnapshot, BuildProgressTracker
from .config import Settings
from .docker_engine import ContainerEngine
from .manifests import ManifestError, PluginManifest, load_plugin_manifest
from .system_metrics import SystemMonitor

logger = logging.getLogger(__name__)

BOOTSTRAP_PRIORITY = ("wirepod-wui", "wirepod-mdns")
BUILD_MEMORY_RESERVE_BYTES = 500 * 1024 * 1024


class PluginStatus(StrEnum):
    DISCOVERED = "discovered"
    BUILDING = "building"
    STARTING = "starting"
    RUNNING = "running"
    STOPPED = "stopped"
    ERROR = "error"


@dataclass
class PluginState:
    status: PluginStatus = PluginStatus.DISCOVERED
    detail: str = ""


class PluginError(Exception):
    pass


class PluginNotFound(PluginError):
    pass


class DependencyError(PluginError):
    pass


class PinnedPluginError(PluginError):
    pass


@dataclass(frozen=True)
class DependencyReport:
    required: list[str]
    recommends: list[str]
    missing_required: list[str]
    missing_recommends: list[str]


class PluginManager:
    def __init__(
        self,
        settings: Settings,
        engine: ContainerEngine,
        *,
        monitor: Any | None = None,
    ) -> None:
        self.settings = settings
        self.engine = engine
        self._monitor = monitor or SystemMonitor(
            disk_path=settings.data_dir,
            host_root=settings.host_root,
        )
        self._lock = threading.RLock()
        self._lifecycle_locks: dict[str, threading.RLock] = {}
        self._manifests: dict[str, PluginManifest] = {}
        self._states: dict[str, PluginState] = {}
        self._build_progress: dict[str, BuildProgressTracker] = {}
        self._last_build_progress: dict[str, BuildProgressSnapshot] = {}
        self._build_condition = threading.Condition()
        self._active_build_slots: dict[str, int] = {}
        self._waiting_builds: set[str] = set()
        self._network_error: str | None = None
        self._bootstrap_thread: threading.Thread | None = None
        self._bootstrap_done = threading.Event()
        self._bootstrap_done.set()

    def discover(self) -> None:
        with self._lock:
            manifests: dict[str, PluginManifest] = {}
            states: dict[str, PluginState] = {}
            plugins_dir: Path = self.settings.plugins_dir
            plugins_dir.mkdir(parents=True, exist_ok=True)
            for entry in sorted(plugins_dir.iterdir()):
                if not entry.is_dir() or entry.name.startswith("."):
                    continue
                if not any(entry.iterdir()):
                    logger.warning("skipping empty plugin directory %s", entry.name)
                    continue
                try:
                    manifest = load_plugin_manifest(entry)
                except ManifestError as exc:
                    states[entry.name] = PluginState(PluginStatus.ERROR, f"invalid manifest: {exc}")
                    continue
                manifests[entry.name] = manifest
                states[entry.name] = self._states.get(entry.name, PluginState())
            self._manifests = manifests
            self._states = states

    def reload(self) -> None:
        self.discover()

    def reload_plugin(self, name: str) -> None:
        directory = self.settings.plugins_dir / name
        with self._lock:
            if not directory.is_dir():
                self._manifests.pop(name, None)
                self._states[name] = PluginState(PluginStatus.ERROR, "plugin directory removed")
                return
            try:
                manifest = load_plugin_manifest(directory)
            except ManifestError as exc:
                self._manifests.pop(name, None)
                self._states[name] = PluginState(PluginStatus.ERROR, f"invalid manifest: {exc}")
                return
            self._manifests[name] = manifest
            self._states.setdefault(name, PluginState())

    def plugin_names(self) -> list[str]:
        with self._lock:
            return sorted(set(self._manifests) | set(self._states))

    def get_manifest(self, name: str) -> PluginManifest:
        with self._lock:
            manifest = self._manifests.get(name)
            if manifest is None:
                if name in self._states:
                    raise PluginError(self._states[name].detail or "invalid plugin manifest")
                raise PluginNotFound(f"plugin '{name}' not found")
            return manifest

    def get_manifest_or_none(self, name: str) -> PluginManifest | None:
        with self._lock:
            return self._manifests.get(name)

    def state(self, name: str) -> PluginState:
        with self._lock:
            state = self._states.get(name)
            if state is None:
                raise PluginNotFound(f"plugin '{name}' not found")
            return PluginState(state.status, state.detail)

    def has_plugin(self, name: str) -> bool:
        with self._lock:
            return name in self._manifests or name in self._states

    def dependency_report(self, name: str) -> DependencyReport:
        with self._lock:
            manifest = self._manifests.get(name)
            if manifest is None:
                return DependencyReport([], [], [], [])
            return DependencyReport(
                required=list(manifest.dependencies),
                recommends=list(manifest.recommends),
                missing_required=[
                    dep for dep in manifest.dependencies if dep not in self._manifests
                ],
                missing_recommends=[
                    dep for dep in manifest.recommends if dep not in self._manifests
                ],
            )

    def prepare(self) -> None:
        """Fast synchronous preparation: docker network and manifest discovery."""
        try:
            self.engine.ensure_network()
            self._network_error = None
        except Exception as exc:
            logger.error("cannot prepare docker network: %s", exc)
            self._network_error = str(exc)
        self.discover()

    def bootstrap(self) -> None:
        """Synchronous full bootstrap: prepare and start all plugins."""
        self.prepare()
        self._start_all()

    def start_background(self) -> None:
        """Discover plugins and build/start them in a background thread."""
        self.prepare()
        self._bootstrap_done.clear()
        self._bootstrap_thread = threading.Thread(
            target=self._bootstrap_worker,
            name="wirepod-plugin-bootstrap",
            daemon=True,
        )
        self._bootstrap_thread.start()

    def wait_bootstrap(self, timeout: float | None = None) -> bool:
        return self._bootstrap_done.wait(timeout)

    def _bootstrap_worker(self) -> None:
        try:
            self._start_all()
        finally:
            self._bootstrap_done.set()

    def _start_all(self) -> None:
        order = self._topological_order()
        logger.info("starting plugins in priority order: %s", ", ".join(order) or "none")
        pending = list(order)
        active: set[str] = set()
        completions: queue.Queue[str] = queue.Queue()

        def launch(name: str) -> None:
            active.add(name)

            def worker() -> None:
                try:
                    self._start(name, rebuild=False, visiting=set())
                except Exception as exc:
                    logger.error("failed to start plugin %s: %s", name, exc)
                finally:
                    completions.put(name)

            thread = threading.Thread(
                target=worker,
                name=f"wirepod-plugin-build-{name}",
                daemon=True,
            )
            thread.start()

        while pending or active:
            launched = False
            index = 0
            while index < len(pending):
                name = pending[index]
                manifest = self._manifests.get(name)
                dependencies = manifest.dependencies if manifest is not None else []
                waiting_for_dependency = any(
                    dep in active or dep in pending
                    for dep in dependencies
                    if dep in self._manifests
                )
                if waiting_for_dependency:
                    index += 1
                    continue
                _memory_bytes, known = self._build_memory_plan(manifest)
                if not known and active:
                    index += 1
                    continue
                pending.pop(index)
                launch(name)
                launched = True
                if not known:
                    # Unknown resource estimates are built sequentially to keep
                    # deterministic order and avoid guessing memory usage.
                    break
            if not active and pending:
                # Only unresolved dependency cycles reach this branch; launch one
                # plugin so the regular cycle detection marks it as errored.
                fallback = pending.pop(0)
                launch(fallback)
                launched = True
            if active and not launched:
                try:
                    finished = completions.get(timeout=0.1)
                except queue.Empty:
                    continue
                active.discard(finished)
            while not completions.empty():
                try:
                    finished = completions.get_nowait()
                except queue.Empty:
                    break
                active.discard(finished)
        logger.info("plugin bootstrap finished")

    def _lifecycle_lock_for(self, name: str) -> threading.RLock:
        with self._lock:
            lock = self._lifecycle_locks.get(name)
            if lock is None:
                lock = threading.RLock()
                self._lifecycle_locks[name] = lock
            return lock

    def _available_memory_bytes(self) -> int:
        checker = getattr(self._monitor, "available_memory_bytes", None)
        if not callable(checker):
            return 0
        try:
            return max(0, int(checker()))
        except Exception:
            # The metrics provider must never break plugin startup.
            return 0

    @staticmethod
    def _build_memory_plan(manifest: PluginManifest | None) -> tuple[int, bool]:
        resources = manifest.resources if manifest is not None else None
        if resources is None or resources.build.memory_mb <= 0:
            return 0, False
        return resources.build_memory_bytes(), True

    @staticmethod
    def _fits_memory_budget(available: int, reserved: int, needed: int) -> bool:
        return available - reserved - needed >= BUILD_MEMORY_RESERVE_BYTES

    def build_progress(self, name: str) -> BuildProgressSnapshot | None:
        with self._lock:
            tracker = self._build_progress.get(name)
            if tracker is not None:
                return tracker.snapshot()
            return self._last_build_progress.get(name)

    def active_builds(self) -> list[BuildProgressSnapshot]:
        with self._lock:
            trackers = list(self._build_progress.values())
        return [tracker.snapshot() for tracker in trackers]

    def reserved_build_memory_bytes(self) -> int:
        with self._build_condition:
            return sum(self._active_build_slots.values())

    def active_build_count(self) -> int:
        with self._build_condition:
            return len(self._active_build_slots)

    def queued_build_count(self) -> int:
        with self._build_condition:
            return len(self._waiting_builds)

    def _acquire_build_slot(self, name: str, memory_bytes: int, known: bool) -> None:
        with self._build_condition:
            self._waiting_builds.add(name)
            try:
                while self._active_build_slots:
                    if not known:
                        self._build_condition.wait(timeout=0.2)
                        continue
                    available = self._available_memory_bytes()
                    if available <= 0:
                        self._build_condition.wait(timeout=0.2)
                        continue
                    reserved = sum(self._active_build_slots.values())
                    if self._fits_memory_budget(available, reserved, memory_bytes):
                        break
                    self._build_condition.wait(timeout=0.2)
                self._active_build_slots[name] = memory_bytes if known else 0
            finally:
                self._waiting_builds.discard(name)
            self._build_condition.notify_all()

    def _release_build_slot(self, name: str) -> None:
        with self._build_condition:
            self._active_build_slots.pop(name, None)
            self._build_condition.notify_all()

    def start_plugin(self, name: str, *, rebuild: bool = False) -> None:
        with self._lifecycle_lock_for(name):
            try:
                self._start(name, rebuild=rebuild, visiting=set())
            except PluginError as exc:
                with self._lock:
                    state = self._states.get(name)
                if state is not None and state.status != PluginStatus.ERROR:
                    self._set_state_locked(name, PluginStatus.ERROR, str(exc))
                raise

    def stop_plugin(self, name: str) -> None:
        with self._lifecycle_lock_for(name):
            manifest = self.get_manifest(name)
            if manifest.methods.pinned:
                raise PinnedPluginError(
                    f"plugin '{name}' is pinned and cannot be stopped; use restart instead"
                )
            try:
                self.engine.stop_container(name)
            except Exception as exc:
                self._set_state_locked(name, PluginStatus.ERROR, f"stop failed: {exc}")
                raise PluginError(f"failed to stop {name}: {exc}") from exc
            self._set_state_locked(name, PluginStatus.STOPPED)

    def restart_plugin(self, name: str) -> None:
        with self._lifecycle_lock_for(name):
            self.get_manifest(name)
            try:
                self.engine.stop_container(name)
            except Exception as exc:
                self._set_state_locked(name, PluginStatus.ERROR, f"stop failed: {exc}")
                raise PluginError(f"failed to stop {name}: {exc}") from exc
            try:
                self._start(name, rebuild=True, visiting=set())
            except PluginError as exc:
                with self._lock:
                    state = self._states.get(name)
                if state is not None and state.status != PluginStatus.ERROR:
                    self._set_state_locked(name, PluginStatus.ERROR, str(exc))
                raise

    def _start(self, name: str, *, rebuild: bool, visiting: set[str]) -> None:
        with self._lock:
            manifest = self._require_manifest_locked(name)
            missing = [dep for dep in manifest.dependencies if dep not in self._manifests]
            if name in visiting:
                raise DependencyError(f"dependency cycle detected involving '{name}'")
            if missing:
                detail = f"missing required plugins: {', '.join(missing)}"
                self._set_state_locked(name, PluginStatus.ERROR, detail)
                raise DependencyError(f"{name}: {detail}")

        visiting.add(name)
        try:
            for dependency in manifest.dependencies:
                self._start(dependency, rebuild=False, visiting=visiting)
        finally:
            visiting.discard(name)

        if not rebuild:
            info = self.engine.container_info(name)
            if info.exists and info.running:
                logger.info("plugin %s is already running", name)
                self._set_state_locked(name, PluginStatus.RUNNING)
                return

        tag = self._image_tag(name)
        self._set_state_locked(name, PluginStatus.BUILDING)
        logger.info("building image for plugin %s", name)
        try:
            self._build_image(manifest, tag)
            self._set_state_locked(name, PluginStatus.STARTING)
            logger.info("starting plugin %s", name)
            ports = {port.container: port.host for port in manifest.methods.ports}
            runtime = manifest.methods.runtime
            core_url = (
                self.settings.host_core_url
                if runtime.network_mode == "host"
                else self.settings.core_url
            )
            env = {
                "WIREPOD_CORE_URL": core_url,
                "WIREPOD_PLUGIN_NAME": name,
                "WIREPOD_NETWORK": self.settings.network_name,
            }
            self.engine.run_container(
                name, tag, self.settings.network_name, env, ports, runtime=runtime
            )
        except Exception as exc:
            self._set_state_locked(name, PluginStatus.ERROR, str(exc))
            raise PluginError(f"failed to start {name}: {exc}") from exc
        self._set_state_locked(name, PluginStatus.RUNNING)
        logger.info("plugin %s is running", name)

    def _build_image(self, manifest: PluginManifest, tag: str) -> None:
        resources = manifest.resources
        bytes_total = resources.download_bytes() if resources is not None else 0
        layers_total = resources.build.layers if resources is not None else 0
        memory_bytes, known = self._build_memory_plan(manifest)
        self._acquire_build_slot(
            manifest.name,
            memory_bytes if known else 0,
            known,
        )
        tracker = BuildProgressTracker(
            manifest.name,
            bytes_total=bytes_total,
            layers_total=layers_total,
        )
        with self._lock:
            self._build_progress[manifest.name] = tracker
        succeeded = False
        try:
            progress_builder = getattr(self.engine, "build_image_with_progress", None)
            if callable(progress_builder):
                progress_builder(manifest.directory, tag, tracker.apply)
            else:
                self.engine.build_image(manifest.directory, tag)
            tracker.mark_complete()
            succeeded = True
        finally:
            if not succeeded:
                tracker.mark_failed()
            snapshot = tracker.snapshot()
            with self._lock:
                self._build_progress.pop(manifest.name, None)
                self._last_build_progress[manifest.name] = snapshot
            self._release_build_slot(manifest.name)

    def _require_manifest_locked(self, name: str) -> PluginManifest:
        manifest = self._manifests.get(name)
        if manifest is None:
            if name in self._states:
                raise PluginError(self._states[name].detail or "invalid plugin manifest")
            raise PluginNotFound(f"plugin '{name}' not found")
        return manifest

    def _topological_order(self) -> list[str]:
        order: list[str] = []
        visited: set[str] = set()
        visiting: set[str] = set()

        def visit(name: str) -> None:
            if name in visited or name in visiting:
                return
            visiting.add(name)
            manifest = self._manifests.get(name)
            if manifest is not None:
                for dependency in manifest.dependencies:
                    if dependency in self._manifests:
                        visit(dependency)
            visiting.discard(name)
            visited.add(name)
            order.append(name)

        for plugin in sorted(self._manifests, key=self._priority_key):
            visit(plugin)
        return order

    @staticmethod
    def _priority_key(name: str) -> tuple[int, str]:
        if name in BOOTSTRAP_PRIORITY:
            return (BOOTSTRAP_PRIORITY.index(name), "")
        return (len(BOOTSTRAP_PRIORITY), name)

    def _set_state_locked(
        self, name: str, status: PluginStatus, detail: str = ""
    ) -> None:
        with self._lock:
            self._states[name] = PluginState(status, detail)

    @staticmethod
    def _image_tag(name: str) -> str:
        return f"wirepod-plugin-{name}:latest"
