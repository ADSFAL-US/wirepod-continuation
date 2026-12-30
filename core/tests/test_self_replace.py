from __future__ import annotations

from app.self_replace import prune_dangling_images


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


def test_prune_dangling_images_warns_on_error(capsys) -> None:
    client = FakeClient(error=RuntimeError("prune boom"))

    prune_dangling_images(client)

    assert "prune boom" in capsys.readouterr().err
