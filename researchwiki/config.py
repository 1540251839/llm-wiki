from __future__ import annotations

import os
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional, Union

from .secrets import read_deepseek_key


DEFAULT_ANALYSIS_MAX_OUTPUT_TOKENS = 4096


DEFAULT_CONFIG: Dict[str, Any] = {
    "llm": {
        "provider": "deepseek",
        "model": "deepseek-flash",
        "base_url": "https://api.deepseek.com",
        "timeout_seconds": 180,
        "max_retries": 1,
        "max_output_tokens": 8192,
        "json_max_retries": 1,
    },
    "wiki": {"root": "./wiki", "language": "zh-CN", "extraction_granularity": "standard",
            "community_match_threshold": 0.6},
    "database": {"path": "./data/researchwiki.db"},
    "qa": {"answer_policy": "augmented", "fallback_strategy": "model",
           "allow_general_knowledge": True, "strict_paper_facts": True,
           "citation_repair_attempts": 1, "augmented_variant": "B3", "paper_reading": "complete",
           "compact_review": False, "research_coverage": False, "research_refinement": True, "research_max_tokens": None,
           "knowledge_route": False, "concise_facts": False, "evidence_min_relevance": 0.0,
           "evidence_sufficiency": "rules"},
    "retrieval": {
        "top_k": 8,
        "max_context_chars": 48000,
        "response_reserve_chars": 6000,
        "max_page_chars": 9000,
        "graph_expansion": True,
        "diagnostics": True,
        "evidence_selection": False,
        "evidence_strategy": "A0",
        "a6_preservation": "protect_top3",
        "a6_extra": 3,
        "a6_claim_anchors": "located",
        "evidence_candidate_budget": "auto",
        "experiment_qa": True,
        "chunking": {"max_chars": 512, "overlap_chars": 80, "parent_chars": 4096,
                     "child_chars": 384, "strategy": "auto"},
        "fusion": {"rank_constant": 60, "keyword_weight": 0.3,
                   "vector_weight": 0.7, "graph_weight": 0.05},
        # BGE models served by tools/bge_service.py; off until that service runs.
        "rerank": {"enabled": False, "base_url": "http://127.0.0.1:8766/v1", "model": "BAAI/bge-reranker-v2-m3",
                   "timeout_seconds": 30, "max_candidates": 40},
        "ranking": {"rerank_weight": 0.6, "retrieval_weight": 0.3,
                    "source_weight": 0.1, "wiki_boost": 0.05, "mmr_lambda": 0.75},
        "expansion": {"parent": True, "neighbors": 0, "max_chars": 2400},
        "vector": {
            "enabled": False,
            "include_sources": True,
            "provider": "local",
            "model": "BAAI/bge-m3",
            "base_url": "http://127.0.0.1:8766/v1",
            "timeout_seconds": 120,
            "batch_size": 32,
        },
    },
    "ingestion": {
        "quality_mode": "basic",
        "section_aware_extraction": False,
        "max_attempts": 3,
        "max_chunk_chars": 12000,
        "analysis_max_output_tokens": DEFAULT_ANALYSIS_MAX_OUTPUT_TOKENS,
        "min_chunk_chars": 2000,
        "max_split_depth": 2,
    },
    "parser": {"backend": "auto", "grobid_url": "", "docling": {"enabled": False, "artifacts_path": ""}},
}


@dataclass
class Config:
    root: Path
    llm: Dict[str, Any]
    wiki: Dict[str, Any]
    database: Dict[str, Any]
    retrieval: Dict[str, Any]
    ingestion: Dict[str, Any]
    parser: Dict[str, Any]
    qa: Dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_CONFIG["qa"]))

    @property
    def wiki_root(self) -> Path:
        return self._resolve(self.wiki.get("root", "./wiki"))

    @property
    def wiki_language(self) -> str:
        """Default response language. Original source fields remain unchanged."""
        language = str(self.wiki.get("language") or "zh-CN").strip().lower()
        return "zh-CN" if language.startswith("zh") else "en"


    @property
    def wiki_granularity(self) -> str:
        """Wiki page density, independent of basic/standard/high paper extraction."""
        value = str(self.wiki.get("extraction_granularity") or "standard").strip().lower()
        if value not in {"focused", "standard", "exhaustive"}:
            raise ValueError("wiki.extraction_granularity must be focused, standard or exhaustive")
        return value

    @property
    def community_match_threshold(self) -> float:
        value = float(self.wiki.get("community_match_threshold", 0.6))
        if not 0 < value <= 1:
            raise ValueError("wiki.community_match_threshold must be in (0, 1]")
        return value

    @property
    def db_path(self) -> Path:
        return self._resolve(self.database.get("path", "./data/researchwiki.db"))

    @property
    def top_k(self) -> int:
        try:
            return int(self.retrieval.get("top_k", 8))
        except (TypeError, ValueError):
            return 8

    @property
    def quality_mode(self) -> str:
        value = str(self.ingestion.get("quality_mode", "basic")).strip().lower()
        return value if value in {"basic", "standard", "high"} else "basic"

    @property
    def max_ingest_attempts(self) -> int:
        try:
            return max(1, min(10, int(self.ingestion.get("max_attempts", 3))))
        except (TypeError, ValueError):
            return 3

    @property
    def vector_config(self) -> Dict[str, Any]:
        value = self.retrieval.get("vector") or {}
        return dict(value) if isinstance(value, dict) else {}

    def _resolve(self, value: str) -> Path:
        path = Path(os.path.expanduser(str(value)))
        return path if path.is_absolute() else self.root / path


def _scalar(value: str) -> Any:
    value = value.strip()
    if not value:
        return ""
    if (value.startswith("\"") and value.endswith("\"")) or (value.startswith("'") and value.endswith("'")):
        return value[1:-1]
    if value.lower() in {"true", "false"}:
        return value.lower() == "true"
    try:
        return int(value)
    except ValueError:
        return value


def _simple_yaml(text: str) -> Dict[str, Any]:
    """Small YAML subset parser used only when PyYAML is unavailable."""
    data: Dict[str, Any] = {}
    section: Optional[Dict[str, Any]] = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 0 and line.endswith(":"):
            section = {}
            data[line[:-1].strip()] = section
        elif section is not None and ":" in line:
            key, value = line.strip().split(":", 1)
            section[key.strip()] = _scalar(value)
    return data


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and value and not os.environ.get(key):
            os.environ[key] = value


def _load_env_file(root_path: Path) -> Dict[str, str]:
    """Read KEY=VALUE pairs from <root>/.env (gitignored local secrets)."""
    env_path = root_path / ".env"
    values: Dict[str, str] = {}
    if not env_path.exists():
        return values
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
            value = value[1:-1]
        values[key.strip()] = value
    return values


def load_config(root: Union[str, Path] = ".") -> Config:
    root_path = Path(root).expanduser().resolve()
    _load_dotenv(root_path / ".env")
    config_path = root_path / "config.yaml"
    data: Dict[str, Any] = {}
    if config_path.exists():
        try:
            import yaml  # type: ignore
            loaded = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
            if isinstance(loaded, dict):
                data = loaded
        except ImportError:
            data = _simple_yaml(config_path.read_text(encoding="utf-8"))
    # Each workspace owns its nested settings. Mutating one Config must not
    # change defaults (or another workspace's Wiki root/vector configuration).
    merged = deepcopy(DEFAULT_CONFIG)
    for key, value in data.items():
        if isinstance(value, dict):
            merged[key] = dict(deepcopy(DEFAULT_CONFIG.get(key, {})), **value)
        else:
            merged[key] = value
    file_env = _load_env_file(root_path)
    if not merged["llm"].get("api_key"):
        provider = str(merged["llm"].get("provider") or "").lower()
        provider_keys = {
            "deepseek": ("DEEPSEEK_API_KEY",),
            "moonshot": ("MOONSHOT_API_KEY", "KIMI_API_KEY"),
            "kimi": ("KIMI_API_KEY", "MOONSHOT_API_KEY"),
            "openai": ("OPENAI_API_KEY",),
        }
        names = provider_keys.get(provider, (provider.upper() + "_API_KEY",))
        for name in names:
            value = os.environ.get(name) or file_env.get(name)
            if value:
                merged["llm"] = dict(merged["llm"], api_key=value)
                break
    rerank = merged["retrieval"].get("rerank")
    if isinstance(rerank, dict) and not rerank.get("api_key"):
        key = file_env.get("RERANK_API_KEY") or os.environ.get("RERANK_API_KEY")
        if key:
            merged["retrieval"]["rerank"] = dict(rerank, api_key=key)
    # Explicitly saved local API key takes precedence over inherited shell/.env
    # credentials so the web settings page remains consistent after a restart.
    saved_key = read_deepseek_key(root_path)
    if saved_key:
        was_deepseek = str(merged["llm"].get("provider") or "").lower() == "deepseek"
        merged["llm"] = dict(
            merged["llm"], api_key=saved_key, provider="deepseek",
            base_url="https://api.deepseek.com",
            model=merged["llm"].get("model") if was_deepseek else "deepseek-chat",
        )
    qa = merged["qa"]
    if not isinstance(qa, dict) or qa.get("answer_policy") not in ("augmented", "grounded"):
        raise ValueError("qa.answer_policy must be augmented or grounded")
    if qa["fallback_strategy"] not in ("model", "fixed") or type(qa["allow_general_knowledge"]) is not bool:
        raise ValueError("qa.fallback_strategy must be model or fixed and allow_general_knowledge must be boolean")
    if type(qa["compact_review"]) is not bool:
        raise ValueError("qa.compact_review must be boolean")
    if qa["strict_paper_facts"] is not True:
        raise ValueError("qa.strict_paper_facts must be true")
    if type(qa["citation_repair_attempts"]) is not int or qa["citation_repair_attempts"] not in (0, 1):
        raise ValueError("qa.citation_repair_attempts must be 0 or 1")
    if type(qa["research_coverage"]) is not bool:
        raise ValueError("qa.research_coverage must be boolean")
    if type(qa["research_refinement"]) is not bool:
        raise ValueError("qa.research_refinement must be boolean")
    token_cap = qa["research_max_tokens"]
    if token_cap is not None and (type(token_cap) is not int or token_cap < 1):
        raise ValueError("qa.research_max_tokens must be null or a positive integer")
    if qa["paper_reading"] not in {"off", "sections", "planned", "complete"}:
        raise ValueError("qa.paper_reading must be off, sections, planned or complete")
    if qa["augmented_variant"] not in ("B1", "B2", "B3", "B4", "B5"):
        raise ValueError("qa.augmented_variant must be B1, B2, B3, B4 or B5")
    if type(qa.get("knowledge_route", False)) is not bool or type(qa.get("concise_facts", False)) is not bool:
        raise ValueError("qa.knowledge_route and qa.concise_facts must be boolean")
    if qa.get("evidence_sufficiency", "rules") not in ("off", "rules", "llm"):
        raise ValueError("qa.evidence_sufficiency must be off, rules or llm")
    gate = qa.get("evidence_min_relevance", 0.0)
    if isinstance(gate, bool) or not isinstance(gate, (int, float)) or not 0 <= gate <= 1:
        raise ValueError("qa.evidence_min_relevance must be a number from 0 to 1")
    retrieval = merged["retrieval"] or {}
    if str(retrieval.get("a6_preservation") or "protect_top3") not in {"extend", "protect_top3", "fuse"}:
        raise ValueError("retrieval.a6_preservation must be extend, protect_top3 or fuse")
    if str(retrieval.get("a6_claim_anchors") or "located") not in {"located", "supported", "off"}:
        raise ValueError("retrieval.a6_claim_anchors must be located, supported or off")
    provider = (retrieval.get("rerank") or {}).get("provider") if isinstance(retrieval.get("rerank"), dict) else None
    if str(provider or "http").strip().lower() not in {"http", "llm"}:
        raise ValueError("retrieval.rerank.provider must be http or llm")
    return Config(
        root=root_path,
        llm=merged["llm"],
        wiki=merged["wiki"],
        database=merged["database"],
        retrieval=merged["retrieval"],
        ingestion=merged["ingestion"],
        parser=merged["parser"],
        qa=qa,
    )
