from __future__ import annotations

import base64
from functools import lru_cache
import importlib.util
from pathlib import Path
from threading import Lock
from typing import Any

from fastapi import APIRouter, HTTPException, Response, status
import fitz
from starlette.concurrency import run_in_threadpool

from backend.context import image_map_renderer
from backend.schemas import (
    ImageMapExportRequest,
    ImageMapMissingGlyphCheckRequest,
    ImageMapRenderRequest,
    ImageMapTraceGlyphsRequest,
)


router = APIRouter(prefix="/image-map", tags=["图像映射渲染"])


@router.post(
    "/render",
    summary="导出图像映射 JPG 或 PNG",
    description=(
        "接收 image-map-editor 导出的完整 Fabric JSON，在无头 Chromium 中按 workarea 裁切，"
        "并直接返回指定 DPI 的 JPG 或 PNG 文件。"
    ),
    responses={
        200: {
            "description": "渲染后的 JPG 或 PNG 文件",
            "content": {
                "image/jpeg": {},
                "image/png": {},
            },
        }
    },
)
async def render_image_map(payload: ImageMapRenderRequest):
    _reject_local_resource_paths(payload.document)
    try:
        content, result = await run_in_threadpool(
            image_map_renderer.render_bytes,
            payload.document,
            output_format=payload.file_format,
            dpi=payload.dpi,
            quality=payload.quality,
            background_color=payload.background_color,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    media_type = "image/jpeg" if payload.file_format == "jpg" else "image/png"
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": (
                f'attachment; filename="image-map-render.{payload.file_format}"'
            ),
            "X-Image-Width": str(result.get("width") or ""),
            "X-Image-Height": str(result.get("height") or ""),
            "X-Image-DPI": str(result.get("dpi") or payload.dpi),
            "X-Fabric-Version": str(result.get("fabric_version") or ""),
        },
    )


@router.post(
    "/export",
    summary="统一导出图像映射 PNG、JPG、SVG 或转曲 SVG",
    description=(
        "接收 image-map-editor 的完整 Fabric JSON，使用后端统一的无头 Chromium 渲染引擎"
        "及同源矢量 PDF 转曲引擎输出 PNG/JPG/SVG/转曲 SVG，保证编辑器导出与生产文件 100% 一致。"
    ),
)
async def export_image_map(payload: ImageMapExportRequest):
    _reject_local_resource_paths(payload.document)
    try:
        content, result = await run_in_threadpool(
            image_map_renderer.export_bytes,
            payload.document,
            output_format=payload.file_format,
            dpi=payload.dpi,
            quality=payload.quality,
            background_color=payload.background_color,
            safe_distances=payload.safe_distances,
            use_safe_distance=payload.use_safe_distance,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        detail = str(exc)
        status_code = (
            status.HTTP_400_BAD_REQUEST
            if ("转曲失败" in detail or "已阻止导出" in detail or "字体" in detail)
            else status.HTTP_502_BAD_GATEWAY
        )
        raise HTTPException(status_code=status_code, detail=detail) from exc

    if payload.file_format in {"svg", "text-to-svg"}:
        media_type = "image/svg+xml; charset=utf-8"
        ext = "svg"
    elif payload.file_format == "jpg":
        media_type = "image/jpeg"
        ext = "jpg"
    else:
        media_type = "image/png"
        ext = "png"

    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": (
                f'attachment; filename="image-map-export.{ext}"'
            ),
            "X-Image-Width": str(result.get("width") or ""),
            "X-Image-Height": str(result.get("height") or ""),
            "X-Image-DPI": str(result.get("dpi") or payload.dpi),
            "X-Fabric-Version": str(result.get("fabric_version") or ""),
        },
    )


def _reject_local_resource_paths(document: Any) -> None:
    if isinstance(document, list):
        for item in document:
            _reject_local_resource_paths(item)
        return
    if not isinstance(document, dict):
        return
    for key in ("src", "fontUrl", "font_url"):
        value = document.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        normalized = value.strip().lower()
        if normalized.startswith(("https://", "http://", "data:")):
            continue
        if key == "src" and value.lstrip().startswith("<"):
            continue
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"{key} 只允许 HTTP(S)、data URL 或内联 SVG，不能读取服务器本地路径",
        )
    for value in document.values():
        if isinstance(value, (dict, list)):
            _reject_local_resource_paths(value)


_FONT_CHECK_CACHE_LOCK = Lock()
_FONT_CHECK_RESOURCE_LOADER = None


def _get_renderer_python_module(module_name: str, filename: str):
    module_path = image_map_renderer.renderer_dir / "python" / filename
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载渲染辅助模块：{module_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@lru_cache(maxsize=1)
def _load_glyph_vectorizer():
    return _get_renderer_python_module("image_map_glyph_vectorizer", "glyph_vectorizer.py")


@lru_cache(maxsize=1)
def _load_render_module():
    return _get_renderer_python_module("image_map_render_helper", "render.py")


@lru_cache(maxsize=128)
def _cached_fitz_font_for_bytes(font_bytes: bytes) -> fitz.Font:
    return fitz.Font(fontbuffer=font_bytes)


def _load_font_bytes_for_glyph_check(font_url: str, font_family: str) -> bytes:
    global _FONT_CHECK_RESOURCE_LOADER
    normalized = font_url.strip()
    if normalized.startswith("data:") and "," in normalized:
        encoded = normalized.split(",", 1)[1]
        raw = base64.b64decode(encoded)
    elif normalized.lower().startswith(("http://", "https://")):
        render_mod = _load_render_module()
        with _FONT_CHECK_CACHE_LOCK:
            if _FONT_CHECK_RESOURCE_LOADER is None:
                _FONT_CHECK_RESOURCE_LOADER = render_mod.ResourceLoader(
                    retry_attempts=2,
                    retry_delay_seconds=0.5,
                    cache_max_bytes=64 * 1024 * 1024,
                )
            raw, _mime = _FONT_CHECK_RESOURCE_LOADER.load(
                normalized,
                resource_kind="字体",
                label=font_family,
            )
    else:
        raise ValueError("fontUrl 只允许 HTTP(S) 或 data URL")
    render_mod = _load_render_module()
    return render_mod.normalize_browser_font(raw)


def _check_missing_glyphs_sync(items: list[dict[str, str]]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for item in items:
        font_family = str(item.get("font_family") or "").strip()
        font_url = str(item.get("font_url") or "").strip()
        chars = str(item.get("chars") or "")
        if not font_url or not chars:
            results.append(
                {
                    "font_family": font_family,
                    "font_url": font_url,
                    "missing_chars": [],
                }
            )
            continue
        raw_bytes = _load_font_bytes_for_glyph_check(font_url, font_family)
        font = _cached_fitz_font_for_bytes(raw_bytes)
        missing: list[str] = []
        seen: set[str] = set()
        for ch in chars:
            if ch.isspace() or ch in seen:
                continue
            seen.add(ch)
            cp = ord(ch)
            # Ignore zero-width / variation selector control characters
            if cp in (0x200B, 0x200C, 0x200D, 0xFE0E, 0xFE0F, 0xFEFF):
                continue
            if not font.has_glyph(cp):
                missing.append(ch)
        results.append(
            {
                "font_family": font_family,
                "font_url": font_url,
                "missing_chars": missing,
            }
        )
    return results


@router.post(
    "/check-missing-glyphs",
    summary="检测文本中主字体缺失的字符",
    description="基于服务端缓存的字体文件检测指定文本中哪些字符在主字体中缺失，供编辑器按当前操作人浏览器精确抓取缺字轮廓。",
)
async def check_missing_glyphs(payload: ImageMapMissingGlyphCheckRequest):
    raw_items: list[dict[str, str]] = []
    for item in payload.items:
        url = item.font_url.strip()
        lower = url.lower()
        if not lower.startswith(("http://", "https://", "data:")):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="fontUrl 只允许 HTTP(S) 或 data URL，不能读取服务器本地路径",
            )
        raw_items.append(
            {
                "font_family": item.font_family,
                "font_url": url,
                "chars": item.chars,
            }
        )
    try:
        results = await run_in_threadpool(_check_missing_glyphs_sync, raw_items)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"缺字检测失败：{exc}") from exc
    return {"results": results}


@router.post(
    "/trace-glyphs",
    summary="将浏览器高分辨率缺字截图矢量化为 SVG 路径",
    description="将编辑器在当前用户浏览器中截取的高分辨率缺字透明位图转换为平滑矢量 SVG 路径（归一化 1000 UPM），供无头浏览器与转曲 SVG 100% 复现用户预览效果。",
)
async def trace_glyphs(payload: ImageMapTraceGlyphsRequest):
    if not payload.items:
        return {"glyphs": []}
    vectorizer = _load_glyph_vectorizer()
    raw_items = [item.model_dump() for item in payload.items]
    try:
        glyphs = await run_in_threadpool(vectorizer.trace_glyph_batch, raw_items)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"缺字矢量化失败：{exc}") from exc
    return {"glyphs": glyphs}
