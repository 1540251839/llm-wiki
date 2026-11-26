"""Read-only, opt-in cross-paper retrieval experiment."""
from __future__ import annotations

from typing import Annotated, Literal, Optional

from fastapi import HTTPException
from pydantic import BaseModel, Field

from ..graph.retrieval import retrieve_graph_experiment
from ..index.database import Database


SourceId = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
CellId = Annotated[str, Field(min_length=1, max_length=200)]


class GraphRetrievalRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    strategy: Literal["baseline", "neighbors", "paths"] = "baseline"
    bridge_type: Literal["dataset", "method"] = "dataset"
    entity: str = Field(default="", max_length=160)
    source_ids: Optional[list[SourceId]] = Field(default=None, max_length=12)
    top_k: int = Field(default=8, ge=1, le=30)
    measurements: Optional[dict[SourceId, CellId]] = Field(default=None, min_length=2, max_length=2)


def register_graph_retrieval_routes(app, config):
    @app.post("/api/graph/retrieval")
    def graph_retrieval(request: GraphRetrievalRequest):
        database = Database(config.db_path, readonly=True)
        try:
            database.conn.execute("BEGIN")
            return retrieve_graph_experiment(config, database, **request.model_dump())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        finally:
            database.close()
