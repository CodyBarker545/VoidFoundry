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
    stored = at.process("image/jpeg", image_bytes("JPEG", size=(4000, 3000)))
    assert (stored.width, stored.height) == (1568, 1176)
    assert refused("image/png", b"%PDF-1.4 not an image") == (422, "unsupported_image")
    assert refused("image/png", b"BM" + b"\0" * 60) == (422, "unsupported_image")


def test_pixel_cap_accepts_the_exact_limit_and_refuses_one_pixel_over_before_any_decoding(monkeypatch):
    limit = image_bytes("PNG", size=(4096, 4096), mode="L", color=0)  # solid greyscale: tiny bytes, 16,777,216 pixels
    over = image_bytes("PNG", size=(4097, 4096), mode="L", color=0)
    assert at.MAX_PIXELS == 4096 * 4096 and len(limit) < 100_000 and len(over) < 100_000

    def no_decoding(self, *args):
        pytest.fail("decoded before the size check")

    with monkeypatch.context() as patched:
        patched.setattr("PIL.ImageFile.ImageFile.load", no_decoding)
        with pytest.raises(at.AttachmentError) as caught:
            at.process("image/png", over)
    assert (caught.value.status, caught.value.code) == (413, "too_large")
    assert "4097 x 4096" in caught.value.detail and "16,777,216" in caught.value.detail
    assert "Resize" in caught.value.detail
    assert at.process("image/png", limit).width == 1568  # exactly at the limit: accepted and processed


def test_sixteen_bit_greyscale_is_scaled_to_eight_bits_not_clipped():
    out = io.BytesIO()
    Image.new("I;16", (20, 10), 40000).save(out, "PNG")  # clipping to 8 bits would give white
    stored = at.process("image/png", out.getvalue())
    value = Image.open(io.BytesIO(stored.data)).convert("L").getpixel((5, 5))
    assert abs(value - 40000 / 256) <= 3


def test_save_repairs_a_corrupt_file_and_start_removes_old_temporary_files(tmp_path):
    import os
    import time
    root = tmp_path / "attachments"
    storage = at.Storage(root)
    stored = at.process("image/png", image_bytes("PNG"))
    storage.save(stored)
    target = root / f"{stored.sha256}.jpg"
    target.write_bytes(b"corrupt")
    assert storage.load(stored.sha256, stored.media_type) is None
    storage.save(stored)  # a file that does not match its hash is replaced
    assert storage.load(stored.sha256, stored.media_type) == stored.data
    assert [p.name for p in root.iterdir()] == [target.name]  # no temporary file is left
    old, fresh, other = root / "save-old.tmp", root / "save-new.tmp", root / "notes.tmp"
    for leftover in (old, fresh, other):
        leftover.write_bytes(b"x")
    past = time.time() - 3600
    os.utime(old, (past, past))
    os.utime(other, (past, past))
    at.Storage.swept.discard(root)
    at.Storage(root)
    assert not old.exists() and fresh.exists() and other.exists()  # only old save-*.tmp files, only in this folder


def test_jpeg_draft_is_called_and_shrinks_the_decode_before_resizing(monkeypatch):
    from PIL import JpegImagePlugin
    original = JpegImagePlugin.JpegImageFile.draft
    calls = []

    def spy(self, mode, size):
        before = self.size
        result = original(self, mode, size)
        calls.append((before, self.size))
        return result

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "draft", spy)
    at.process("image/jpeg", image_bytes("JPEG", size=(4096, 4096)))
    assert calls[0] == ((4096, 4096), (2048, 2048))  # decoded at half scale (both sides stay above 1568), resized after


def test_a_failed_sweep_is_retried_by_the_next_storage_and_a_finished_one_is_not_repeated(tmp_path, monkeypatch):
    from pathlib import Path
    root = tmp_path / "attachments"
    root.mkdir()
    at.Storage.swept.discard(root)
    real_glob, runs = Path.glob, []

    def failing(self, pattern):
        if self == root:
            runs.append("fail")
            raise OSError("sweep failed")
        return real_glob(self, pattern)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "glob", failing)
        at.Storage(root)  # never raises
    assert runs == ["fail"] and root not in at.Storage.swept

    def counting(self, pattern):
        if self == root:
            runs.append("ok")
        return real_glob(self, pattern)

    monkeypatch.setattr(Path, "glob", counting)
    at.Storage(root)  # retried, finishes
    at.Storage(root)  # already swept: not run again
    assert runs == ["fail", "ok"] and root in at.Storage.swept
    at.Storage.swept.discard(root)
