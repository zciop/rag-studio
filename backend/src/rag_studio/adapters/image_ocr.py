"""Local native Tesseract image OCR. No vision inference or external upload."""

from __future__ import annotations

import csv
import io
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .parsers import ParsedBlock, ParseError, ParseResult, assemble

MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_PIXELS = 20_000_000


def _recognize(path: Path, psm: int) -> str:
    executable = shutil.which("tesseract")
    if executable is None:
        raise ParseError("OCR_NOT_INSTALLED", "로컬 Tesseract 및 kor/eng 언어팩을 설치하세요", retryable=True)
    try:
        result = subprocess.run(
            [executable, str(path), "stdout", "-l", "kor+eng", "--psm", str(psm), "tsv"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=90,
            check=True,
            # 여러 작업이 함께 돌 때 스레드끼리 다퉈 시간 초과가 나는 것을 막는다. 한 장의 속도는 같다.
            env={"OMP_THREAD_LIMIT": "1", **os.environ},
        )
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        raise ParseError("OCR_FAILED", "Tesseract 인식 실패 — 설치 및 언어팩을 확인하세요", retryable=True) from exc
    return result.stdout


def _blocks(tsv: str, width: int, height: int, psm: int) -> list[ParsedBlock]:
    groups: dict[tuple[int, int, int], list[tuple[str, tuple[int, int, int, int]]]] = {}
    try:
        for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
            if row["level"] != "5" or not row["text"].strip():
                continue
            left, top, w, h = (int(row[name]) for name in ("left", "top", "width", "height"))
            if not (0 <= left < left + w <= width and 0 <= top < top + h <= height):
                raise ValueError("invalid OCR pixel box")
            key = (int(row["block_num"]), int(row["par_num"]), int(row["line_num"]))
            groups.setdefault(key, []).append((row["text"].strip(), (left, top, left + w, top + h)))
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise ParseError("OCR_OUTPUT_INVALID", "OCR 출력의 문자 위치를 확인할 수 없어요") from exc
    blocks = []
    for words in groups.values():
        boxes = [box for _, box in words]
        bbox = [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]
        blocks.append(
            ParsedBlock(
                " ".join(word for word, _ in words),
                kind="text",
                page=1,
                meta={
                    "source": "native-tesseract",
                    "bbox_px": bbox,
                    "image_size": [width, height],
                    "coordinate_origin": "top-left",
                    "coordinate_space": "exif-oriented-image",
                    "psm": psm,
                    "verified": False,
                },
            )
        )
    return blocks


def parse_image(kind: str, data: bytes, *, psm: Any = 11) -> ParseResult:
    if type(psm) is not int or psm not in (3, 6, 11):
        raise ParseError("OCR_PROFILE_INVALID", "이미지 OCR 방식은 3, 6, 11 중 선택하세요")
    if len(data) > MAX_IMAGE_BYTES:
        raise ParseError("FILE_TOO_LARGE", "이미지는 15 MB까지 지원해요")
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError as exc:
        raise ParseError("OCR_NOT_INSTALLED", "Pillow 설치 후 다시 읽으세요", retryable=True) from exc
    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory) / "input.png"
        try:
            with Image.open(io.BytesIO(data)) as image:
                expected = "PNG" if kind == "png" else "JPEG"
                if image.format != expected or getattr(image, "n_frames", 1) != 1:
                    raise ParseError("FILE_DISGUISED", "단일 PNG 또는 JPEG 이미지가 필요해요")
                width, height = image.size
                if width * height > MAX_PIXELS:
                    raise ParseError("IMAGE_TOO_LARGE", "이미지 해상도는 2천만 픽셀까지 지원해요")
                # Browsers display EXIF-oriented pixels. OCR must use the same coordinate space.
                oriented = ImageOps.exif_transpose(image)
                width, height = oriented.size
                oriented.convert("RGB").save(target, format="PNG")
        except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
            raise ParseError("IMAGE_CORRUPT", "이미지를 읽지 못했어요") from exc
        blocks = _blocks(_recognize(target, psm), width, height, psm)
    return assemble(
        blocks,
        "image.tesseract",
        page_count=1,
        needs_ocr_pages=[] if blocks else [1],
        warnings=[{"code": "OCR_UNVERIFIED", "message": "이미지 글자 인식은 원문 검수가 필요해요"}],
    )
