from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from app.installer import PluginInstaller, PluginInstallError
from conftest import write_plugin


def _init_repo(repo: Path, plugin_files: Path) -> None:
    for item in plugin_files.iterdir():
        target = repo / item.name
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            for child in item.iterdir():
                (target / child.name).write_text(
                    child.read_text(encoding="utf-8"), encoding="utf-8"
                )
        else:
            repo.mkdir(parents=True, exist_ok=True)
            target.write_text(item.read_text(encoding="utf-8"), encoding="utf-8")
    commands = [
        ["git", "init", "-q"],
        ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "Test"],
        ["git", "add", "."],
        ["git", "commit", "-q", "-m", "init"],
    ]
    for command in commands:
        subprocess.run(command, cwd=repo, check=True, capture_output=True)


def test_install_clones_local_repository(tmp_path: Path):
    source = tmp_path / "source"
    files = write_plugin(source, "wirepod-demo")
    repo = tmp_path / "wirepod-demo"
    _init_repo(repo, files)
    plugins_dir = tmp_path / "plugins"
    installer = PluginInstaller(plugins_dir)

    name = installer.install(repo.as_uri())

    assert name == "wirepod-demo"
    assert (plugins_dir / "wirepod-demo" / "methods.json").is_file()
    assert not list(plugins_dir.glob(".install-*"))


def test_install_rejects_invalid_url(tmp_path: Path):
    installer = PluginInstaller(tmp_path / "plugins")

    with pytest.raises(PluginInstallError):
        installer.install("ftp://example.com/plugin")
    with pytest.raises(PluginInstallError):
        installer.install("not a url")


def test_install_rejects_existing_plugin(tmp_path: Path):
    plugins_dir = tmp_path / "plugins"
    write_plugin(plugins_dir, "wirepod-demo")
    installer = PluginInstaller(plugins_dir)

    with pytest.raises(PluginInstallError, match="already installed"):
        installer.install("https://example.com/wirepod-demo.git")


def test_failed_clone_cleans_up(tmp_path: Path):
    installer = PluginInstaller(tmp_path / "plugins")

    with pytest.raises(PluginInstallError, match="git clone failed"):
        installer.install((tmp_path / "does-not-exist").as_uri())
    assert not list((tmp_path / "plugins").glob(".install-*"))
