"""
Graph query engine for AuthLookup.

Translates parsed user input (procedure, payer, CPT code, diagnosis)
into Cypher traversals and returns structured PA lookup results.
Uses template-based Cypher queries (not LLM-generated) for reliability.
"""

from dataclasses import dataclass, field
from typing import Any

from src.core.graph_store import GraphStore


@dataclass
class GraphResult:
    """Structured result from graph PA lookup."""

    pa_required: bool | None
    policy_id: str | None
    policy_title: str | None
    clinical_criteria: list[dict]
    documentation_requirements: list[dict]
    denial_reasons: list[dict]
    diagnoses: list[dict]
    preventive_docs: list[dict]
    alternatives: list[dict]
    source: str = "graph"

    def is_complete(self) -> bool:
        """Graph result is complete if we have PA status + at least 1 doc requirement + at least 1 criteria."""
        return (
            self.pa_required is not None
            and len(self.documentation_requirements) > 0
            and len(self.clinical_criteria) > 0
        )


def _node_to_dict(node: Any) -> dict:
    """Convert Neo4j Node to dict of properties; return {} if not a node."""
    if node is None:
        return {}
    if hasattr(node, "items"):
        return dict(node)
    if hasattr(node, "__iter__") and not isinstance(node, (str, bytes)):
        return {}
    return {}


def _collect_to_list(record_value: Any) -> list[dict]:
    """Turn a record value (list of nodes or mixed) into list of property dicts."""
    if record_value is None:
        return []
    out = []
    for x in record_value if isinstance(record_value, (list, tuple)) else [record_value]:
        if x is None:
            continue
        if hasattr(x, "items"):
            out.append(dict(x))
        elif hasattr(x, "__iter__") and not isinstance(x, (str, bytes)):
            for y in x:
                if y is not None and hasattr(y, "items"):
                    out.append(dict(y))
    return out


class GraphQueryEngine:
    """Runs template Cypher against GraphStore and returns GraphResult."""

    def __init__(self, graph_store: GraphStore | None = None) -> None:
        self._store = graph_store or GraphStore()

    def query_pa_requirements(
        self,
        cpt_code: str,
        payer: str,
        diagnosis: str | None = None,
    ) -> GraphResult:
        """Main PA lookup: payer + CPT -> policy, criteria, docs, denials, preventive_docs."""
        if not cpt_code or not payer:
            return _empty_result()
        try:
            if not self._store._driver:
                self._store.connect()
        except Exception:
            return _empty_result()

        q = """
        MATCH (payer:Payer {name: $payer})-[:HAS_POLICY]->(policy:Policy)-[:APPLIES_TO_CPT]->(cpt:CPTCode {code: $cpt_code})
        OPTIONAL MATCH (policy)-[:HAS_CRITERIA]->(criteria:ClinicalCriteria)
        OPTIONAL MATCH (criteria)-[:SATISFIED_BY_DIAGNOSIS]->(diag:Diagnosis)
        OPTIONAL MATCH (policy)-[:REQUIRES_DOCUMENTATION]->(doc:DocumentationRequirement)
        OPTIONAL MATCH (policy)-[:COMMON_DENIAL]->(denial:DenialReason)
        OPTIONAL MATCH (denial)-[:PREVENTED_BY]->(prevent_doc:DocumentationRequirement)
        RETURN policy,
               collect(DISTINCT criteria) AS criteria,
               collect(DISTINCT diag) AS diagnoses,
               collect(DISTINCT doc) AS documentation,
               collect(DISTINCT denial) AS denials,
               collect(DISTINCT prevent_doc) AS preventive_docs
        """
        params: dict[str, Any] = {"payer": payer.strip(), "cpt_code": str(cpt_code).strip()}
        try:
            rows = self._store.run_cypher(q, params)
        except Exception:
            return _empty_result()
        if not rows:
            return _empty_result()
        row = rows[0]
        policy = row.get("policy")
        if policy is None:
            return _empty_result()
        policy_dict = _node_to_dict(policy)
        pa = policy_dict.get("pa_required")
        return GraphResult(
            pa_required=bool(pa) if pa is not None else None,
            policy_id=policy_dict.get("policy_id"),
            policy_title=policy_dict.get("title"),
            clinical_criteria=_collect_to_list(row.get("criteria")),
            documentation_requirements=_collect_to_list(row.get("documentation")),
            denial_reasons=_collect_to_list(row.get("denials")),
            diagnoses=_collect_to_list(row.get("diagnoses")),
            preventive_docs=_collect_to_list(row.get("preventive_docs")),
            alternatives=[],
        )

    def query_by_procedure_name(self, procedure_name: str, payer: str) -> GraphResult:
        """Resolve procedure name to CPT/policy via fulltext or CONTAINS fallback."""
        if not procedure_name or not payer:
            return _empty_result()
        try:
            if not self._store._driver:
                self._store.connect()
        except Exception:
            return _empty_result()
        search_term = procedure_name.strip()
        try:
            rows = self._store.run_cypher(
                """
                CALL db.index.fulltext.queryNodes('procedure_keywords', $search_term) YIELD node, score
                WITH node AS proc, score
                MATCH (proc)-[:HAS_CPT_CODE]->(cpt:CPTCode)
                MATCH (payer:Payer {name: $payer})-[:HAS_POLICY]->(policy:Policy)-[:APPLIES_TO_CPT]->(cpt)
                RETURN proc, cpt, policy, score
                ORDER BY score DESC
                LIMIT 5
                """,
                {"search_term": search_term, "payer": payer.strip()},
            )
        except Exception:
            rows = []
        if not rows:
            try:
                rows = self._store.run_cypher(
                    """
                    MATCH (proc:Procedure)
                    WHERE toLower(proc.name) CONTAINS toLower($search_term)
                    MATCH (proc)-[:HAS_CPT_CODE]->(cpt:CPTCode)
                    MATCH (payer:Payer {name: $payer})-[:HAS_POLICY]->(policy:Policy)-[:APPLIES_TO_CPT]->(cpt)
                    RETURN proc, cpt, policy
                    LIMIT 5
                    """,
                    {"search_term": search_term, "payer": payer.strip()},
                )
            except Exception:
                rows = []
        if not rows:
            return _empty_result()
        row = rows[0]
        cpt = row.get("cpt")
        code = None
        if cpt is not None and hasattr(cpt, "get"):
            code = cpt.get("code")
        elif cpt is not None and hasattr(cpt, "items"):
            code = dict(cpt).get("code")
        if code:
            return self.query_pa_requirements(str(code), payer)
        return _empty_result()

    def check_diagnosis_coverage(self, cpt_code: str, payer: str, icd10_code: str) -> bool:
        """True if this diagnosis satisfies any criteria for this procedure+payer."""
        if not cpt_code or not payer or not icd10_code:
            return False
        try:
            if not self._store._driver:
                self._store.connect()
        except Exception:
            return False
        try:
            rows = self._store.run_cypher(
                """
                MATCH (payer:Payer {name: $payer})-[:HAS_POLICY]->(policy:Policy)-[:APPLIES_TO_CPT]->(cpt:CPTCode {code: $cpt_code})
                MATCH (policy)-[:HAS_CRITERIA]->(criteria:ClinicalCriteria)-[:SATISFIED_BY_DIAGNOSIS]->(diag:Diagnosis {icd10_code: $icd10_code})
                RETURN count(criteria) AS n
                """,
                {"payer": payer.strip(), "cpt_code": str(cpt_code).strip(), "icd10_code": str(icd10_code).strip()},
            )
        except Exception:
            return False
        if not rows:
            return False
        n = rows[0].get("n") or 0
        return int(n) > 0

    def get_cpt_family(self, cpt_code: str) -> list[dict]:
        """Related CPT codes via SAME_FAMILY_AS."""
        if not cpt_code:
            return []
        try:
            if not self._store._driver:
                self._store.connect()
        except Exception:
            return []
        try:
            rows = self._store.run_cypher(
                """
                MATCH (cpt:CPTCode {code: $cpt_code})-[:SAME_FAMILY_AS]-(related:CPTCode)
                RETURN related.code AS code, related.description AS description, related.category AS category
                """,
                {"cpt_code": str(cpt_code).strip()},
            )
        except Exception:
            return []
        return [r for r in rows if r.get("code")]


def _empty_result() -> GraphResult:
    return GraphResult(
        pa_required=None,
        policy_id=None,
        policy_title=None,
        clinical_criteria=[],
        documentation_requirements=[],
        denial_reasons=[],
        diagnoses=[],
        preventive_docs=[],
        alternatives=[],
    )
