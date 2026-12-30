from __future__ import annotations

import json
import subprocess
import time
from datetime import datetime
from pathlib import Path

from app.config import Settings
from app.updater import NightlyScheduler, UpdateManager
from conftest import FakeEngine

GIT_ENV = {"GIT_TERMINAL_PROMPT": "0"}


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={**__import__("os").environ, **GIT_ENV},
    )
    return result.stdout.strip()


def init_repo(path: Path, files: dict[str, str], branch: str = "main") -> None:
    path.mkdir(parents=True, exist_ok=True)
    for relative, content in files.items():
        target = path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    git(path, "init", "-q")
    git(path, "checkout", "-q", "-b", branch)
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "user.name", "Test")
    git(path, "add", ".")
    git(path, "commit", "-q", "-m", "init")


def make_bare_remote(tmp_path: Path, name: str, files: dict[str, str]) -> Path:
    seed = tmp_path / f"{name}-seed"
    init_repo(seed, files)
    remote = tmp_path / f"{name}.git"
    git(tmp_path, "clone", "--bare", "-q", str(seed), str(remote))
    return remote


def push_change(tmp_path: Path, remote: Path, files: dict[str, str], branch: str = "main") -> None:
    clone = tmp_path / f"push-{__import__('uuid').uuid4().hex[:8]}"
    git(tmp_path, "clone", "-q", str(remote), str(clone))
    for relative, content in files.items():
        target = clone / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    git(clone, "add", ".")
    git(clone, "commit", "-q", "-m", "update")
    git(clone, "push", "-q", "origin", branch)


def push_branch_change(
    tmp_path: Path, remote: Path, branch: str, files: dict[str, str]
) -> None:
    clone = tmp_path / f"push-{__import__('uuid').uuid4().hex[:8]}"
    git(tmp_path, "clone", "-q", str(remote), str(clone))
    git(clone, "checkout", "-q", "-B", branch)
    for relative, content in files.items():
        target = clone / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    git(clone, "add", ".")
    git(clone, "commit", "-q", "-m", f"update {branch}")
    git(clone, "push", "-q", "origin", branch)


class FakePluginManager:
    def __init__(self) -> None:
        self.restarted: list[str] = []
        self.reloads = 0

    def restart_plugin(self, name: str) -> None:
        self.restarted.append(name)

    def reload(self) -> None:
        self.reloads += 1


class FakeSelfUpdater:
    def __init__(self) -> None:
        self.replaced: list[str] = []

    def replace(self, image: str) -> None:
        self.replaced.append(image)


def make_update_manager(
    tmp_path: Path,
    *,
    plugins_dir: Path | None = None,
    data_dir: Path | None = None,
    repo_dir: Path | None = None,
    library_url: str = "https://example.invalid/library.git",
) -> tuple[UpdateManager, FakeEngine, FakePluginManager, FakeSelfUpdater, Settings]:
    plugins = plugins_dir or (tmp_path / "plugins")
    data = data_dir or (tmp_path / "data")
    repo = repo_dir or (tmp_path / "core-repo")
    settings = Settings(
        plugins_dir=plugins,
        data_dir=data,
        network_name="wirepod-test",
        plugin_port=8000,
        core_url="http://core:8000",
        repo_dir=repo,
        core_branch="main",
        core_image="wirepod/vectorpod-core:test",
        core_container_name="vectorpod-core",
        chipper_image="wirepod/chipper:test",
        chipper_container_name="chipper",
        plugin_library_url=library_url,
        plugin_library_branch="main",
    )
    engine = FakeEngine()
    plugin_manager = FakePluginManager()
    self_updater = FakeSelfUpdater()
    updater = UpdateManager(
        settings,
        plugin_manager=plugin_manager,
        engine=engine,
        self_updater=self_updater,
    )
    return updater, engine, plugin_manager, self_updater, settings


def setup_core_repo(tmp_path: Path, v1: str = "v1\n") -> tuple[Path, Path]:
    remote = make_bare_remote(
        tmp_path, "core-remote", {"core/app/main.py": v1, "core/Dockerfile": "FROM scratch\n"}
    )
    repo = tmp_path / "core-repo"
    git(tmp_path, "clone", "-q", str(remote), str(repo))
    return remote, repo


def test_check_core_reports_update_and_update_rebuilds(tmp_path: Path):
    remote, repo = setup_core_repo(tmp_path)
    push_change(tmp_path, remote, {"core/app/main.py": "v2\n"})
    updater, engine, _pm, self_updater, settings = make_update_manager(
        tmp_path, repo_dir=repo
    )

    status = updater.check_core()

    assert status.status == "available"
    assert status.current != status.latest

    updated = updater.update_core()

    assert updated.status == "updated"
    assert updated.conflict is False
    assert (repo / "core" / "app" / "main.py").read_text(encoding="utf-8") == "v2\n"
    assert ("build", "chipper") in engine.calls
    assert ("build", "core") in engine.calls
    assert ("replace", "chipper", settings.chipper_image) in engine.calls
    assert engine.calls.index(("build", "chipper")) < engine.calls.index(
        ("replace", "chipper", settings.chipper_image)
    )
    assert ("prune_images",) in engine.calls
    assert engine.calls.index(("prune_images",)) > engine.calls.index(
        ("replace", "chipper", settings.chipper_image)
    )
    assert self_updater.replaced == [settings.core_image]
    assert updater.check_core().status == "up_to_date"


def test_update_core_no_changes_does_nothing(tmp_path: Path):
    _remote, repo = setup_core_repo(tmp_path)
    updater, engine, _pm, self_updater, _settings = make_update_manager(
        tmp_path, repo_dir=repo
    )

    status = updater.update_core()

    assert status.status == "up_to_date"
    assert engine.calls == []
    assert self_updater.replaced == []


def test_update_core_conflict_then_reset(tmp_path: Path):
    remote, repo = setup_core_repo(tmp_path)
    (repo / "core" / "app" / "main.py").write_text("local edit\n", encoding="utf-8")
    push_change(tmp_path, remote, {"core/app/main.py": "v2\n"})
    updater, engine, _pm, self_updater, settings = make_update_manager(
        tmp_path, repo_dir=repo
    )

    conflicts = updater.check_core()
    assert conflicts.status == "available"

    conflicted = updater.update_core()
    assert conflicted.status == "conflict"
    assert conflicted.conflict is True
    assert updater.overview().conflicts[0].target == "core"
    assert self_updater.replaced == []

    reset = updater.reset_core()
    assert reset.conflict is False
    assert reset.status == "updated"
    assert (repo / "core" / "app" / "main.py").read_text(encoding="utf-8") == "v2\n"
    assert self_updater.replaced == [settings.core_image]
    assert updater.overview().conflicts == []
    assert ("build", "chipper") in engine.calls
    assert ("build", "core") in engine.calls
    assert ("replace", "chipper", settings.chipper_image) in engine.calls


def test_update_core_does_not_replace_containers_when_chipper_build_fails(tmp_path: Path):
    remote, repo = setup_core_repo(tmp_path)
    push_change(tmp_path, remote, {"core/app/main.py": "v2\n"})
    updater, engine, _pm, self_updater, _settings = make_update_manager(
        tmp_path, repo_dir=repo
    )
    engine.failing_builds.add("chipper")

    status = updater.update_core()

    assert status.status == "error"
    assert "chipper" in status.message
    assert ("build", "core") not in engine.calls
    assert not any(call[0] == "replace" for call in engine.calls)
    assert not any(call[0] == "prune_images" for call in engine.calls)
    assert self_updater.replaced == []


def test_library_plugin_update_and_custom_single_repo_handling(tmp_path: Path):
    library_files = {
        "wirepod-demo/Dockerfile": "FROM scratch\n",
        "wirepod-demo/methods.json": '{"methods": []}',
        "wirepod-demo/README.md": "old readme\n",
        "wirepod-other/Dockerfile": "FROM scratch\n",
        "wirepod-other/methods.json": '{"methods": []}',
    }
    remote = make_bare_remote(tmp_path, "library", library_files)
    plugins_dir = tmp_path / "plugins"
    plugin_dir = plugins_dir / "wirepod-demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (plugin_dir / "methods.json").write_text('{"methods": []}', encoding="utf-8")
    (plugin_dir / "README.md").write_text("old readme\n", encoding="utf-8")
    push_change(tmp_path, remote, {"wirepod-demo/README.md": "new readme\n"})
    updater, engine, pm, _self_updater, _settings = make_update_manager(
        tmp_path,
        plugins_dir=plugins_dir,
        library_url=remote.as_uri(),
    )

    checked = updater.check_plugins()
    assert checked["wirepod-demo"].status == "available"
    assert "wirepod-other" not in checked
    assert engine.calls == []

    updated = updater.update_plugin("wirepod-demo")
    assert updated.status == "updated"
    assert (plugin_dir / "README.md").read_text(encoding="utf-8") == "new readme\n"
    assert pm.restarted == ["wirepod-demo"]
    assert pm.reloads >= 1
    assert engine.calls == [("prune_images",)]
    assert updater.check_plugins()["wirepod-demo"].status == "up_to_date"


def test_plugin_update_succeeds_when_image_prune_fails(tmp_path: Path):
    library_files = {"wirepod-demo/Dockerfile": "FROM scratch\n", "wirepod-demo/app.py": "v1"}
    remote = make_bare_remote(tmp_path, "library", library_files)
    plugins_dir = tmp_path / "plugins"
    plugin_dir = plugins_dir / "wirepod-demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (plugin_dir / "app.py").write_text("v1", encoding="utf-8")
    push_change(tmp_path, remote, {"wirepod-demo/app.py": "v2"})
    updater, engine, _pm, _self_updater, _settings = make_update_manager(
        tmp_path,
        plugins_dir=plugins_dir,
        library_url=remote.as_uri(),
    )
    engine.failing_prune = True

    updated = updater.update_plugin("wirepod-demo")

    assert updated.status == "updated"
    assert engine.calls == [("prune_images",)]


def test_library_plugin_conflict_and_reset(tmp_path: Path):
    library_files = {"wirepod-demo/Dockerfile": "FROM scratch\n", "wirepod-demo/app.py": "v1"}
    remote = make_bare_remote(tmp_path, "library", library_files)
    plugins_dir = tmp_path / "plugins"
    plugin_dir = plugins_dir / "wirepod-demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (plugin_dir / "app.py").write_text("v1", encoding="utf-8")
    updater, _engine, pm, _self_updater, _settings = make_update_manager(
        tmp_path,
        plugins_dir=plugins_dir,
        library_url=remote.as_uri(),
    )
    assert updater.check_plugins()["wirepod-demo"].status == "up_to_date"

    (plugin_dir / "app.py").write_text("local", encoding="utf-8")
    push_change(tmp_path, remote, {"wirepod-demo/app.py": "v2"})
    updater._plugin_check_at -= 11

    checked = updater.check_plugins()
    assert checked["wirepod-demo"].status == "conflict"
    assert updater.overview().conflicts[0].target == "wirepod-demo"

    reset = updater.reset_plugin("wirepod-demo")
    assert reset.conflict is False
    assert (plugin_dir / "app.py").read_text(encoding="utf-8") == "v2"
    assert pm.restarted == ["wirepod-demo"]
    assert updater.check_plugins()["wirepod-demo"].status == "up_to_date"


def test_standalone_plugin_git_update_and_conflict_reset(tmp_path: Path):
    plugin_files = {"Dockerfile": "FROM scratch\n", "methods.json": '{"methods": []}'}
    remote = make_bare_remote(tmp_path, "plugin-remote", plugin_files)
    plugins_dir = tmp_path / "plugins"
    plugin_dir = plugins_dir / "wirepod-custom"
    git(tmp_path, "clone", "-q", str(remote), str(plugin_dir))
    push_change(tmp_path, remote, {"README.md": "new\n"})
    updater, _engine, pm, _self_updater, _settings = make_update_manager(
        tmp_path, plugins_dir=plugins_dir
    )

    checked = updater.check_plugins()
    assert checked["wirepod-custom"].status == "available"

    updated = updater.update_plugin("wirepod-custom")
    assert updated.status == "updated"
    assert (plugin_dir / "README.md").read_text(encoding="utf-8") == "new\n"
    assert pm.restarted == ["wirepod-custom"]

    (plugin_dir / "Dockerfile").write_text("dirty\n", encoding="utf-8")
    push_change(tmp_path, remote, {"Dockerfile": "FROM scratch\n# v2\n"})
    assert updater.check_plugins()["wirepod-custom"].status == "available"
    conflict = updater.update_plugin("wirepod-custom")
    assert conflict.status == "conflict"
    assert conflict.conflict is True

    reset = updater.reset_plugin("wirepod-custom")
    assert reset.conflict is False
    assert (plugin_dir / "Dockerfile").read_text(encoding="utf-8") == "FROM scratch\n# v2\n"
    assert pm.restarted == ["wirepod-custom", "wirepod-custom"]
    assert updater.check_plugins()["wirepod-custom"].status == "up_to_date"


def test_plugin_update_check_is_cached_for_short_ttl(tmp_path: Path, monkeypatch):
    library_files = {"wirepod-demo/Dockerfile": "FROM scratch\n", "wirepod-demo/app.py": "v1"}
    remote = make_bare_remote(tmp_path, "library", library_files)
    plugins_dir = tmp_path / "plugins"
    plugin_dir = plugins_dir / "wirepod-demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (plugin_dir / "app.py").write_text("v1", encoding="utf-8")
    updater, *_rest = make_update_manager(
        tmp_path,
        plugins_dir=plugins_dir,
        library_url=remote.as_uri(),
    )
    calls = {"count": 0}
    original = updater._library_cache

    def counting_library_cache():
        calls["count"] += 1
        return original()

    monkeypatch.setattr(updater, "_library_cache", counting_library_cache)

    first = updater.check_plugins()
    second = updater.check_plugins()
    assert calls["count"] == 1
    assert first["wirepod-demo"].status == second["wirepod-demo"].status

    updater._plugin_check_at -= 11
    updater.check_plugins()
    assert calls["count"] == 2


def test_nightly_release_switches_core_and_library_channels(tmp_path: Path):
    core_remote = make_bare_remote(
        tmp_path,
        "core-remote",
        {"core/app/main.py": "main\n", "core/Dockerfile": "FROM scratch\n"},
    )
    push_branch_change(tmp_path, core_remote, "nightly", {"core/app/main.py": "nightly\n"})
    core_repo = tmp_path / "core-repo"
    git(tmp_path, "clone", "-q", str(core_remote), str(core_repo))

    library_remote = make_bare_remote(
        tmp_path,
        "library",
        {
            "wirepod-demo/Dockerfile": "FROM scratch\n",
            "wirepod-demo/app.py": "main",
        },
    )
    push_branch_change(
        tmp_path, library_remote, "nightly", {"wirepod-demo/app.py": "nightly"}
    )
    plugins_dir = tmp_path / "plugins"
    plugin_dir = plugins_dir / "wirepod-demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (plugin_dir / "app.py").write_text("main", encoding="utf-8")
    updater, _engine, _pm, _self_updater, _settings = make_update_manager(
        tmp_path,
        repo_dir=core_repo,
        plugins_dir=plugins_dir,
        library_url=library_remote.as_uri(),
    )
    assert updater.check_core().status == "up_to_date"
    assert updater.check_plugins()["wirepod-demo"].status == "up_to_date"

    saved = updater.update_settings(nightly_release=True)
    assert saved.nightly_release is True

    assert updater.check_core().status == "available"
    updated_core = updater.update_core()
    assert updated_core.status == "updated"
    assert git(core_repo, "rev-parse", "--abbrev-ref", "HEAD") == "nightly"
    assert (core_repo / "core" / "app" / "main.py").read_text(encoding="utf-8") == "nightly\n"

    assert updater.check_plugins()["wirepod-demo"].status == "available"
    updated_plugin = updater.update_plugin("wirepod-demo")
    assert updated_plugin.status == "updated"
    assert (plugin_dir / "app.py").read_text(encoding="utf-8") == "nightly"


def test_update_all_plugins_reports_aggregate_network_and_layers(tmp_path: Path):
    resources = {
        "runtime": {"memory_mb": 64},
        "build": {"memory_mb": 256, "network_mb": 10, "layers": 3},
    }
    library_files = {
        "wirepod-a/Dockerfile": "FROM scratch\n",
        "wirepod-a/methods.json": '{"methods": []}',
        "wirepod-a/app.py": "old-a",
        "wirepod-a/resources.json": json.dumps(resources),
        "wirepod-b/Dockerfile": "FROM scratch\n",
        "wirepod-b/methods.json": '{"methods": []}',
        "wirepod-b/app.py": "old-b",
        "wirepod-b/resources.json": json.dumps(
            {
                "runtime": {"memory_mb": 64},
                "build": {"memory_mb": 256, "network_mb": 20, "layers": 5},
            }
        ),
    }
    remote = make_bare_remote(tmp_path, "library", library_files)
    plugins_dir = tmp_path / "plugins"
    for name in ("wirepod-a", "wirepod-b"):
        plugin_dir = plugins_dir / name
        plugin_dir.mkdir(parents=True)
        (plugin_dir / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
        (plugin_dir / "methods.json").write_text('{"methods": []}', encoding="utf-8")
        (plugin_dir / "app.py").write_text(f"old-{name[-1]}", encoding="utf-8")
    push_change(
        tmp_path,
        remote,
        {"wirepod-a/app.py": "new-a", "wirepod-b/app.py": "new-b"},
    )
    updater, _engine, pm, _self_updater, _settings = make_update_manager(
        tmp_path,
        plugins_dir=plugins_dir,
        library_url=remote.as_uri(),
    )
    assert updater.update_all_status().status == "idle"

    started = updater.start_update_all()
    assert started.status in ("idle", "running", "done")
    assert started.targets == ["wirepod-a", "wirepod-b"]

    deadline = time.monotonic() + 10
    status = updater.update_all_status()
    while status.status == "running" and time.monotonic() < deadline:
        time.sleep(0.02)
        status = updater.update_all_status()

    assert status.status == "done"
    assert status.total == 2
    assert status.completed == 2
    assert status.failed == 0
    assert status.bytes_total == 30 * 1024 * 1024
    assert status.bytes_done == 30 * 1024 * 1024
    assert status.bytes_left == 0
    assert status.layers_total == 8
    assert status.layers_done == 8
    assert status.layers_left == 0
    assert sorted(pm.restarted) == ["wirepod-a", "wirepod-b"]
    assert updater.update_all_status().finished_at is not None


def test_resolve_conflicts_queues_force_resets_for_all_targets(tmp_path: Path):
    library_files = {
        "wirepod-a/Dockerfile": "FROM scratch\n",
        "wirepod-a/methods.json": '{"methods": []}',
        "wirepod-a/app.py": "base-a",
        "wirepod-b/Dockerfile": "FROM scratch\n",
        "wirepod-b/methods.json": '{"methods": []}',
        "wirepod-b/app.py": "base-b",
    }
    remote = make_bare_remote(tmp_path, "library", library_files)
    plugins_dir = tmp_path / "plugins"
    for name in ("wirepod-a", "wirepod-b"):
        plugin_dir = plugins_dir / name
        plugin_dir.mkdir(parents=True)
        (plugin_dir / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
        (plugin_dir / "methods.json").write_text('{"methods": []}', encoding="utf-8")
        (plugin_dir / "app.py").write_text(f"local-0-{name[-1]}", encoding="utf-8")
    updater, _engine, pm, _self_updater, _settings = make_update_manager(
        tmp_path,
        plugins_dir=plugins_dir,
        library_url=remote.as_uri(),
    )
    assert updater.check_plugins()["wirepod-a"].status == "available"
    for name in ("wirepod-a", "wirepod-b"):
        (plugins_dir / name / "app.py").write_text(f"local-{name[-1]}", encoding="utf-8")
    push_change(
        tmp_path,
        remote,
        {"wirepod-a/app.py": "remote-a", "wirepod-b/app.py": "remote-b"},
    )
    updater._plugin_check_at -= 11
    checked = updater.check_plugins()
    assert checked["wirepod-a"].status == "conflict"
    assert checked["wirepod-b"].status == "conflict"

    started = updater.resolve_conflicts(["wirepod-b", "wirepod-a", "unknown"])

    assert started.status in ("running", "done")
    assert started.targets == ["wirepod-a", "wirepod-b"]
    deadline = time.monotonic() + 10
    status = updater.update_all_status()
    while status.status == "running" and time.monotonic() < deadline:
        time.sleep(0.02)
        status = updater.update_all_status()

    assert status.status == "done"
    assert status.completed == 2
    assert status.failed == 0
    assert (plugins_dir / "wirepod-a" / "app.py").read_text(encoding="utf-8") == "remote-a"
    assert (plugins_dir / "wirepod-b" / "app.py").read_text(encoding="utf-8") == "remote-b"
    assert sorted(pm.restarted) == ["wirepod-a", "wirepod-b"]
    assert updater.overview().conflicts == []


def test_resolve_conflicts_can_reset_core_async(tmp_path: Path):
    remote, repo = setup_core_repo(tmp_path)
    (repo / "core" / "app" / "main.py").write_text("local edit\n", encoding="utf-8")
    push_change(tmp_path, remote, {"core/app/main.py": "v2\n"})
    updater, _engine, _pm, self_updater, settings = make_update_manager(
        tmp_path, repo_dir=repo
    )
    assert updater.check_core().status == "available"
    assert updater.update_core().status == "conflict"

    started = updater.resolve_conflicts(["core"])
    assert started.status in ("running", "done")
    deadline = time.monotonic() + 10
    status = updater.update_all_status()
    while status.status == "running" and time.monotonic() < deadline:
        time.sleep(0.02)
        status = updater.update_all_status()

    assert status.status == "done"
    assert status.completed == 1
    assert (repo / "core" / "app" / "main.py").read_text(encoding="utf-8") == "v2\n"
    assert self_updater.replaced == [settings.core_image]
    assert updater.overview().conflicts == []


def test_update_settings_persist(tmp_path: Path):
    updater, *_rest = make_update_manager(tmp_path)
    assert updater.overview().settings.core_auto_update is True
    assert updater.overview().settings.plugins_auto_update is True
    assert updater.overview().settings.nightly_release is False

    saved = updater.update_settings(
        core_auto_update=False, plugins_auto_update=False, nightly_release=True
    )
    assert saved.core_auto_update is False
    assert saved.plugins_auto_update is False
    assert saved.nightly_release is True

    reloaded, *_other = make_update_manager(tmp_path)
    assert reloaded.overview().settings.core_auto_update is False
    assert reloaded.overview().settings.plugins_auto_update is False
    assert reloaded.overview().settings.nightly_release is True


class FixedRandom:
    def __init__(self, value: float) -> None:
        self.value = value

    def random(self) -> float:
        return self.value


def test_nightly_scheduler_next_run_is_in_three_to_four_window():
    early = datetime(2026, 1, 1, 2, 0, 0)
    run = NightlyScheduler.next_run(early, FixedRandom(0.5))
    assert run.date() == early.date()
    assert run.hour == 3
    assert 0 <= run.minute < 60

    late = datetime(2026, 1, 1, 5, 0, 0)
    run_late = NightlyScheduler.next_run(late, FixedRandom(0.5))
    assert run_late.date().day == 2
    assert 3 <= run_late.hour < 4

    edge_min = NightlyScheduler.next_run(early, FixedRandom(0.0))
    edge_max = NightlyScheduler.next_run(early, FixedRandom(0.999999))
    assert edge_min.hour == 3 and edge_min.minute == 0
    assert edge_max.hour == 3 and edge_max.minute == 59
