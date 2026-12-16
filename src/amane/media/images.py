"""海报裁剪与封面角标. 裁切判定分为尺寸与内容类型两层."""

import io
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

import structlog
from PIL import Image, ImageOps

from ..enums import WatermarkCorner, WatermarkKind
from ..parsing import ContentType, FileInfo, Mosaic, shows_uncensored
from .watermarks import load_stamp

logger = structlog.get_logger()

# 自动裁切假定封面是横版夹页: 右侧 height × poster_ratio 为竖版海报. 仅传统 JAV 类型符合;
# 欧美与 FC2 的来源只给横版场景图, 国产 / 动漫 / 素人的封面不保证是夹页.
_AUTO_CROP_CONTENT_TYPES: frozenset[ContentType] = frozenset({ContentType.CENSORED, ContentType.UNCENSORED})

# 与自动右侧比 `0.7000` 共存于 op=crop.
CROP_BOX_ARGS_PREFIX = "box:"
# 派生键中附加的变换: 顺时针旋转.
_CROP_ROTATION_TOKEN = "r"

_EXIF_ORIENTATION_TAG = 0x0112
# EXIF 方向 5-8 是转置类变换, 宽高互换.
_SWAPPED_ORIENTATIONS = frozenset((5, 6, 7, 8))
# 顺时针角度 → Pillow 的逆时针转置.
_TRANSPOSE_BY_ROTATION: dict[int, Image.Transpose] = {
    90: Image.Transpose.ROTATE_270,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_90,
}

# 裁切前施加的顺时针旋转, 仅 90° 整数倍: 走像素矩阵转置, 不重采样.
CropRotation = Literal[0, 90, 180, 270]


def _save_jpeg(img: Image.Image, path: Path, quality: int) -> None:
    """落盘为 JPEG, 格式由本函数决定而非路径后缀.

    带 alpha 的源图不能直接存 JPEG: Pillow 按 ``.jpg`` 后缀选中 JPEG 编码器后拒绝
    RGBA. 源图是下载来的, 调用方无法预判它是否为 RGBA, 故转码不交给调用方.
    """
    img.convert("RGB").save(path, format="JPEG", quality=quality)


def format_crop_box_args(left: int, top: int, right: int, bottom: int, *, rotation: CropRotation = 0) -> str:
    """派生键: 像素框 + 非 0 的旋转, 否则换角度会命中同一结果."""
    args = f"{CROP_BOX_ARGS_PREFIX}{left},{top},{right},{bottom}"
    if rotation:
        args += f":{_CROP_ROTATION_TOKEN}{rotation}"
    return args


def rotated_size(size: tuple[int, int], rotation: CropRotation) -> tuple[int, int]:
    """90° / 270° 旋转后的尺寸: 宽高互换."""
    return (size[1], size[0]) if rotation in (90, 270) else size


def _read_orientation(img: Image.Image) -> int:
    """EXIF 方向标记; 缺失 / 非法按 1 (正常) 处理, 不因坏 EXIF 拒绝整张图."""
    try:
        value = img.getexif().get(_EXIF_ORIENTATION_TAG)
    except Exception as e:
        logger.debug("read exif orientation failed", error=str(e))
        return 1
    return value if isinstance(value, int) and 1 <= value <= 8 else 1


def probe_oriented_size(path: Path) -> tuple[int, int] | None:
    """EXIF 转正后的像素尺寸. 损坏 / 非图像返回 None."""
    try:
        with Image.open(path) as img:
            orientation = _read_orientation(img)
            width, height = img.size
    except Exception as e:
        logger.debug("probe_oriented_size failed", path=str(path), error=str(e))
        return None
    if orientation in _SWAPPED_ORIENTATIONS:
        return (height, width)
    return (width, height)


def _apply_rotation(img: Image.Image, rotation: CropRotation) -> Image.Image:
    method = _TRANSPOSE_BY_ROTATION.get(rotation)
    return img.transpose(method) if method is not None else img


def validate_crop_box(box: tuple[int, int, int, int], image_size: tuple[int, int]) -> bool:
    left, top, right, bottom = box
    w, h = image_size
    if w <= 0 or h <= 0:
        return False
    return left >= 0 and top >= 0 and right <= w and bottom <= h and left < right and top < bottom


def probe_size(path: Path) -> tuple[int, int] | None:
    # 损坏 / 非图像返回 None, 不抛异常.
    try:
        with Image.open(path) as img:
            return img.size
    except Exception as e:
        logger.debug("probe_size failed", path=str(path), error=str(e))
        return None


# 可接收的上传图片: Pillow 格式名 → (扩展名, MIME). 只收这三种, 其余格式未必能走完裁剪 / 水印.
_UPLOAD_IMAGE_FORMATS: dict[str, tuple[str, str]] = {
    "JPEG": (".jpg", "image/jpeg"),
    "PNG": (".png", "image/png"),
    "WEBP": (".webp", "image/webp"),
}

# 单张封面 / 海报远超此值就不再是图片本身的大小.
MAX_IMAGE_UPLOAD_BYTES = 20 * 1024 * 1024

# 解压炸弹防护: Pillow 自身在约 1.8 亿像素时才抛错, 这里更早截断.
_MAX_UPLOAD_PIXELS = 100_000_000


def detect_upload_image(data: bytes) -> tuple[str, str] | None:
    """按内容判定上传图片, 返回 (扩展名, MIME); 不可解码或格式不受支持返回 None.

    只认内容不认文件名: 客户端给的扩展名与 Content-Type 都可与真实字节不符.
    """
    try:
        with Image.open(io.BytesIO(data)) as img:
            fmt = img.format
            width, height = img.size
            img.verify()
    except Exception as e:
        logger.debug("upload image not decodable", error=str(e))
        return None
    if fmt is None or fmt not in _UPLOAD_IMAGE_FORMATS:
        logger.debug("upload image format unsupported", image_format=fmt)
        return None
    if width * height > _MAX_UPLOAD_PIXELS:
        logger.debug("upload image too large", width=width, height=height)
        return None
    return _UPLOAD_IMAGE_FORMATS[fmt]


def should_crop_poster(
    thumb_size: tuple[int, int] | None, candidate_size: tuple[int, int] | None, *, skip_ratio: float
) -> bool:
    """只依据尺寸与阈值判定. 无 thumb 尺寸则 False. 无 poster 候选则 True.

    候选已足够高 (b/h ≥ skip_ratio) 则不裁剪: 裁剪有错位风险.
    """
    if thumb_size is None:
        return False
    if candidate_size is None:
        return True
    h = thumb_size[1]
    b = candidate_size[1]
    if h <= 0 or b <= 0:
        return False
    return (b / h) < skip_ratio


def allows_poster_crop(content_type: ContentType) -> bool:
    """自动裁切只对封面为横版夹页的类型启用."""
    return content_type in _AUTO_CROP_CONTENT_TYPES


def needs_upscale(
    size: tuple[int, int] | None,
    file_bytes: int,
    *,
    max_dim_threshold: int,
    max_bytes_threshold: int,
) -> bool:
    """最长边 < max_dim_threshold 且 文件大小 ≤ max_bytes_threshold. 无法读取尺寸时不超分."""
    if size is None:
        return False
    if file_bytes > max_bytes_threshold:
        return False
    return max(size) < max_dim_threshold


def crop_poster(
    thumb_path: Path,
    poster_path: Path,
    *,
    poster_ratio: float,
    jpeg_quality: int,
) -> bool:
    """海报取封面右侧, 宽度 = height × poster_ratio."""
    try:
        img = Image.open(thumb_path)
        w, h = img.size

        target_w = int(h * poster_ratio)
        if target_w >= w:
            # 已足够窄, 整图作为海报.
            _save_jpeg(img, poster_path, jpeg_quality)
            return True

        # 从右侧裁剪.
        left = w - target_w
        cropped = img.crop((left, 0, w, h))
        poster_path.parent.mkdir(parents=True, exist_ok=True)
        _save_jpeg(cropped, poster_path, jpeg_quality)
        return True
    except Exception as e:
        logger.warning("poster crop failed", path=str(thumb_path), error=str(e))
        return False


def crop_box(
    src_path: Path,
    dest_path: Path,
    box: tuple[int, int, int, int],
    *,
    rotation: CropRotation = 0,
    jpeg_quality: int,
) -> bool:
    """先按 EXIF 转正、再顺时针旋转, 最后裁切; 框相对旋转后的图像 (见 ``validate_crop_box``)."""
    try:
        with Image.open(src_path) as src:
            orientation = _read_orientation(src)
            img = ImageOps.exif_transpose(src) if orientation != 1 else src
            img = _apply_rotation(img, rotation)
            if not validate_crop_box(box, img.size):
                logger.warning(
                    "crop box invalid",
                    path=str(src_path),
                    box=box,
                    rotation=rotation,
                    size=img.size,
                )
                return False
            cropped = img.crop(box)
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            _save_jpeg(cropped, dest_path, jpeg_quality)
        return True
    except Exception as e:
        logger.warning("box crop failed", path=str(src_path), error=str(e))
        return False


_SCALE_MIN = 0.03
_SCALE_MAX = 0.25
_STAMP_MIN_HEIGHT = 16

_FIXED_KINDS: frozenset[str] = frozenset(
    (WatermarkKind.SUBTITLE, WatermarkKind.UNCENSORED, WatermarkKind.CRACKED, WatermarkKind.LEAKED)
)
_RIGHT_CORNERS = frozenset((WatermarkCorner.TOP_RIGHT, WatermarkCorner.BOTTOM_RIGHT))
_BOTTOM_CORNERS = frozenset((WatermarkCorner.BOTTOM_LEFT, WatermarkCorner.BOTTOM_RIGHT))


def _stamp_stems(
    *,
    has_subtitle: bool,
    uncensored: bool,
    mosaic: Mosaic | None,
    definition: str | None,
) -> list[str]:
    """相位 → PNG 主干, 顺序: 中字 / 无码 / 破解 / 流出 / 分辨率."""
    stems: list[str] = []
    if has_subtitle:
        stems.append("subtitle")
    if uncensored:
        stems.append("uncensored")
    if mosaic is Mosaic.CRACKED:
        stems.append("cracked")
    elif mosaic is Mosaic.LEAKED:
        stems.append("leaked")
    if definition:
        stems.append(definition.casefold())
    return stems


def _stamp_kind(stem: str) -> WatermarkKind:
    if stem in _FIXED_KINDS:
        return WatermarkKind(stem)
    return WatermarkKind.DEFINITION


def _corner_for(stem: str, corners: Mapping[WatermarkKind, WatermarkCorner] | None) -> WatermarkCorner:
    kind = _stamp_kind(stem)
    if corners is None:
        return WatermarkCorner.TOP_LEFT
    return corners.get(kind, WatermarkCorner.TOP_LEFT)


def _fit_stamp(stamp: Image.Image, target_h: int) -> Image.Image | None:
    """裁掉透明边再按高度缩放. 无可见像素则跳过."""
    rgba = stamp.convert("RGBA")
    bbox = rgba.getbbox()
    if bbox is None:
        return None
    cropped = rgba.crop(bbox)
    width, height = cropped.size
    if height <= 0 or width <= 0:
        return None
    new_h = target_h
    new_w = max(1, round(width * new_h / height))
    return cropped.resize((new_w, new_h), Image.Resampling.LANCZOS)


def _paste_stamps(
    img: Image.Image,
    stamps_by_corner: dict[WatermarkCorner, list[Image.Image]],
    *,
    pad: int,
    gap: int,
) -> None:
    """同角按列表顺序向内叠: 上角往下, 下角往上; 右角右对齐."""
    width, height = img.size
    for corner, stamps in stamps_by_corner.items():
        if not stamps:
            continue
        right = corner in _RIGHT_CORNERS
        if corner in _BOTTOM_CORNERS:
            y = height - pad
            for stamp in stamps:
                stamp_w, stamp_h = stamp.size
                y -= stamp_h
                x = width - pad - stamp_w if right else pad
                img.paste(stamp, (x, y), stamp)
                y -= gap
        else:
            y = pad
            for stamp in stamps:
                stamp_w, stamp_h = stamp.size
                x = width - pad - stamp_w if right else pad
                img.paste(stamp, (x, y), stamp)
                y += stamp_h + gap


def apply_cover_watermarks(
    path: Path,
    *,
    has_subtitle: bool,
    uncensored: bool,
    mosaic: Mosaic | None,
    definition: str | None,
    jpeg_quality: int,
    watermark_dir: Path | None = None,
    scale: float,
    corners: Mapping[WatermarkKind, WatermarkCorner] | None = None,
) -> bool:
    """叠到库路径封面/海报. 无标记或无图则不动. 不修改 Resource 原图."""
    stems = _stamp_stems(has_subtitle=has_subtitle, uncensored=uncensored, mosaic=mosaic, definition=definition)
    if not stems:
        return False
    try:
        with Image.open(path) as src:
            img = src.convert("RGBA")
        width, height = img.size
        if width <= 0 or height <= 0:
            return False
        ratio = min(_SCALE_MAX, max(_SCALE_MIN, scale))
        target_h = max(_STAMP_MIN_HEIGHT, round(height * ratio))
        pad = max(4, target_h // 8)
        gap = max(4, target_h // 10)
        grouped: dict[WatermarkCorner, list[Image.Image]] = {corner: [] for corner in WatermarkCorner}
        for stem in stems:
            raw = load_stamp(stem, watermark_dir)
            if raw is None:
                continue
            fitted = _fit_stamp(raw, target_h)
            if fitted is None:
                continue
            grouped[_corner_for(stem, corners)].append(fitted)
        if not any(grouped.values()):
            return False
        _paste_stamps(img, grouped, pad=pad, gap=gap)
        _save_jpeg(img, path, jpeg_quality)
        return True
    except Exception as e:
        logger.warning("cover watermark failed", path=str(path), error=str(e))
        return False


def apply_cover_watermarks_from_info(
    path: Path,
    info: FileInfo,
    content_type: ContentType,
    *,
    jpeg_quality: int,
    watermark_dir: Path | None = None,
    scale: float,
    corners: Mapping[WatermarkKind, WatermarkCorner] | None = None,
) -> bool:
    """``content_type`` 是条目类型: 无码章与列表角标同用 ``parsing/file_info.py::shows_uncensored`` 的口径."""
    return apply_cover_watermarks(
        path,
        has_subtitle=info.has_subtitle,
        uncensored=shows_uncensored(info.mosaic, content_type),
        mosaic=info.mosaic,
        definition=info.definition,
        jpeg_quality=jpeg_quality,
        watermark_dir=watermark_dir,
        scale=scale,
        corners=corners,
    )
