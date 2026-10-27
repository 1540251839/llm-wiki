"""Replaceable offline parsers with a provenance-preserving document contract.

Knowledge extraction, indexing and model calls consume ParsedDocument; parser
adapters do not depend on the Wiki, database, Agent or a configured LLM.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple, Union
from urllib.parse import quote

from ..models import ParsedDocument


@dataclass(frozen=True)
class ParserAdapter:
    name: str
    version: str
    extensions: Tuple[str, ...]
    parse: Callable[[Path], ParsedDocument]


_PARSERS: Dict[str, ParserAdapter] = {}
_BUILTIN_DEFAULTS = {".pdf": "pymupdf", ".docx": "office-xml", ".txt": "text",
                     ".md": "text", ".markdown": "text"}


def _builtins() -> None:
    from .pdf import _builtin_parse_file, PARSER_VERSION, TEXT_PARSER_VERSION
    from .layout import parse_layout_pdf, LAYOUT_PARSER_VERSION
    for name, version, extensions, parser in (
        ("pymupdf", PARSER_VERSION, (".pdf",), _builtin_parse_file),
        ("pymupdf-layout", LAYOUT_PARSER_VERSION, (".pdf",), parse_layout_pdf),
        ("office-xml", TEXT_PARSER_VERSION, (".docx",), _builtin_parse_file),
        ("text", TEXT_PARSER_VERSION, (".txt", ".md", ".markdown"), _builtin_parse_file),
    ):
        _PARSERS.setdefault(name, ParserAdapter(name, version, extensions, parser))


def register_parser(adapter: ParserAdapter, *, replace: bool = False) -> None:
    """Register trusted application code, not a callable supplied by a request."""
    _builtins()
    if not adapter.name or not adapter.version or not callable(adapter.parse):
        raise ValueError("A parser needs a stable name, version and parse callable")
    if not adapter.extensions or any(not suffix.startswith(".") for suffix in adapter.extensions):
        raise ValueError("Parser extensions must use suffixes such as .pdf")
    if adapter.name in _PARSERS and not replace:
        raise ValueError("Parser is already registered: " + adapter.name)
    _PARSERS[adapter.name] = adapter


def available_parsers() -> list[Dict[str, object]]:
    _builtins()
    return [{"id": parser.name, "version": parser.version, "extensions": list(parser.extensions)}
            for parser in sorted(_PARSERS.values(), key=lambda parser: parser.name)]


def parser_for_path(path: Union[str, Path], backend: Optional[str] = None) -> ParserAdapter:
    _builtins()
    suffix = Path(path).suffix.lower()
    name = backend if backend and backend != "auto" else _BUILTIN_DEFAULTS.get(suffix)
    if not name or name not in _PARSERS:
        raise ValueError("No registered parser for " + (str(backend) if backend else suffix))
    parser = _PARSERS[name]
    if suffix not in parser.extensions:
        raise ValueError("Parser " + name + " does not support " + suffix)
    return parser


def _validate(document: ParsedDocument) -> None:
    if not isinstance(document, ParsedDocument):
        raise ValueError("Parser must return ParsedDocument")
    pages = {}
    for page in document.pages:
        if not isinstance(page.number, int) or page.number < 1 or page.number in pages or not isinstance(page.text, str):
            raise ValueError("Parser pages need unique positive numbers and original text")
        pages[page.number] = page.text
    if document.text != "\n\n".join(page.text for page in document.pages):
        raise ValueError("Parser document text must be the ordered original page text")
    for block in document.blocks:
        text = pages.get(block.page)
        if (text is None or not 0 <= block.char_start < block.char_end <= len(text)
                or text[block.char_start:block.char_end] != block.text):
            raise ValueError("Parser block does not match its original page span")
    for asset in document.assets:
        if (not asset.asset_id or not asset.uri or asset.page is not None and asset.page not in pages
                or not asset.uri.startswith(("pdf-image:", "zip-member:", "asset:"))):
            raise ValueError("Parser asset must reference embedded/local document content")


def _markdown(document: ParsedDocument) -> str:
    """Display-only Markdown; source evidence always uses the parser page text."""
    from .pdf import section_heading
    import re
    sections = []
    visual_headings = {(block.page, block.char_start): str(block.section or block.text).strip()
                       for block in document.blocks if block.block_type == "heading"}
    for page in document.pages:
        lines = []
        offset = 0
        for raw_line in page.text.splitlines(keepends=True):
            line = raw_line.rstrip("\r\n")
            heading = section_heading(line)
            visual = visual_headings.get((page.number, offset))
            title = (visual or heading or "").strip()
            if title and not line.lstrip().startswith("#") and len(line.strip()) <= 120 and not line.rstrip().endswith((".", "。")):
                numbered = re.match(r"^(\d+(?:\.\d+)*)\.?\s+", title)
                level = min(6, len(numbered.group(1).split(".")) + 1) if numbered else 2
                lines.append("#" * level + " " + line.strip())
            else:
                lines.append(line)
            offset += len(raw_line)
        sections.append("<!-- source-page:" + str(page.number) + " -->\n" + "\n".join(lines))
        for asset in document.assets:
            if asset.page == page.number:
                sections.append("![" + asset.asset_id + "](" + quote(asset.uri, safe=":/") + ")")
    for asset in document.assets:
        if asset.page is None:
            sections.append("![" + asset.asset_id + "](" + quote(asset.uri, safe=":/") + ")")
    return "\n\n".join(sections)


def parse_document(path: Union[str, Path], backend: Optional[str] = None) -> ParsedDocument:
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(str(source))
    parser = parser_for_path(source, backend)
    document = parser.parse(source)
    _validate(document)
    document.parser_id = parser.name
    document.parser_version = parser.version
    document.quality["parser_id"] = parser.name
    document.quality["parser_version"] = parser.version
    if not document.markdown:
        document.markdown = _markdown(document)
    return document


def document_parser_identity(document: ParsedDocument) -> Dict[str, str]:
    identity = {"parser_id": document.parser_id or str(document.quality.get("parser_id") or ""),
                "parser_version": document.parser_version or str(document.quality.get("parser_version") or "")}
    return {key: value for key, value in identity.items() if value}


def paper_parser_identity(paper: Any) -> Dict[str, str]:
    metadata = paper.extraction_meta or {}
    sources = [metadata, metadata.get("document_quality") or {}, paper.quality or {}]
    # Explicit parser-owned metadata wins over model payloads. Claim evidence
    # is supplementary provenance and is never used to select executable code.
    for source in sources:
        if isinstance(source, dict) and source.get("parser_id"):
            return {"parser_id": str(source["parser_id"]),
                    "parser_version": str(source.get("parser_version") or "")}
    # Historical extractions recorded a version before engine ids existed.
    # Keep that version constraint rather than silently accepting a new engine.
    for source in sources:
        if isinstance(source, dict) and source.get("parser_version"):
            return {"parser_version": str(source["parser_version"])}
    return {}


def assert_paper_parser(document: ParsedDocument, paper: Any) -> None:
    expected = paper_parser_identity(paper)
    actual = document_parser_identity(document)
    if expected and (expected.get("parser_id") and expected["parser_id"] != actual.get("parser_id") or
                     expected.get("parser_version") and expected["parser_version"] != actual.get("parser_version")):
        raise ValueError("Stored evidence parser identity/version changed; re-extract the complete source")


def parse_for_paper(path: Union[str, Path], paper: Any) -> ParsedDocument:
    """Reopen extraction evidence with its historical parser, not UI defaults."""
    expected = paper_parser_identity(paper)
    document = parse_document(path, backend=expected.get("parser_id") or None)
    assert_paper_parser(document, paper)
    return document
