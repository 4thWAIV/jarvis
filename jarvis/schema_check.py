"""schema_check.py — a JSON value checked against a JSON Schema, by program.

The role tool server (role_mcp.py) checks a long-lived Claude role's answer
against the turn's form before it accepts it, so a wrong answer is told
what is wrong inside the same turn. Only the keywords the forms JARVIS gives
(sessions.py) use are read; one it does not know is ignored, never guessed.
No dependency.
"""
from __future__ import annotations

import re

_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "null": lambda v: v is None,
}


def problems(value, schema: dict, at: str = "") -> list[str]:
    """Every way `value` does not match `schema`, each as `<path>: <what>`
    (an empty list: it matches)."""
    where = at or "the answer"
    found: list[str] = []
    wanted = schema.get("type")
    if wanted is not None:
        names = wanted if isinstance(wanted, list) else [wanted]
        if not any(_TYPES.get(n, lambda v: True)(value) for n in names):
            return [f"{where}: must be {' or '.join(names)}"]
    if "enum" in schema and value not in schema["enum"]:
        found.append(f"{where}: must be one of {schema['enum']}")
    if "anyOf" in schema and not any(not problems(value, s, at) for s in schema["anyOf"]):
        found.append(f"{where}: matches none of the allowed forms")
    if isinstance(value, dict):
        props = schema.get("properties") or {}
        for key in schema.get("required") or []:
            if key not in value:
                found.append(f"{where}: missing the required key {key!r}")
        for key, item in value.items():
            if key in props:
                found += problems(item, props[key], f"{at}/{key}")
            elif schema.get("additionalProperties") is False:
                found.append(f"{where}: {key!r} is not allowed")
    elif isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            found.append(f"{where}: needs at least {schema['minItems']} item(s)")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            found.append(f"{where}: allows at most {schema['maxItems']} item(s)")
        if isinstance(schema.get("items"), dict):
            for i, item in enumerate(value):
                found += problems(item, schema["items"], f"{at}/{i}")
    elif isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            found.append(f"{where}: needs at least {schema['minLength']} character(s)")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            found.append(f"{where}: must match {schema['pattern']}")
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            found.append(f"{where}: must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            found.append(f"{where}: must be <= {schema['maximum']}")
    return found
