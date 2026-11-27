import io
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageOps

from konspekt_search import settings

FORMATS = {
    "JPEG": "jpg",
    "PNG": "png",
    "WEBP": "webp",
}


class ImageValidationError(ValueError):
    pass


def validate_and_save_original(file_bytes: bytes, original_filename: str = "") -> str:
    if not file_bytes:
        raise ImageValidationError("Пустой файл")

    if len(file_bytes) > settings.MAX_UPLOAD_BYTES:
        raise ImageValidationError(
            f"Файл превышает лимит {settings.MAX_UPLOAD_BYTES} байт"
        )

    try:
        img = Image.open(io.BytesIO(file_bytes))
        img.verify()
    except Exception as e:
        raise ImageValidationError(f"Не удалось прочитать изображение: {e}")

    fmt = (img.format or "").upper()
    if fmt not in FORMATS:
        raise ImageValidationError(
            f"Неподдерживаемый формат: {img.format}. Разрешены: {', '.join(FORMATS)}"
        )

    filename = f"{uuid4().hex}.{FORMATS[fmt]}"
    upload_dir = Path(settings.UPLOAD_DIR)
    upload_dir.mkdir(parents=True, exist_ok=True)
    (upload_dir / filename).write_bytes(file_bytes)

    return filename


def prepare_vlm_copy(original_name: str) -> bytes:
    src = Path(settings.UPLOAD_DIR) / original_name
    if not src.is_file():
        raise FileNotFoundError(f"Оригинал не найден: {src}")

    with Image.open(src) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode != "RGB":
            img = img.convert("RGB")

        max_side = settings.RESIZE_LONG_SIDE
        if max(img.width, img.height) > max_side:
            img.thumbnail((max_side, max_side), Image.LANCZOS)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=90)
        return buf.getvalue()