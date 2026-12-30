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
    def __init__(
        self,
        error: Exception | None = None,
        build_logs: list[dict[str, Any]] | None = None,
    ) -> None:
        self.error = error
        self.prune_kwargs: dict[str, Any] | None = None
        self.build_logs = build_logs or []
        self.build_kwargs: dict[str, Any] | None = None

    def prune(self, **kwargs: Any) -> None:
        self.prune_kwargs = kwargs
        if self.error is not None:
            raise self.error

    def build(self, **kwargs: Any) -> tuple[object, list[dict[str, Any]]]:
        self.build_kwargs = kwargs
        if self.error is not None:
            raise self.error
        return object(), list(self.build_logs)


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


def test_build_image_with_progress_reports_layers_and_downloads(tmp_path) -> None:
    from app.build_progress import BuildLogEvent

    engine = DockerEngine(network_name="wirepod")
    client = FakeClient()
    client.images = FakeImages(
        build_logs=[
            {"stream": "Step 1/3 : FROM python:3.12-slim\n"},
            {"stream": "Step 2/3 : RUN pip install foo\n"},
            {"stream": "Downloading [==>   ] 1.5MB/5MB\n"},
            {"stream": "Downloading [====> ] 3.5MB/5MB\n"},
            {"stream": "Step 3/3 : COPY app ./app\n"},
            {"stream": "Successfully built abcdef\n"},
        ]
    )
    engine._client = client  # noqa: SLF001
    events: list[BuildLogEvent] = []

    engine.build_image_with_progress(tmp_path, "demo:latest", events.append)

    assert client.images.build_kwargs is not None
    assert client.images.build_kwargs["tag"] == "demo:latest"
    assert sum(event.bytes_delta for event in events) >= 3 * 1024 * 1024
    assert sum(1 for event in events if event.layer_done) == 3


def test_build_image_with_progress_reports_docker_errors(tmp_path) -> None:
    engine = DockerEngine(network_name="wirepod")
    client = FakeClient()
    engine._client = client  # noqa: SLF001
    client.images = FakeImages(
        build_logs=[{"stream": "Step 1/2 : FROM bad\n"}, {"error": "boom"}]
    )

    with pytest.raises(DockerEngineError, match="boom"):
        engine.build_image_with_progress(tmp_path, "demo:latest", lambda _event: None)


class FakeBuildxProcess:
    def __init__(self, lines: list[str], returncode: int = 0) -> None:
        self.stdout = list(lines)
        self.returncode = returncode
        self.killed = False

    def wait(self, timeout: int | None = None) -> int:
        return self.returncode

    def kill(self) -> None:
        self.killed = True


def test_build_image_buildkit_cli_runs_buildx_and_parses_progress(tmp_path, monkeypatch) -> None:
    from app.build_progress import BuildLogEvent

    captured: dict[str, Any] = {}

    def fake_popen(command: list[str], **kwargs: Any) -> FakeBuildxProcess:
        captured["command"] = command
        captured["kwargs"] = kwargs
        return FakeBuildxProcess(
            [
                "#1 [1/2] FROM docker.io/library/golang:1.27.4\n",
                "#2 [2/2] RUN go build ./cmd/chipper\n",
                "#2 DONE 0.1s\n",
            ]
        )

    monkeypatch.setattr("app.docker_engine.shutil.which", lambda _name: "docker")
    monkeypatch.setattr("app.docker_engine.subprocess.Popen", fake_popen)
    engine = DockerEngine(network_name="wirepod", use_buildkit=True)
    events: list[BuildLogEvent] = []

    engine.build_image_with_progress(tmp_path, "demo:latest", events.append)

    assert captured["command"] == [
        "docker",
        "buildx",
        "build",
        "--load",
        "--progress=plain",
        "-t",
        "demo:latest",
        str(tmp_path),
    ]
    assert captured["kwargs"]["env"]["DOCKER_BUILDKIT"] == "1"
    assert sum(1 for event in events if event.layer_done) >= 1


def test_build_image_buildkit_cli_prefers_dockerfile_buildkit(tmp_path, monkeypatch) -> None:
    (tmp_path / "Dockerfile.buildkit").write_text("FROM scratch\n", encoding="utf-8")
    captured: dict[str, Any] = {}

    def fake_popen(command: list[str], **kwargs: Any) -> FakeBuildxProcess:
        captured["command"] = command
        return FakeBuildxProcess(["#1 [1/1] FROM scratch\n"])

    monkeypatch.setattr("app.docker_engine.shutil.which", lambda _name: "docker")
    monkeypatch.setattr("app.docker_engine.subprocess.Popen", fake_popen)
    engine = DockerEngine(network_name="wirepod", use_buildkit=True)

    engine.build_image_with_progress(tmp_path, "demo:latest", lambda _event: None)

    command = captured["command"]
    assert "-f" in command
    assert command[command.index("-f") + 1] == "Dockerfile.buildkit"
    assert command[-2:] == ["demo:latest", str(tmp_path)]


def test_build_image_buildkit_cli_reports_failure(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("app.docker_engine.shutil.which", lambda _name: "docker")
    monkeypatch.setattr(
        "app.docker_engine.subprocess.Popen",
        lambda command, **kwargs: FakeBuildxProcess(
            ["#1 [1/1] RUN false\n", "ERROR: process did not complete successfully\n"],
            returncode=1,
        ),
    )
    engine = DockerEngine(network_name="wirepod", use_buildkit=True)

    with pytest.raises(DockerEngineError, match="docker buildx"):
        engine.build_image_with_progress(tmp_path, "demo:latest", lambda _event: None)


def test_buildkit_backend_can_be_enabled_by_env(monkeypatch) -> None:
    monkeypatch.setenv("WIREPOD_DOCKER_BUILDKIT", "1")
    engine = DockerEngine(network_name="wirepod")
    assert engine.use_buildkit is True

    monkeypatch.delenv("WIREPOD_DOCKER_BUILDKIT", raising=False)
    engine = DockerEngine(network_name="wirepod")
    assert engine.use_buildkit is False


class FakeStatsContainer:
    def __init__(self, stats: dict[str, Any]) -> None:
        self.stats_payload = stats

    def stats(self, **kwargs: Any) -> dict[str, Any]:
        assert kwargs == {"stream": False, "one_shot": True}
        return self.stats_payload


class FakeStatsContainers(FakeContainers):
    def __init__(self, payloads: dict[str, dict[str, Any]]) -> None:
        super().__init__()
        self.payloads = payloads

    def get(self, name: str) -> Any:
        if name not in self.payloads:
            raise NotFound(name)
        return FakeStatsContainer(self.payloads[name])


def test_containers_memory_usage_reads_one_shot_stats_and_subtracts_cache() -> None:
    engine = DockerEngine(network_name="wirepod")
    client = FakeClient()
    client.containers = FakeStatsContainers(
        {
            "vectorpod-core": {
                "memory_stats": {
                    "usage": 300 * 1024 * 1024,
                    "stats": {"inactive_file": 100 * 1024 * 1024},
                }
            },
            "chipper": {"memory_stats": {"usage": 50 * 1024 * 1024}},
        }
    )
    engine._client = client  # noqa: SLF001

    usage = engine.containers_memory_usage(
        ["vectorpod-core", "chipper", "missing", "vectorpod-core"]
    )

    assert usage == {
        "vectorpod-core": 200 * 1024 * 1024,
        "chipper": 50 * 1024 * 1024,
        "missing": 0,
    }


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
