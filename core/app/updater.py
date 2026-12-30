from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import shutil
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from time import monotonic
from typing import Any, Protocol

from .config import Settings
from .docker_engine import ContainerEngine
from .doh import DohResolver
from .manifests import PLUGIN_NAME_RE, ManifestError, load_plugin_manifest
from .schemas import (
    BulkUpdateStatus,
    ConflictInfo,
    LibraryPluginInfo,
    UpdateSettings,
    UpdatesOverview,
    UpdateStatus,
)
from .self_replace import DockerSelfUpdater

logger = logging.getLogger(__name__)

IGNORED_DIRS = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "dist",
    "node_modules",
    "venv",
}
IGNORED_FILES = {".DS_Store", "Thumbs.db"}
GIT_TIMEOUT = 30
PLUGIN_CHECK_TTL_SECONDS = 10.0


class GitError(Exception):
    pass


class PluginUpdateNotFound(Exception):
    pass


class LibraryPluginNotFound(Exception):
    pass


class SelfUpdater(Protocol):
    def replace(self, image: str) -> None: ...


class PluginRestarter(Protocol):
    def restart_plugin(self, name: str) -> None: ...

    def reload(self) -> None: ...


@dataclass
class _State:
    settings: dict[str, bool]
    core: dict[str, Any]
    plugins: dict[str, dict[str, Any]]
    baselines: dict[str, str]


@dataclass
class _BatchUpdate:
    status: str = "idle"
    targets: list[str] = field(default_factory=list)
    totals: dict[str, tuple[int, int]] = field(default_factory=dict)
    finished: dict[str, bool] = field(default_factory=dict)
    failed: set[str] = field(default_factory=set)
    active: set[str] = field(default_factory=set)
    force: bool = False
    current: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    last_bytes_done: int = 0
    last_sample_at: float = 0.0
    speed_mbps: float = 0.0
    message: str = ""


class UpdateManager:
    def __init__(
        self,
        settings: Settings,
        *,
        plugin_manager: PluginRestarter,
        engine: ContainerEngine,
        self_updater: SelfUpdater | None = None,
        doh_resolver: DohResolver | None = None,
        git_binary: str = "git",
    ) -> None:
        self.settings = settings
        self._plugin_manager = plugin_manager
        self._engine = engine
        self._self_updater = self_updater or DockerSelfUpdater(settings.core_container_name)
        self._doh = doh_resolver or DohResolver(settings.doh_url)
        self._git_binary = git_binary
        self._lock = threading.RLock()
        self._op_lock = threading.RLock()
        self._library_lock = threading.RLock()
        self._plugin_update_locks: dict[str, threading.RLock] = {}
        self._batch_lock = threading.RLock()
        self._batch = _BatchUpdate()
        self._scheduler: NightlyScheduler | None = None
        self._state_path = settings.data_dir / "updates.json"
        self._state = self._load_state()
        self._plugin_check_at = 0.0
        self._plugin_check_names: tuple[str, ...] = ()

    def start_scheduler(self) -> None:
        with self._lock:
            if self._scheduler is not None:
                return
            self._scheduler = NightlyScheduler(self.auto_update)
            self._scheduler.start()

    def stop_scheduler(self) -> None:
        with self._lock:
            scheduler = self._scheduler
            self._scheduler = None
        if scheduler is not None:
            scheduler.stop()

    # --- persisted state -----------------------------------------------------

    def _load_state(self) -> _State:
        payload: dict[str, Any] = {}
        try:
            if self._state_path.is_file():
                loaded = json.loads(self._state_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    payload = loaded
        except (OSError, json.JSONDecodeError):
            payload = {}
        raw_settings = payload.get("settings") if isinstance(payload.get("settings"), dict) else {}
        settings = {
            "core_auto_update": bool(raw_settings.get("core_auto_update", True)),
            "plugins_auto_update": bool(raw_settings.get("plugins_auto_update", True)),
            "nightly_release": bool(raw_settings.get("nightly_release", False)),
        }
        core = payload.get("core") if isinstance(payload.get("core"), dict) else {}
        raw_plugins = payload.get("plugins")
        plugins: dict[str, dict[str, Any]] = {}
        if isinstance(raw_plugins, dict):
            for name, value in raw_plugins.items():
                if isinstance(name, str) and isinstance(value, dict):
                    plugins[name] = dict(value)
        raw_baselines = payload.get("baselines")
        baselines: dict[str, str] = {}
        if isinstance(raw_baselines, dict):
            for name, value in raw_baselines.items():
                if isinstance(name, str) and isinstance(value, str):
                    baselines[name] = value
        return _State(settings=settings, core=dict(core), plugins=plugins, baselines=baselines)

    def _save_state(self) -> None:
        payload = {
            "settings": self._state.settings,
            "core": self._state.core,
            "plugins": self._state.plugins,
            "baselines": self._state.baselines,
        }
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._state_path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._state_path)
        except OSError as exc:
            logger.warning("cannot persist update state: %s", exc)

    def _core_state(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state.core)

    def _plugin_state(self, name: str) -> dict[str, Any]:
        with self._lock:
            return dict(self._state.plugins.get(name, {}))

    def _store_core_state(self, values: dict[str, Any]) -> UpdateStatus:
        with self._lock:
            current = dict(self._state.core)
            current.update(values)
            self._state.core = current
            self._save_state()
            return UpdateStatus.model_validate(current)

    def _store_plugin_state(self, name: str, values: dict[str, Any]) -> UpdateStatus:
        with self._lock:
            current = dict(self._state.plugins.get(name, {}))
            current.update(values)
            self._state.plugins[name] = current
            self._save_state()
            return UpdateStatus.model_validate(current)

    def _set_baseline(self, name: str, digest: str) -> None:
        with self._lock:
            self._state.baselines[name] = digest
            self._save_state()

    def _get_baseline(self, name: str) -> str | None:
        with self._lock:
            return self._state.baselines.get(name)

    def overview(self) -> UpdatesOverview:
        with self._lock:
            settings = UpdateSettings.model_validate(self._state.settings)
            core = UpdateStatus.model_validate(self._state.core)
            plugins = {
                name: UpdateStatus.model_validate(value)
                for name, value in sorted(self._state.plugins.items())
            }
        conflicts: list[ConflictInfo] = []
        if core.conflict:
            conflicts.append(
                ConflictInfo(
                    target="core",
                    kind="core",
                    message=core.message or "Конфликт при обновлении ядра",
                    detail=core.conflict_detail,
                )
            )
        for name, status in plugins.items():
            if status.conflict:
                conflicts.append(
                    ConflictInfo(
                        target=name,
                        kind="plugin",
                        message=status.message or f"Конфликт при обновлении плагина {name}",
                        detail=status.conflict_detail,
                    )
                )
        return UpdatesOverview(settings=settings, core=core, plugins=plugins, conflicts=conflicts)

    def update_settings(
        self,
        *,
        core_auto_update: bool | None = None,
        plugins_auto_update: bool | None = None,
        nightly_release: bool | None = None,
    ) -> UpdateSettings:
        with self._lock:
            if core_auto_update is not None:
                self._state.settings["core_auto_update"] = bool(core_auto_update)
            if plugins_auto_update is not None:
                self._state.settings["plugins_auto_update"] = bool(plugins_auto_update)
            if nightly_release is not None:
                self._state.settings["nightly_release"] = bool(nightly_release)
            self._plugin_check_at = 0.0
            self._save_state()
            return UpdateSettings.model_validate(self._state.settings)

    def _nightly_release(self) -> bool:
        with self._lock:
            return bool(self._state.settings.get("nightly_release", False))

    def _target_core_branch(self) -> str:
        return "nightly" if self._nightly_release() else self.settings.core_branch

    def _target_library_branch(self) -> str:
        return "nightly" if self._nightly_release() else self.settings.plugin_library_branch

    # --- git helpers ---------------------------------------------------------

    def _remote_url(self, repo: Path, remote: str) -> str | None:
        command = [
            self._git_binary,
            "-c",
            "safe.directory=*",
            "-C",
            str(repo),
            "remote",
            "get-url",
            remote,
        ]
        try:
            result = subprocess.run(
                command, capture_output=True, text=True, timeout=5, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        url = result.stdout.strip()
        return url or None

    def _prepare_doh(self, cwd: Path, args: tuple[str, ...]) -> None:
        if not args or not self._doh.enabled or args[0] not in ("fetch", "clone"):
            return
        urls: list[str] = []
        if args[0] == "clone":
            if "--" in args:
                index = args.index("--")
                if index + 1 < len(args):
                    urls.append(args[index + 1])
            else:
                for arg in args[1:]:
                    if "://" in arg or arg.startswith("git@"):
                        urls.append(arg)
                        break
        else:
            remote: str | None = None
            for arg in args[1:]:
                if arg.startswith("-"):
                    continue
                remote = arg
                break
            if remote is not None:
                if "://" in remote or remote.startswith("git@"):
                    urls.append(remote)
                else:
                    url = self._remote_url(cwd, remote)
                    if url:
                        urls.append(url)
        for url in urls:
            try:
                self._doh.ensure_hosts(url)
            except Exception as exc:
                logger.warning("DoH pre-resolution failed for %s: %s", url, exc)

    def _git(self, cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        self._prepare_doh(cwd, args)
        command = [self._git_binary, "-c", "safe.directory=*", "-C", str(cwd), *args]
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=GIT_TIMEOUT,
                env=env,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GitError(f"не удалось запустить git: {exc}") from exc
        if check and result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip() or "unknown git error"
            raise GitError(detail)
        return result

    @staticmethod
    def _is_git_repo(path: Path) -> bool:
        return (path / ".git").exists()

    @staticmethod
    def _short(rev: str) -> str:
        return rev[:7] if len(rev) > 7 else rev

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    def _dirty(self, repo: Path) -> bool:
        status = self._git(repo, "status", "--porcelain", "--untracked-files=no")
        return bool(status.stdout.strip())

    def _fetch_branch(self, repo: Path, branch: str) -> tuple[str, str]:
        refspec = f"refs/heads/{branch}:refs/remotes/origin/{branch}"
        self._git(repo, "fetch", "--quiet", "origin", refspec)
        local = self._git(repo, "rev-parse", "HEAD").stdout.strip()
        remote = self._git(repo, "rev-parse", f"refs/remotes/origin/{branch}").stdout.strip()
        return local, remote

    def _upstream_ref(self, repo: Path) -> str:
        result = self._git(
            repo,
            "rev-parse",
            "--abbrev-ref",
            "--symbolic-full-name",
            "@{u}",
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
        candidates: list[str] = []
        branch_result = self._git(repo, "rev-parse", "--abbrev-ref", "HEAD", check=False)
        branch = branch_result.stdout.strip() if branch_result.returncode == 0 else ""
        if branch and branch != "HEAD":
            candidates.append(f"origin/{branch}")
        head_result = self._git(repo, "rev-parse", "--abbrev-ref", "origin/HEAD", check=False)
        if head_result.returncode == 0 and head_result.stdout.strip():
            candidates.append(head_result.stdout.strip())
        candidates.append(f"origin/{self.settings.plugin_library_branch}")
        for upstream in candidates:
            verify = self._git(repo, "rev-parse", "--verify", upstream, check=False)
            if verify.returncode == 0:
                return upstream
        raise GitError("не найдена удалённая ветка для обновления плагина")

    def _fetch_plugin_git(self, repo: Path) -> tuple[str, str, str]:
        self._git(repo, "fetch", "--quiet", "origin")
        upstream = self._upstream_ref(repo)
        local = self._git(repo, "rev-parse", "HEAD").stdout.strip()
        remote = self._git(repo, "rev-parse", upstream).stdout.strip()
        return local, remote, upstream

    def _library_cache(self) -> tuple[Path, str]:
        with self._library_lock:
            return self._library_cache_locked()

    def _library_cache_locked(self) -> tuple[Path, str]:
        cache = self.settings.data_dir / "update_cache" / "base-plugins"
        branch = self._target_library_branch()
        if not self._is_git_repo(cache):
            if cache.exists():
                shutil.rmtree(cache, ignore_errors=True)
            cache.parent.mkdir(parents=True, exist_ok=True)
            self._git(
                cache.parent,
                "clone",
                "--quiet",
                "--branch",
                branch,
                "--single-branch",
                "--",
                self.settings.plugin_library_url,
                str(cache),
            )
        else:
            self._git(
                cache,
                "fetch",
                "--quiet",
                "origin",
                f"refs/heads/{branch}:refs/remotes/origin/{branch}",
            )
            self._git(cache, "reset", "--quiet", "--hard", f"refs/remotes/origin/{branch}")
        commit = self._git(cache, "rev-parse", "HEAD").stdout.strip()
        return cache, commit

    # --- base plugin library -------------------------------------------------

    def list_library_plugins(self) -> list[LibraryPluginInfo]:
        with self._op_lock:
            cache, commit = self._library_cache()
            installed = set(self._installed_plugins())
            plugins: list[LibraryPluginInfo] = []
            for entry in sorted(cache.iterdir()):
                if not entry.is_dir() or entry.name.startswith("."):
                    continue
                if not (entry / "Dockerfile").is_file() or not (entry / "methods.json").is_file():
                    continue
                try:
                    manifest = load_plugin_manifest(entry)
                except ManifestError:
                    continue
                plugins.append(
                    LibraryPluginInfo(
                        name=entry.name,
                        description=_readme_description(entry),
                        installed=entry.name in installed,
                        has_logo=(entry / "logo.png").is_file(),
                        dependencies=manifest.dependencies,
                        recommends=manifest.recommends,
                        commit=commit or None,
                        resources=manifest.resources,
                    )
                )
            return plugins

    def library_source(self, name: str) -> tuple[Path, str, str]:
        if not PLUGIN_NAME_RE.match(name):
            raise LibraryPluginNotFound(name)
        with self._op_lock:
            cache, commit = self._library_cache()
            source = cache / name
            if (
                not source.is_dir()
                or not (source / "Dockerfile").is_file()
                or not (source / "methods.json").is_file()
            ):
                raise LibraryPluginNotFound(name)
            try:
                load_plugin_manifest(source)
            except ManifestError as exc:
                raise LibraryPluginNotFound(name) from exc
            return source, commit, self._tree_digest(source)

    def library_logo_path(self, name: str) -> Path | None:
        if not PLUGIN_NAME_RE.match(name):
            return None
        cache = self.settings.data_dir / "update_cache" / "base-plugins"
        logo = cache / name / "logo.png"
        return logo if logo.is_file() else None

    def record_library_install(self, name: str, digest: str, commit: str) -> UpdateStatus:
        self._set_baseline(name, digest)
        return self._store_plugin_state(
            name,
            {
                "status": "up_to_date",
                "current": digest[:7],
                "latest": digest[:7],
                "last_checked": self._now(),
                "message": "",
                "source": "library",
                "conflict": False,
                "conflict_detail": "",
                "commit": commit,
            },
        )

    # --- core updates --------------------------------------------------------

    def check_core(self) -> UpdateStatus:
        with self._op_lock:
            state = self._core_state()
            repo = self.settings.repo_dir
            try:
                if not self._is_git_repo(repo):
                    return self._store_core_state(
                        {
                            "status": "error",
                            "last_checked": self._now(),
                            "message": (
                                "Репозиторий ядра не найден или не является git-репозиторием"
                            ),
                            "conflict": False,
                            "conflict_detail": "",
                        }
                    )
                branch = self._target_core_branch()
                local, remote = self._fetch_branch(repo, branch)
                dirty = self._dirty(repo)
                conflict = bool(state.get("conflict"))
                if local == remote:
                    if not dirty:
                        conflict = False
                    status = "conflict" if conflict else "up_to_date"
                else:
                    status = "conflict" if conflict else "available"
                values = {
                    "status": status,
                    "current": self._short(local),
                    "latest": self._short(remote),
                    "last_checked": self._now(),
                    "conflict": conflict,
                }
                if status == "up_to_date":
                    values["message"] = ""
                    values["conflict_detail"] = ""
                elif status == "conflict":
                    values["message"] = state.get("message") or "Конфликт при обновлении ядра"
                    values["conflict_detail"] = state.get("conflict_detail", "")
                elif status == "available":
                    values["message"] = f"Доступна новая версия ядра ({branch})"
                    values["conflict_detail"] = ""
                return self._store_core_state(values)
            except GitError as exc:
                return self._store_core_state(
                    {
                        "status": "error",
                        "last_checked": self._now(),
                        "message": f"Ошибка проверки ядра: {exc}",
                        "conflict": False,
                        "conflict_detail": "",
                    }
                )

    def _switch_core_branch(
        self, repo: Path, branch: str, remote_ref: str, *, force: bool
    ) -> str | None:
        if force:
            result = self._git(
                repo, "checkout", "--quiet", "-f", "-B", branch, remote_ref, check=False
            )
        else:
            branch_exists = (
                self._git(
                    repo, "rev-parse", "--verify", f"refs/heads/{branch}", check=False
                ).returncode
                == 0
            )
            if branch_exists:
                result = self._git(repo, "checkout", "--quiet", branch, check=False)
            else:
                result = self._git(
                    repo, "checkout", "--quiet", "-b", branch, remote_ref, check=False
                )
        if result.returncode != 0:
            return result.stderr.strip() or result.stdout.strip() or "не удалось сменить ветку"
        return None

    def update_core(self, *, force: bool = False) -> UpdateStatus:
        with self._op_lock:
            repo = self.settings.repo_dir
            if not self._is_git_repo(repo):
                return self._store_core_state(
                    {
                        "status": "error",
                        "message": "Репозиторий ядра не найден или не является git-репозиторием",
                    }
                )
            try:
                state = self._core_state()
                branch = self._target_core_branch()
                remote_ref = f"refs/remotes/origin/{branch}"
                local, remote = self._fetch_branch(repo, branch)
                dirty = self._dirty(repo)
                current_branch = self._git(
                    repo, "rev-parse", "--abbrev-ref", "HEAD"
                ).stdout.strip()
                if local == remote and not force:
                    if dirty and state.get("conflict"):
                        return self._store_core_state(
                            {
                                "status": "conflict",
                                "current": self._short(local),
                                "latest": self._short(remote),
                                "last_checked": self._now(),
                                "message": state.get("message")
                                or "Конфликт при обновлении ядра",
                                "conflict": True,
                                "conflict_detail": state.get("conflict_detail", ""),
                            }
                        )
                    return self._store_core_state(
                        {
                            "status": "up_to_date",
                            "current": self._short(local),
                            "latest": self._short(remote),
                            "last_checked": self._now(),
                            "message": "",
                            "conflict": False,
                            "conflict_detail": "",
                        }
                    )
                if current_branch != branch:
                    switch_error = self._switch_core_branch(
                        repo, branch, remote_ref, force=force
                    )
                    if switch_error is not None:
                        return self._store_core_state(
                            {
                                "status": "conflict",
                                "current": self._short(local),
                                "latest": self._short(remote),
                                "last_checked": self._now(),
                                "message": f"Конфликт при переключении на ветку {branch}",
                                "conflict": True,
                                "conflict_detail": switch_error,
                            }
                        )
                    self._git(repo, "branch", "--set-upstream-to", f"origin/{branch}")
                if force:
                    self._git(repo, "reset", "--hard", remote_ref)
                else:
                    merge = self._git(
                        repo,
                        "merge",
                        "--ff-only",
                        remote_ref,
                        check=False,
                    )
                    if merge.returncode != 0:
                        detail = merge.stderr.strip() or merge.stdout.strip() or "git merge failed"
                        return self._store_core_state(
                            {
                                "status": "conflict",
                                "current": self._short(local),
                                "latest": self._short(remote),
                                "last_checked": self._now(),
                                "message": "Конфликт при обновлении ядра",
                                "conflict": True,
                                "conflict_detail": detail,
                            }
                        )
                current = self._git(repo, "rev-parse", "HEAD").stdout.strip()
                self._store_core_state(
                    {
                        "status": "updating",
                        "current": self._short(current),
                        "latest": self._short(current),
                        "last_checked": self._now(),
                        "message": "Пересборка ядра и chipper…",
                        "conflict": False,
                        "conflict_detail": "",
                    }
                )
                try:
                    self._engine.build_image(repo / "chipper", self.settings.chipper_image)
                    self._engine.build_image(repo / "core", self.settings.core_image)
                    self._engine.replace_container(
                        self.settings.chipper_container_name,
                        self.settings.chipper_image,
                    )
                    self._self_updater.replace(self.settings.core_image)
                    self._prune_images()
                except Exception as exc:
                    logger.exception("failed to rebuild core or chipper")
                    return self._store_core_state(
                        {
                            "status": "error",
                            "message": f"Не удалось пересобрать ядро или chipper: {exc}",
                        }
                    )
                return self._store_core_state(
                    {
                        "status": "updated",
                        "current": self._short(current),
                        "latest": self._short(current),
                        "last_checked": self._now(),
                        "message": "Ядро и chipper обновлены, выполняется перезапуск ядра",
                        "conflict": False,
                        "conflict_detail": "",
                    }
                )
            except GitError as exc:
                return self._store_core_state(
                    {
                        "status": "error",
                        "last_checked": self._now(),
                        "message": f"Ошибка обновления ядра: {exc}",
                    }
                )

    def reset_core(self) -> UpdateStatus:
        return self.update_core(force=True)

    # --- plugin updates ------------------------------------------------------

    def _installed_plugins(self) -> list[str]:
        directory = self.settings.plugins_dir
        if not directory.is_dir():
            return []
        return sorted(
            entry.name
            for entry in directory.iterdir()
            if entry.is_dir() and not entry.name.startswith(".")
        )

    def _tree_digest(self, root: Path) -> str:
        digest = hashlib.sha256()
        if not root.is_dir():
            return ""
        for current_root, dirs, files in os.walk(root):
            dirs[:] = sorted(name for name in dirs if name not in IGNORED_DIRS)
            current_path = Path(current_root)
            for filename in sorted(files):
                if filename in IGNORED_FILES:
                    continue
                path = current_path / filename
                relative = path.relative_to(root).as_posix()
                digest.update(relative.encode("utf-8"))
                digest.update(b"\0")
                try:
                    digest.update(path.read_bytes())
                except OSError:
                    digest.update(b"<unreadable>")
                digest.update(b"\0")
        return digest.hexdigest()

    def _sync_tree(self, source: Path, target: Path) -> None:
        if not source.is_dir():
            raise GitError(f"источник обновления не найден: {source}")
        source_files: set[str] = set()
        for current_root, dirs, files in os.walk(source):
            dirs[:] = sorted(name for name in dirs if name not in IGNORED_DIRS)
            current_path = Path(current_root)
            for filename in files:
                if filename in IGNORED_FILES:
                    continue
                src = current_path / filename
                relative = src.relative_to(source)
                source_files.add(relative.as_posix())
                dst = target / relative
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        for current_root, dirs, files in os.walk(target):
            dirs[:] = sorted(name for name in dirs if name not in IGNORED_DIRS)
            current_path = Path(current_root)
            for filename in files:
                path = current_path / filename
                relative = path.relative_to(target).as_posix()
                if relative not in source_files and filename not in IGNORED_FILES:
                    try:
                        path.unlink()
                    except OSError:
                        # a leftover file should not abort syncing the rest of the plugin
                        pass

    def _check_library_plugin(
        self,
        name: str,
        plugin_dir: Path,
        cache: Path,
        commit: str,
    ) -> dict[str, Any]:
        remote_dir = cache / name
        if not remote_dir.is_dir():
            return {
                "status": "unavailable",
                "last_checked": self._now(),
                "message": "Плагин не входит в стандартную библиотеку",
                "source": "library",
                "conflict": False,
                "conflict_detail": "",
            }
        local_digest = self._tree_digest(plugin_dir)
        remote_digest = self._tree_digest(remote_dir)
        baseline = self._get_baseline(name)
        state = self._plugin_state(name)
        conflict = bool(state.get("conflict"))
        if local_digest == remote_digest:
            self._set_baseline(name, remote_digest)
            status = "up_to_date"
            message = ""
            conflict = False
        elif baseline is None:
            self._set_baseline(name, local_digest)
            status = "available"
            message = "Доступна новая версия плагина"
        elif remote_digest == baseline:
            status = "up_to_date"
            message = "Локальные изменения плагина не затронуты"
        elif local_digest == baseline:
            status = "available"
            message = "Доступна новая версия плагина"
        else:
            status = "conflict"
            message = "Конфликт при обновлении плагина"
            conflict = True
        values = {
            "status": "conflict" if conflict else status,
            "current": local_digest[:7],
            "latest": remote_digest[:7],
            "last_checked": self._now(),
            "message": message,
            "source": "library",
            "commit": commit,
            "conflict": conflict,
        }
        if not conflict:
            values["conflict_detail"] = ""
        elif not values.get("conflict_detail"):
            values["conflict_detail"] = state.get("conflict_detail") or (
                "Локальные изменения плагина пересекаются с обновлением"
            )
        return values

    def check_plugins(self) -> dict[str, UpdateStatus]:
        with self._op_lock:
            names = tuple(self._installed_plugins())
            now = monotonic()
            if (
                names == self._plugin_check_names
                and self._plugin_check_at > 0
                and now - self._plugin_check_at < PLUGIN_CHECK_TTL_SECONDS
            ):
                with self._lock:
                    cached = {
                        name: UpdateStatus.model_validate(self._state.plugins[name])
                        for name in names
                        if name in self._state.plugins
                    }
                if len(cached) == len(names):
                    return cached
            logger.info("checking plugin updates for %d plugins", len(names))
            cache: Path | None = None
            commit = ""
            library_error: GitError | None = None
            needs_library = any(
                not self._is_git_repo(self.settings.plugins_dir / name) for name in names
            )
            if needs_library:
                try:
                    cache, commit = self._library_cache()
                except GitError as exc:
                    library_error = exc
                    logger.warning("cannot refresh plugin library: %s", exc)
            results: dict[str, UpdateStatus] = {}
            for name in names:
                plugin_dir = self.settings.plugins_dir / name
                try:
                    if self._is_git_repo(plugin_dir):
                        local, remote, _upstream = self._fetch_plugin_git(plugin_dir)
                        state = self._plugin_state(name)
                        dirty = self._dirty(plugin_dir)
                        previous_conflict = bool(state.get("conflict"))
                        if local == remote:
                            conflict = previous_conflict and dirty
                            status = "conflict" if conflict else "up_to_date"
                        else:
                            conflict = previous_conflict
                            status = "conflict" if conflict else "available"
                        message = {
                            "available": "Доступна новая версия плагина",
                            "conflict": state.get("message")
                            or f"Конфликт при обновлении плагина {name}",
                        }.get(status, "")
                        values: dict[str, Any] = {
                            "status": status,
                            "current": self._short(local),
                            "latest": self._short(remote),
                            "last_checked": self._now(),
                            "message": message,
                            "source": "git",
                            "conflict": conflict,
                            "conflict_detail": state.get("conflict_detail", "")
                            if conflict
                            else "",
                        }
                    elif library_error is not None or cache is None:
                        values = {
                            "status": "error",
                            "last_checked": self._now(),
                            "message": f"Не удалось получить библиотеку плагинов: {library_error}",
                            "source": "library",
                            "conflict": False,
                            "conflict_detail": "",
                        }
                    else:
                        values = self._check_library_plugin(name, plugin_dir, cache, commit)
                    results[name] = self._store_plugin_state(name, values)
                except GitError as exc:
                    results[name] = self._store_plugin_state(
                        name,
                        {
                            "status": "error",
                            "last_checked": self._now(),
                            "message": f"Ошибка проверки обновлений: {exc}",
                            "conflict": False,
                            "conflict_detail": "",
                        },
                    )
            self._plugin_check_names = names
            self._plugin_check_at = monotonic()
            return results

    def _prune_images(self) -> None:
        try:
            self._engine.prune_images()
        except Exception as exc:
            logger.warning("failed to prune old images after update: %s", exc)

    def _plugin_update_lock(self, name: str) -> threading.RLock:
        with self._lock:
            lock = self._plugin_update_locks.get(name)
            if lock is None:
                lock = threading.RLock()
                self._plugin_update_locks[name] = lock
            return lock

    def _restart_plugin(self, name: str) -> str | None:
        try:
            reload_plugin = getattr(self._plugin_manager, "reload_plugin", None)
            if callable(reload_plugin):
                reload_plugin(name)
            else:
                self._plugin_manager.reload()
            self._plugin_manager.restart_plugin(name)
        except Exception as exc:
            logger.exception("failed to restart plugin %s after update", name)
            return str(exc)
        self._prune_images()
        return None

    def update_plugin(self, name: str, *, force: bool = False) -> UpdateStatus:
        with self._plugin_update_lock(name):
            with self._lock:
                self._plugin_check_at = 0.0
            plugin_dir = self.settings.plugins_dir / name
            if not plugin_dir.is_dir():
                raise PluginUpdateNotFound(name)
            logger.info("updating plugin %s (force=%s)", name, force)
            try:
                if self._is_git_repo(plugin_dir):
                    return self._update_git_plugin(name, plugin_dir, force=force)
                return self._update_library_plugin(name, plugin_dir, force=force)
            except GitError as exc:
                return self._store_plugin_state(
                    name,
                    {
                        "status": "error",
                        "last_checked": self._now(),
                        "message": f"Ошибка обновления плагина: {exc}",
                    },
                )

    def _update_git_plugin(self, name: str, plugin_dir: Path, *, force: bool) -> UpdateStatus:
        state = self._plugin_state(name)
        local, remote, upstream = self._fetch_plugin_git(plugin_dir)
        dirty = self._dirty(plugin_dir)
        if local == remote and not force:
            if dirty and state.get("conflict"):
                return self._store_plugin_state(
                    name,
                    {
                        "status": "conflict",
                        "current": self._short(local),
                        "latest": self._short(remote),
                        "last_checked": self._now(),
                        "message": state.get("message")
                        or f"Конфликт при обновлении плагина {name}",
                        "source": "git",
                        "conflict": True,
                        "conflict_detail": state.get("conflict_detail", ""),
                    },
                )
            return self._store_plugin_state(
                name,
                {
                    "status": "up_to_date",
                    "current": self._short(local),
                    "latest": self._short(remote),
                    "last_checked": self._now(),
                    "message": "",
                    "source": "git",
                    "conflict": False,
                    "conflict_detail": "",
                },
            )
        if force:
            self._git(plugin_dir, "reset", "--hard", upstream)
        else:
            merge = self._git(plugin_dir, "merge", "--ff-only", upstream, check=False)
            if merge.returncode != 0:
                detail = merge.stderr.strip() or merge.stdout.strip() or "git merge failed"
                return self._store_plugin_state(
                    name,
                    {
                        "status": "conflict",
                        "current": self._short(local),
                        "latest": self._short(remote),
                        "last_checked": self._now(),
                        "message": f"Конфликт при обновлении плагина {name}",
                        "source": "git",
                        "conflict": True,
                        "conflict_detail": detail,
                    },
                )
        current = self._git(plugin_dir, "rev-parse", "HEAD").stdout.strip()
        self._store_plugin_state(
            name,
            {
                "status": "updating",
                "current": self._short(current),
                "latest": self._short(current),
                "last_checked": self._now(),
                "message": "Пересборка и перезапуск плагина…",
                "source": "git",
                "conflict": False,
                "conflict_detail": "",
            },
        )
        error = self._restart_plugin(name)
        if error is not None:
            return self._store_plugin_state(
                name,
                {
                    "status": "error",
                    "message": f"Плагин обновлён, но перезапуск не удался: {error}",
                },
            )
        return self._store_plugin_state(
            name,
            {
                "status": "updated",
                "current": self._short(current),
                "latest": self._short(current),
                "last_checked": self._now(),
                "message": "Плагин обновлён и перезапущен",
                "source": "git",
                "conflict": False,
                "conflict_detail": "",
            },
        )

    def _update_library_plugin(
        self, name: str, plugin_dir: Path, *, force: bool
    ) -> UpdateStatus:
        cache, commit = self._library_cache()
        remote_dir = cache / name
        if not remote_dir.is_dir():
            return self._store_plugin_state(
                name,
                {
                    "status": "unavailable",
                    "last_checked": self._now(),
                    "message": "Плагин не входит в стандартную библиотеку",
                    "source": "library",
                    "conflict": False,
                    "conflict_detail": "",
                },
            )
        local_digest = self._tree_digest(plugin_dir)
        remote_digest = self._tree_digest(remote_dir)
        baseline = self._get_baseline(name)
        if not force:
            if local_digest == remote_digest:
                self._set_baseline(name, remote_digest)
                return self._store_plugin_state(
                    name,
                    {
                        "status": "up_to_date",
                        "current": remote_digest[:7],
                        "latest": remote_digest[:7],
                        "last_checked": self._now(),
                        "message": "",
                        "source": "library",
                        "conflict": False,
                        "conflict_detail": "",
                        "commit": commit,
                    },
                )
            if baseline is not None and local_digest != baseline:
                if remote_digest == baseline:
                    return self._store_plugin_state(
                        name,
                        {
                            "status": "up_to_date",
                            "current": local_digest[:7],
                            "latest": remote_digest[:7],
                            "last_checked": self._now(),
                            "message": "Локальные изменения плагина не затронуты",
                            "source": "library",
                            "conflict": False,
                            "conflict_detail": "",
                            "commit": commit,
                        },
                    )
                return self._store_plugin_state(
                    name,
                    {
                        "status": "conflict",
                        "current": local_digest[:7],
                        "latest": remote_digest[:7],
                        "last_checked": self._now(),
                        "message": f"Конфликт при обновлении плагина {name}",
                        "source": "library",
                        "conflict": True,
                        "conflict_detail": (
                            "Локальные изменения плагина пересекаются с обновлением"
                        ),
                        "commit": commit,
                    },
                )
        self._sync_tree(remote_dir, plugin_dir)
        self._set_baseline(name, remote_digest)
        self._store_plugin_state(
            name,
            {
                "status": "updating",
                "current": remote_digest[:7],
                "latest": remote_digest[:7],
                "last_checked": self._now(),
                "message": "Пересборка и перезапуск плагина…",
                "source": "library",
                "conflict": False,
                "conflict_detail": "",
                "commit": commit,
            },
        )
        error = self._restart_plugin(name)
        if error is not None:
            return self._store_plugin_state(
                name,
                {
                    "status": "error",
                    "message": f"Плагин обновлён, но перезапуск не удался: {error}",
                },
            )
        return self._store_plugin_state(
            name,
            {
                "status": "updated",
                "current": remote_digest[:7],
                "latest": remote_digest[:7],
                "last_checked": self._now(),
                "message": "Плагин обновлён и перезапущен",
                "source": "library",
                "conflict": False,
                "conflict_detail": "",
                "commit": commit,
            },
        )

    def reset_plugin(self, name: str) -> UpdateStatus:
        return self.update_plugin(name, force=True)

    # --- bulk plugin updates -------------------------------------------------

    def _plugin_resource_totals(self, name: str) -> tuple[int, int]:
        try:
            manifest = load_plugin_manifest(self.settings.plugins_dir / name)
        except ManifestError:
            return 0, 0
        resources = manifest.resources
        if resources is None:
            return 0, 0
        return resources.download_bytes(), resources.build.layers

    def _build_progress_for(self, name: str) -> Any | None:
        getter = getattr(self._plugin_manager, "build_progress", None)
        if not callable(getter):
            return None
        try:
            return getter(name)
        except Exception:
            # Progress reporting must not break the batch updater.
            return None

    def _start_batch_locked(
        self,
        targets: list[str],
        *,
        force: bool,
        empty_message: str,
    ) -> BulkUpdateStatus:
        totals = {
            name: (0, 0) if name == "core" else self._plugin_resource_totals(name)
            for name in targets
        }
        now = self._now()
        self._batch = _BatchUpdate(
            status="running" if targets else "done",
            targets=targets,
            totals=totals,
            force=force,
            started_at=now,
            finished_at=None if targets else now,
            last_sample_at=monotonic(),
            message="" if targets else empty_message,
        )
        if not targets:
            return self._batch_status_locked()
        thread = threading.Thread(
            target=self._batch_update_worker,
            args=(list(targets), force),
            name="wirepod-plugin-update-all",
            daemon=True,
        )
        thread.start()
        return self._batch_status_locked()

    def start_update_all(self) -> BulkUpdateStatus:
        with self._batch_lock:
            if self._batch.status == "running":
                return self._batch_status_locked()
        try:
            checked = self.check_plugins()
        except Exception as exc:
            logger.warning("cannot check plugins before bulk update: %s", exc)
            checked = {}
        targets = sorted(
            name for name, status in checked.items() if status.status == "available"
        )
        with self._batch_lock:
            if self._batch.status == "running":
                return self._batch_status_locked()
            return self._start_batch_locked(
                targets, force=False, empty_message="Нет доступных обновлений"
            )

    def resolve_conflicts(self, targets: list[str]) -> BulkUpdateStatus:
        requested: list[str] = []
        for raw in targets:
            name = raw.strip()
            if not name or name in requested:
                continue
            if name == "core":
                requested.append(name)
            elif PLUGIN_NAME_RE.match(name) and (self.settings.plugins_dir / name).is_dir():
                requested.append(name)
        ordered = sorted(name for name in requested if name != "core")
        if "core" in requested:
            ordered.append("core")
        with self._batch_lock:
            if self._batch.status == "running":
                return BulkUpdateStatus(
                    status="error",
                    message="Уже выполняется другое массовое обновление",
                )
            return self._start_batch_locked(
                ordered, force=True, empty_message="Нет конфликтов для сброса"
            )

    def _batch_update_worker(self, targets: list[str], force: bool = False) -> None:
        plugin_targets = [name for name in targets if name != "core"]
        threads: list[threading.Thread] = []
        for name in plugin_targets:
            thread = threading.Thread(
                target=self._batch_update_item,
                args=(name, force),
                name=f"wirepod-plugin-update-{name}",
                daemon=True,
            )
            threads.append(thread)
            thread.start()
        for thread in threads:
            thread.join()
        if "core" in targets:
            with self._batch_lock:
                self._batch.active.add("core")
                self._batch.current = sorted(self._batch.active)[0]
            ok = False
            try:
                result = self.update_core(force=True)
                ok = result.status in ("updated", "up_to_date")
            except Exception:
                logger.exception("conflict reset failed for core")
            with self._batch_lock:
                self._batch.finished["core"] = ok
                if not ok:
                    self._batch.failed.add("core")
                self._batch.active.discard("core")
                self._batch.current = (
                    sorted(self._batch.active)[0] if self._batch.active else None
                )
        with self._batch_lock:
            self._batch.current = None
            self._batch.finished_at = self._now()
            if self._batch.failed:
                self._batch.status = "error"
                self._batch.message = (
                    "Не удалось обновить: " + ", ".join(sorted(self._batch.failed))
                )
            else:
                self._batch.status = "done"
                self._batch.message = "Очередь обновления завершена"

    def _batch_update_item(self, name: str, force: bool = False) -> None:
        with self._batch_lock:
            self._batch.active.add(name)
            self._batch.current = sorted(self._batch.active)[0]
        ok = False
        try:
            result = self.update_plugin(name, force=force)
            ok = result.status in ("updated", "up_to_date")
        except Exception:
            logger.exception("bulk update failed for plugin %s", name)
        totals = self._plugin_resource_totals(name)
        with self._batch_lock:
            self._batch.finished[name] = ok
            if not ok:
                self._batch.failed.add(name)
            if totals != (0, 0) or self._batch.totals.get(name, (0, 0)) == (0, 0):
                self._batch.totals[name] = totals
            self._batch.active.discard(name)
            self._batch.current = sorted(self._batch.active)[0] if self._batch.active else None

    def update_all_status(self) -> BulkUpdateStatus:
        with self._batch_lock:
            return self._batch_status_locked()

    def _batch_status_locked(self) -> BulkUpdateStatus:
        batch = self._batch
        bytes_total = 0
        layers_total = 0
        bytes_done = 0
        layers_done = 0
        active_plugins = sorted(batch.active)
        for name in batch.targets:
            total_bytes, total_layers = batch.totals.get(name, (0, 0))
            bytes_total += total_bytes
            layers_total += total_layers
            if name in batch.finished or name in batch.failed:
                bytes_done += total_bytes
                layers_done += total_layers
            elif name in batch.active:
                progress = self._build_progress_for(name)
                if progress is not None and getattr(progress, "active", False):
                    bytes_done += min(total_bytes, max(0, int(progress.bytes_done)))
                    layers_done += min(total_layers, max(0, int(progress.layers_done)))
        bytes_done = min(bytes_total, bytes_done)
        layers_done = min(layers_total, layers_done)
        bytes_left = max(0, bytes_total - bytes_done)
        layers_left = max(0, layers_total - layers_done)
        running = batch.status == "running"
        speed = 0.0
        if running:
            now = monotonic()
            if now - batch.last_sample_at >= 0.05:
                elapsed = now - batch.last_sample_at
                delta = max(0, bytes_done - batch.last_bytes_done)
                instant = delta / elapsed / (1024 * 1024)
                if batch.speed_mbps > 0:
                    speed = round(batch.speed_mbps * 0.5 + instant * 0.5, 3)
                else:
                    speed = round(instant, 3)
                batch.speed_mbps = speed
            else:
                speed = batch.speed_mbps
            batch.last_sample_at = now
            batch.last_bytes_done = bytes_done
        eta_seconds = None
        if running and speed > 0 and bytes_left > 0:
            eta_seconds = round(bytes_left / (speed * 1024 * 1024), 1)
        completed = sum(1 for ok in batch.finished.values() if ok)
        failed = len(batch.failed)
        return BulkUpdateStatus(
            status=batch.status,
            total=len(batch.targets),
            completed=completed,
            failed=failed,
            current=batch.current,
            targets=list(batch.targets),
            active_plugins=active_plugins,
            failed_plugins=sorted(batch.failed),
            bytes_total=bytes_total,
            bytes_done=bytes_done,
            bytes_left=bytes_left,
            speed_mbps=round(speed, 3),
            layers_total=layers_total,
            layers_done=layers_done,
            layers_left=layers_left,
            eta_seconds=eta_seconds,
            message=batch.message,
            started_at=batch.started_at,
            finished_at=batch.finished_at,
        )

    # --- scheduled auto update ----------------------------------------------

    def auto_update(self) -> None:
        with self._op_lock:
            settings = self.overview().settings
            if settings.plugins_auto_update:
                results = self.check_plugins()
                for name, status in results.items():
                    if status.status == "available":
                        try:
                            self.update_plugin(name)
                        except Exception:
                            logger.exception("auto update failed for plugin %s", name)
            if settings.core_auto_update:
                status = self.check_core()
                if status.status == "available":
                    self.update_core()


def _readme_description(plugin_dir: Path) -> str:
    readme = plugin_dir / "README.md"
    if not readme.is_file():
        return ""
    try:
        lines = readme.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    paragraph: list[str] = []
    started = False
    for raw in lines:
        line = raw.strip()
        if not line:
            if started:
                break
            continue
        if line.startswith(("#", "![", "[![", "<", "```", "|", "---")):
            if started:
                break
            continue
        started = True
        paragraph.append(line)
    if not paragraph:
        return ""
    text = " ".join(paragraph)
    text = re.sub(r"[*_`]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > 220:
        text = text[:217].rstrip() + "…"
    return text


class NightlyScheduler:
    """Runs callback once per night at a random time inside [start_hour, end_hour)."""

    def __init__(
        self,
        callback: Callable[[], None],
        *,
        start_hour: int = 3,
        end_hour: int = 4,
        rng: random.Random | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._callback = callback
        self._start_hour = start_hour
        self._end_hour = end_hour
        self._rng = rng or random.Random()
        self._now = now or datetime.now
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @staticmethod
    def next_run(
        now: datetime | None = None,
        rng: Any = None,
        *,
        start_hour: int = 3,
        end_hour: int = 4,
    ) -> datetime:
        current = now or datetime.now()
        random_source = rng or random
        window_seconds = max(1, (end_hour - start_hour) * 3600)
        offset = int(random_source.random() * window_seconds)
        start = datetime.combine(current.date(), time(hour=start_hour))
        candidate = start + timedelta(seconds=offset)
        if candidate <= current:
            start = datetime.combine(current.date() + timedelta(days=1), time(hour=start_hour))
            candidate = start + timedelta(seconds=offset)
        return candidate

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._loop, name="wirepod-nightly-update", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            target = self.next_run(
                self._now(),
                self._rng,
                start_hour=self._start_hour,
                end_hour=self._end_hour,
            )
            delay = max(0.0, (target - self._now()).total_seconds())
            if self._stop.wait(delay):
                return
            if self._stop.is_set():
                return
            try:
                self._callback()
            except Exception:
                logger.exception("nightly auto-update failed")
