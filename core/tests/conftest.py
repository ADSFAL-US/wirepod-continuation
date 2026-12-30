from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from app.config import Settings
from app.docker_engine import ContainerInfo
from fastapi.testclient import TestClient


def write_plugin(
    plugins_dir: Path,
    name: str,
    *,
    methods: list[dict[str, Any]] | None = None,
    ports: list[dict[str, int]] | None = None,
    dependencies: list[str] | None = None,
    recommends: list[str] | None = None,
    options: list[dict[str, Any]] | None = None,
    resources: dict[str, Any] | None = None,
    dockerfile: bool = True,
) -> Path:
    directory = plugins_dir / name
    directory.mkdir(parents=True, exist_ok=True)
    if dockerfile:
        (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    payload: dict[str, Any] = {"methods": methods or []}
    if ports is not None:
        payload["ports"] = ports
    (directory / "methods.json").write_text(json.dumps(payload), encoding="utf-8")
    if dependencies is not None:
        (directory / "dependencies.json").write_text(json.dumps(dependencies), encoding="utf-8")
    if recommends is not None:
        (directory / "recommends.json").write_text(json.dumps(recommends), encoding="utf-8")
    if options is not None:
        (directory / "options.json").write_text(json.dumps({"options": options}), encoding="utf-8")
    if resources is not None:
        (directory / "resources.json").write_text(json.dumps(resources), encoding="utf-8")
    return directory


class FakeEngine:
    def __init__(
        self,
        failing_builds: tuple[str, ...] = (),
        failing_runs: tuple[str, ...] = (),
    ) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.containers: dict[str, str] = {}
        self.failing_builds = set(failing_builds)
        self.failing_runs = set(failing_runs)
        self.failing_prune = False

    def ensure_network(self) -> None:
        self.calls.append(("ensure_network",))

    def prune_images(self) -> None:
        self.calls.append(("prune_images",))
        if self.failing_prune:
            raise RuntimeError("prune boom")

    def build_image(self, context_dir: Path, tag: str) -> None:
        plugin = context_dir.name
        self.calls.append(("build", plugin))
        if plugin in self.failing_builds:
            raise RuntimeError(f"build boom for {plugin}")

    def run_container(
        self,
        name: str,
        image: str,
        network: str,
        env: dict[str, str],
        ports: dict[int, int],
        runtime: Any | None = None,
    ) -> None:
        self.calls.append(("run", name, image, network, env, ports, runtime))
        if name in self.failing_runs:
            raise RuntimeError(f"run boom for {name}")
        self.containers[name] = "running"

    def replace_container(self, name: str, image: str) -> None:
        self.calls.append(("replace", name, image))

    def stop_container(self, name: str) -> None:
        self.calls.append(("stop", name))
        if name in self.containers:
            self.containers[name] = "exited"

    def remove_container(self, name: str) -> None:
        self.calls.append(("remove", name))
        self.containers.pop(name, None)

    def container_info(self, name: str) -> ContainerInfo:
        status = self.containers.get(name, "missing")
        return ContainerInfo(
            exists=name in self.containers, running=status == "running", status=status
        )


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        plugins_dir=tmp_path / "plugins",
        data_dir=tmp_path / "data",
        network_name="wirepod-test",
        plugin_port=8000,
        core_url="http://core:8000",
    )


@pytest.fixture
def engine() -> FakeEngine:
    return FakeEngine()


class BootstrapTestClient(TestClient):
    def __enter__(self):
        client = super().__enter__()
        manager = getattr(self.app.state, "manager", None)
        if manager is not None:
            assert manager.wait_bootstrap(timeout=5), "plugin bootstrap did not finish"
        return client


@pytest.fixture
def engine_factory():
    return FakeEngine
