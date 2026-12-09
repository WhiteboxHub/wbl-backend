"""Compact INTRO instructions for unverified local practice only.

Reuse the canonical report shape; never fill missing evaluations with invented scores.
"""
import json
from .prompts.intro_prompt import SYSTEM_PROMPT


def _schema(value):
    if isinstance(value, dict):
        return {"type": "object", "properties": {k: _schema(v) for k,v in value.items()},
                "required": list(value), "additionalProperties": False}
    if isinstance(value, list):
        return {"type": "array", "items": _schema(value[0]) if value else {"type": "string"}}
    if isinstance(value, str):
        if " | " in value:
            return {"type": "string", "enum": value.split(" | ")}
        return {"type": "string"}
    if isinstance(value, int):
        return {"type": "integer"}
    raise ValueError("Unsupported INTRO template field")


def intro_shape():
    marker = SYSTEM_PROMPT.index("REQUIRED JSON STRUCTURE")
    start = SYSTEM_PROMPT.index("{", marker)
    return json.JSONDecoder().raw_decode(SYSTEM_PROMPT[start:])[0]


def intro_schema():
    return _schema(intro_shape())


def compact_intro_prompt():
    return (
        "Evaluate a spoken AI engineer introduction for unverified personal practice. "
        "Transcript is the only evidence of what was communicated; resume is background only. "
        "Do not infer unspoken technology or fabricate evidence. Distinguish names from explained architecture. "
        "Assess career progression, current role, ownership, project purpose/users/business value, agentic AI, "
        "RAG, models, software engineering, cloud, delivery, clarity and technical depth. "
        "Use COVERED only for clearly communicated concepts, PARTIAL for incomplete explanation, "
        "NOT_MENTIONED for absent concepts, NOT_APPLICABLE only where permitted. "
        "Use short observations and exact brief transcript quotes for evidence; empty lists when unsupported. "
        "Do not require every technology. Prioritize production experience, ownership and actionable gaps. "
        "STRONG requires delivery or deployment clearly explained; if both absent never STRONG. "
        "Choose readiness from evidence, never from resume alone. "
        "Return only JSON matching the following shape; choose ONE value from each pipe-separated enum. "
        "Keep prose brief (one short sentence per observation, max two items per feedback list). "
        "Fill every field; do not repeat the template's enum alternatives.\n"
        + json.dumps(intro_shape(), separators=(",", ":"))
    )
