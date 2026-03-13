"""
Hybrid retriever for AuthLookup.

Tries graph traversal first for structured PA lookup.
Falls back to ChromaDB vector search for unstructured/incomplete results.
Merges results from both sources, graph taking priority.
"""

from typing import Any

from src.core.graph_query_engine import GraphQueryEngine, GraphResult
from src.core.policy_extractor import extract as policy_extract
from src.lookup.vector_store import PolicyVectorStore


class HybridRetriever:
    """Graph-first retrieval with vector fallback; returns pipeline-shaped requirements dict."""

    def __init__(
        self,
        graph_engine: GraphQueryEngine | None = None,
        vector_store: PolicyVectorStore | None = None,
        skip_vector: bool = False,
    ) -> None:
        self._graph = graph_engine or GraphQueryEngine()
        self._vector = vector_store or PolicyVectorStore()
        self._skip_vector = skip_vector  # True for graph_only mode

    def retrieve(
        self,
        parsed_query: dict,
        ollama_client: Any,
    ) -> dict[str, Any]:
        """
        Run graph-first retrieval; fall back to vector + policy_extractor when incomplete.
        parsed_query must have cpt_code, payer, diagnosis (optional), raw_query.
        """
        cpt_code = parsed_query.get("cpt_code") or ""
        payer = parsed_query.get("payer") or ""
        diagnosis = parsed_query.get("diagnosis")
        raw_query = parsed_query.get("raw_query") or ""

        graph_result = self._graph.query_pa_requirements(
            cpt_code=cpt_code,
            payer=payer,
            diagnosis=diagnosis,
        )

        if graph_result.is_complete():
            return self._format_graph_result(graph_result)

        if self._skip_vector:
            return self._format_graph_result(graph_result)

        vector_chunks = self._vector.search(raw_query or f"CPT {cpt_code} prior auth {payer}", n_results=5)
        vector_result = policy_extract(vector_chunks, cpt_code, ollama_client)

        if graph_result.pa_required is not None or graph_result.clinical_criteria or graph_result.documentation_requirements:
            return self._merge_results(graph_result, vector_result)
        return vector_result

    def _format_graph_result(self, g: GraphResult) -> dict[str, Any]:
        """Convert GraphResult to the dict shape expected by streamlit, CRD, DTR."""
        return {
            "prior_auth_required": g.pa_required if g.pa_required is not None else True,
            "documentation_required": [d.get("description", "") for d in g.documentation_requirements if isinstance(d, dict) and d.get("description")],
            "medical_necessity_criteria": [c.get("description", "") for c in g.clinical_criteria if isinstance(c, dict) and c.get("description")],
            "common_denial_reasons": [r.get("description", "") for r in g.denial_reasons if isinstance(r, dict) and r.get("description")],
            "source_section": "graph",
        }

    def _merge_results(self, graph_result: GraphResult, vector_result: dict) -> dict[str, Any]:
        """Prefer graph fields; fill gaps from vector."""
        out = dict(vector_result)
        out["source_section"] = "merged"
        if graph_result.pa_required is not None:
            out["prior_auth_required"] = graph_result.pa_required
        if graph_result.documentation_requirements:
            out["documentation_required"] = [d.get("description", "") for d in graph_result.documentation_requirements if isinstance(d, dict) and d.get("description")]
        if graph_result.clinical_criteria:
            out["medical_necessity_criteria"] = [c.get("description", "") for c in graph_result.clinical_criteria if isinstance(c, dict) and c.get("description")]
        if graph_result.denial_reasons:
            out["common_denial_reasons"] = [r.get("description", "") for r in graph_result.denial_reasons if isinstance(r, dict) and r.get("description")]
        return out
