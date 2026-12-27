import os
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import HTTPException, Response
from PIL import Image, ImageOps, PngImagePlugin


ROOT = Path("/var/lib/profile-images")
TYPES = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}


def avatar_path(user_id: int):
    return ROOT / f"{user_id}.png"


def respond(data, version):
    return Response(data, media_type="image/png", headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "X-Avatar-Version": version,
    })


def avatar_response(user_id):
    try:
        data = avatar_path(user_id).read_bytes()
    except FileNotFoundError:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    with Image.open(BytesIO(data), formats=["PNG"]) as image:
        return respond(data, image.info.get("version", ""))


def store_avatar(user_id, data, mime, version):
    if mime not in TYPES:
        raise HTTPException(415, "対応していない画像形式です。")
    try:
        with Image.open(BytesIO(data), formats=[TYPES[mime]]) as image:
            if image.width * image.height > 16_000_000 or max(image.size) > 8192:
                raise HTTPException(422, "画像は1600万画素以下、各辺8192px以下にしてください。")
            if getattr(image, "is_animated", False):
                raise HTTPException(422, "静止画像を選択してください。")
            image.verify()
        with Image.open(BytesIO(data), formats=[TYPES[mime]]) as image:
            image.thumbnail((384, 384), Image.Resampling.LANCZOS)
            clean = ImageOps.exif_transpose(image).convert("RGBA")
            clean.info.clear()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, OverflowError) as exc:
        raise HTTPException(422, "画像を読み込めませんでした。") from exc

    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("version", str(version))
    output = BytesIO()
    clean.save(output, format="PNG", pnginfo=metadata)
    payload = output.getvalue()
    ROOT.mkdir(parents=True, exist_ok=True)
    temp = NamedTemporaryFile(dir=ROOT, delete=False)
    path = Path(temp.name)
    try:
        with temp:
            temp.write(payload)
        os.replace(path, avatar_path(user_id))
    finally:
        path.unlink(missing_ok=True)
    return respond(payload, str(version))
