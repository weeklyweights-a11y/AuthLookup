"""
Policy extractor for vector fallback path.

Takes vector search chunks, concatenates text, runs the policy_extractor prompt,
and returns the same requirements dict shape as PolicyLookup for downstream
(staff_rewriter, CRD/DTR). Used by hybrid_retriever when graph result is incomplete.
"""

from typing import Any

from src.llm.prompt_manager import format_prompt

# Max chars to send to policy_extractor (match PolicyLookup)
MAX_POLICY_TEXT = 8000


def extract(
    chunks: list[dict],
    cpt_code: str,
    ollama_client: Any,
) -> dict[str, Any]:
    """
    Extract PA requirements from vector search chunks using the policy_extractor prompt.

    Args:
        chunks: List of dicts with "text" (and optionally "metadata") from vector search.
        cpt_code: CPT code for the procedure.
        ollama_client: Client with extract_json(prompt) (e.g. OllamaClient).

    Returns:
        Dict with prior_auth_required, documentation_required, medical_necessity_criteria,
        common_denial_reasons, source_section (same shape as PolicyLookup._extract_with_llm).
    """
    if not chunks:
        return {
            "prior_auth_required": True,
            "documentation_required": ["See policy for documentation requirements"],
            "medical_necessity_criteria": ["See policy for medical necessity criteria"],
            "common_denial_reasons": ["See policy for denial criteria"],
            "source_section": "vector",
        }
    texts = []
    for c in chunks:
        if isinstance(c, dict) and c.get("text"):
            texts.append(str(c["text"]))
        elif isinstance(c, str):
            texts.append(c)
    combined = "\n\n".join(texts)[:MAX_POLICY_TEXT]
    prompt = format_prompt(
        "policy_extractor",
        cpt_code=cpt_code,
        policy_text=combined,
    )
    result = ollama_client.extract_json(prompt)
    if not isinstance(result, dict):
        result = {}
    return {
        "prior_auth_required": result.get("prior_auth_required", True),
        "documentation_required": result.get("documentation_required", []),
        "medical_necessity_criteria": result.get("medical_necessity_criteria", []),
        "common_denial_reasons": result.get("common_denial_reasons", []),
        "source_section": result.get("source_section", "vector"),
    }
