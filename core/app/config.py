from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PLUGINS_DIR = Path("/app/plugins")
DEFAULT_DATA_DIR = Path("/app/data")
DEFAULT_REPO_DIR = Path("/repo")
DEFAULT_NETWORK = "wirepod"
DEFAULT_PLUGIN_PORT = 8000
DEFAULT_CORE_URL = "http://core:8000"
DEFAULT_HOST_CORE_URL = "http://127.0.0.1:8000"
DEFAULT_CHIPPER_URL = "http://127.0.0.1:8080"
DEFAULT_CORE_BRANCH = "main"
DEFAULT_CORE_IMAGE = "wirepod/vectorpod-core:local"
DEFAULT_CORE_CONTAINER = "vectorpod-core"
DEFAULT_CHIPPER_IMAGE = "wirepod/chipper:local"
DEFAULT_CHIPPER_CONTAINER = "chipper"
DEFAULT_PLUGIN_LIBRARY_URL = (
    "https://github.com/ADSFAL-US/wirepod-continuation-base-plugins-library.git"
)
DEFAULT_PLUGIN_LIBRARY_BRANCH = "main"
DEFAULT_DOH_URL = "https://1.1.1.1/dns-query,https://8.8.8.8/resolve"
DEFAULT_HOST_ROOT = Path("/host")


@dataclass(frozen=True)
class Settings:
    plugins_dir: Path = DEFAULT_PLUGINS_DIR
    data_dir: Path = DEFAULT_DATA_DIR
    network_name: str = DEFAULT_NETWORK
    plugin_port: int = DEFAULT_PLUGIN_PORT
    core_url: str = DEFAULT_CORE_URL
    host_core_url: str = DEFAULT_HOST_CORE_URL
    chipper_url: str = DEFAULT_CHIPPER_URL
    repo_dir: Path = DEFAULT_REPO_DIR
    core_branch: str = DEFAULT_CORE_BRANCH
    core_image: str = DEFAULT_CORE_IMAGE
    core_container_name: str = DEFAULT_CORE_CONTAINER
    chipper_image: str = DEFAULT_CHIPPER_IMAGE
    chipper_container_name: str = DEFAULT_CHIPPER_CONTAINER
    plugin_library_url: str = DEFAULT_PLUGIN_LIBRARY_URL
    plugin_library_branch: str = DEFAULT_PLUGIN_LIBRARY_BRANCH
    doh_url: str = DEFAULT_DOH_URL
    host_root: Path = DEFAULT_HOST_ROOT

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            plugins_dir=Path(os.environ.get("WIREPOD_PLUGINS_DIR", str(DEFAULT_PLUGINS_DIR))),
            data_dir=Path(os.environ.get("WIREPOD_DATA_DIR", str(DEFAULT_DATA_DIR))),
            network_name=os.environ.get("WIREPOD_NETWORK", DEFAULT_NETWORK),
            plugin_port=int(os.environ.get("WIREPOD_PLUGIN_PORT", str(DEFAULT_PLUGIN_PORT))),
            core_url=os.environ.get("WIREPOD_CORE_URL", DEFAULT_CORE_URL),
            host_core_url=os.environ.get("WIREPOD_HOST_CORE_URL", DEFAULT_HOST_CORE_URL),
            chipper_url=os.environ.get("WIREPOD_CHIPPER_URL", DEFAULT_CHIPPER_URL),
            repo_dir=Path(os.environ.get("WIREPOD_REPO_DIR", str(DEFAULT_REPO_DIR))),
            core_branch=os.environ.get("WIREPOD_CORE_BRANCH", DEFAULT_CORE_BRANCH),
            core_image=os.environ.get("WIREPOD_CORE_IMAGE", DEFAULT_CORE_IMAGE),
            core_container_name=os.environ.get(
                "WIREPOD_CORE_CONTAINER", DEFAULT_CORE_CONTAINER
            ),
            chipper_image=os.environ.get("WIREPOD_CHIPPER_IMAGE", DEFAULT_CHIPPER_IMAGE),
            chipper_container_name=os.environ.get(
                "WIREPOD_CHIPPER_CONTAINER", DEFAULT_CHIPPER_CONTAINER
            ),
            plugin_library_url=os.environ.get(
                "WIREPOD_PLUGIN_LIBRARY_URL", DEFAULT_PLUGIN_LIBRARY_URL
            ),
            plugin_library_branch=os.environ.get(
                "WIREPOD_PLUGIN_LIBRARY_BRANCH", DEFAULT_PLUGIN_LIBRARY_BRANCH
            ),
            doh_url=os.environ.get("WIREPOD_DOH_URL", DEFAULT_DOH_URL),
            host_root=Path(os.environ.get("WIREPOD_HOST_ROOT", str(DEFAULT_HOST_ROOT))),
        )
