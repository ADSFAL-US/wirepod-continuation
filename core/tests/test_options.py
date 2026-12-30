from __future__ import annotations

import json

import pytest
from app.manifests import load_plugin_manifest
from app.options import OptionsStore
from conftest import write_plugin

OPTION_SCHEMA = [
    {
        "key": "theme",
        "label": "Theme",
        "type": "select",
        "choices": ["dark", "light"],
        "default": "dark",
    },
    {"key": "retries", "label": "Retries", "type": "number", "default": 3},
    {"key": "enabled", "label": "Enabled", "type": "boolean", "default": True},
    {"key": "name", "label": "Name", "type": "string", "default": "wirepod"},
]


@pytest.fixture
def manifest(settings):
    directory = write_plugin(settings.plugins_dir, "demo", options=OPTION_SCHEMA)
    return load_plugin_manifest(directory)


def test_get_returns_defaults(settings, manifest):
    store = OptionsStore(settings.data_dir)

    assert store.get(manifest) == {
        "theme": "dark",
        "retries": 3,
        "enabled": True,
        "name": "wirepod",
    }


def test_update_persists_and_merges(settings, manifest):
    store = OptionsStore(settings.data_dir)

    updated = store.update(manifest, {"theme": "light", "retries": 10})

    assert updated["theme"] == "light"
    assert updated["retries"] == 10
    assert updated["enabled"] is True
    assert OptionsStore(settings.data_dir).get(manifest) == updated
    saved = json.loads((settings.data_dir / "options" / "demo.json").read_text(encoding="utf-8"))
    assert saved["theme"] == "light"


def test_update_rejects_unknown_option(settings, manifest):
    store = OptionsStore(settings.data_dir)

    with pytest.raises(ValueError, match="unknown options"):
        store.update(manifest, {"missing": 1})


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("theme", "blue"),
        ("retries", "ten"),
        ("retries", True),
        ("enabled", 1),
        ("name", 42),
    ],
)
def test_update_rejects_wrong_types(settings, manifest, key, value):
    store = OptionsStore(settings.data_dir)

    with pytest.raises(ValueError):
        store.update(manifest, {key: value})


def test_corrupted_saved_file_falls_back_to_defaults(settings, manifest):
    path = settings.data_dir / "options" / "demo.json"
    path.parent.mkdir(parents=True)
    path.write_text("{broken", encoding="utf-8")

    assert OptionsStore(settings.data_dir).get(manifest)["theme"] == "dark"


def test_textarea_option_accepts_multiline_string(settings):
    directory = write_plugin(
        settings.plugins_dir,
        "demo",
        options=[
            {
                "key": "ssh_key",
                "label": "SSH key",
                "type": "textarea",
                "default": "",
                "secret": True,
            }
        ],
    )
    manifest = load_plugin_manifest(directory)
    store = OptionsStore(settings.data_dir)
    key = "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----"

    updated = store.update(manifest, {"ssh_key": key})

    assert updated["ssh_key"] == key
    assert OptionsStore(settings.data_dir).get(manifest)["ssh_key"] == key
    with pytest.raises(ValueError):
        store.update(manifest, {"ssh_key": 123})
