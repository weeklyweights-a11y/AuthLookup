"""
Create Neo4j schema: constraints and indexes for AuthLookup GraphRAG.
Run from repo root. Idempotent (IF NOT EXISTS). Requires Neo4j running.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import get_config
from src.core.graph_store import GraphStore


# Unique constraints per spec: CPTCode.code, Payer.name, Policy.policy_id, Diagnosis.icd10_code
CONSTRAINTS = [
    "CREATE CONSTRAINT cptcode_code IF NOT EXISTS FOR (n:CPTCode) REQUIRE n.code IS UNIQUE",
    "CREATE CONSTRAINT payer_name IF NOT EXISTS FOR (n:Payer) REQUIRE n.name IS UNIQUE",
    "CREATE CONSTRAINT policy_policy_id IF NOT EXISTS FOR (n:Policy) REQUIRE n.policy_id IS UNIQUE",
    "CREATE CONSTRAINT diagnosis_icd10_code IF NOT EXISTS FOR (n:Diagnosis) REQUIRE n.icd10_code IS UNIQUE",
]

# Minimal indexes for Phase 4 query patterns (Procedure.name; others in Phase 2 if needed)
INDEXES = [
    "CREATE INDEX procedure_name IF NOT EXISTS FOR (n:Procedure) ON (n.name)",
]


def main() -> int:
    get_config()
    store = GraphStore()
    try:
        store.connect()
        for stmt in CONSTRAINTS:
            store.run_cypher(stmt)
        print("Constraints created: CPTCode.code, Payer.name, Policy.policy_id, Diagnosis.icd10_code")
        for stmt in INDEXES:
            store.run_cypher(stmt)
        print("Index created: Procedure.name")
        # Fulltext index for query_by_procedure_name (Phase 2)
        try:
            store.run_cypher(
                "CALL db.index.fulltext.createNodeIndex('procedure_keywords', ['Procedure'], ['name'])"
            )
            print("Fulltext index created: procedure_keywords on Procedure(name)")
        except Exception as e:
            if "equivalent index" in str(e).lower() or "already exists" in str(e).lower():
                print("Fulltext index procedure_keywords already exists")
            else:
                print(f"Fulltext index skipped (use CONTAINS fallback): {e}")
        print("Schema ready. Run SHOW CONSTRAINTS and SHOW INDEXES in Neo4j Browser to verify.")
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
