from __future__ import annotations

from app.self_replace import ensure_host_root_mount, prune_dangling_images


class FakeImages:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.prune_kwargs: dict[str, object] | None = None

    def prune(self, **kwargs: object) -> None:
        self.prune_kwargs = kwargs
        if self.error is not None:
            raise self.error


class FakeClient:
    def __init__(self, error: Exception | None = None) -> None:
        self.images = FakeImages(error)


def test_prune_dangling_images_removes_dangling_images() -> None:
    client = FakeClient()

    prune_dangling_images(client)

    assert client.images.prune_kwargs == {"filters": {"dangling": True}}


def test_ensure_host_root_mount_adds_readonly_bind_and_env() -> None:
    env = ["WIREPOD_PLUGINS_DIR=/app/plugins"]
    host_config: dict[str, object] = {"Binds": ["/var/run/docker.sock:/var/run/docker.sock"]}

    ensure_host_root_mount(env, host_config)

    assert "/:/host:ro" in host_config["Binds"]
    assert "WIREPOD_HOST_ROOT=/host" in env
    assert env.count("WIREPOD_HOST_ROOT=/host") == 1
    assert host_config["Binds"].count("/:/host:ro") == 1

    ensure_host_root_mount(env, host_config)
    assert env.count("WIREPOD_HOST_ROOT=/host") == 1
    assert host_config["Binds"].count("/:/host:ro") == 1


def test_prune_dangling_images_warns_on_error(capsys) -> None:
    client = FakeClient(error=RuntimeError("prune boom"))

    prune_dangling_images(client)

    assert "prune boom" in capsys.readouterr().err
