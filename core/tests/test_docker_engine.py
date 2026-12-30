from __future__ import annotations

from typing import Any

from app.docker_engine import DockerEngine
from app.manifests import RuntimeSpec
from docker.errors import NotFound


class FakeContainers:
    def __init__(self) -> None:
        self.run_kwargs: dict[str, Any] | None = None

    def get(self, name: str) -> Any:
        raise NotFound(f"no such container {name}")

    def run(self, **kwargs: Any) -> None:
        self.run_kwargs = kwargs


class FakeClient:
    def __init__(self) -> None:
        self.containers = FakeContainers()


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
