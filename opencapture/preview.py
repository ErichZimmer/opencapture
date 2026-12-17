from __future__ import annotations

import json
import re
from collections.abc import Mapping
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image

from .validation import ProjectError


__all__ = [
    'autoscale_flag',
    'camera_setting_bits',
    'camera_slot_from_path',
    'encode_preview_png',
    'image_encoding_bits',
    'pixel_format_bits',
    'resolve_preview_bits',
    'scale_for_preview',
]

_SLOT_PATTERN = re.compile(r'(?:^|/)(cam(?:1[01]|[0-9]))(?:[_./]|$)')
_TIFF_IMAGE_DESCRIPTION = 270
_TIFF_MAX_SAMPLE_VALUE = 281


def autoscale_flag(args: Mapping[str, object]) -> bool:
    value = args.get('autoscale')
    if value is None:
        return False

    return str(value).strip().lower() in ('1', 'true', 'yes', 'on')


def pixel_format_bits(pixel_format: object) -> int | None:
    if (
        not isinstance(pixel_format, str)
        or not pixel_format.startswith('Mono')
    ):
        return None

    digits = pixel_format[4:]
    if not digits.isascii() or not digits.isdecimal():
        return None

    bits = int(digits)
    if 1 <= bits <= 16:
        return bits

    return None


def _tiff_tag_bits(tags):
    maximum = tags.get(_TIFF_MAX_SAMPLE_VALUE)
    if maximum is not None:
        sample_max = (
            maximum[0] if isinstance(maximum, (tuple, list)) else maximum
        )
        if isinstance(sample_max, int) and sample_max > 0:
            return min(16, sample_max.bit_length())

    description = tags.get(_TIFF_IMAGE_DESCRIPTION)
    if isinstance(description, bytes):
        description = description.decode('utf-8', errors='ignore')

    if not isinstance(description, str):
        return None

    try:
        metadata = json.loads(description)
    except ValueError:
        return None

    if isinstance(metadata, dict):
        return pixel_format_bits(metadata.get('pixel_format'))

    return None


def image_encoding_bits(image: Image.Image) -> int | None:
    annotated = image.info.get('sensorBits')
    if type(annotated) is int and 1 <= annotated <= 16:
        return annotated

    tags = getattr(image, 'tag_v2', None)
    if tags is not None:
        bits = _tiff_tag_bits(tags)
        if bits is not None:
            return bits

    if image.mode == 'L':
        return 8

    return None


def camera_slot_from_path(relative_path: Path | str | None) -> str | None:
    if not relative_path:
        return None

    normalized = str(relative_path).replace('\\', '/')
    match = _SLOT_PATTERN.search(normalized)
    if match is None:
        return None

    return match.group(1)


def camera_setting_bits(
    projects,
    project_id: str,
    *,
    slot: str | None = None,
    relative_path: Path | str | None = None,
) -> int | None:
    target = slot or camera_slot_from_path(relative_path)

    try:
        workspace = projects.load(project_id)
    except ProjectError:
        return None

    camera_files = workspace.get('cameraFiles') or {}
    if target is None and len(camera_files) == 1:
        target = next(iter(camera_files))
    if target is None:
        return None

    settings = camera_files.get(target)
    if not isinstance(settings, dict):
        return None

    return pixel_format_bits(settings.get('bitDepth'))


def resolve_preview_bits(
    image: Image.Image,
    projects=None,
    project_id: str | None = None,
    *,
    slot: str | None = None,
    relative_path: Path | str | None = None,
) -> int:
    bits = image_encoding_bits(image)
    if bits is not None:
        return bits

    if projects is not None and project_id is not None:
        configured = camera_setting_bits(
            projects,
            project_id,
            slot=slot,
            relative_path=relative_path,
        )
        if configured is not None and (image.mode == 'L' or configured > 8):
            return configured

    return 8 if image.mode == 'L' else 16


def scale_for_preview(
    source: Image.Image | np.ndarray,
    *,
    sensor_bits: int | None = None,
    autoscale: bool = False,
    max_size: tuple[int, int] | None = None,
) -> Image.Image:
    if isinstance(source, Image.Image):
        if source.mode in ('RGB', 'RGBA') and not autoscale:
            display = source.copy()
            if max_size is not None:
                display.thumbnail(max_size)
            return display

        default_bits = 8 if source.mode == 'L' else 16
        bits = sensor_bits or image_encoding_bits(source) or default_bits
        pixels = np.asarray(source)
    else:
        pixels = np.asarray(source)
        default_bits = 8 if pixels.dtype == np.uint8 else 16
        bits = sensor_bits or default_bits

    scaled = _scale_pixels(pixels, bits=bits, autoscale=autoscale)
    display = Image.fromarray(scaled)
    if max_size is not None:
        display.thumbnail(max_size)

    return display


def encode_preview_png(
    source: Image.Image | np.ndarray,
    *,
    sensor_bits: int | None = None,
    autoscale: bool = False,
    max_size: tuple[int, int] | None = None,
) -> BytesIO:
    display = scale_for_preview(
        source,
        sensor_bits=sensor_bits,
        autoscale=autoscale,
        max_size=max_size,
    )

    encoded = BytesIO()
    display.save(encoded, format='PNG')
    encoded.seek(0)
    return encoded


def _scale_pixels(pixels, *, bits, autoscale):
    if autoscale and pixels.size > 0:
        low = np.float32(pixels.min())
        high = np.float32(pixels.max())
        if high > low:
            normalized = (
                (pixels.astype(np.float32) - low)
                * np.float32(255.0)
                / (high - low)
            )
            return np.clip(normalized, 0.0, 255.0).astype(np.uint8)

    if pixels.dtype == np.uint8 and bits == 8:
        return pixels

    ceiling = np.float32((1 << bits) - 1)
    normalized = pixels.astype(np.float32) * np.float32(255.0) / ceiling
    return np.clip(normalized, 0.0, 255.0).astype(np.uint8)
