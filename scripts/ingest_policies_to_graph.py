"""
Ingest policy entities into Neo4j: extract ClinicalCriteria, DocumentationRequirement,
DenialReason, Diagnosis, Alternative from policy raw_text via LLM and create nodes/edges.
Run from repo root. Requires PROJECT Phase 2 (ingest_cpt, ingest_cms) so Policy nodes exist.
Idempotent: skips policies that already have HAS_CRITERIA or extracted=true.
"""

import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import get_config
from src.core.graph_store import GraphStore
from src.llm.ollama_client import OllamaClient
from src.utils.graph_entity_extractor import extract_entities


def _sid(s: str) -> str:
    """Stable short id for criteria/requirement/reason."""
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:24]


def main() -> int:
    get_config()
    config = get_config()
    extraction = config.get("extraction", {})
    model = extraction.get("model", "llama3:8b")
    # Use extraction model for batch; OllamaClient reads ollama config by default, override model
    client = OllamaClient(model=model)

    store = GraphStore()
    try:
        store.connect()
    except Exception as e:
        print(f"Neo4j connection failed: {e}")
        return 1

    # Policies that have raw_text and no HAS_CRITERIA yet (or not extracted)
    try:
        rows = store.run_cypher(
            """
            MATCH (p:Policy)
            WHERE p.raw_text IS NOT NULL AND p.raw_text <> ''
              AND NOT (p)-[:HAS_CRITERIA]->()
            RETURN p.policy_id AS policy_id, p.raw_text AS raw_text, p.title AS title
            """
        )
    except Exception as e:
        print(f"Query policies failed: {e}")
        store.close()
        return 1

    if not rows:
        print("No policies with raw_text and no HAS_CRITERIA found. Run ingest_cms_to_graph / ingest_cpt_to_graph first.")
        store.close()
        return 0

    total_criteria = 0
    total_docs = 0
    total_denials = 0
    total_diagnoses = 0
    total_alternatives = 0

    for r in rows:
        policy_id = r.get("policy_id") or ""
        raw_text = r.get("raw_text") or ""
        if not policy_id or not raw_text:
            continue
        print(f"Processing policy: {policy_id}")
        try:
            entities = extract_entities(raw_text, client)
        except Exception as e:
            print(f"  Extract failed: {e}")
            continue

        # 1. MERGE Diagnosis nodes (keyed on icd10_code)
        for d in entities.get("diagnoses", []):
            if not isinstance(d, dict) or not d.get("icd10_code"):
                continue
            icd = str(d["icd10_code"]).strip()
            desc = d.get("description", "")
            cat = d.get("category", "")
            store.run_cypher(
                """
                MERGE (d:Diagnosis {icd10_code: $icd10_code})
                ON CREATE SET d.description = $description, d.category = $category
                """,
                {"icd10_code": icd, "description": desc, "category": cat},
            )
            total_diagnoses += 1

        # 2. MERGE ClinicalCriteria and (Policy)-[:HAS_CRITERIA]->(ClinicalCriteria)
        criteria_list = entities.get("clinical_criteria", [])
        criteria_ids = []
        for i, cr in enumerate(criteria_list):
            if not isinstance(cr, dict) or not cr.get("description"):
                continue
            desc = cr["description"]
            cid = _sid(f"{policy_id}:{desc}")
            criteria_ids.append(cid)
            store.run_cypher(
                """
                MERGE (c:ClinicalCriteria {criteria_id: $criteria_id})
                ON CREATE SET c.description = $description, c.criteria_type = $criteria_type, c.logic = $logic
                WITH c
                MATCH (p:Policy {policy_id: $policy_id})
                MERGE (p)-[:HAS_CRITERIA {criteria_order: $criteria_order}]->(c)
                """,
                {
                    "criteria_id": cid,
                    "description": desc,
                    "criteria_type": cr.get("criteria_type", "medical_necessity"),
                    "logic": cr.get("logic", "ANY_OF"),
                    "policy_id": policy_id,
                    "criteria_order": i,
                },
            )
            total_criteria += 1

        # 3. Link each Diagnosis to every ClinicalCriteria for this policy
        icd10_codes = []
        for d in entities.get("diagnoses", []):
            if isinstance(d, dict) and d.get("icd10_code"):
                icd10_codes.append(str(d["icd10_code"]).strip())
        if criteria_ids and icd10_codes:
            store.run_cypher(
                """
                MATCH (p:Policy {policy_id: $policy_id})-[:HAS_CRITERIA]->(c:ClinicalCriteria)
                MATCH (d:Diagnosis) WHERE d.icd10_code IN $icd10_codes
                MERGE (c)-[:SATISFIED_BY_DIAGNOSIS]->(d)
                """,
                {"policy_id": policy_id, "icd10_codes": icd10_codes},
            )

        # 4. DocumentationRequirement and (Policy)-[:REQUIRES_DOCUMENTATION]->
        doc_descriptions = []
        for doc in entities.get("documentation_requirements", []):
            if not isinstance(doc, dict) or not doc.get("description"):
                continue
            desc = doc["description"]
            rid = _sid(f"{policy_id}:{desc}")
            doc_descriptions.append(desc)
            store.run_cypher(
                """
                MERGE (r:DocumentationRequirement {requirement_id: $requirement_id})
                ON CREATE SET r.description = $description, r.doc_type = $doc_type, r.required = $required
                WITH r
                MATCH (p:Policy {policy_id: $policy_id})
                MERGE (p)-[:REQUIRES_DOCUMENTATION {when_required: 'always'}]->(r)
                """,
                {
                    "requirement_id": rid,
                    "description": desc,
                    "doc_type": doc.get("doc_type", "clinical_notes"),
                    "required": bool(doc.get("required", True)),
                    "policy_id": policy_id,
                },
            )
            total_docs += 1

        # 5. DenialReason, (Policy)-[:COMMON_DENIAL]->, and PREVENTED_BY->DocumentationRequirement
        for den in entities.get("denial_reasons", []):
            if not isinstance(den, dict) or not den.get("description"):
                continue
            desc = den["description"]
            rid = _sid(f"{policy_id}:{desc}")
            store.run_cypher(
                """
                MERGE (r:DenialReason {reason_id: $reason_id})
                ON CREATE SET r.description = $description, r.frequency = $frequency, r.preventable = $preventable
                WITH r
                MATCH (p:Policy {policy_id: $policy_id})
                MERGE (p)-[:COMMON_DENIAL]->(r)
                """,
                {
                    "reason_id": rid,
                    "description": desc,
                    "frequency": den.get("frequency", "common"),
                    "preventable": bool(den.get("preventable", False)),
                    "policy_id": policy_id,
                },
            )
            total_denials += 1
            prevented_by = den.get("prevented_by_doc")
            if prevented_by and isinstance(prevented_by, str) and prevented_by.strip():
                store.run_cypher(
                    """
                    MATCH (r:DenialReason {reason_id: $reason_id})
                    MATCH (doc:DocumentationRequirement) WHERE doc.description = $prevented_by_doc
                    MERGE (r)-[:PREVENTED_BY]->(doc)
                    """,
                    {"reason_id": rid, "prevented_by_doc": prevented_by.strip()},
                )

        # 6. Alternative and (Procedure)-[:HAS_ALTERNATIVE]->; Procedure via Policy->CPTCode<-Procedure
        for alt in entities.get("alternatives", []):
            if not isinstance(alt, dict) or not alt.get("name"):
                continue
            name = alt.get("name", "")
            cpt = str(alt.get("cpt_code", "")).strip()
            reason = alt.get("reason", "")
            store.run_cypher(
                """
                MERGE (a:Alternative {name: $name, cpt_code: $cpt_code})
                ON CREATE SET a.reason = $reason
                WITH a
                MATCH (p:Policy {policy_id: $policy_id})-[:APPLIES_TO_CPT]->(cpt:CPTCode)
                MATCH (proc:Procedure)-[:HAS_CPT_CODE]->(cpt)
                MERGE (proc)-[:HAS_ALTERNATIVE]->(a)
                """,
                {"name": name, "cpt_code": cpt, "reason": reason, "policy_id": policy_id},
            )
            total_alternatives += 1

        # 7. Mark policy as extracted
        store.run_cypher(
            "MATCH (p:Policy {policy_id: $policy_id}) SET p.extracted = true",
            {"policy_id": policy_id},
        )

    store.close()
    print(f"Policies processed: {len(rows)}")
    print(f"ClinicalCriteria: {total_criteria}, DocumentationRequirement: {total_docs}, DenialReason: {total_denials}, Diagnosis: {total_diagnoses}, Alternative: {total_alternatives}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
