import io
import struct
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image, PngImagePlugin

from app.services.branding import BrandingFiles, decode_banner, normalize_banner, normalize_branding


def image_bytes(fmt: str, size: tuple[int, int] = (32, 16)) -> bytes:
    image = Image.new("RGBA", size, (50, 100, 150, 100))
    if fmt == "JPEG":
        image = image.convert("RGB")
    output = io.BytesIO()
    image.save(output, format=fmt)
    return output.getvalue()


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_logo_formats(fmt: str) -> None:
    result = normalize_branding(image_bytes(fmt), "logo")
    image = Image.open(io.BytesIO(result))
    assert image.format == "PNG" and image.size == (32, 16)
    if fmt != "JPEG":
        assert image.getpixel((0, 0))[3] == 100


def test_favicon_ico_and_padding() -> None:
    source = Image.new("RGBA", (256, 256), (255, 0, 0, 120))
    data = io.BytesIO()
    source.save(data, format="ICO", sizes=[(16, 16), (32, 32), (256, 256)])
    result = Image.open(io.BytesIO(normalize_branding(data.getvalue(), "favicon")))
    assert result.size == (64, 64)
    result = Image.open(io.BytesIO(normalize_branding(image_bytes("PNG"), "favicon")))
    assert result.getpixel((0, 0))[3] == 0


@pytest.mark.parametrize("data", [b"", b"<svg/>", b"<html>not an image</html>", b"PK0000"])
def test_invalid_images(data: bytes) -> None:
    with pytest.raises(ValueError):
        normalize_branding(data, "logo")


def test_dimensions_animation_and_metadata() -> None:
    with pytest.raises(ValueError):
        normalize_branding(image_bytes("PNG", (2049, 1)), "logo")
    with pytest.raises(ValueError):
        normalize_branding(image_bytes("PNG", (513, 1)), "favicon")
    data = io.BytesIO()
    image = Image.new("RGBA", (8, 8))
    image.save(data, format="PNG", save_all=True,
               append_images=[Image.new("RGBA", (8, 8), "red")])
    with pytest.raises(ValueError):
        normalize_branding(data.getvalue(), "logo")
    data = io.BytesIO()
    info = PngImagePlugin.PngInfo()
    info.add_text("secret", "private metadata")
    image.save(data, format="PNG", pnginfo=info)
    assert not Image.open(io.BytesIO(normalize_branding(data.getvalue(), "logo"))).info


def test_storage_symlinks(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "root"
    root.mkdir()
    (root / "branding").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        BrandingFiles(root).write("a"*32 + ".png", b"PNG")
    assert not list(outside.iterdir())


def test_ico_embedded_dimensions_are_checked_before_decode() -> None:
    payload = image_bytes("PNG", (513, 1))
    data = b"\x00\x00\x01\x00\x01\x00" + struct.pack(
        "<BBBBHHII", 16, 16, 0, 0, 1, 32, len(payload), 22
    ) + payload
    with pytest.raises(ValueError, match="dimensions"):
        normalize_branding(data, "favicon")


def test_storage_file_symlink_and_traversal(tmp_path: Path) -> None:
    files = BrandingFiles(tmp_path)
    target = tmp_path / "secret"
    target.write_bytes(b"private")
    (tmp_path / "branding").mkdir()
    name = "a"*32 + ".png"
    (tmp_path / "branding" / name).symlink_to(target)
    with pytest.raises(OSError):
        files.read(name)
    with pytest.raises(FileNotFoundError):
        files.read("../secret")
    files.cleanup(set())
    assert target.read_bytes() == b"private"


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_banner_normalization(fmt: str) -> None:
    result = normalize_banner(image_bytes(fmt, (400, 100)))
    image = Image.open(io.BytesIO(result))
    assert image.format == "JPEG" and image.size == (1600, 400)
    assert len(result) <= 1024 * 1024
    assert "exif" not in image.info and "icc_profile" not in image.info


def test_banner_rejects_bad_dimensions_animation_and_corruption() -> None:
    for data in (b"", b"<svg/>", image_bytes("PNG", (200, 100)),
                 image_bytes("PNG", (4100, 1025)), image_bytes("JPEG", (400, 100))[:100]):
        with pytest.raises(ValueError):
            normalize_banner(data)
    data = io.BytesIO()
    image = Image.new("RGBA", (40, 10))
    image.save(data, format="PNG", save_all=True, append_images=[Image.new("RGBA", image.size)])
    with pytest.raises(ValueError):
        normalize_banner(data.getvalue())
    data = io.BytesIO()
    info = PngImagePlugin.PngInfo()
    info.add_text("secret", "private metadata")
    image.save(data, format="PNG", pnginfo=info)
    assert "secret" not in Image.open(io.BytesIO(normalize_banner(data.getvalue()))).info


def test_banner_decoder_timeout_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def timeout(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("decoder", 12)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(OSError, match="decoder unavailable"):
        decode_banner(b"image")


def test_banner_decoder_platform_protection(monkeypatch: pytest.MonkeyPatch) -> None:
    data = image_bytes("PNG", (400, 100))
    if sys.platform == "linux":
        assert Image.open(io.BytesIO(decode_banner(data))).size == (1600, 400)
    else:
        monkeypatch.setenv("APP_ENV", "production")
        with pytest.raises(OSError, match="decoder failed"):
            decode_banner(data)
        monkeypatch.delenv("APP_ENV")
        with pytest.raises(OSError, match="decoder failed"):
            decode_banner(data)
        if sys.platform == "darwin":
            monkeypatch.setenv("APP_ENV", "development")
            assert Image.open(io.BytesIO(decode_banner(data))).size == (1600, 400)
