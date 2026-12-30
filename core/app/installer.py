from __future__ import annotations

import shutil
import subprocess
import uuid
from pathlib import Path

from .manifests import PLUGIN_NAME_RE

ALLOWED_PREFIXES = ("https://", "http://", "git@", "file://")
IGNORED_COPY_NAMES = (
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "dist",
    "node_modules",
    "venv",
)


class PluginInstallError(Exception):
    pass


class PluginInstaller:
    def __init__(self, plugins_dir: Path, *, git_binary: str = "git") -> None:
        self._plugins_dir = plugins_dir
        self._git_binary = git_binary
        self._timeout = 300

    def install(self, url: str) -> str:
        url = url.strip()
        if not url or any(char.isspace() for char in url):
            raise PluginInstallError("invalid repository url")
        if not url.startswith(ALLOWED_PREFIXES):
            raise PluginInstallError("repository url must start with https://, http://, git@ or file://")
        name = self._derive_name(url)
        if not PLUGIN_NAME_RE.match(name):
            raise PluginInstallError(f"invalid plugin name derived from url: {name!r}")

        target = self._plugins_dir / name
        if target.exists():
            raise PluginInstallError(f"plugin '{name}' is already installed")
        self._plugins_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._plugins_dir / f".install-{name}-{uuid.uuid4().hex[:8]}"
        try:
            result = subprocess.run(
                [self._git_binary, "clone", "--depth", "1", "--", url, str(tmp)],
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            shutil.rmtree(tmp, ignore_errors=True)
            raise PluginInstallError(f"git clone failed: {exc}") from exc
        if result.returncode != 0:
            shutil.rmtree(tmp, ignore_errors=True)
            detail = result.stderr.strip() or result.stdout.strip() or "unknown git error"
            raise PluginInstallError(f"git clone failed: {detail}")
        try:
            tmp.rename(target)
        except OSError as exc:
            shutil.rmtree(tmp, ignore_errors=True)
            raise PluginInstallError(f"failed to move cloned plugin: {exc}") from exc
        return name

    def install_directory(self, source: Path, name: str) -> str:
        if not PLUGIN_NAME_RE.match(name):
            raise PluginInstallError(f"invalid plugin name: {name!r}")
        if not source.is_dir():
            raise PluginInstallError(f"source directory does not exist: {source}")
        target = self._plugins_dir / name
        if target.exists():
            raise PluginInstallError(f"plugin '{name}' is already installed")
        self._plugins_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._plugins_dir / f".install-{name}-{uuid.uuid4().hex[:8]}"
        try:
            shutil.copytree(
                source,
                tmp,
                ignore=shutil.ignore_patterns(*IGNORED_COPY_NAMES),
            )
            tmp.rename(target)
        except OSError as exc:
            shutil.rmtree(tmp, ignore_errors=True)
            raise PluginInstallError(f"failed to copy plugin: {exc}") from exc
        return name

    @staticmethod
    def _derive_name(url: str) -> str:
        cleaned = url.rstrip("/")
        if ":" in cleaned and not cleaned.startswith("file://"):
            cleaned = cleaned.rsplit(":", 1)[-1]
        name = cleaned.rsplit("/", 1)[-1]
        if name.endswith(".git"):
            name = name[:-4]
        return name
