"""
Extract structured medical entities from policy text using LLM.

Used during offline ingestion (not at query time).
Sends policy text through entity_extractor prompt, parses JSON output.
Handles LLM response cleaning (strip markdown fences, fix common JSON issues).
"""

import json
import logging
import re
from typing import Any

from src.llm.prompt_manager import format_prompt

logger = logging.getLogger(__name__)

REQUIRED_KEYS = [
    "clinical_criteria",
    "documentation_requirements",
    "denial_reasons",
    "diagnoses",
    "alternatives",
]

EMPTY_STRUCTURE: dict[str, list[Any]] = {
    "clinical_criteria": [],
    "documentation_requirements": [],
    "denial_reasons": [],
    "diagnoses": [],
    "alternatives": [],
}

# Approximate context window for chunking (chars); conservative for 8B models
CHUNK_SIZE = 6000
CHUNK_OVERLAP = 500


def _clean_json_string(raw: str) -> str:
    """Strip markdown code fences and common JSON issues."""
    text = raw.strip()
    # Remove ```json ... ``` or ``` ... ```
    match = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if match:
        text = match.group(1).strip()
    # Remove trailing commas before ] or }
    text = re.sub(r",\s*([}\]])", r"\1", text)
    return text


def _parse_entity_response(raw: str) -> dict[str, Any] | None:
    """Parse JSON from LLM response; return None if invalid."""
    text = _clean_json_string(raw)
    json_match = re.search(r"\{[\s\S]*\}", text)
    if not json_match:
        return None
    try:
        data = json.loads(json_match.group())
        if not isinstance(data, dict):
            return None
        for key in REQUIRED_KEYS:
            if key not in data:
                data[key] = []
            elif not isinstance(data[key], list):
                data[key] = []
        return data
    except json.JSONDecodeError:
        return None


def _dedupe_by_description(items: list[dict], key: str = "description") -> list[dict]:
    """Deduplicate list of dicts by normalized key value."""
    seen: set[str] = set()
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        val = item.get(key, "")
        norm = str(val).strip().lower() if val else ""
        if norm and norm not in seen:
            seen.add(norm)
            out.append(item)
    return out


def extract_entities(policy_text: str, ollama_client: Any) -> dict[str, Any]:
    """
    Extract structured entities from policy text using the entity_extractor prompt.

    Args:
        policy_text: Raw policy document text.
        ollama_client: Client with query() or extract_json() (e.g. OllamaClient).

    Returns:
        Dict with keys: clinical_criteria, documentation_requirements,
        denial_reasons, diagnoses, alternatives (all lists). On failure returns
        empty structure and logs warning.
    """
    if not policy_text or not policy_text.strip():
        return dict(EMPTY_STRUCTURE)

    # Chunk if too long
    text = policy_text.strip()
    if len(text) <= CHUNK_SIZE:
        return _extract_single(text, ollama_client)

    # Chunk, extract each, merge and dedupe
    merged: dict[str, list[Any]] = {k: [] for k in REQUIRED_KEYS}
    start = 0
    while start < len(text):
        chunk = text[start : start + CHUNK_SIZE]
        if not chunk.strip():
            break
        result = _extract_single(chunk, ollama_client)
        for key in REQUIRED_KEYS:
            merged[key].extend(result.get(key, []))
        start += CHUNK_SIZE - CHUNK_OVERLAP

    # Dedupe by description (or equivalent key)
    for key in REQUIRED_KEYS:
        if key == "diagnoses":
            merged[key] = _dedupe_by_description(merged[key], "icd10_code")
        else:
            merged[key] = _dedupe_by_description(merged[key], "description")
    return merged


def _extract_single(policy_text: str, ollama_client: Any) -> dict[str, Any]:
    """Run extraction on a single chunk; retry once on invalid JSON."""
    prompt = format_prompt("entity_extractor", policy_text=policy_text[:8000])
    # Use query() to get raw response so we can clean it
    if hasattr(ollama_client, "query"):
        response = ollama_client.query(prompt)
    elif hasattr(ollama_client, "extract_json"):
        data = ollama_client.extract_json(prompt)
        if isinstance(data, dict) and all(k in data for k in REQUIRED_KEYS):
            return {k: data.get(k, []) for k in REQUIRED_KEYS}
        response = json.dumps(data) if data else "{}"
    else:
        logger.warning("ollama_client has no query() or extract_json(); returning empty structure")
        return dict(EMPTY_STRUCTURE)

    parsed = _parse_entity_response(response)
    if parsed is not None:
        return {k: parsed.get(k, []) for k in REQUIRED_KEYS}

    # Retry once with stricter instruction
    strict_prompt = prompt + "\n\nImportant: Reply with ONLY the JSON object, no other text."
    if hasattr(ollama_client, "query"):
        response = ollama_client.query(strict_prompt)
    else:
        response = json.dumps(ollama_client.extract_json(strict_prompt))
    parsed = _parse_entity_response(response)
    if parsed is not None:
        return {k: parsed.get(k, []) for k in REQUIRED_KEYS}

    logger.warning("Entity extraction returned invalid JSON after retry; using empty structure")
    return dict(EMPTY_STRUCTURE)
