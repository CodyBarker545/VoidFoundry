"""Image checks, re-encoding and storage (T-WB-2a). Images are built in memory: no session, no Git."""
import base64
import io
import random

import pytest
from PIL import Image

from backend.app import attachments as at


def image_bytes(kind="PNG", size=(40, 30), mode="RGB", color=(200, 10, 10), **save):
    out = io.BytesIO()
    Image.new(mode, size, color).save(out, kind, **save)
    return out.getvalue()


def noise(size, seed=1):
    rng = random.Random(seed)
    image = Image.new("RGB", size)
    image.putdata([(rng.randrange(256), rng.randrange(256), rng.randrange(256)) for _ in range(size[0] * size[1])])
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def refused(declared, raw):
    with pytest.raises(at.AttachmentError) as caught:
        at.process(declared, raw)
    return caught.value.status, caught.value.code


@pytest.mark.parametrize("kind,media", [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp"),
                                        ("GIF", "image/gif")])
def test_the_four_types_are_identified_by_content_and_stored_as_png_or_jpeg(kind, media):
    stored = at.process(media, image_bytes(kind))
    assert stored.media_type == "image/jpeg" and (stored.width, stored.height) == (40, 30)
    assert stored.sha256 == at.digest(stored.data) and Image.open(io.BytesIO(stored.data)).format == "JPEG"


def test_content_decides_the_type_not_the_declaration():
    assert refused("image/jpeg", image_bytes("PNG")) == (422, "media_type_mismatch")
    assert refused("image/png", b"not an image at all") == (422, "unsupported_image")
    assert refused("image/png", image_bytes("PNG")[:-40]) == (422, "unsupported_image")  # truncated
    assert refused("image/png", b"") == (422, "unsupported_image")
    assert refused("image/png", image_bytes("BMP")) == (422, "unsupported_image")  # an image, but not one of the four


def test_metadata_is_removed_and_orientation_is_applied():
    exif = Image.Exif()
    exif[0x010F] = "SyntheticCamera"
    exif[0x0112] = 6  # rotate 90 degrees when displayed
    raw = image_bytes("JPEG", size=(40, 20), exif=exif, comment=b"secret note")
    assert b"SyntheticCamera" in raw
    stored = at.process("image/jpeg", raw)
    assert b"SyntheticCamera" not in stored.data and b"secret note" not in stored.data
    assert not Image.open(io.BytesIO(stored.data)).getexif()
    assert (stored.width, stored.height) == (20, 40)


def test_png_text_chunks_and_profile_are_removed_and_transparency_keeps_png():
    source = Image.new("RGBA", (16, 16), (1, 2, 3, 0))
    out = io.BytesIO()
    from PIL.PngImagePlugin import PngInfo
    info = PngInfo()
    info.add_text("Comment", "synthetic-text-chunk")
    source.save(out, "PNG", pnginfo=info)
    assert b"synthetic-text-chunk" in out.getvalue()
    stored = at.process("image/png", out.getvalue())
    assert stored.media_type == "image/png" and b"synthetic-text-chunk" not in stored.data
    assert Image.open(io.BytesIO(stored.data)).getpixel((0, 0))[3] == 0


def test_gif_keeps_only_its_first_frame():
    frames = [Image.new("RGB", (10, 10), color) for color in ((255, 0, 0), (0, 0, 255))]
    out = io.BytesIO()
    frames[0].save(out, "GIF", save_all=True, append_images=frames[1:])
    stored = at.process("image/gif", out.getvalue())
    result = Image.open(io.BytesIO(stored.data))
    assert getattr(result, "n_frames", 1) == 1 and result.getpixel((5, 5))[0] > 200 and result.getpixel((5, 5))[2] < 60


def test_large_images_are_scaled_to_1568_and_the_limits_refuse():
    assert at.process("image/png", image_bytes("PNG", size=(3136, 1000))).width == 1568
    assert (at.process("image/png", image_bytes("PNG", size=(3136, 1000))).height) == 500
    assert refused("image/png", image_bytes("PNG", size=(8001, 4))) == (413, "too_large")
    assert at.process("image/png", image_bytes("PNG", size=(8000, 4))).width == 1568
    assert refused("image/png", b"\0" * (at.MAX_UPLOAD + 1)) == (413, "too_large")


def test_a_result_over_the_message_limit_is_shrunk_until_it_fits():
    stored = at.process("image/png", noise((1200, 1200)))
    assert len(stored.data) <= at.MAX_TOTAL and stored.width < 1200


def test_base64_is_strict_and_bounded():
    raw = image_bytes("PNG")
    assert at.decode(base64.b64encode(raw).decode()) == raw
    for bad in ("###", "abc"):
        with pytest.raises(at.AttachmentError) as caught:
            at.decode(bad)
        assert (caught.value.status, caught.value.code) == (422, "malformed")
    with pytest.raises(at.AttachmentError) as caught:
        at.decode("A" * (at.MAX_BASE64 + 4))
    assert (caught.value.status, caught.value.code) == (413, "too_large")


def test_storage_is_content_addressed_atomic_and_verified(tmp_path):
    storage = at.Storage(tmp_path / "attachments")
    stored = at.process("image/png", image_bytes("PNG"))
    storage.save(stored)
    storage.save(stored)  # idempotent
    assert sorted(p.name for p in (tmp_path / "attachments").iterdir()) == [f"{stored.sha256}.jpg"]
    assert storage.load(stored.sha256, stored.media_type) == stored.data
    (tmp_path / "attachments" / f"{stored.sha256}.jpg").write_bytes(b"tampered")
    assert storage.load(stored.sha256, stored.media_type) is None
    assert storage.load("../" * 20 + "x" * 40, "image/jpeg") is None
    assert storage.load(stored.sha256, "image/gif") is None


def test_shrinking_works_on_the_same_small_image_not_the_full_size_original(monkeypatch):
    seen = []
    real = at.encode

    def spy(image, alpha, quality=at.JPEG_QUALITY):
        seen.append((id(image), image.size))
        return real(image, alpha, quality)

    monkeypatch.setattr(at, "encode", spy)
    at.process("image/png", noise((1200, 1200)))
    assert len(seen) > 1 and len({i for i, _ in seen}) == 1  # one object, resized in place
    assert all(a[1][0] > b[1][0] for a, b in zip(seen, seen[1:]))


def test_jpeg_is_decoded_at_reduced_scale_and_other_formats_are_not_parsed():
    stored = at.process("image/jpeg", image_bytes("JPEG", size=(6000, 4000)))
    assert (stored.width, stored.height) == (1568, 1045)
    assert refused("image/png", b"%PDF-1.4 not an image") == (422, "unsupported_image")
    assert refused("image/png", b"BM" + b"\0" * 60) == (422, "unsupported_image")
