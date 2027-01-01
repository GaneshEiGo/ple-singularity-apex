r"""harness/vision.py — On-Demand Multimodal Engineering Drawing Inspection (v11.0).

Renders high-DPI cropped regions of PDF plans, title blocks, riser diagrams, load tables,
and DXF CAD drawings inside the task container (`/tmp/ple_harness/scripts/render_visual.py`),
auto-resizing to <= 1600 px and <= 600 KB so frames remain fast and cheap.

Provides provider-aware multimodal content blocks for Gemini Native (`inlineData`),
OpenAI Chat Completions (`image_url`), and Anthropic Messages (`image`), with automatic
text-metadata fallback whenever `supports_vision` is False.
"""

from __future__ import annotations

import json
from typing import Any

MAX_VISUAL_DIM_PX = 1600
MAX_VISUAL_BYTES = 600 * 1024

RENDER_VISUAL_SCRIPT = r'''#!/usr/bin/env python3
"""Container-side high-DPI PDF/DXF/image visual renderer for PLE-Singularity-APEX v11.0."""
import base64
import io
import json
import os
import sys

MAX_DIM = 1600
MAX_BYTES = 600 * 1024


def _compress_pil(img):
    w, h = img.size
    if max(w, h) > MAX_DIM:
        scale = MAX_DIM / float(max(w, h))
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))))
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    raw = buf.getvalue()
    mime = "image/png"
    if len(raw) > MAX_BYTES:
        rgb = img.convert("RGB")
        for q in (82, 68, 55):
            jbuf = io.BytesIO()
            rgb.save(jbuf, format="JPEG", quality=q, optimize=True)
            if len(jbuf.getvalue()) <= MAX_BYTES:
                raw = jbuf.getvalue()
                mime = "image/jpeg"
                break
        else:
            raw = jbuf.getvalue()
            mime = "image/jpeg"
    return raw, mime, img.size


def render_pdf(path, page=1, crop_box=None, dpi=220):
    try:
        import pymupdf as fitz  # PyMuPDF >= 1.24
    except ImportError:
        import fitz  # PyMuPDF fallback
    from PIL import Image

    doc = fitz.open(path)
    total_pages = len(doc)
    idx = max(0, min(total_pages - 1, int(page) - 1))
    pg = doc[idx]
    rect = pg.rect
    clip = None
    if isinstance(crop_box, (list, tuple)) and len(crop_box) == 4:
        x0, y0, x1, y1 = [max(0.0, min(1.0, float(v))) for v in crop_box]
        if x1 > x0 and y1 > y0:
            clip = fitz.Rect(rect.x0 + x0 * rect.width, rect.y0 + y0 * rect.height,
                             rect.x0 + x1 * rect.width, rect.y0 + y1 * rect.height)
    mat = fitz.Matrix(dpi / 72.0, dpi / 72.0)
    pix = pg.get_pixmap(matrix=mat, clip=clip, alpha=False)
    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    raw, mime, (rw, rh) = _compress_pil(img)
    text_preview = (pg.get_text("text", clip=clip) or "")[:2000]
    doc.close()
    return {
        "ok": True,
        "kind": "pdf",
        "path": path,
        "page": idx + 1,
        "total_pages": total_pages,
        "width": rw,
        "height": rh,
        "mime": mime,
        "bytes": len(raw),
        "b64": base64.b64encode(raw).decode("ascii"),
        "text_preview": text_preview,
    }


def render_dxf(path, dxf_layers=None):
    import ezdxf
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from PIL import Image

    doc = ezdxf.readfile(path)
    msp = doc.modelspace()
    layer_filter = set(dxf_layers) if dxf_layers else None
    fig, ax = plt.subplots(figsize=(10, 8), dpi=160)
    plotted = 0
    for e in msp:
        if layer_filter and getattr(e.dxf, "layer", None) not in layer_filter:
            continue
        etype = e.dxftype()
        if etype == "LINE":
            s, t = e.dxf.start, e.dxf.end
            ax.plot([s.x, t.x], [s.y, t.y], linewidth=0.8)
            plotted += 1
        elif etype in ("LWPOLYLINE", "POLYLINE"):
            try:
                pts = list(e.get_points()) if etype == "LWPOLYLINE" else [(v.dxf.location.x, v.dxf.location.y) for v in e.vertices]
                if len(pts) >= 2:
                    xs = [p[0] for p in pts]
                    ys = [p[1] for p in pts]
                    ax.plot(xs, ys, linewidth=0.9)
                    plotted += 1
            except Exception:
                pass
        elif etype == "CIRCLE":
            c = e.dxf.center
            circ = plt.Circle((c.x, c.y), e.dxf.radius, fill=False, linewidth=0.8)
            ax.add_patch(circ)
            plotted += 1
        if plotted >= 15000:
            break
    ax.set_aspect("equal", adjustable="datalim")
    ax.grid(True, alpha=0.25)
    ax.set_title(f"DXF: {os.path.basename(path)} ({plotted} entities)")
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    img = Image.open(buf)
    raw, mime, (rw, rh) = _compress_pil(img)
    return {
        "ok": True,
        "kind": "dxf",
        "path": path,
        "entities_plotted": plotted,
        "width": rw,
        "height": rh,
        "mime": mime,
        "bytes": len(raw),
        "b64": base64.b64encode(raw).decode("ascii"),
    }


def render_image(path, crop_box=None):
    from PIL import Image

    img = Image.open(path)
    if isinstance(crop_box, (list, tuple)) and len(crop_box) == 4:
        w, h = img.size
        x0, y0, x1, y1 = [max(0.0, min(1.0, float(v))) for v in crop_box]
        if x1 > x0 and y1 > y0:
            img = img.crop((int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h)))
    raw, mime, (rw, rh) = _compress_pil(img)
    return {
        "ok": True,
        "kind": "image",
        "path": path,
        "width": rw,
        "height": rh,
        "mime": mime,
        "bytes": len(raw),
        "b64": base64.b64encode(raw).decode("ascii"),
    }


def main():
    req = json.loads(sys.argv[1])
    path = req["path"]
    if not os.path.isfile(path):
        print(json.dumps({"ok": False, "error": f"File not found: {path}"}))
        return
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == ".pdf":
            res = render_pdf(path, page=req.get("page", 1), crop_box=req.get("crop_box"), dpi=req.get("dpi", 220))
        elif ext == ".dxf":
            res = render_dxf(path, dxf_layers=req.get("dxf_layers"))
        elif ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
            res = render_image(path, crop_box=req.get("crop_box"))
        else:
            res = {"ok": False, "error": f"Unsupported visual format: {ext}"}
    except Exception as exc:
        res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(res))


if __name__ == "__main__":
    main()
'''


def encode_image_for_provider(
    b64_data: str,
    mime: str = "image/png",
    provider: str = "openai_compat",
    supports_vision: bool = True,
    label: str = "Engineering drawing render",
) -> dict[str, Any]:
    """Build a provider-compatible multimodal content block, or graceful text fallback if vision is unsupported."""
    if not supports_vision or not b64_data:
        return {
            "type": "text",
            "text": f"[Visual render unavailable for text-only model: {label} ({mime}, {len(b64_data)} b64 chars)]",
        }
    prov = (provider or "openai_compat").lower()
    if prov == "anthropic_native":
        return {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": mime,
                "data": b64_data,
            },
        }
    if prov == "gemini_native":
        return {
            "inlineData": {
                "mimeType": mime,
                "data": b64_data,
            }
        }
    # Default: OpenAI Chat Completions multimodal image_url block
    return {
        "type": "image_url",
        "image_url": {"url": f"data:{mime};base64,{b64_data}"},
    }


DEFAULT_MAX_MULTIMODAL_IMAGES = 10
DEFAULT_MAX_MULTIMODAL_BYTES = 12 * 1024 * 1024


def cap_multimodal_attachments(
    images: list[dict[str, Any]],
    max_images: int = DEFAULT_MAX_MULTIMODAL_IMAGES,
    max_total_bytes: int = DEFAULT_MAX_MULTIMODAL_BYTES,
    priority_keywords: list[str] | None = None,
) -> dict[str, Any]:
    """Deterministically cap multimodal image attachments to protect payload budgets.

    Prioritizes images whose path/label/caption matches `priority_keywords` (or
    smaller/higher-signal renders on ties), enforces both `max_images` and
    `max_total_bytes`, and returns a compact manifest of deferred images so the
    agent knows what remains inspectable on demand.
    """
    kws = [str(k).strip().lower() for k in (priority_keywords or []) if str(k).strip()]

    def _est_bytes(item: dict[str, Any]) -> int:
        if isinstance(item.get("bytes"), (int, float)) and int(item["bytes"]) > 0:
            return int(item["bytes"])
        b64 = str(item.get("b64") or item.get("data") or "")
        if b64:
            return max(1, (len(b64) * 3) // 4)
        return 0

    def _score(idx: int, item: dict[str, Any]) -> tuple[int, int, int]:
        hay = " ".join(
            str(item.get(k) or "") for k in ("path", "file", "label", "caption", "title", "kind")
        ).lower()
        hits = sum(1 for kw in kws if kw in hay)
        explicit_prio = int(item.get("priority", 0) or 0)
        return (-(hits * 10 + explicit_prio), _est_bytes(item), idx)

    indexed = list(enumerate(images or []))
    indexed.sort(key=lambda pair: _score(pair[0], pair[1]))

    selected: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    total_bytes = 0
    cap_imgs = max(0, int(max_images))
    cap_bytes = max(0, int(max_total_bytes))

    for _, item in indexed:
        sz = _est_bytes(item)
        if len(selected) < cap_imgs and (total_bytes + sz <= cap_bytes or (len(selected) == 0 and sz <= cap_bytes)):
            selected.append(item)
            total_bytes += sz
        else:
            deferred.append({
                "path": str(item.get("path") or item.get("file") or item.get("label") or ""),
                "page": item.get("page"),
                "bytes": sz,
                "reason": "max_images" if len(selected) >= cap_imgs else "max_total_bytes",
            })

    return {
        "selected": selected,
        "deferred": deferred,
        "selected_count": len(selected),
        "deferred_count": len(deferred),
        "total_bytes": total_bytes,
        "max_images": cap_imgs,
        "max_total_bytes": cap_bytes,
    }