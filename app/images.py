from __future__ import annotations

from io import BytesIO

from PIL import Image, UnidentifiedImageError

MAX_META_IMAGE_BYTES = 5 * 1024 * 1024
MAX_META_IMAGE_PIXELS = 40_000_000
MAX_STORED_META_IMAGE_BYTES = 100 * 1024 * 1024


def validate_meta_image(content_type: str, image_data: bytes) -> str:
    media_type = content_type.split(";", 1)[0].strip().lower()
    expected_format = {"image/jpeg": "JPEG", "image/png": "PNG"}.get(media_type)
    if expected_format is None:
        raise ValueError("Upload a JPG or PNG image.")
    if not image_data or len(image_data) > MAX_META_IMAGE_BYTES:
        raise ValueError("Image must be non-empty and no larger than 5 MB.")

    try:
        with Image.open(BytesIO(image_data)) as image:
            if image.format != expected_format:
                raise ValueError("Image content does not match its JPG/PNG file type.")
            if image.width * image.height > MAX_META_IMAGE_PIXELS:
                raise ValueError("Image dimensions are too large.")
            image.verify()
    except (Image.DecompressionBombError, OSError, UnidentifiedImageError) as exc:
        raise ValueError("The uploaded image is invalid or unreadable.") from exc

    return media_type
