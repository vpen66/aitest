"""为上传测试生成本地图片。"""
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4


IMAGE_FORMATS = {"png": "PNG", "jpg": "JPEG", "jpeg": "JPEG"}
DEFAULT_IMAGE_SIZE = 640
MAX_IMAGE_SIZE = 4096


def fixture_image(format: str = "png", width: int = DEFAULT_IMAGE_SIZE,
                  height: int = DEFAULT_IMAGE_SIZE) -> dict:
    if not isinstance(format, str) or format not in IMAGE_FORMATS:
        raise ValueError("图片格式须为 png、jpg 或 jpeg")
    for name, value in (("width", width), ("height", height)):
        if type(value) is not int or not 1 <= value <= MAX_IMAGE_SIZE:
            raise ValueError(f"{name} 须为 1–{MAX_IMAGE_SIZE} 的整数")

    from PIL import Image, ImageDraw

    marker = uuid4().hex[:8]
    accent = tuple(bytes.fromhex(marker[:6]))
    with Image.new("RGB", (width, height), accent) as image:
        draw = ImageDraw.Draw(image)
        if width >= 2:
            draw.rectangle((0, 0, width // 2 - 1, height - 1), fill=(21, 43, 68))
        if width >= 128 and height >= 40:
            draw.rectangle((0, 0, width - 1, 39), fill=(21, 43, 68))
            draw.text((8, 5), f"AITEST {marker}\n{width} x {height}", fill="white")
        file = NamedTemporaryFile(prefix="aitest-image-", suffix=f".{format}", delete=False)
        path = Path(file.name).absolute()
        try:
            with file:
                image.save(file, format=IMAGE_FORMATS[format])
        except Exception:
            path.unlink(missing_ok=True)
            raise
    return {"path": str(path), "format": format, "width": width, "height": height,
            "bytes": path.stat().st_size}
