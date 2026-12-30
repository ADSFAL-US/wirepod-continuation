from __future__ import annotations

import json
import threading

import pytest
from app.build_progress import BuildLogEvent
from app.plugins import (
    DependencyError,
    PinnedPluginError,
    PluginError,
    PluginManager,
    PluginStatus,
)
from conftest import FakeEngine, write_plugin


def make_manager(settings, engine):
    manager = PluginManager(settings, engine)
    return manager


def test_discover_loads_valid_and_flags_invalid(settings, engine):
    write_plugin(settings.plugins_dir, "alpha")
    broken = settings.plugins_dir / "broken"
    broken.mkdir(parents=True)
    (broken / "methods.json").write_text("{}", encoding="utf-8")
    manager = make_manager(settings, engine)

    manager.discover()

    assert manager.plugin_names() == ["alpha", "broken"]
    assert manager.state("alpha").status == PluginStatus.DISCOVERED
    assert manager.state("broken").status == PluginStatus.ERROR
    assert "Dockerfile" in manager.state("broken").detail


def test_discover_ignores_empty_directories(settings, engine):
    (settings.plugins_dir / "empty").mkdir(parents=True)
    write_plugin(settings.plugins_dir, "alpha")
    manager = make_manager(settings, engine)

    manager.discover()

    assert manager.plugin_names() == ["alpha"]


def test_start_builds_and_runs_container(settings, engine):
    write_plugin(
        settings.plugins_dir,
        "wirepod-wui",
        methods=[{"id": "health", "http_method": "GET", "path": "/health"}],
        ports=[{"container": 443, "host": 443}],
    )
    manager = make_manager(settings, engine)
    manager.discover()

    manager.start_plugin("wirepod-wui")

    assert manager.state("wirepod-wui").status == PluginStatus.RUNNING
    assert ("build", "wirepod-wui") in engine.calls
    run_call = next(call for call in engine.calls if call[0] == "run")
    assert run_call[1] == "wirepod-wui"
    assert run_call[2] == "wirepod-plugin-wirepod-wui:latest"
    assert run_call[3] == "wirepod-test"
    assert run_call[5] == {443: 443}
    assert run_call[4]["WIREPOD_CORE_URL"] == "http://core:8000"


def test_start_skips_already_running_container(settings, engine):
    write_plugin(settings.plugins_dir, "alpha")
    manager = make_manager(settings, engine)
    manager.discover()
    manager.start_plugin("alpha")
    engine.calls.clear()

    manager.start_plugin("alpha")

    assert engine.calls == []
    assert manager.state("alpha").status == PluginStatus.RUNNING


def test_start_with_rebuild_rebuilds_even_if_running(settings, engine):
    write_plugin(settings.plugins_dir, "alpha")
    manager = make_manager(settings, engine)
    manager.discover()
    manager.start_plugin("alpha")
    engine.calls.clear()

    manager.start_plugin("alpha", rebuild=True)

    assert ("build", "alpha") in engine.calls
    assert any(call[0] == "run" for call in engine.calls)


def test_dependencies_start_before_dependant(settings, engine):
    write_plugin(settings.plugins_dir, "base")
    write_plugin(settings.plugins_dir, "app", dependencies=["base"])
    manager = make_manager(settings, engine)
    manager.discover()

    manager.start_plugin("app")

    runs = [call[1] for call in engine.calls if call[0] == "run"]
    assert runs == ["base", "app"]
    assert manager.state("base").status == PluginStatus.RUNNING
    assert manager.state("app").status == PluginStatus.RUNNING


def test_missing_required_dependency_blocks_start(settings, engine):
    write_plugin(settings.plugins_dir, "app", dependencies=["missing"])
    manager = make_manager(settings, engine)
    manager.discover()

    with pytest.raises(DependencyError, match="missing"):
        manager.start_plugin("app")

    state = manager.state("app")
    assert state.status == PluginStatus.ERROR
    assert "missing required plugins: missing" in state.detail
    assert not any(call[0] == "run" for call in engine.calls)


def test_dependency_cycle_is_detected(settings, engine):
    write_plugin(settings.plugins_dir, "a", dependencies=["b"])
    write_plugin(settings.plugins_dir, "b", dependencies=["a"])
    manager = make_manager(settings, engine)
    manager.discover()

    with pytest.raises(DependencyError, match="cycle"):
        manager.start_plugin("a")

    assert manager.state("a").status == PluginStatus.ERROR
    assert not any(call[0] == "run" for call in engine.calls)


def test_failed_dependency_start_marks_dependant_error(settings, engine_factory):
    engine = engine_factory(failing_builds=("base",))
    write_plugin(settings.plugins_dir, "base")
    write_plugin(settings.plugins_dir, "app", dependencies=["base"])
    manager = make_manager(settings, engine)
    manager.discover()

    with pytest.raises(PluginError):
        manager.start_plugin("app")

    assert manager.state("base").status == PluginStatus.ERROR
    assert manager.state("app").status == PluginStatus.ERROR
    assert not any(call[0] == "run" for call in engine.calls)


def test_failed_build_marks_error(settings, engine_factory):
    engine = engine_factory(failing_builds=("alpha",))
    write_plugin(settings.plugins_dir, "alpha")
    manager = make_manager(settings, engine)
    manager.discover()

    with pytest.raises(PluginError, match="failed to start"):
        manager.start_plugin("alpha")

    state = manager.state("alpha")
    assert state.status == PluginStatus.ERROR
    assert "build boom" in state.detail


def test_stop_and_restart(settings, engine):
    write_plugin(settings.plugins_dir, "alpha")
    manager = make_manager(settings, engine)
    manager.discover()
    manager.start_plugin("alpha")

    manager.stop_plugin("alpha")
    assert manager.state("alpha").status == PluginStatus.STOPPED
    assert engine.containers["alpha"] == "exited"

    engine.calls.clear()
    manager.restart_plugin("alpha")
    assert manager.state("alpha").status == PluginStatus.RUNNING
    assert ("build", "alpha") in engine.calls


def test_dependency_report_lists_missing(settings, engine):
    write_plugin(settings.plugins_dir, "alpha")
    write_plugin(
        settings.plugins_dir,
        "app",
        dependencies=["alpha", "ghost"],
        recommends=["nice", "alpha"],
    )
    manager = make_manager(settings, engine)
    manager.discover()

    report = manager.dependency_report("app")

    assert report.required == ["alpha", "ghost"]
    assert report.missing_required == ["ghost"]
    assert report.missing_recommends == ["nice"]


def test_bootstrap_starts_all_in_dependency_order(settings, engine):
    write_plugin(settings.plugins_dir, "base")
    write_plugin(settings.plugins_dir, "app", dependencies=["base"])
    write_plugin(settings.plugins_dir, "broken", dependencies=["ghost"])
    manager = make_manager(settings, engine)

    manager.bootstrap()

    runs = [call[1] for call in engine.calls if call[0] == "run"]
    assert runs == ["base", "app"]
    assert manager.state("app").status == PluginStatus.RUNNING
    assert manager.state("broken").status == PluginStatus.ERROR


def test_pinned_plugin_cannot_be_stopped_but_can_restart(settings, engine):
    directory = write_plugin(settings.plugins_dir, "pinned")
    methods_file = directory / "methods.json"
    methods_file.write_text(json.dumps({"methods": [], "pinned": True}), encoding="utf-8")
    manager = make_manager(settings, engine)
    manager.discover()
    manager.start_plugin("pinned")

    with pytest.raises(PinnedPluginError, match="pinned"):
        manager.stop_plugin("pinned")

    assert engine.containers["pinned"] == "running"
    manager.restart_plugin("pinned")
    assert manager.state("pinned").status == PluginStatus.RUNNING


def test_host_network_plugin_gets_host_core_url(settings, engine):
    directory = write_plugin(settings.plugins_dir, "mdns")
    methods = json.loads((directory / "methods.json").read_text(encoding="utf-8"))
    methods["runtime"] = {"network_mode": "host", "dbus": True}
    (directory / "methods.json").write_text(json.dumps(methods), encoding="utf-8")
    manager = make_manager(settings, engine)
    manager.discover()

    manager.start_plugin("mdns")

    run_call = next(call for call in engine.calls if call[0] == "run")
    assert run_call[4]["WIREPOD_CORE_URL"] == "http://127.0.0.1:8000"
    assert run_call[6].network_mode == "host"


def test_unknown_plugin_raises(settings, engine):
    manager = make_manager(settings, engine)
    manager.discover()

    with pytest.raises(PluginError, match="not found"):
        manager.start_plugin("ghost")


def test_bootstrap_prioritizes_wui_and_mdns(settings, engine):
    for name in ("alpha", "wirepod-agent-server", "wirepod-mdns", "wirepod-wui", "zeta"):
        write_plugin(settings.plugins_dir, name)
    manager = make_manager(settings, engine)

    manager.bootstrap()

    runs = [call[1] for call in engine.calls if call[0] == "run"]
    assert runs[:2] == ["wirepod-wui", "wirepod-mdns"]
    assert runs[2:] == ["alpha", "wirepod-agent-server", "zeta"]


class FixedMonitor:
    def __init__(self, available_mb: int) -> None:
        self.available_bytes = available_mb * 1024 * 1024

    def available_memory_bytes(self) -> int:
        return self.available_bytes


class GatedEngine(FakeEngine):
    def __init__(self) -> None:
        super().__init__()
        self.build_started = threading.Event()
        self.release_build = threading.Event()

    def build_image(self, context_dir, tag):
        self.build_started.set()
        assert self.release_build.wait(5)
        super().build_image(context_dir, tag)


def test_start_background_exposes_state_while_building(settings):
    engine = GatedEngine()
    write_plugin(settings.plugins_dir, "alpha")
    manager = make_manager(settings, engine)

    manager.start_background()

    assert engine.build_started.wait(2)
    assert manager.plugin_names() == ["alpha"]
    assert manager.state("alpha").status == PluginStatus.BUILDING
    engine.release_build.set()
    assert manager.wait_bootstrap(2)
    assert manager.state("alpha").status == PluginStatus.RUNNING


class MemoryAwareEngine(FakeEngine):
    def __init__(self) -> None:
        super().__init__()
        self.lock = threading.Lock()
        self.started: list[str] = []
        self.release: dict[str, threading.Event] = {}
        self.active = 0
        self.max_active = 0

    def event_for(self, name: str) -> threading.Event:
        return self.release.setdefault(name, threading.Event())

    def build_image(self, context_dir, tag):
        name = context_dir.name
        event = self.event_for(name)
        with self.lock:
            self.started.append(name)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        assert event.wait(5), f"build {name} was not released"
        try:
            super().build_image(context_dir, tag)
        finally:
            with self.lock:
                self.active -= 1


def _resources(build_mb: int, network_mb: int = 0, layers: int = 1) -> dict:
    return {
        "runtime": {"memory_mb": 64},
        "build": {
            "memory_mb": build_mb,
            "network_mb": network_mb,
            "layers": layers,
        },
    }


def test_parallel_build_respects_memory_budget_and_reserve(settings):
    for name, build_mb in (("alpha", 600), ("beta", 600), ("gamma", 300)):
        write_plugin(
            settings.plugins_dir,
            name,
            resources=_resources(build_mb),
        )
    engine = MemoryAwareEngine()
    # 1500 MB available - 500 MB reserve = 1000 MB usable for parallel builds.
    monitor = FixedMonitor(available_mb=1500)
    manager = PluginManager(settings, engine, monitor=monitor)

    manager.start_background()

    def wait_started(*names: str) -> None:
        deadline = threading.Event()
        for _ in range(50):
            with engine.lock:
                if all(name in engine.started for name in names):
                    return
            deadline.wait(0.05)
        raise AssertionError(f"expected builds to start: {names}, got {engine.started}")

    wait_started("alpha", "gamma")
    with engine.lock:
        assert "beta" not in engine.started
        assert engine.active == 2
    engine.event_for("alpha").set()
    wait_started("alpha", "beta", "gamma")
    engine.event_for("beta").set()
    engine.event_for("gamma").set()
    assert manager.wait_bootstrap(5)
    assert manager.state("alpha").status == PluginStatus.RUNNING
    assert manager.state("beta").status == PluginStatus.RUNNING
    assert manager.state("gamma").status == PluginStatus.RUNNING
    assert engine.max_active == 2


def test_single_build_over_budget_still_starts_to_avoid_deadlock(settings):
    write_plugin(settings.plugins_dir, "huge", resources=_resources(2000))
    engine = MemoryAwareEngine()
    engine.event_for("huge").set()
    manager = PluginManager(settings, engine, monitor=FixedMonitor(available_mb=600))

    manager.bootstrap()

    assert manager.state("huge").status == PluginStatus.RUNNING


class ProgressEngine(FakeEngine):
    def __init__(self) -> None:
        super().__init__()
        self.progress_started = threading.Event()
        self.release = threading.Event()

    def build_image_with_progress(self, context_dir, tag, on_progress=None):
        self.calls.append(("build", context_dir.name))
        if on_progress is not None:
            if context_dir.name == "slow":
                on_progress(BuildLogEvent(bytes_delta=1024 * 1024, layer_done=True))
                self.progress_started.set()
                assert self.release.wait(5)
            on_progress(BuildLogEvent(bytes_delta=2 * 1024 * 1024, layer_done=True))


def test_build_progress_tracks_bytes_and_layers(settings):
    write_plugin(
        settings.plugins_dir,
        "slow",
        resources=_resources(build_mb=256, network_mb=3, layers=2),
    )
    engine = ProgressEngine()
    manager = PluginManager(settings, engine, monitor=FixedMonitor(available_mb=10_000))
    manager.discover()
    results: list[Exception] = []

    def run() -> None:
        try:
            manager.start_plugin("slow")
        except Exception as exc:  # pragma: no cover - assertion helper
            results.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    assert engine.progress_started.wait(2)
    active = manager.build_progress("slow")
    assert active is not None
    assert active.active is True
    assert active.bytes_total == 3 * 1024 * 1024
    assert active.bytes_done == 1024 * 1024
    assert active.bytes_left == 2 * 1024 * 1024
    assert active.layers_total == 2
    assert active.layers_done == 1
    assert active.layers_left == 1
    assert manager.reserved_build_memory_bytes() == 256 * 1024 * 1024
    engine.release.set()
    thread.join(5)
    assert not results
    finished = manager.build_progress("slow")
    assert finished is not None
    assert finished.active is False
    assert finished.bytes_left == 0
    assert finished.layers_left == 0
    assert manager.reserved_build_memory_bytes() == 0
