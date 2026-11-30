"""Local BGE-M3 embeddings and BGE-Reranker-v2-M3 behind the endpoints ResearchWiki already calls.

    POST /v1/embeddings  {"model", "input": [...]}         -> {"data": [{"index", "embedding"}], "usage"}
    POST /v1/rerank      {"model", "query", "documents"}   -> {"results": [{"index", "relevance_score"}], "usage"}

Run it in its own environment so torch stays out of the application:

    python -m venv .venv-bge && .venv-bge/bin/pip install torch "FlagEmbedding>=1.3" fastapi uvicorn
    .venv-bge/bin/python tools/bge_service.py --port 8766

Without --embedding-path/--rerank-path the models download from the Hub on first use.
Dense BGE-M3 vectors only; sparse and ColBERT outputs are not used. Rerank scores
are the model's sigmoid-normalised relevance in [0, 1]. Models load on first use.
"""
import argparse
import threading
import time
from typing import List

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

EMBEDDING_MODEL = "BAAI/bge-m3"
RERANK_MODEL = "BAAI/bge-reranker-v2-m3"

app = FastAPI(title="ResearchWiki local BGE service")
_lock = threading.Lock()
_models = {}
_settings = {"device": None, "fp16": True, "max_length": 1024, "batch_size": 16}
_paths = {EMBEDDING_MODEL: EMBEDDING_MODEL, RERANK_MODEL: RERANK_MODEL}


def _device():
    if _settings["device"]:
        return _settings["device"]
    import torch
    if torch.cuda.is_available():
        return "cuda"
    return "mps" if torch.backends.mps.is_available() else "cpu"


def _model(name):
    if name not in _models:
        from FlagEmbedding import BGEM3FlagModel, FlagReranker
        device, fp16 = _device(), _settings["fp16"] and _device() != "cpu"
        if name == EMBEDDING_MODEL:
            _models[name] = BGEM3FlagModel(_paths[name], use_fp16=fp16, devices=device)
        else:
            _models[name] = FlagReranker(_paths[name], use_fp16=fp16, devices=device)
    return _models[name]


def _tokens(texts):
    return sum(len(text.split()) for text in texts)


class EmbeddingRequest(BaseModel):
    model: str = EMBEDDING_MODEL
    input: List[str]


class RerankRequest(BaseModel):
    model: str = RERANK_MODEL
    query: str
    documents: List[str]
    top_n: int = 0
    return_documents: bool = False


@app.get("/health")
def health():
    return {"status": "ok", "device": _device(), "loaded": sorted(_models),
            "embedding_model": EMBEDDING_MODEL, "rerank_model": RERANK_MODEL}


@app.post("/v1/embeddings")
def embeddings(request: EmbeddingRequest):
    if request.model != EMBEDDING_MODEL:
        raise HTTPException(400, "this service only provides " + EMBEDDING_MODEL)
    if not request.input or len(request.input) > 256:
        raise HTTPException(400, "input must hold 1 to 256 texts")
    started = time.monotonic()
    with _lock:
        output = _model(EMBEDDING_MODEL).encode(
            request.input, batch_size=_settings["batch_size"], max_length=_settings["max_length"],
            return_dense=True, return_sparse=False, return_colbert_vecs=False)
    vectors = output["dense_vecs"]
    count = _tokens(request.input)
    return {"object": "list", "model": EMBEDDING_MODEL,
            "data": [{"object": "embedding", "index": i, "embedding": [float(x) for x in vector]}
                     for i, vector in enumerate(vectors)],
            "usage": {"prompt_tokens": count, "total_tokens": count},
            "elapsed_ms": round((time.monotonic() - started) * 1000)}


@app.post("/v1/rerank")
def rerank(request: RerankRequest):
    if request.model != RERANK_MODEL:
        raise HTTPException(400, "this service only provides " + RERANK_MODEL)
    if not request.documents or len(request.documents) > 200:
        raise HTTPException(400, "documents must hold 1 to 200 texts")
    started = time.monotonic()
    with _lock:
        scores = _model(RERANK_MODEL).compute_score(
            [[request.query, text] for text in request.documents], normalize=True,
            batch_size=_settings["batch_size"], max_length=_settings["max_length"])
    if not isinstance(scores, list):
        scores = [scores]
    results = [{"index": i, "relevance_score": min(1.0, max(0.0, float(score)))} for i, score in enumerate(scores)]
    results.sort(key=lambda row: -row["relevance_score"])
    if request.top_n:
        results = results[:request.top_n]
    count = _tokens([request.query, *request.documents])
    return {"model": RERANK_MODEL, "results": results, "usage": {"prompt_tokens": count, "total_tokens": count},
            "elapsed_ms": round((time.monotonic() - started) * 1000)}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--device", choices=("cuda", "mps", "cpu"))
    parser.add_argument("--no-fp16", action="store_true")
    parser.add_argument("--max-length", type=int, default=1024)
    parser.add_argument("--embedding-path", help="local copy of " + EMBEDDING_MODEL)
    parser.add_argument("--rerank-path", help="local copy of " + RERANK_MODEL)
    parser.add_argument("--preload", action="store_true", help="load both models before serving")
    args = parser.parse_args()
    _settings.update(device=args.device, fp16=not args.no_fp16, max_length=args.max_length)
    _paths.update({EMBEDDING_MODEL: args.embedding_path or EMBEDDING_MODEL,
                   RERANK_MODEL: args.rerank_path or RERANK_MODEL})
    if args.preload:
        _model(EMBEDDING_MODEL)
        _model(RERANK_MODEL)
    import uvicorn
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
