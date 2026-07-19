"""Tests for policy lookup."""

import json

from src.lookup.policy_lookup import (
    PolicyLookup,
    _default_requirements,
    _extract_list_items,
    _rewrite_for_staff,
)


def test_default_requirements():
    """Default requirements have expected keys."""
    r = _default_requirements()
    assert "prior_auth_required" in r
    assert "documentation_required" in r
    assert "medical_necessity_criteria" in r
    assert r["source_section"] == "default"


def test_policy_lookup_returns_cms_for_medicare():
    """PolicyLookup returns CMS data for Medicare (config-driven)."""
    pl = PolicyLookup()
    r = pl.get_requirements("70553", "Medicare")
    assert r["source_section"].startswith("CMS MCD")
    assert "documentation_required" in r


def test_policy_lookup_returns_default_when_no_data():
    """PolicyLookup returns default when payer not in config."""
    pl = PolicyLookup()
    r = pl.get_requirements("70553", "UnknownPayerXYZ")
    assert "prior_auth_required" in r
    assert isinstance(r["documentation_required"], list)
    assert r["source_section"] == "default"


# --- _extract_list_items -------------------------------------------------


def test_extract_list_items_dash_bullets():
    """Dash-prefixed lines are captured, keyword/header lines are skipped."""
    text = (
        "Documentation required:\n"
        "- History and physical with neurological exam\n"
        "- Prior imaging if available\n"
        "short\n"
    )
    items = _extract_list_items(text, "documentation", "required")
    assert items == [
        "History and physical with neurological exam",
        "Prior imaging if available",
    ]


def test_extract_list_items_numbered_bullets():
    """Numbered lines (e.g. '1.') are captured as list items."""
    text = "1. Known or suspected brain tumor\n2. Suspected CNS infection\n"
    items = _extract_list_items(text, "criteria")
    assert items == ["Known or suspected brain tumor", "Suspected CNS infection"]


def test_extract_list_items_falls_back_when_nothing_found():
    """No bullet-like lines returns the generic fallback message."""
    items = _extract_list_items("Just a paragraph with no bullets at all here.", "denial")
    assert items == ["See policy document for details"]


# --- _parse_chunk_to_requirements -----------------------------------------


def test_parse_chunk_to_requirements_dict_chunk():
    """Dict chunks pull payer/source from metadata and detect PA language."""
    pl = PolicyLookup()
    chunk = {
        "text": "Prior authorization is required.\n- Chart notes from the visit\n- Imaging report on file",
        "metadata": {"payer": "UnitedHealthcare"},
    }
    r = pl._parse_chunk_to_requirements(chunk, "70553")
    assert r["prior_auth_required"] is True
    assert r["source_section"] == "UnitedHealthcare"
    assert "Chart notes from the visit" in r["documentation_required"]


def test_parse_chunk_to_requirements_string_chunk():
    """Plain string chunks (no metadata) default source_section to 'parsed'."""
    pl = PolicyLookup()
    r = pl._parse_chunk_to_requirements("no auth language here", "70553")
    assert r["prior_auth_required"] is False
    assert r["source_section"] == "parsed"


# --- _query_source: vector_store type -------------------------------------


class _FakeVectorStore:
    def __init__(self, chunks):
        self._chunks = chunks
        self.last_call = None

    def search(self, query, n_results=5, where=None):
        self.last_call = {"query": query, "n_results": n_results, "where": where}
        return self._chunks


class _FakeOllamaClient:
    def __init__(self, response):
        self._response = response

    def extract_json(self, prompt):
        return self._response


def test_query_source_vector_store_uses_metadata_filter_and_llm():
    """vector_store source passes metadata_filter as 'where' and uses the LLM when given."""
    chunks = [{"text": "Documentation required: chart notes", "metadata": {"payer": "Aetna"}}]
    vs = _FakeVectorStore(chunks)
    llm_response = {
        "prior_auth_required": True,
        "documentation_required": ["Chart notes"],
        "medical_necessity_criteria": [],
        "common_denial_reasons": [],
        "source_section": "llm",
    }
    pl = PolicyLookup(vector_store=vs)
    source_config = {"type": "vector_store", "metadata_filter": {"payer": "Aetna"}}
    result = pl._query_source(source_config, "70553", "Aetna", _FakeOllamaClient(llm_response))
    assert result["source_section"] == "llm"
    assert vs.last_call["where"] == {"payer": "Aetna"}


def test_query_source_vector_store_no_llm_parses_first_chunk():
    """Without an ollama_client, the first chunk is parsed heuristically instead."""
    chunks = [{"text": "- Chart notes required", "metadata": {"payer": "Aetna"}}]
    vs = _FakeVectorStore(chunks)
    pl = PolicyLookup(vector_store=vs)
    source_config = {"type": "vector_store"}
    result = pl._query_source(source_config, "70553", "Aetna", None)
    assert result["source_section"] == "Aetna"


def test_query_source_vector_store_no_chunks_returns_none():
    """No results from the vector store means no requirements found."""
    vs = _FakeVectorStore([])
    pl = PolicyLookup(vector_store=vs)
    result = pl._query_source({"type": "vector_store"}, "70553", "Aetna", None)
    assert result is None


def test_query_source_vector_store_missing_store_returns_none():
    """A vector_store source with no vector_store configured returns None."""
    pl = PolicyLookup(vector_store=None)
    result = pl._query_source({"type": "vector_store"}, "70553", "Aetna", None)
    assert result is None


# --- _query_source: parsed_json type ---------------------------------------


def test_query_source_parsed_json_finds_matching_chunk(tmp_path):
    """parsed_json source scans the configured dir for a chunk containing the CPT code."""
    payer_dir = tmp_path / "anthem"
    payer_dir.mkdir()
    (payer_dir / "policy.json").write_text(
        json.dumps({"chunks": [{"text": "CPT 70553 requires prior authorization"}]})
    )
    pl = PolicyLookup()
    source_config = {"type": "parsed_json", "parsed_dir": str(payer_dir)}
    result = pl._query_source(source_config, "70553", "Anthem", None)
    assert result is not None
    assert result["prior_auth_required"] is True


def test_query_source_parsed_json_no_match_returns_none(tmp_path):
    """parsed_json source returns None when no chunk mentions the CPT code."""
    payer_dir = tmp_path / "anthem"
    payer_dir.mkdir()
    (payer_dir / "policy.json").write_text(json.dumps({"chunks": [{"text": "unrelated text"}]}))
    pl = PolicyLookup()
    source_config = {"type": "parsed_json", "parsed_dir": str(payer_dir)}
    result = pl._query_source(source_config, "70553", "Anthem", None)
    assert result is None


def test_query_source_unknown_type_returns_none():
    """Unrecognized source types return None rather than raising."""
    pl = PolicyLookup()
    result = pl._query_source({"type": "carrier_pigeon"}, "70553", "Anthem", None)
    assert result is None


# --- _try_generic_parsed_vector (fallback path) -----------------------------


def test_try_generic_parsed_vector_matches_by_filename(tmp_path):
    """Fallback scan matches files whose name/parent contains the payer name."""
    payer_dir = tmp_path / "some_payer"
    payer_dir.mkdir()
    (payer_dir / "policy.json").write_text(
        json.dumps({"chunks": [{"text": "70553 prior auth details"}]})
    )
    pl = PolicyLookup()
    pl._parsed_base = tmp_path
    result = pl._try_generic_parsed_vector("70553", "some_payer", None)
    assert result is not None


def test_try_generic_parsed_vector_no_base_or_store_returns_none():
    """With no parsed base and no vector store, the fallback finds nothing."""
    pl = PolicyLookup()
    pl._parsed_base = None
    result = pl._try_generic_parsed_vector("70553", "Nobody", None)
    assert result is None


# --- _rewrite_for_staff / _maybe_rewrite_for_staff --------------------------


def test_rewrite_for_staff_merges_llm_output():
    """LLM rewrite output overwrites only the fields it returns."""
    original = {
        "prior_auth_required": True,
        "documentation_required": ["raw doc line"],
        "medical_necessity_criteria": ["raw criteria"],
        "common_denial_reasons": [],
        "source_section": "CMS MCD",
    }
    llm = _FakeOllamaClient({"documentation_required": ["Bring chart notes"]})
    result = _rewrite_for_staff(original, llm)
    assert result["documentation_required"] == ["Bring chart notes"]
    assert result["medical_necessity_criteria"] == ["raw criteria"]
    assert result["source_section"] == "CMS MCD"


def test_rewrite_for_staff_returns_original_on_llm_error():
    """If the LLM call raises, the original (unrewritten) result is kept."""
    class _BrokenClient:
        def extract_json(self, prompt):
            raise RuntimeError("ollama unavailable")

    original = {"documentation_required": ["raw doc line"]}
    result = _rewrite_for_staff(original, _BrokenClient())
    assert result == original


def test_maybe_rewrite_for_staff_skips_when_no_ollama_client():
    """No ollama_client means the raw result passes through unchanged."""
    pl = PolicyLookup()
    original = {"documentation_required": ["raw doc line"]}
    assert pl._maybe_rewrite_for_staff(original, None) == original


def test_maybe_rewrite_for_staff_skips_when_no_content():
    """Empty requirement lists skip the LLM rewrite even if a client is given."""
    pl = PolicyLookup()
    original = {
        "documentation_required": [],
        "medical_necessity_criteria": [],
        "common_denial_reasons": [],
    }
    llm = _FakeOllamaClient({"documentation_required": ["should not be used"]})
    assert pl._maybe_rewrite_for_staff(original, llm) == original


# --- get_requirements end-to-end for a vector_store-backed payer -----------


def test_get_requirements_routes_unitedhealthcare_to_vector_store():
    """get_requirements() routes UnitedHealthcare to the configured vector store."""
    chunks = [{"text": "- Imaging report required", "metadata": {"payer": "UnitedHealthcare"}}]
    vs = _FakeVectorStore(chunks)
    pl = PolicyLookup(vector_store=vs)
    result = pl.get_requirements("70553", "united")  # exercises payer alias normalization
    assert result["source_section"] == "UnitedHealthcare"
    assert vs.last_call["where"] == {"payer": "UnitedHealthcare"}
