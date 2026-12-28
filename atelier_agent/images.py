import io

from PIL import Image, ImageOps

# Big enough to read a code screenshot; model APIs scale anything larger down anyway.
MAX_SIDE = 2000
MAX_BYTES = 1_500_000
MIME_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg", "MPO": "image/jpeg", "GIF": "image/gif", "WEBP": "image/webp"}


def prepare_image(data: bytes) -> tuple[bytes, str] | None:
    """Bytes and mime type to keep for the model, shrunk if large. None if it isn't an image we can read."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            mime = MIME_TYPES.get(image.format or "")
            if mime is None:
                return None
            image.load()
            if len(data) <= MAX_BYTES and max(image.size) <= MAX_SIDE:
                return data, mime
            image.thumbnail((MAX_SIDE, MAX_SIDE))
            try:
                image = ImageOps.exif_transpose(image)
            except Exception:
                pass  # damaged EXIF: keep the picture as stored
            rgba = image.convert("RGBA")
        flat = Image.new("RGB", rgba.size, "white")
        flat.paste(rgba, mask=rgba.getchannel("A"))
        out = io.BytesIO()
        flat.save(out, "JPEG", quality=88)
        return out.getvalue(), "image/jpeg"
    except Exception:
        # Pillow raises many different errors for broken or oversized files.
        return None
