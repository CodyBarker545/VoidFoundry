"""T-DIR-5a: files dropped onto a board are typed by their bytes, cleaned, stored by Foundry and served back.

One app, one database and a few sessions at module scope (docs/TESTING.md rule 4). No model, no Git, no
worker. Uploads are sent with httpx's own multipart encoder (python-multipart is not a dependency)."""
import io
import random
import struct
import zlib
import zipfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import boards
from backend.app import database as db
from backend.app.main import create
from backend.app.providers import Mock
from backend.tests.conftest import schema_copy
from backend.tests.test_orchestration import HEADERS

GLB = b"glTF" + struct.pack("<IIII", 2, 24, 4, 0x4E4F534A) + b"{}  "


@pytest.fixture(scope="module")
def rig(schema_template, tmp_path_factory):
    base = tmp_path_factory.mktemp("board-uploads")
    engine = schema_copy(schema_template, base / "uploads.db")
    with TestClient(create(engine, {"mock": Mock()}), base_url="http://localhost", headers=HEADERS) as client:
        with Session(engine) as s, s.begin():
            pid = s.scalar(select(db.Project.id))
            other = db.Project(name="Other", path="/not/active")
            s.add(other)
            s.flush()
            make = lambda project: db.AgentSession(  # noqa: E731
                project_id=project, driver="human", provider="mock", mode="edit", state="active",
                base_revision="b", policy_hash="p")
            rows = dict(a=make(pid), b=make(pid), caps=make(pid), bytes=make(pid), foreign=make(other.id))
            s.add_all(rows.values())
            s.flush()
            sids = {name: row.id for name, row in rows.items()}
        yield dict(client=client, engine=engine, pid=pid, sids=sids, root=base)
    engine.dispose()


def url(rig, name="a", tail=""):
    return f"/api/projects/{rig['pid']}/sessions/{rig['sids'][name]}/board/uploads{tail}"


def send(rig, name, filename, data, session="a", **fields):
    return rig["client"].post(url(rig, session), files={"file": (filename, data, name)}, data=fields)


def png(**info):
    out, meta = io.BytesIO(), PngInfo()
    for key, value in info.items():
        meta.add_text(key, value)
    Image.new("RGB", (40, 30), (200, 10, 10)).save(out, "PNG", pnginfo=meta)
    return out.getvalue()


def alpha_png():
    out = io.BytesIO()
    Image.new("RGBA", (8, 8), (0, 0, 0, 0)).save(out, "PNG")
    return out.getvalue()


def jpeg_with_exif():
    exif = Image.Exif()
    exif[0x010E] = "SECRET-CAMERA-NOTE"
    out = io.BytesIO()
    Image.new("RGB", (40, 30), (10, 200, 10)).save(out, "JPEG", exif=exif)
    return out.getvalue()


def test_each_type_is_stored_and_served_with_the_safe_headers(rig):
    c = rig["client"]
    cases = [("sprite.png", png(), "image/png", "image"),
             ("alpha.png", alpha_png(), "image/png", "image"), ("photo.jpg", jpeg_with_exif(), "image/jpeg", "image"),
             ("model.glb", GLB, "model/gltf-binary", "model"), ("notes.md", "# héllo\n".encode(), "text/markdown", "document"),
             ("plain.txt", b"just text", "text/plain", "document")]
    out, gif, webp = io.BytesIO(), io.BytesIO(), io.BytesIO()
    Image.new("P", (8, 8)).save(gif, "GIF")
    Image.new("RGB", (8, 8)).save(webp, "WEBP")
    cases += [("anim.gif", gif.getvalue(), None, "image"), ("pic.webp", webp.getvalue(), None, "image")]
    for name, data, media, kind in cases:
        r = send(rig, "application/octet-stream", name, data, x="12.5", y="-40")  # the declared type is never used
        assert r.status_code == 201, (name, r.text)
        item = r.json()
        assert item["origin"] == "human" and item["kind"] == kind and item["title"] == name
        assert (item["x"], item["y"]) == (12.5, -40.0) and item["hidden"] is False
        content = item["content"]
        assert set(content) == {"upload", "media_type", "name", "bytes"} and content["name"] == name
        if media:
            assert content["media_type"] == media
        sha = content["upload"]
        got = c.get(url(rig, "a", f"/{sha}"))
        assert got.status_code == 200 and got.content and len(got.content) == content["bytes"]
        served = "text/plain; charset=utf-8" if kind == "document" else content["media_type"]
        assert got.headers["content-type"] == served
        assert got.headers["x-content-type-options"] == "nosniff"
        assert got.headers["content-security-policy"] == "sandbox; default-src 'none'"
        assert got.headers["content-disposition"] == "inline"
        assert got.headers["cache-control"] == "private, max-age=3600"
        stored = rig["root"] / "board-uploads" / rig["sids"]["a"] / f"{sha}.{boards.UPLOAD_TYPES[content['media_type']][0]}"
        assert stored.read_bytes() == got.content
    assert [i["title"] for i in c.get(f"/api/projects/{rig['pid']}/sessions/{rig['sids']['a']}/board").json()["items"]][:2] \
        == ["sprite.png", "alpha.png"]


def stored(rig, item):
    return rig["client"].get(url(rig, "a", f"/{item['content']['upload']}")).content


def test_images_keep_type_and_size_and_lose_their_metadata(rig):
    secret = "SECRET-TEXT-CHUNK"
    original = png(Comment=secret)
    assert secret.encode() in original
    item = send(rig, "image/png", "m.png", original).json()
    kept = stored(rig, item)
    assert item["content"]["media_type"] == "image/png" and secret.encode() not in kept
    assert Image.open(io.BytesIO(kept)).format == "PNG" and Image.open(io.BytesIO(kept)).size == (40, 30)
    big = io.BytesIO()
    Image.new("RGB", (3000, 2000), (5, 5, 5)).save(big, "JPEG", exif=exif_of("SECRET-CAMERA-NOTE"))
    item = send(rig, "image/jpeg", "big.jpg", big.getvalue()).json()
    kept = stored(rig, item)
    image = Image.open(io.BytesIO(kept))
    assert item["content"]["media_type"] == "image/jpeg" and image.format == "JPEG" and image.size == (3000, 2000)  # not scaled
    assert b"SECRET-CAMERA-NOTE" not in kept and not image.getexif() and "icc_profile" not in image.info
    # alpha stays, in the same format
    item = send(rig, "image/png", "alpha.png", alpha_png()).json()
    assert Image.open(io.BytesIO(stored(rig, item))).mode == "RGBA" and item["content"]["media_type"] == "image/png"


def exif_of(note, orientation=None):
    exif = Image.Exif()
    exif[0x010E] = note
    if orientation:
        exif[0x0112] = orientation
    return exif


def test_exif_orientation_is_applied_before_it_is_dropped(rig):
    out = io.BytesIO()
    Image.new("RGB", (60, 20), (1, 2, 3)).save(out, "JPEG", exif=exif_of("N", orientation=6))  # rotate 90 clockwise
    item = send(rig, "image/jpeg", "turned.jpg", out.getvalue()).json()
    image = Image.open(io.BytesIO(stored(rig, item)))
    assert image.size == (20, 60) and not image.getexif()


def test_animations_keep_every_frame(rig):
    frames = [Image.new("RGB", (16, 16), color) for color in ((255, 0, 0), (0, 255, 0), (0, 0, 255))]
    for kind, name in (("GIF", "a.gif"), ("PNG", "a.png"), ("WEBP", "a.webp")):
        out = io.BytesIO()
        metadata = ({"comment": b"fixture-comment"} if kind == "GIF"
                    else {"icc_profile": b"fixture-profile"} if kind == "PNG" else {"lossless": True})  # lossy WebP is not exact
        frames[0].save(out, kind, save_all=True, append_images=frames[1:], duration=[50, 60, 70], loop=0, **metadata)
        item = send(rig, "image/x", name, out.getvalue()).json()
        image = Image.open(io.BytesIO(stored(rig, item)))
        assert image.format == kind and image.n_frames == 3 and image.size == (16, 16), kind
        assert "comment" not in image.info and "icc_profile" not in image.info
        image.seek(2)
        assert image.convert("RGB").getpixel((0, 0)) == (0, 0, 255)


def test_too_many_pixels_is_refused(rig):
    out = io.BytesIO()
    Image.new("L", (8000, 6300)).save(out, "PNG")  # 50.4 megapixels, a few KiB
    assert len(out.getvalue()) < 1_000_000
    r = send(rig, "image/png", "huge.png", out.getvalue())
    assert r.status_code == 413 and r.json()["detail"]["code"] == "too_many_pixels"


def test_what_is_refused(rig):
    bad_utf8, nul = b"caf\xe9", b"a\x00b"
    refused = [("logo.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>"), ("bad.md", bad_utf8), ("nul.txt", nul), ("data.bin", b"\x00\x01\x02"),
               ("fake.png", b"this is not a png"), ("empty.png", b""), ("v1.glb", b"glTF" + struct.pack("<II", 1, 24) + bytes(16)),
               ("short.glb", b"glTF\x02\x00"), ("model.gltf", b'{"asset":{"version":"2.0"}}'),
               ("truncated.png", b"\x89PNG\r\n\x1a\nxx"), ("x.exe", b"MZ\x90\x00")]
    for name, data in refused:
        r = send(rig, "image/png", name, data)  # a declared image type does not help
        assert r.status_code == 415, (name, r.status_code)
    # content that is a real type under a name that says another: refused, not guessed
    assert send(rig, "model/gltf-binary", "really-a-png.glb", png()).status_code == 415
    assert send(rig, "image/png", "really-a-glb.png", GLB).status_code == 415
    with Session(rig["engine"]) as s:  # nothing refused was kept
        assert not [i for i in s.scalars(select(db.BoardItem)) if i.title in {n for n, _ in refused}]


def test_malformed_requests(rig):
    c = rig["client"]
    assert c.post(url(rig), json={}).status_code == 422                       # not multipart
    assert c.post(url(rig), files={"other": ("a.txt", b"x")}).status_code == 422  # no file part
    assert send(rig, "text/plain", "a.txt", b"x", x="nan").status_code == 422
    assert send(rig, "text/plain", "a.txt", b"x", x="1e9").status_code == 422
    assert send(rig, "text/plain", "a.txt", b"x", z="1").status_code == 422
    assert c.post(url(rig), files=[("file", ("a.txt", b"x")), ("file", ("b.txt", b"y"))]).status_code == 422
    # the name is sanitised: no directories, no control characters, at most 200 characters
    item = send(rig, "text/plain", "..\\..\\evil/\x07name" + "n" * 300 + ".txt", b"x").json()
    assert "/" not in item["title"] and "\\" not in item["title"] and "\x07" not in item["title"] and len(item["title"]) <= 200
    # a card with no position goes to the right of what is on the board
    first, second = send(rig, "text/plain", "p1.txt", b"1", session="b").json(), send(rig, "text/plain", "p2.txt", b"2", session="b").json()
    assert (first["x"], first["y"]) == (0.0, 0.0) and second["x"] == first["x"] + first["width"] + boards.GAP


def test_guard_ownership_and_isolation_between_sessions(rig):
    c = rig["client"]
    item = send(rig, "image/png", "mine.png", png()).json()
    sha = item["content"]["upload"]
    assert c.post(url(rig), files={"file": ("a.txt", b"x")}, headers={"origin": "http://evil.example"}).status_code == 403
    assert c.get(url(rig, "a", f"/{sha}"), headers={"x-void-foundry": "nope"}).status_code == 403
    assert c.get(url(rig, "b", f"/{sha}")).status_code == 404      # another session's file, same project
    assert c.get(url(rig, "foreign", f"/{sha}")).status_code == 404
    assert c.post(url(rig, "foreign"), files={"file": ("a.txt", b"x")}).status_code == 404  # session of another project
    assert c.post(f"/api/projects/{rig['pid']}/sessions/nope/board/uploads", files={"file": ("a.txt", b"x")}).status_code == 404
    for odd in ("0" * 64, "A" * 64, "x", "../x", "1" * 63):
        assert c.get(url(rig, "a", f"/{odd}")).status_code == 404
    # the same bytes in session b are not served until session b has its own item for them
    assert send(rig, "image/png", "mine.png", png(), session="b").status_code == 201
    assert c.get(url(rig, "b", f"/{sha}")).status_code == 200
    # clients still cannot make file-backed or upload-backed items through the item route
    for content in (dict(upload=sha, media_type="image/png", name="x", bytes=1), dict(path="a.png", revision="a" * 40)):
        r = c.post(f"/api/projects/{rig['pid']}/sessions/{rig['sids']['a']}/board/items", json=dict(
            kind="image", title="x", content=content, x=0, y=0, width=100, height=100))
        assert r.status_code == 422


@pytest.mark.parametrize("name, data", [
    ("header.glb", b"glTF" + struct.pack("<II", 2, 12)),
    ("trailer.glb", GLB + b"junk"),
    ("html.txt", b"<!doctype html><html><title>fixture</title></html>"),
    ("svg.md", b'<svg xmlns="http://www.w3.org/2000/svg"></svg>'),
])
def test_misnamed_or_malformed_uploads_are_refused(rig, name, data):
    assert send(rig, "application/octet-stream", name, data).status_code == 415


def test_multipart_framing_preserves_embedded_boundary(rig):
    c = rig["client"]
    headers = {"content-type": "multipart/form-data; boundary=fixture"}
    head = b'--fixture\r\nContent-Disposition: form-data; name="file"; filename="a.txt"\r\n'
    body = head + b'\r\nhello--fixture world\r\n--fixture--\r\n'
    response = c.post(url(rig), content=body, headers=headers)
    assert response.status_code == 201
    sha = response.json()["content"]["upload"]
    assert c.get(url(rig, tail=f"/{sha}")).content == b"hello--fixture world"
    for invalid in (
        body + b"junk", b"prelude" + body,
        head + b"Malformed line\r\n\r\nx\r\n--fixture--\r\n",
        head + head.split(b"\r\n", 1)[1] + b"\r\nx\r\n--fixture--\r\n",
    ):
        assert c.post(url(rig), content=invalid, headers=headers).status_code == 422


def test_multipart_part_limit_is_enforced_while_parsing(rig):
    headers = {"content-type": "multipart/form-data; boundary=fixture"}
    part = b'--fixture\r\nContent-Disposition: form-data; name="f%d"\r\n\r\nx\r\n'
    body = b"".join(part % n for n in range(boards.MAX_PARTS + 1)) + b"--fixture--\r\n"
    assert rig["client"].post(url(rig), content=body, headers=headers).status_code == 422


def test_size_limit(rig):
    big = b"a" * (boards.MAX_UPLOAD + 1)
    r = send(rig, "text/plain", "big.txt", big)
    assert r.status_code == 413 and r.json()["detail"]["limit"] == boards.MAX_UPLOAD
    assert send(rig, "text/plain", "fits.txt", b"a" * (boards.MAX_UPLOAD - 100)).status_code == 201


def test_per_session_caps(rig):
    c, engine = rig["client"], rig["engine"]
    sid = rig["sids"]["caps"]
    with Session(engine) as s, s.begin():  # 199 uploads already, then one more through the route
        for n in range(boards.MAX_UPLOADS - 1):
            s.add(db.BoardItem(session_id=sid, kind="document", title=f"u{n}", origin="human", source={},
                               content=dict(upload=f"{n:064x}", media_type="text/plain", name="u", bytes=1),
                               x=0, y=0, width=100, height=100, z=n, hidden=False))
    assert send(rig, "text/plain", "last.txt", b"last", session="caps").status_code == 201
    r = send(rig, "text/plain", "over.txt", b"over", session="caps")
    assert r.status_code == 409 and r.json()["detail"] == dict(code="too_many", limit=boards.MAX_UPLOADS)
    # the byte total: 500 MiB already stored in another session, one more byte over
    sid = rig["sids"]["bytes"]
    with Session(engine) as s, s.begin():
        s.add(db.BoardItem(session_id=sid, kind="model", title="huge", origin="human", source={},
                           content=dict(upload="f" * 64, media_type="model/gltf-binary", name="h", bytes=boards.MAX_UPLOAD_TOTAL - 3),
                           x=0, y=0, width=100, height=100, z=0, hidden=False))
    assert send(rig, "text/plain", "fits.txt", b"abc", session="bytes").status_code == 201
    assert send(rig, "text/plain", "over.txt", b"a", session="bytes").status_code == 409


def test_an_animation_counts_all_its_frames_against_the_pixel_cap(rig):
    out = io.BytesIO()
    frames = [Image.new("L", (4000, 3000), 40 * n) for n in range(5)]  # 12 MP each: 60 MP in all, a few KiB
    frames[0].save(out, "GIF", save_all=True, append_images=frames[1:], duration=50, loop=0)
    assert len(out.getvalue()) < 1_000_000
    r = send(rig, "image/gif", "long.gif", out.getvalue())
    assert r.status_code == 413 and r.json()["detail"]["code"] == "too_many_pixels"


def test_variable_gif_canvas_is_counted(rig, monkeypatch):
    out = io.BytesIO()
    a, b = Image.new("L", (25, 25), 10), Image.new("L", (25, 25), 200)
    a.save(out, "GIF", save_all=True, append_images=[b], duration=50, loop=0)
    data = bytearray(out.getvalue())
    # Enlarge the second image's canvas via a left offset, with an unchanged first frame.
    image_descriptor = data.rindex(b"\x2c\x00\x00\x00\x00\x19\x00\x19\x00")
    data[image_descriptor + 1] = 25
    with Image.open(io.BytesIO(data)) as image:
        assert image.size == (25, 25)
        image.seek(1)
        assert image.size == (50, 25)
    monkeypatch.setattr(boards, "MAX_FRAME_PIXELS", 1500)
    assert send(rig, "image/gif", "variable.gif", bytes(data)).status_code == 413


@pytest.mark.parametrize("reused", [False, True])
def test_upload_commit_failure_preserves_only_reused_bytes(rig, monkeypatch, reused):
    data = b"fixture-existing" if reused else b"fixture-new"
    if reused:
        assert send(rig, "text/plain", "shared.txt", data).status_code == 201
    sha = boards.attachments.digest(data)
    target = boards.UploadStorage(rig["engine"], rig["sids"]["a"]).path(sha, "text/plain")

    def fail_commit(self):
        raise RuntimeError("synthetic commit failure")

    with monkeypatch.context() as patch:
        patch.setattr(Session, "commit", fail_commit)
        with pytest.raises(RuntimeError, match="synthetic commit failure"):
            send(rig, "text/plain", "try.txt", data)
    assert target.exists() is reused


def test_the_last_slot_goes_to_exactly_one_of_many_concurrent_uploads(rig, monkeypatch):
    import threading
    import time
    save = boards.UploadStorage.save
    monkeypatch.setattr(boards.UploadStorage, "save", lambda *a: (time.sleep(0.3), save(*a))[1])  # widen the race
    engine = rig["engine"]
    with Session(engine) as s:  # a session of this project, not used by the other tests
        row = db.AgentSession(project_id=rig["pid"], driver="human", provider="mock", mode="edit", state="active",
                              base_revision="b", policy_hash="p")
        s.add(row)
        s.commit()
        sid = row.id
        for n in range(boards.MAX_UPLOADS - 1):
            s.add(db.BoardItem(session_id=sid, kind="document", title=f"u{n}", origin="human", source={},
                               content=dict(upload=f"{n:064x}", media_type="text/plain", name="u", bytes=1),
                               x=0, y=0, width=100, height=100, z=n, hidden=False))
        s.commit()
    gate, codes = threading.Barrier(6), []

    def post(n):
        gate.wait()
        r = rig["client"].post(f"/api/projects/{rig['pid']}/sessions/{sid}/board/uploads",
                               files={"file": (f"t{n}.txt", f"text {n}".encode())})
        codes.append(r.status_code)

    threads = [threading.Thread(target=post, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert sorted(codes) == [201] + [409] * 5
    with Session(engine) as s:
        assert len(s.scalars(select(db.BoardItem.id).filter_by(session_id=sid)).all()) == boards.MAX_UPLOADS


def docx(*extra, skip=()):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        parts = {"[Content_Types].xml": "<Types/>", "word/document.xml": "<w:document/>"}
        for name in skip:
            parts.pop(name)
        for name, body in {**parts, **dict(extra)}.items():
            z.writestr(name, body)
    return out.getvalue()


PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
SOURCE = {"Player.cs": b"class Player { }", "tool.py": b"print('x')", "shader.gdshader": b"shader_type spatial;",
          "build.ps1": b"Write-Host hi", "run.bat": b"@echo off", "page.html": b"<html><script>1</script></html>",
          "style.scss": b"a { b { c: d } }", "main.lua": b"print(1)", "world.tscn": b"[gd_scene]", "crlf.yaml": b"a: 1\r\nb: 2\r\n"}


def test_pdf_docx_and_source_files_are_typed_by_their_bytes_and_served_as_inert_bytes(rig):
    c = rig["client"]
    cases = [("paper.pdf", PDF, boards.PDF_MEDIA, "document"), ("letter.docx", docx(), boards.DOCX_MEDIA, "document")]
    cases += [(name, data, "text/x-source", "code") for name, data in SOURCE.items()]
    for name, data, media, kind in cases:
        r = send(rig, "application/octet-stream", name, data)
        assert r.status_code == 201, (name, r.text)
        item = r.json()
        assert item["kind"] == kind and item["content"]["media_type"] == media and item["content"]["name"] == name
        got = c.get(url(rig, "a", f"/{item['content']['upload']}"))
        assert got.status_code == 200 and got.content == data
        # source text is plain text, never markup; a PDF and a .docx are bytes the page only hands to a viewer
        assert got.headers["content-type"] == boards.SERVED_AS.get(media, media)
        assert got.headers["x-content-type-options"] == "nosniff"
        assert got.headers["content-security-policy"] == "sandbox; default-src 'none'"


def test_pdf_docx_source_and_old_doc_refusals(rig, monkeypatch):
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(64)
    cases = [("fake.pdf", b"not a pdf", "unsupported_type"), ("empty.pdf", b"", "unsupported_type"),
             ("fake.docx", b"not a zip", "unsupported_type"),
             ("plain.docx", docx(skip=("word/document.xml",)), "unsupported_type"),   # a zip, but not a Word document
             ("macro.docx", docx(("word/vbaProject.bin", "x")), "unsupported_type"),
             ("old.doc", ole, "old_doc"), ("old.doc", b"plain text under an old name", "old_doc"),
             ("binary.py", b"a\x00b", "unsupported_type"), ("latin.cs", b"caf\xe9", "unsupported_type"),
             ("tool.exe", b"MZ\x90\x00", "unsupported_type"), ("notes.rtf", b"{\\rtf1}", "unsupported_type")]
    for name, data, code in cases:
        r = send(rig, "application/pdf", name, data)
        assert r.status_code == 415, (name, r.status_code)
        assert r.json()["detail"] == code, (name, r.json())
    # a name that says one thing and bytes another
    assert send(rig, "application/pdf", "really-a-png.pdf", png()).status_code == 415
    assert send(rig, "application/pdf", "really-a-pdf.png", PDF).status_code == 415
    assert send(rig, "application/pdf", "really-a-docx.pdf", docx()).status_code == 415
    assert send(rig, "application/pdf", "really-a-pdf.docx", PDF).status_code == 415
    assert send(rig, "application/pdf", "really-a-pdf.py", PDF).status_code == 415
    monkeypatch.setattr(boards, "MAX_DOCX_EXPANDED", 1000)  # a small stand in for a zip bomb
    assert send(rig, "application/pdf", "bomb.docx", docx(("word/big.xml", b"0" * 5000))).status_code == 415


def declare(data: bytes, name: str, size: int, crc: int | None = None) -> bytes:
    """`data` with one member's central directory entry claiming another unpacked size (and CRC)."""
    out, at = bytearray(data), 0
    while True:
        at = out.index(b"PK\x01\x02", at)
        if out[at + 46:at + 46 + struct.unpack_from("<H", out, at + 28)[0]] == name.encode():
            break
        at += 4
    struct.pack_into("<I", out, at + 24, size)
    if crc is not None:
        struct.pack_into("<I", out, at + 16, crc)
    return bytes(out)


def test_a_docx_is_judged_by_what_it_really_unpacks_to(monkeypatch):
    big = b"0" * 100_000
    honest = docx(("word/big.xml", big))
    assert boards.is_docx(honest)
    # what zipfile does with an understated size and a CRC forged to match: it returns the prefix, no error
    hidden = declare(honest, "word/big.xml", 10, zlib.crc32(big[:10]))
    with zipfile.ZipFile(io.BytesIO(hidden)) as z:
        assert z.read("word/big.xml") == big[:10]
    assert not boards.is_docx(hidden)
    assert not boards.is_docx(declare(honest, "word/big.xml", 10))       # understated, real CRC
    assert not boards.is_docx(declare(honest, "word/big.xml", 200_000))  # overstated
    assert not boards.is_docx(declare(honest, "word/big.xml", len(big), 1))  # wrong CRC
    broken = bytearray(honest)
    start = broken.index(b"word/big.xml") + len("word/big.xml")  # its local header's name, then its compressed bytes
    broken[start:start + 8] = b"\xff" * 8
    assert not boards.is_docx(bytes(broken))
    monkeypatch.setattr(boards, "MAX_DOCX_EXPANDED", 1000)
    assert not boards.is_docx(hidden)  # over the cap however little it declares
    monkeypatch.undo()
    other = io.BytesIO()  # only stored and deflated members can be read in bounded steps
    with zipfile.ZipFile(other, "w", zipfile.ZIP_BZIP2) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", "<w:document/>")
    assert not boards.is_docx(other.getvalue())


def test_docx_entries_cannot_share_compressed_bytes():
    """Entries pointing at one stream would inflate it once each; zipfile only warns about that."""
    data = docx(("word/big.bin", random.Random(1).randbytes(10_000)))
    end = data.rindex(b"PK\x05\x06")
    count, size, offset = struct.unpack_from("<HII", data, end + 10)
    record = data[data.rindex(b"PK\x01\x02", 0, end):end]  # the last member's central entry, listed once more
    twice = (data[:end] + record + data[end:end + 8]
             + struct.pack("<HHII", count + 1, count + 1, size + len(record), offset) + data[end + 20:])
    with zipfile.ZipFile(io.BytesIO(twice)) as z:
        assert len(z.infolist()) == count + 1
    assert boards.is_docx(data)
    assert not boards.is_docx(twice)
