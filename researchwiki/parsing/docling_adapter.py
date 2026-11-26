"""Optional Docling structure overlay. Evidence offsets always refer to native pages."""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path


SCHEMA = 1


class StructureUnavailable(RuntimeError):
    pass


def docling_version():
    for package in ("docling-slim", "docling"):
        try:
            return metadata.version(package)
        except metadata.PackageNotFoundError:
            continue
    return None


def _box(box, page):
    if box is None or page is None:
        return None
    box = box.to_top_left_origin(page_height=page.size.height)
    coords = [box.l, box.t, box.r, box.b]
    return coords if all(math.isfinite(v) for v in coords) else None


def structure_items(doc):
    """Preserve tree order, table grid coordinates and physical regions."""
    items = []
    for item, level in doc.iterate_items():
        regions = [{"page_number": p.page_no, "bbox": _box(p.bbox, doc.pages.get(p.page_no))}
                   for p in item.prov]
        region = regions[0] if len(regions) == 1 else {"page_number": None, "bbox": None}
        entry = {"order": len(items) + 1, "level": level, "kind": item.label.value,
                 "text": getattr(item, "text", ""), "regions": regions, **region}
        if entry["kind"] == "table":
            entry["rows"], entry["columns"] = item.data.num_rows, item.data.num_cols
            entry["cells"] = [
                {"row": c.start_row_offset_idx, "column": c.start_col_offset_idx,
                 "row_span": c.row_span, "column_span": c.col_span,
                 "column_header": c.column_header, "row_header": c.row_header, "text": c.text,
                 "bbox": _box(c.bbox, doc.pages.get(region["page_number"]))}
                for c in item.data.table_cells
            ]
        items.append(entry)
    return items


def _convert(content, artifacts):
    from docling.datamodel.base_models import DocumentStream, InputFormat
    from docling.datamodel.pipeline_options import NativePdfPipelineOptions, PdfPipelineOptions
    from docling.document_converter import DocumentConverter, NativePdfFormatOption, PdfFormatOption

    if artifacts:
        options = PdfPipelineOptions(artifacts_path=artifacts, enable_remote_services=False,
                                     do_ocr=False, do_table_structure=True, do_formula_enrichment=True)
        pdf_format = PdfFormatOption(pipeline_options=options)
    else:
        pdf_format = NativePdfFormatOption(pipeline_options=NativePdfPipelineOptions())
    converter = DocumentConverter(allowed_formats=[InputFormat.PDF], format_options={InputFormat.PDF: pdf_format})
    result = converter.convert(DocumentStream(name="paper.pdf", stream=io.BytesIO(content)))
    if result.status.value != "success":
        raise StructureUnavailable("Docling 未完整处理此 PDF。")
    return structure_items(result.document)


def convert_pdf(content, artifacts=None):
    """Keep offline/model settings out of the web process and all other requests."""
    if docling_version() is None:
        raise StructureUnavailable("当前环境缺少 Docling，请安装项目的 docling 可选依赖。")
    if artifacts and not Path(artifacts).is_dir():
        raise StructureUnavailable("Docling 的本地模型目录不存在。")
    env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
           "HF_HUB_DISABLE_TELEMETRY": "1"}
    try:
        run = subprocess.run([sys.executable, "-m", __name__, "--convert", str(artifacts or "")],
                             input=content, capture_output=True, timeout=600, env=env)
    except subprocess.TimeoutExpired:
        raise StructureUnavailable("Docling 处理超时。") from None
    if run.returncode:
        raise StructureUnavailable("Docling 转换未完成，请核对可选依赖及当前模式需要的本地模型。")
    try:
        return json.loads(run.stdout)
    except (UnicodeDecodeError, ValueError):
        raise StructureUnavailable("Docling 返回了无法读取的结构数据。") from None


def _page_stream(text):
    """A whitespace-only search view with a map back to original character positions."""
    chars, offsets = [], []
    for match in re.finditer(r"\S+|\s+", text):
        token = match.group()
        if token.isspace():
            chars.append(" ")
            offsets.append(match.start())
        else:
            chars.append(token)
            offsets.extend(range(match.start(), match.end()))
    return "".join(chars), offsets


def _overlap(a, b):
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _attach_span(entry, page, streams, blocks):
    entry.pop("char_start", None)
    entry.pop("char_end", None)
    entry["alignment"] = "structure_only"
    needle = " ".join(entry["text"].split())
    if page not in streams or not needle:
        return
    text, offsets = streams[page]
    start = text.find(needle)
    if start < 0:
        return
    end = start + len(needle)
    if text.find(needle, start + 1) >= 0:
        entry["alignment"] = "ambiguous"
        return
    # A unique occurrence inside another word or a larger measurement is not a span.
    before, after = text[start - 1:start] if start else "", text[end:end + 1]
    if ((before.isascii() and before.isalnum() and needle[0].isascii() and needle[0].isalnum())
            or (after.isascii() and after.isalnum() and needle[-1].isascii() and needle[-1].isalnum())
            or (needle[0].isdigit() and before in {".", "+", "-"})
            or (needle[-1].isdigit() and (after == "%" or (after == "." and text[end + 1:end + 2].isdigit())))):
        return
    lo, hi = offsets[start], offsets[end - 1] + 1
    if hi - lo > 10000:  # /evidence serves at most 10,000 original characters per locator.
        return
    bbox = entry.get("bbox")
    if bbox and page in blocks:
        touching = [b for b in blocks[page] if b.char_start < hi and lo < b.char_end]
        if not touching or any(not _overlap(b.bbox, bbox) for b in touching):
            return
    entry.update(alignment="located", char_start=lo, char_end=hi)


def aligned_structure(items, document, source_id, version, mode):
    streams = {page.number: _page_stream(page.text) for page in document.pages}
    blocks = {}
    for block in document.blocks:
        if block.bbox:
            blocks.setdefault(block.page, []).append(block)
    located = candidates = 0
    for item in items:
        for entry in [item, *item.get("cells", [])]:
            _attach_span(entry, item["page_number"], streams, blocks)
            candidates += bool(entry["text"].strip())
            located += entry["alignment"] == "located"
    return {"schema": SCHEMA, "source_id": source_id, "parser_id": document.parser_id,
            "parser_version": document.parser_version, "enhancer_version": version, "mode": mode,
            "page_digests": [hashlib.sha256(p.text.encode()).hexdigest() for p in document.pages],
            "counts": {"items": len(items), "text_candidates": candidates, "located": located},
            "items": items}


if __name__ == "__main__" and sys.argv[1:2] == ["--convert"]:
    json.dump(_convert(sys.stdin.buffer.read(), sys.argv[2]), sys.stdout, ensure_ascii=False, allow_nan=False)
