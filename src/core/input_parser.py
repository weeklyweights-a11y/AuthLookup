"""
Input parser: extract procedure, payer, and diagnosis from natural language query.

Used by Streamlit and by any code building parsed_query for the hybrid retriever.
Returns dict with procedure, payer, diagnosis (diagnosis None when not mentioned).
"""

from typing import Any


def parse(query: str, ollama_client: Any) -> dict[str, Any]:
    """
    Parse user query into procedure, payer, and optional diagnosis.

    Args:
        query: Natural language query (e.g. "brain MRI with contrast, Medicare").
        ollama_client: Client with extract_json(prompt) (e.g. OllamaClient).

    Returns:
        Dict with keys procedure (str | None), payer (str | None), diagnosis (str | None).
    """
    if not query or not str(query).strip():
        return {"procedure": None, "payer": None, "diagnosis": None}
    from src.llm.prompt_manager import format_prompt
    prompt = format_prompt("input_parser", query=query.strip())
    result = ollama_client.extract_json(prompt)
    if not isinstance(result, dict):
        result = {}
    return {
        "procedure": result.get("procedure"),
        "payer": result.get("payer"),
        "diagnosis": result.get("diagnosis"),
    }
