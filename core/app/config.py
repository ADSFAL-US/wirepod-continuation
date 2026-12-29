from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PLUGINS_DIR = Path("/app/plugins")
DEFAULT_DATA_DIR = Path("/app/data")
DEFAULT_NETWORK = "wirepod"
DEFAULT_PLUGIN_PORT = 8000
DEFAULT_CORE_URL = "http://core:8000"
DEFAULT_HOST_CORE_URL = "http://127.0.0.1:8000"
DEFAULT_CHIPPER_URL = "http://127.0.0.1:8080"


@dataclass(frozen=True)
class Settings:
    plugins_dir: Path = DEFAULT_PLUGINS_DIR
    data_dir: Path = DEFAULT_DATA_DIR
    network_name: str = DEFAULT_NETWORK
    plugin_port: int = DEFAULT_PLUGIN_PORT
    core_url: str = DEFAULT_CORE_URL
    host_core_url: str = DEFAULT_HOST_CORE_URL
    chipper_url: str = DEFAULT_CHIPPER_URL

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
        )
