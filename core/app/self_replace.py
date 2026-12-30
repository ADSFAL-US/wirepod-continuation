from __future__ import annotations

import copy
import os
import sys
import time
import uuid


class DockerSelfUpdater:
    """Recreate the core container from a freshly built image via a helper container."""

    def __init__(self, container_name: str) -> None:
        self._container_name = container_name

    def replace(self, image: str) -> None:
        import docker

        client = docker.from_env()
        client.containers.get(self._container_name)
        helper_name = f"wirepod-core-replace-{uuid.uuid4().hex[:8]}"
        client.containers.run(
            image=image,
            command=["python", "-m", "app.self_replace", self._container_name, image],
            name=helper_name,
            detach=True,
            remove=True,
            volumes={"/var/run/docker.sock": {"bind": "/var/run/docker.sock", "mode": "rw"}},
            environment={"WIREPOD_SELF_REPLACE_DELAY": "1.5"},
        )


def _networking_config(client, attrs: dict):
    networks = (attrs.get("NetworkSettings") or {}).get("Networks") or {}
    endpoints: dict[str, object] = {}
    for network_name, endpoint in networks.items():
        aliases = [alias for alias in (endpoint.get("Aliases") or []) if alias]
        endpoints[network_name] = client.api.create_endpoint_config(aliases=aliases)
    if not endpoints:
        return None
    return client.api.create_networking_config(endpoints)


def ensure_host_root_mount(env: list[str], host_config: dict) -> None:
    binds = host_config.get("Binds")
    if not isinstance(binds, list):
        binds = []
    def targets_host_root(bind: object) -> bool:
        if not isinstance(bind, str):
            return False
        parts = bind.split(":")
        return len(parts) >= 2 and parts[1] == "/host"

    if not any(targets_host_root(bind) for bind in binds):
        binds.append("/:/host:ro")
    host_config["Binds"] = binds
    env[:] = [item for item in env if not item.startswith("WIREPOD_HOST_ROOT=")]
    env.append("WIREPOD_HOST_ROOT=/host")


def replace_container(
    client,
    name: str,
    image: str,
    *,
    include_host_root: bool = False,
) -> None:
    old = client.containers.get(name)
    attrs = old.attrs
    config = attrs.get("Config") or {}
    host_config = copy.deepcopy(attrs.get("HostConfig") or {})
    config_env = list(config.get("Env") or [])
    if include_host_root:
        ensure_host_root_mount(config_env, host_config)
    next_name = f"{name}-next-{uuid.uuid4().hex[:8]}"
    backup_name = f"{name}-old-{uuid.uuid4().hex[:8]}"
    created = client.api.create_container(
        image=image,
        command=config.get("Cmd"),
        name=next_name,
        host_config=host_config,
        networking_config=_networking_config(client, attrs),
        environment=config_env,
        labels=config.get("Labels"),
        user=config.get("User"),
        working_dir=config.get("WorkingDir"),
        entrypoint=config.get("Entrypoint"),
        tty=bool(config.get("Tty", False)),
        stdin_open=bool(config.get("OpenStdin", False)),
        stop_signal=config.get("StopSignal"),
        healthcheck=config.get("Healthcheck"),
    )
    replacement = client.containers.get(created["Id"])
    old.stop(timeout=10)
    old.rename(backup_name)
    replacement.rename(name)
    try:
        replacement.start()
    except Exception:
        try:
            replacement.rename(next_name)
        except Exception:
            # best-effort rollback: keep the original error from start() instead
            pass
        backup = client.containers.get(backup_name)
        try:
            backup.rename(name)
            backup.start()
        except Exception:
            # best-effort rollback: if restoring the old container fails there is
            # nothing else we can do from inside the helper container
            pass
        raise
    client.containers.get(backup_name).remove(force=True)


def prune_dangling_images(client) -> None:
    try:
        client.images.prune(filters={"dangling": True})
    except Exception as exc:
        # pruning is best-effort and must not undo a successful core replacement
        print(f"failed to prune dangling images: {exc}", file=sys.stderr)


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("usage: python -m app.self_replace <container> <image>")
    name, image = sys.argv[1], sys.argv[2]
    delay = float(os.environ.get("WIREPOD_SELF_REPLACE_DELAY", "1.5"))
    if delay > 0:
        time.sleep(delay)
    import docker

    client = docker.from_env()
    replace_container(client, name, image, include_host_root=True)
    prune_dangling_images(client)


if __name__ == "__main__":
    main()
