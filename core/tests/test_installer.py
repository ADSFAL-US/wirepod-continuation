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


def test_install_directory_copies_plugin(tmp_path: Path):
    source = tmp_path / "library" / "wirepod-demo"
    source.mkdir(parents=True)
    (source / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (source / "methods.json").write_text('{"methods": []}', encoding="utf-8")
    (source / "README.md").write_text("# Demo\n", encoding="utf-8")
    (source / ".git").mkdir()
    (source / ".git" / "HEAD").write_text("ref\n", encoding="utf-8")
    (source / "__pycache__").mkdir()
    (source / "__pycache__" / "x.pyc").write_bytes(b"x")
    plugins_dir = tmp_path / "plugins"
    installer = PluginInstaller(plugins_dir)

    name = installer.install_directory(source, "wirepod-demo")

    assert name == "wirepod-demo"
    target = plugins_dir / "wirepod-demo"
    assert (target / "Dockerfile").is_file()
    assert (target / "README.md").read_text(encoding="utf-8") == "# Demo\n"
    assert not (target / ".git").exists()
    assert not (target / "__pycache__").exists()
    assert not list(plugins_dir.glob(".install-*"))


def test_install_directory_rejects_existing_and_invalid_name(tmp_path: Path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    plugins_dir = tmp_path / "plugins"
    write_plugin(plugins_dir, "wirepod-demo")
    installer = PluginInstaller(plugins_dir)

    with pytest.raises(PluginInstallError, match="already installed"):
        installer.install_directory(source, "wirepod-demo")
    with pytest.raises(PluginInstallError, match="invalid plugin name"):
        installer.install_directory(source, "../bad")
    with pytest.raises(PluginInstallError, match="source directory"):
        installer.install_directory(tmp_path / "missing", "wirepod-other")
