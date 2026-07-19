"""Shared FHIR utilities."""
import uuid
from datetime import datetime


def generate_id(prefix: str = "authlookup") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def fhir_datetime() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S+00:00")


def cpt_coding(code: str) -> dict:
    return {"system": "http://www.ama-assn.org/go/cpt", "code": code}
