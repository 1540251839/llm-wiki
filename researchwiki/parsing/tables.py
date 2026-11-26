"""Physical PDF table cells, independent of the parser used for text offsets."""
from __future__ import annotations

import hashlib
import re
import threading

try:
    import pymupdf as pdf
except ImportError:
    import fitz as pdf

TABLE_PARSER = "pymupdf-table-cells-v2"
# Older supported PyMuPDF releases use module-global table-detection state.
_PDF_TABLE_LOCK = threading.Lock()
_CAPTION = re.compile(r"^(?:Table\s+(?:[A-Z]?\d+|[IVX]+)\b(?!\s+(?:and Table|shows?|demonstrates?|reports?|summarizes?|lists?|compares?|presents?)\b)|表\s*[一二三四五六七八九十\d]+)", re.I)
_NOTE = re.compile(r"^(?:Notes?\b|Footnotes?\b|注[：:]|[*†‡])", re.I)
_TABLE_NUMBER = re.compile(r"(?:\bTable\s+([A-Z]?\d+|[IVX]+)\b|表\s*([一二三四五六七八九十\d]+))", re.I)
_CONDITION_LEAD = re.compile(r"^(?:For|In)\s+Table\s+\w+\s*[,，:：]|^(?:对于|针对)\s*表\s*[一二三四五六七八九十\d]+\s*[,，:：]", re.I)


METRICS = {
    "accuracy": ("accuracy", "acc", "acc."), "AUROC": ("auroc", "roc-auc", "auc-roc"),
    "AUC": ("auc",), "F1": ("f1", "f1 score", "f1-score"),
    "macro-F1": ("macro-f1", "macro f1", "macro avg f1"),
    "micro-F1": ("micro-f1", "micro f1"), "weighted-F1": ("weighted-f1", "weighted f1"),
    "precision": ("precision", "prec", "prec."), "recall": ("recall", "rec", "rec."), "MAE": ("mae",), "RMSE": ("rmse",),
    "AUPRC": ("auprc",), "mAP": ("map",), "BLEU": ("bleu",),
}


def metric_name(value):
    label = re.sub(r"\s*\(?%\)?|[↑↓]", "", value.casefold()).strip()
    return next((key for key, aliases in METRICS.items() if label in aliases), None)


def clean(text):
    return " ".join(str(text or "").split())


def _box(coords):
    return [round(float(x), 3) for x in coords]


def _lines(page):
    lines = []
    for block in page.get_text("dict", flags=pdf.TEXTFLAGS_DICT & ~pdf.TEXT_PRESERVE_IMAGES)["blocks"]:
        previous = None
        for line in block.get("lines", []):
            value = clean("".join(s["text"] for s in line["spans"]))
            if not value:
                continue
            rect = pdf.Rect(line["bbox"])
            if previous is not None:
                box, label = lines[-1]
                wrapped = (len(label) >= 35 and -3 <= rect.y0 - previous.y1 <= 4
                           and abs(rect.x0 - box.x0) < 4 and not _NOTE.match(value) and not _CAPTION.match(value))
                if wrapped:
                    lines[-1] = (box | rect, label + " " + value)
                    previous = rect
                    continue
            lines.append((rect, value))
            previous = rect if _CAPTION.match(value) or _NOTE.match(value) else None
    return lines


def _same_column(rect, region):
    overlap = min(rect.x1, region.x1) - max(rect.x0, region.x0)
    return overlap > min(rect.width, region.width) / 2


def _label_distance(rect, region):
    if region.y1 <= rect.y0:
        return rect.y0 - region.y1
    if rect.y1 <= region.y0:
        return region.y0 - rect.y1
    return float("inf")


def _table_id(source_id, page_number, region):
    position = f"{source_id}:{page_number}:{_box(region)}"
    return hashlib.sha256(position.encode()).hexdigest()[:24]


def _word_text(words, rect):
    """Cell membership by the glyphs' word midpoints avoids clipping ascenders."""
    selected = [word for word in words
                if rect.x0 <= (word[0] + word[2]) / 2 < rect.x1
                and rect.y0 <= (word[1] + word[3]) / 2 < rect.y1]
    return clean(" ".join(w[4] for w in sorted(selected, key=lambda w: (w[5], w[6], w[7]))))


def _capture(found, source_id, page_number, caption, lines, words):
    region = pdf.Rect(found.bbox)
    texts = [[clean(v) for v in row] for row in found.extract()]
    coords = [[_box(cell) if cell else None for cell in row.cells] for row in found.rows]
    # External column headings are physical text outside the ruled grid.
    header = getattr(found, "header", None)
    if header and header.external and len(header.names) == found.col_count:
        texts.insert(0, [clean(x) for x in header.names])
        coords.insert(0, [_box(x) if x else None for x in header.cells])
        region |= pdf.Rect(header.bbox)
    cells = []
    for row, boxes in zip(texts, coords):
        cells.append([{"text": text, "bbox": box, "matches_pdf": bool(box and text and
                      clean(_word_text(words, pdf.Rect(box))) == text)}
                      for text, box in zip(row, boxes)])
    notes = [text for rect, text in lines if _same_column(rect, region) and
             0 <= rect.y0 - region.y1 <= 34 and _NOTE.match(text)]
    return {"table_id": _table_id(source_id, page_number, region), "page": page_number,
            "bbox": _box(region), "caption": caption, "rows": cells, "footnotes": notes,
            "parser": TABLE_PARSER, "source_id": source_id, "status": "located"}


def _horizontal_rules(page):
    groups = {}
    for drawing in page.get_drawings():
        for item in drawing["items"]:
            if item[0] == "l":
                a, b = item[1:3]
                if abs(a.y - b.y) > 1:
                    continue
                x0, x1, y = min(a.x, b.x), max(a.x, b.x), a.y
            elif item[0] == "re" and item[1].height <= 2:
                x0, x1, y = item[1].x0, item[1].x1, item[1].y0
            else:
                continue
            if x1 - x0 >= 80:
                groups.setdefault((round(x0 / 2)*2, round(x1 / 2)*2), set()).add(round(y, 1))
    return groups


def _text_bands(words):
    bands = []
    for word in sorted(words, key=lambda w: ((w[1]+w[3])/2, w[0])):
        cy = (word[1] + word[3]) / 2
        if not bands or abs(cy - bands[-1][0]) > 2:
            bands.append((cy, []))
        bands[-1][1].append(word)
    return [sorted(line, key=lambda w: w[0]) for _, line in bands]


def _three_rule_tables(page, source_id, captions, assigned, lines, words, covered):
    # Many publisher tables have only a top rule, a header rule and a bottom
    # rule. Accept a simple header only when several rows independently agree
    # on every column, leaving a clear shared gutter between adjacent values.
    result = []
    numeric = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)%?")
    for (x0, x1), rules in _horizontal_rules(page).items():
        ys = sorted(rules)
        for top, mid, bottom in zip(ys, ys[1:], ys[2:]):
            if mid-top < 7 or bottom-mid < 12:
                continue
            region = pdf.Rect(x0, top, x1, bottom)
            if any((region & box).get_area() > region.get_area() * .5 for box in covered):
                continue
            nearby = [(i,_label_distance(rect,region)) for i,(rect,_) in enumerate(captions)
                      if i not in assigned and _same_column(rect,region)]
            idx, distance = min(nearby,key=lambda item:item[1],default=(-1,999))
            if distance > 42:
                continue
            enclosed = [w for w in words if x0 <= (w[0]+w[2])/2 < x1 and top <= (w[1]+w[3])/2 < bottom]
            header = _text_bands([w for w in enclosed if (w[1]+w[3])/2 < mid])
            body = _text_bands([w for w in enclosed if (w[1]+w[3])/2 >= mid])
            if len(header) != 1 or len(body) < 2:
                continue
            columns = []
            for band in body:
                start = next((i for i,w in enumerate(band) if numeric.fullmatch(w[4])),len(band))
                if not 0 < start < len(band) or not all(numeric.fullmatch(w[4]) for w in band[start:]):
                    break
                columns.append([band[:start], *[[w] for w in band[start:]]])
            if len(columns) != len(body) or len({len(r) for r in columns}) != 1:
                continue
            breaks = [x0]
            for col in range(len(columns[0]) - 1):
                left = max(group[col][-1][2] for group in columns)
                right = min(group[col+1][0][0] for group in columns)
                centers = [(group[col+1][0][0]+group[col+1][0][2])/2 for group in columns]
                if right-left < 5 or max(centers)-min(centers) > 9:
                    break
                # Right-aligned numeric cells can be narrower than the metric
                # label. Place the first gutter using the printed header too.
                candidates = []
                for a,b in zip(header[0],header[0][1:]):
                    start, end = max(left,a[2]), min(right,b[0])
                    if end-start >= 3:
                        candidates.append(((start+end)/2, end-start))
                if not candidates:
                    break
                breaks.append(max(candidates, key=lambda x: x[1])[0])
            if len(breaks) != len(columns[0]):
                continue
            breaks.append(x1)
            boundaries = [top,mid] + [(max(w[3] for w in a)+min(w[1] for w in b))/2
                                        for a,b in zip(body,body[1:])] + [bottom]
            rows = []
            for ri,(y0,y1) in enumerate(zip(boundaries,boundaries[1:])):
                cells = []
                for ci,(xmin,xmax) in enumerate(zip(breaks,breaks[1:])):
                    box = pdf.Rect(xmin,y0,xmax,y1)
                    text = _word_text(enclosed, box)
                    valid = bool(text) and (not ri or text == clean(" ".join(w[4] for w in columns[ri-1][ci])))
                    cells.append({"text": text, "bbox": _box(box), "matches_pdf": valid})
                rows.append(cells)
            if not all(cell["matches_pdf"] for row in rows for cell in row):
                continue
            assigned.add(idx)
            covered.append(region)
            notes = [v for r,v in lines if _same_column(r,region) and 0<=r.y0-bottom<=34 and _NOTE.match(v)]
            result.append({"table_id":_table_id(source_id,page.number+1,region), "source_id":source_id,
                           "parser":TABLE_PARSER, "page":page.number+1,"bbox":_box(region),"rows":rows,
                           "caption":captions[idx][1],"footnotes":notes,"status":"located"})
    return result


def _word_center(word):
    return (word[0] + word[2]) / 2, (word[1] + word[3]) / 2


def _unpack_printed_grid(found, table, words):
    """Resolve printed subcolumns/rows inside a coarser PDF drawing grid.

    Bottom-tier metric labels fix the x axes. Numeric baselines fix row axes.
    A vertically centered model name is inherited only within a physical ruled
    row containing exactly one model label in that column.
    """
    physical = pdf.Rect(found.bbox)
    enclosed = [w for w in words if pdf.Point(*_word_center(w)) in physical]
    header_words = None
    method = None
    for band in _text_bands(enclosed):
        if sum(metric_name(w[4]) is not None for w in band) >= 2 and method:
            header_words = band
            break
        candidate = next((w for w in band if w[4].casefold() in {"method", "model", "approach", "system"}), None)
        if candidate:
            method = candidate
        if method and sum(metric_name(w[4]) is not None for w in band) >= 2:
            header_words = band
            break
        if any(re.fullmatch(r"\d*\.\d+", w[4]) for w in band):
            return
    if not header_words or not method:
        return
    anchors = list(header_words)
    if method not in anchors:
        anchors.append(method)
    anchors.sort(key=lambda w: w[0])
    if anchors[0] != method or any(w[4] in {"(%)", "%", "±"} for w in anchors):
        return
    centers = [_word_center(w)[0] for w in anchors]
    coarse = [pdf.Rect(box) for box in found.rows[0].cells if box]
    limits = [physical.x0]
    for i, (a, b) in enumerate(zip(centers, centers[1:])):
        cuts = [r.x1 for r in coarse if a < r.x1 < b]
        limits.append(cuts[0] if len(cuts) == 1 else (a+b)/2)
    limits.append(physical.x1)
    metric_cols = [i for i,w in enumerate(anchors) if metric_name(w[4])]
    def column(word):
        x = _word_center(word)[0]
        return next((i for i in range(len(anchors)) if limits[i] <= x < limits[i+1]), None)
    # Include just model names and numeric results for computing row baselines.
    # Modality glyphs, superscripts and subscripts may be a few points higher.
    baseline = sum(_word_center(w)[1] for w in header_words) / len(header_words)
    body = [w for w in enclosed if _word_center(w)[1] > baseline + 3]
    values = [w for w in body if column(w) in metric_cols and re.fullmatch(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)%?", w[4])]
    bands = _text_bands(values)
    if len(bands) < 2 or any(len({column(w) for w in band}) != len(band) for band in bands):
        return
    ys = [sum(_word_center(w)[1] for w in band)/len(band) for band in bands]
    if any(b-a < 3 for a,b in zip(ys,ys[1:])):
        return
    edges = [(ys[0]+baseline)/2, *[(a+b)/2 for a,b in zip(ys,ys[1:])], physical.y1]
    def cell(text, box, matches=True):
        return {"text": text, "bbox": _box(box), "matches_pdf": bool(text and matches)}
    # Retain parent labels only when original cell geometry spans the anchor.
    rows = []
    if _word_center(method)[1] < baseline - 3:
        top = []
        for rect in coarse:
            top_box = pdf.Rect(rect.x0, physical.y0, rect.x1, (baseline+_word_center(method)[1])/2)
            value = _word_text(enclosed, top_box)
            if value:
                top.append(cell(value,top_box))
        if not top:
            return
        rows.append(top)
    header = []
    for i,w in enumerate(anchors):
        y0 = _word_center(w)[1]
        # Method may itself be centered across the two header rows.
        y_floor = edges[0] if w != method or not rows else min(edges[0], baseline-1)
        box = pdf.Rect(limits[i],max(physical.y0, y0-3),limits[i+1],y_floor)
        if _word_text(enclosed,box) != w[4]:
            return
        header.append(cell(w[4],box))
    rows.append(header)
    method_col = [w for w in body if column(w)==0]
    modeled = 0
    for ri,cy in enumerate(ys):
        row = []
        for i in range(len(anchors)):
            rect = pdf.Rect(limits[i],edges[ri],limits[i+1],edges[ri+1])
            value = _word_text(enclosed,rect)
            item = cell(value,rect)
            if i == 0 and not value:
                scope = next((r.bbox for r in found.rows if r.bbox[1] <= cy < r.bbox[3]),None)
                if scope:
                    models = [w for w in method_col if scope[1] <= _word_center(w)[1] < scope[3]]
                    if len(_text_bands(models)) == 1:
                        model_box = pdf.Rect(limits[0],scope[1],limits[1],scope[3])
                        item=cell(_word_text(enclosed,model_box),model_box)
                        item["inherited"] = True
            row.append(item)
        if row[0]["text"]:
            modeled += 1
        # A split numeric token or two adjacent results in one inferred cell
        # invalidates this refinement. Preserve the original region for review.
        for w in bands[ri]:
            if row[column(w)]["text"] != w[4]:
                return
        rows.append(row)
    if modeled != len(bands):
        return
    table["rows"] = rows


def _condition_lines(page, lines):
    for rect, text in lines:
        if _CONDITION_LEAD.match(text):
            numbers = _TABLE_NUMBER.findall(text)
            if len(numbers) == 1:
                label = (numbers[0][0] or numbers[0][1]).casefold()
                yield label, {"kind": "text", "page": page.number + 1, "bbox": _box(rect), "quote": text}


def _bind_conditions(tables, references):
    by_label = {}
    for table in tables:
        table["condition_text"] = []
        label = _TABLE_NUMBER.match(table["caption"])
        if label:
            by_label.setdefault((label[1] or label[2]).casefold(), []).append(table)
    for label, anchor in references:
        matches = by_label.get(label, [])
        if len(matches) == 1:
            matches[0]["condition_text"].append(anchor)


def verify_cached_grids(content, tables, source_id):
    """Recheck cached grid labels and physical cells against the current PDF."""
    by_page = {}
    for table in tables:
        by_page.setdefault(table["page"], []).append(table)
    refs = []
    with _PDF_TABLE_LOCK, pdf.open(stream=content, filetype="pdf") as doc:
        if any(type(p) is not int or not 1 <= p <= len(doc) for p in by_page):
            raise ValueError("Invalid cached table page")
        for page in doc:
            lines = _lines(page)
            refs.extend(_condition_lines(page, lines))
            if page.number + 1 not in by_page:
                continue
            words = page.get_text("words", sort=False)
            for table in by_page[page.number + 1]:
                if table["source_id"] != source_id or table["parser"] != TABLE_PARSER:
                    raise ValueError("Cached grid source mismatch")
                if table["status"] != "located":
                    continue
                region = pdf.Rect(table["bbox"])
                if table["table_id"] != _table_id(source_id, table["page"], region):
                    raise ValueError("Cached table locator mismatch")
                near = [(rect, text) for rect, text in lines if _same_column(rect, region)]
                captions = {text for rect, text in near if _CAPTION.match(text) and _label_distance(rect, region) < 48}
                notes = [text for rect, text in near if _NOTE.match(text) and 0 <= rect.y0 - region.y1 <= 34]
                subcaptions = {text for rect, text in near if 0 <= region.y0 - rect.y1 < 12}
                if (table["caption"] and table["caption"] not in captions or notes != table["footnotes"]
                        or table.get("subcaption") and table["subcaption"] not in subcaptions):
                    raise ValueError("Cached table annotation mismatch")
                for row in table["rows"]:
                    for cell in row:
                        if cell["matches_pdf"] and cell["text"] != _word_text(words, pdf.Rect(cell["bbox"])):
                            raise ValueError("Cached cell mismatch")
    _bind_conditions(tables, refs)


def read_tables(content, source_id):
    """Unsupported/unruled grids remain page-region evidence for manual inspection."""
    tables = []
    references = []
    with _PDF_TABLE_LOCK, pdf.open(stream=content, filetype="pdf") as doc:
        for page in doc:
            lines = _lines(page)
            references.extend(_condition_lines(page, lines))
            captions = [(rect, text) for rect, text in lines if _CAPTION.match(text)]
            assigned = set()
            try:
                found = page.find_tables().tables
            except (AttributeError, ValueError, RuntimeError):
                found = []
            words = page.get_text("words", sort=False)
            covered = []
            for table in found:
                if table.col_count < 2 or table.row_count < 2:
                    continue
                region = pdf.Rect(table.bbox)
                covered.append(region)
                nearby = [(i, _label_distance(rect, region)) for i, (rect, _) in enumerate(captions)
                          if i not in assigned and _same_column(rect, region)]
                idx, distance = min(nearby, key=lambda item: item[1], default=(-1, 999))
                caption = ""
                if distance < 48:
                    assigned.add(idx)
                    caption = captions[idx][1]
                capture = _capture(table, source_id, page.number + 1, caption, lines, words)
                # Some typeset tables draw only dataset or method-group boxes.
                # Resolve their constituent scores using the actual glyphs.
                if any(len(re.findall(r"(?<!\w)\d*\.\d+(?!\w)", cell["text"])) > 1
                       for row in capture["rows"] for cell in row):
                    _unpack_printed_grid(table, capture, words)
                nearby = [(r, text) for r, text in lines if _same_column(r, region) and 0 <= region.y0-r.y1 < 12
                          and re.fullmatch(r"\([a-z]\)\s+.{1,70}datasets?\.?", text, re.I)]
                if len(nearby) == 1:
                    capture["subcaption"] = nearby[0][1]
                tables.append(capture)
            if captions and len(assigned) < len(captions):
                tables.extend(_three_rule_tables(page, source_id, captions, assigned, lines, words, covered))
            # A printed caption is evidence that a table is present, even when
            # the coordinates of its individual rows and columns are unclear.
            for i, (rect, caption) in enumerate(captions):
                if i not in assigned:
                    tables.append({"table_id": _table_id(source_id, page.number + 1, rect),
                                   "source_id": source_id, "parser": TABLE_PARSER, "page": page.number + 1,
                                   "bbox": _box(page.rect), "caption": caption, "rows": [], "footnotes": [],
                                   "status": "pending_review"})
    _bind_conditions(tables, references)
    return tables


def region_image(content, table, cell=None):
    """Return the source region with a box over the requested physical cell."""
    with pdf.open(stream=content, filetype="pdf") as doc:
        page = doc[table["page"] - 1]
        region = pdf.Rect(table["bbox"])
        if cell:
            selected = pdf.Rect(cell["bbox"])
            page.draw_rect(selected, color=(.78, .16, .09), width=1.4, overlay=True)
        clip = (region + (-6, -6, 6, 6)) & page.rect
        scale = min(2, 1400 / max(1, clip.width, clip.height))
        return page.get_pixmap(matrix=pdf.Matrix(scale, scale), clip=clip, alpha=False).tobytes("png")
