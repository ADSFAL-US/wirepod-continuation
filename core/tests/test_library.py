from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from app.config import Settings
from app.main import create_app
from conftest import BootstrapTestClient, FakeEngine, write_plugin


def _git(cwd: Path, *args: str) -> None:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        env=env,
    )


def make_library_remote(tmp_path: Path) -> Path:
    seed = tmp_path / "library-seed"
    files = {
        "wirepod-demo/Dockerfile": "FROM scratch\n",
        "wirepod-demo/methods.json": '{"methods": []}',
        "wirepod-demo/README.md": "# wirepod-demo\n\nДемо-плагин из библиотеки.\n",
        "wirepod-demo/logo.png": "PNGDATA",
        "wirepod-demo/dependencies.json": '["wirepod-base"]',
        "wirepod-demo/resources.json": json.dumps(
            {
                "runtime": {"memory_mb": 128},
                "build": {"memory_mb": 512, "network_mb": 64, "layers": 4},
            }
        ),
        "wirepod-other/Dockerfile": "FROM scratch\n",
        "wirepod-other/methods.json": '{"methods": []}',
        "wirepod-other/README.md": "# wirepod-other\n\nВторой плагин.\n",
        "wirepod-broken/Dockerfile": "FROM scratch\n",
        "wirepod-broken/methods.json": "{not json",
        "wpc-base-plugin/README.md": "not a plugin\n",
    }
    for relative, content in files.items():
        target = seed / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(seed, "init", "-q")
    _git(seed, "checkout", "-q", "-b", "main")
    _git(seed, "config", "user.email", "test@example.com")
    _git(seed, "config", "user.name", "Test")
    _git(seed, "add", ".")
    _git(seed, "commit", "-q", "-m", "init")
    remote = tmp_path / "library.git"
    _git(tmp_path, "clone", "--bare", "-q", str(seed), str(remote))
    return remote


def make_settings(tmp_path: Path, library_url: str) -> Settings:
    return Settings(
        plugins_dir=tmp_path / "plugins",
        data_dir=tmp_path / "data",
        network_name="wirepod-test",
        plugin_port=8000,
        core_url="http://core:8000",
        plugin_library_url=library_url,
        plugin_library_branch="main",
    )


def test_list_library_plugins(tmp_path: Path) -> None:
    remote = make_library_remote(tmp_path)
    settings = make_settings(tmp_path, remote.as_uri())
    write_plugin(settings.plugins_dir, "wirepod-demo")
    engine = FakeEngine()
    app = create_app(settings=settings, engine=engine)

    with BootstrapTestClient(app) as client:
        response = client.get("/api/library")

    assert response.status_code == 200
    items = {item["name"]: item for item in response.json()}
    assert set(items) == {"wirepod-demo", "wirepod-other"}
    demo = items["wirepod-demo"]
    assert demo["description"] == "Демо-плагин из библиотеки."
    assert demo["installed"] is True
    assert demo["has_logo"] is True
    assert demo["dependencies"] == ["wirepod-base"]
    assert demo["commit"]
    assert demo["resources"]["runtime"]["memory_mb"] == 128
    assert demo["resources"]["build"]["layers"] == 4
    other = items["wirepod-other"]
    assert other["resources"] is None
    assert other["description"] == "Второй плагин."
    assert other["installed"] is False
    assert other["has_logo"] is False


def test_install_library_plugin_and_reject_duplicate(tmp_path: Path) -> None:
    remote = make_library_remote(tmp_path)
    settings = make_settings(tmp_path, remote.as_uri())
    engine = FakeEngine()
    app = create_app(settings=settings, engine=engine)

    with BootstrapTestClient(app) as client:
        installed = client.post("/api/library/wirepod-other/install")
        listing_after = client.get("/api/library")
        duplicate = client.post("/api/library/wirepod-other/install")
        unknown = client.post("/api/library/ghost/install")

    assert installed.status_code == 200
    info = installed.json()
    assert info["name"] == "wirepod-other"
    assert info["status"] == "running"
    target = settings.plugins_dir / "wirepod-other"
    assert (target / "Dockerfile").is_file()
    assert (target / "README.md").read_text(encoding="utf-8").startswith("# wirepod-other")
    items = {item["name"]: item for item in listing_after.json()}
    assert items["wirepod-other"]["installed"] is True
    assert duplicate.status_code == 409
    assert unknown.status_code == 404

    status = app.state.updater.check_plugins()
    assert status["wirepod-other"].status == "up_to_date"


def test_library_logo_endpoint(tmp_path: Path) -> None:
    remote = make_library_remote(tmp_path)
    settings = make_settings(tmp_path, remote.as_uri())
    app = create_app(settings=settings, engine=FakeEngine())

    with BootstrapTestClient(app) as client:
        assert client.get("/api/library").status_code == 200
        logo = client.get("/api/library/wirepod-demo/logo")
        missing = client.get("/api/library/wirepod-other/logo")
        unknown = client.get("/api/library/ghost/logo")

    assert logo.status_code == 200
    assert logo.content == b"PNGDATA"
    assert logo.headers["content-type"] == "image/png"
    assert missing.status_code == 404
    assert unknown.status_code == 404


def test_library_unavailable_returns_502(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, (tmp_path / "missing.git").as_uri())
    app = create_app(settings=settings, engine=FakeEngine())

    with BootstrapTestClient(app) as client:
        response = client.get("/api/library")

    assert response.status_code == 502
    assert "библиотек" in response.json()["detail"]
