from __future__ import annotations

from typing import Any

import pytest
from app.docker_engine import DockerEngine, DockerEngineError
from app.manifests import RuntimeSpec
from docker.errors import DockerException, NotFound


class FakeContainers:
    def __init__(self) -> None:
        self.run_kwargs: dict[str, Any] | None = None

    def get(self, name: str) -> Any:
        raise NotFound(f"no such container {name}")

    def run(self, **kwargs: Any) -> None:
        self.run_kwargs = kwargs


class FakeImages:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.prune_kwargs: dict[str, Any] | None = None

    def prune(self, **kwargs: Any) -> None:
        self.prune_kwargs = kwargs
        if self.error is not None:
            raise self.error


class FakeClient:
    def __init__(self) -> None:
        self.containers = FakeContainers()
        self.images = FakeImages()


def test_prune_images_removes_dangling_images() -> None:
    engine = DockerEngine(network_name="wirepod")
    client = FakeClient()
    engine._client = client  # noqa: SLF001

    engine.prune_images()

    assert client.images.prune_kwargs == {"filters": {"dangling": True}}


def test_prune_images_wraps_docker_errors() -> None:
    engine = DockerEngine(network_name="wirepod")
    client = FakeClient()
    client.images.error = DockerException("disk full")
    engine._client = client  # noqa: SLF001

    with pytest.raises(DockerEngineError, match="disk full"):
        engine.prune_images()


def test_run_container_mounts_persistent_cache_volume() -> None:
    engine = DockerEngine(network_name="wirepod")
    client = FakeClient()
    engine._client = client  # noqa: SLF001

    engine.run_container(
        "wirepod-tts",
        "image:latest",
        "wirepod",
        {},
        {},
        runtime=RuntimeSpec(),
    )

    assert client.containers.run_kwargs is not None
    volumes = client.containers.run_kwargs["volumes"]
    assert volumes["wirepod-plugin-cache-wirepod-tts"] == {"bind": "/cache", "mode": "rw"}


def test_run_container_skips_cache_volume_when_disabled() -> None:
    engine = DockerEngine(network_name="wirepod")
    client = FakeClient()
    engine._client = client  # noqa: SLF001

    engine.run_container(
        "wirepod-tts",
        "image:latest",
        "wirepod",
        {},
        {},
        runtime=RuntimeSpec(cache=False),
    )

    assert client.containers.run_kwargs is not None
    assert "volumes" not in client.containers.run_kwargs


def test_host_network_merges_dbus_and_cache_volumes() -> None:
    engine = DockerEngine(network_name="wirepod")
    client = FakeClient()
    engine._client = client  # noqa: SLF001

    engine.run_container(
        "wirepod-mdns",
        "image:latest",
        "wirepod",
        {},
        {},
        runtime=RuntimeSpec(network_mode="host", dbus=True),
    )

    assert client.containers.run_kwargs is not None
    volumes = client.containers.run_kwargs["volumes"]
    assert volumes["/run/dbus"] == {"bind": "/run/dbus", "mode": "ro"}
    assert volumes["wirepod-plugin-cache-wirepod-mdns"] == {"bind": "/cache", "mode": "rw"}
