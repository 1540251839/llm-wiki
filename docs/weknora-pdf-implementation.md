# WeKnora-inspired PDF processing on an isolated development branch

This branch keeps the existing ResearchWiki Paper / Method / Dataset / Topic and
Claim-verification pipeline, but introduces an **explicit** adaptive retrieval
chunker, independent parent-chunk records, and an **opt-in** layout PDF parser.

## What is implemented

1. Adaptive splitter in `researchwiki/index/adaptive_chunker.py`: a structure
   profile, `auto / heading / heuristic / recursive / legacy` modes,
   three candidate tiers, WeKnora-inspired validation/fallback, protected
   Markdown code/table/math spans, hierarchical heading breadcrumbs, and
   separate parent/child splitting. Child embedding text can include the
   breadcrumb, but raw quoted evidence never does.
2. Ingest now uses the adaptive strategy because `config.yaml` and
   `DEFAULT_CONFIG` explicitly select `strategy: auto`. The
   parent and child budgets are **4096** and **384** characters. `max_chars: 512`
   is retained for flat/legacy compatibility; the small child overlap is
   computed as `child_chars // 5` (76 by default). An unset strategy still
   means `legacy`, matching WeKnora's backward-compatible setting.
3. SQLite stores **independent parent records** in `source_parent_chunks`
   and keeps a parent index on each child. Old duplicated parent metadata is
   preserved temporarily for compatibility. Source and independent parent
   records must agree before contextual expansion is allowed.
4. The retrieval vector content includes the paper title, heading context
   and raw child text. Headings are not silently inserted into the original
   evidence quote; the child span and source hash remain authoritative.
5. `pymupdf-layout` is a new, versioned, **opt-in** parser. It uses
   geometric two-column ordering and typography/section-number hints.
   It is **not** a full PDFium/XY-cut/MinerU parser, and does not run OCR.
   The old `pymupdf` parser and its version are retained for historical
   Claim verification.

## Try without modifying the existing corpus

On the feature branch, install dependencies in a disposable environment:

```bash
python -m pip install -e '.[dev]'
rw chunk-preview path/to/paper.pdf --backend pymupdf-layout --strategy auto --limit 12
rw chunk-preview path/to/paper.pdf --backend pymupdf --strategy legacy --limit 12
```

The preview command does **not** write to the database, call an LLM, or create
embeddings. It reports parser identity, page-specific selected tier, ordered
candidate tiers, rejection reasons, and example chunks with raw character
spans. It can be used to compare the baseline and layout parser on the same
PDF.

The default parser remains `auto` (old PyMuPDF) to avoid changing the
meaning of previously approved citations. To use the new layout parser for
**new data**, make an explicit workspace configuration change:

```yaml
parser:
  backend: pymupdf-layout
```

Changing a parser on an existing corpus is a deliberate evidence migration:
legacy Claim offsets and human approvals are **not** transferred. Restore the
old adapter for historical evidence or fully re-extract/review those sources.

After selecting the chunking strategy in an existing workspace, stop the
running server, back up the workspace, then execute `rw build` to
rebuild **retrieval** chunks and optional embeddings. This does not imply
regenerating the deep paper extraction, or re-approving old claims.

## Important differences from WeKnora

- The adaptive selection currently runs **per parser page**, because the
  ResearchWiki source index stores one page and one exact character range
  per child. WeKnora operates on document Markdown and can map one chunk to
  several source locators. **Cross-page chunks are not implemented here.**
- The Heading/Heuristic/Legacy tiers, oversize protection and coalescing
  are a Python implementation inspired by WeKnora, **not a byte-for-byte Go
  translation**. The WeKnora validator thresholds and strategy ordering are
  intentionally mirrored and covered by tests.
- Two-column geometric reconstruction is heuristic. It does not recover all
  tables, formula semantics, scanned pages, figure bounding boxes or complex
  magazine-style layouts. For low-quality PDFs, compare against external
  structured parsers and inspect the resulting source spans.
- No new OCR, MinerU deployment, web-agent runtime or general-purpose Wiki
  Map-Reduce scheduler is included in this branch. Existing scientific Wiki
  compilation and Claim review remain unchanged on purpose.

## Compatibility and regression checks

```bash
python -m pytest -q
node --check researchwiki/web/static/app.js
```

New tests in `tests/test_weknora_pdf_adaptive.py` cover profile selection,
tier validation, raw-source offsets, parent-child indexing and explicit PDF
parser identities. GitHub Actions also runs the full existing test suite on
this feature branch.

## Source references

- [WeKnora profiler](https://github.com/Tencent/WeKnora/blob/main/internal/infrastructure/chunker/profiler.go)
- [WeKnora tier dispatcher](https://github.com/Tencent/WeKnora/blob/main/internal/infrastructure/chunker/strategy.go)
- [WeKnora validator](https://github.com/Tencent/WeKnora/blob/main/internal/infrastructure/chunker/validator.go)
- [WeKnora built-in PDF reader](https://github.com/Tencent/WeKnora/blob/main/docreader/parser/pdf_parser.py)

No new copy of WeKnora's code was added: this is an independently
implemented Python adaptation of the documented and observed algorithms.
