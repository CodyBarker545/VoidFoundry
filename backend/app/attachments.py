"""Image attachments for workbench sessions (docs/AGENT_RUNTIME.md §9).

An upload is identified by its content (never its declared type or file name), decoded, scaled down
and re-encoded, which drops EXIF, ICC profiles, text chunks and every GIF frame after the first.
The stored bytes live under platform storage keyed by SHA-256, beside the platform database, and
are never written into a project. The session link is the `attachment.uploaded` event.
"""
import base64
import binascii
import hashlib
import io
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

MEDIA = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp", "GIF": "image/gif"}
EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg"}
MAX_UPLOAD = 5 * 1024 * 1024  # decoded bytes
MAX_BASE64 = (MAX_UPLOAD + 2) // 3 * 4
MAX_SIDE = 8000  # pixels, per side, of the upload
MAX_PIXELS = 16_777_216  # width x height of the upload, checked from the header before any decoding
LONGEST = 1568  # pixels, longest side of the stored image
JPEG_QUALITY = 85
MAX_COUNT = 4  # images per message (the adapters' limit)
MAX_TOTAL = 512 * 1024  # stored bytes per message (the adapters' limit)


class AttachmentError(Exception):
    def __init__(self, status: int, code: str, detail: str):
        super().__init__(code)
        self.status, self.code, self.detail = status, code, detail


@dataclass(frozen=True)
class Stored:
    media_type: str
    data: bytes
    sha256: str
    width: int
    height: int


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def decode(text: str) -> bytes:
    if len(text) > MAX_BASE64:
        raise AttachmentError(413, "too_large", "The image is larger than 5 MiB")
    try:
        raw = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise AttachmentError(422, "malformed", "The image data is not valid base64") from None
    if len(raw) > MAX_UPLOAD:
        raise AttachmentError(413, "too_large", "The image is larger than 5 MiB")
    return raw


def too_many_pixels(size: tuple[int, int]) -> AttachmentError:
    return AttachmentError(413, "too_large", f"The image is {size[0]} x {size[1]} pixels ({size[0] * size[1]:,}), "
                           f"more than the limit of {MAX_PIXELS:,} pixels. Resize the image and upload it again.")


def encode(image: Image.Image, alpha: bool, quality: int = JPEG_QUALITY) -> tuple[str, bytes]:
    image.info.clear()  # comments, ICC profiles, EXIF and PNG text never reach the encoder
    out = io.BytesIO()
    if alpha:
        image.convert("RGBA").save(out, "PNG", optimize=True)
        return "image/png", out.getvalue()
    image.convert("RGB").save(out, "JPEG", quality=quality)
    return "image/jpeg", out.getvalue()


def process(declared: str, raw: bytes) -> Stored:
    """Validate by content, scale to at most 1568 px, re-encode without metadata."""
    if not raw:
        raise AttachmentError(422, "unsupported_image", "The file is not a supported image")
    if len(raw) > MAX_UPLOAD:
        raise AttachmentError(413, "too_large", "The image is larger than 5 MiB")
    try:
        with Image.open(io.BytesIO(raw), formats=list(MEDIA)) as probe:
            kind, size = probe.format, probe.size
            if kind not in MEDIA:
                raise AttachmentError(422, "unsupported_image", "Only PNG, JPEG, WebP and GIF images are accepted")
            if MEDIA[kind] != declared:
                raise AttachmentError(422, "media_type_mismatch", "The image content does not match its declared type")
            if max(size) > MAX_SIDE:
                raise AttachmentError(413, "too_large", "The image is wider or taller than 8000 pixels")
            if size[0] * size[1] > MAX_PIXELS:  # from the header: nothing is decoded or resized yet
                raise too_many_pixels(size)
            probe.seek(0)  # a GIF keeps only its first frame
            alpha = probe.mode in ("RGBA", "LA", "PA") or "transparency" in probe.info
            probe.draft("RGB", (LONGEST, LONGEST))  # JPEG: decode at a reduced scale (no-op for other formats)
            probe.load()
            if probe.mode.startswith("I"):  # 16-bit greyscale: scale to 8 bits (clipping would turn it white)
                probe = probe.convert("I").point(lambda value: value * (1 / 256)).convert("L")
            if probe.mode not in ("RGB", "RGBA", "L", "LA"):  # palette and the like resample badly
                probe = probe.convert("RGBA" if alpha else "RGB")
            probe.thumbnail((LONGEST, LONGEST), Image.Resampling.LANCZOS)  # in place: no second full-size copy
            image = ImageOps.exif_transpose(probe)  # applies the orientation; metadata is dropped on encode
    except AttachmentError:
        raise
    except Image.DecompressionBombError:  # Pillow's own header check, far above our cap
        raise AttachmentError(413, "too_large", "The image has too many pixels. Resize it and upload it again.") from None
    except Exception:  # noqa: BLE001 - Pillow raises many types for hostile or truncated files
        raise AttachmentError(422, "unsupported_image", "The file is not a supported image") from None
    # The image is now at most 1568 px. If the result would not fit one message, shrink it further, each
    # step from the previous (already small) result.
    limit, quality = LONGEST, JPEG_QUALITY
    while True:
        media, data = encode(image, alpha, quality)
        if len(data) <= MAX_TOTAL:
            return Stored(media, data, digest(data), *image.size)
        if limit <= 64:
            raise AttachmentError(413, "too_large", "The image is too large to send after re-encoding")
        limit = int(limit * 0.75)
        image.thumbnail((limit, limit), Image.Resampling.LANCZOS)


class Storage:
    """Content-addressed files under `root/<sha256>.<ext>`."""

    swept: set[Path] = set()  # attachment folders already cleaned of crashed-save leftovers, once per process
    TEMP_PREFIX = "save-"
    TEMP_AGE = 600  # seconds: a younger temporary file may belong to a save in progress

    def __init__(self, root: Path):
        self.root = root
        if root not in Storage.swept:
            if self.sweep():  # only a finished sweep counts; a failed one is retried by the next Storage
                Storage.swept.add(root)

    def sweep(self) -> bool:
        """Remove temporary files that a crashed save left, only inside this folder, by prefix and age.
        Never raises; returns whether the sweep finished."""
        try:
            for leftover in self.root.glob(f"{self.TEMP_PREFIX}*.tmp"):
                if leftover.is_file() and time.time() - leftover.stat().st_mtime > self.TEMP_AGE:
                    leftover.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    @classmethod
    def beside(cls, engine) -> "Storage":
        """var/attachments next to the platform database (a test's own folder in tests)."""
        name = engine.url.database
        if not name or name == ":memory:":
            raise RuntimeError("attachment storage needs a file database")
        return cls(Path(name).resolve().parent / "attachments")

    def path(self, sha256: str, media_type: str) -> Path:
        extension = EXTENSIONS.get(media_type)
        if extension is None or len(sha256) != 64 or any(c not in "0123456789abcdef" for c in sha256):
            raise ValueError("bad attachment key")
        return self.root / f"{sha256}.{extension}"

    def save(self, stored: Stored) -> None:
        target = self.path(stored.sha256, stored.media_type)
        if target.is_file() and self.load(stored.sha256, stored.media_type) is not None:
            return  # an existing file that does not match its hash is replaced below
        self.root.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=self.root, prefix=self.TEMP_PREFIX, suffix=".tmp")
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(stored.data)
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def load(self, sha256: str, media_type: str) -> bytes | None:
        try:
            data = self.path(sha256, media_type).read_bytes()
        except (OSError, ValueError):
            return None
        return data if digest(data) == sha256 else None
