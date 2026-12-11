"""A small JSON Schema validator for the subset MCP tool schemas use.

Pure Python on purpose (jsonschema pulls in a native dependency). Supports:
type (incl. lists), enum, const, required, properties, additionalProperties,
anyOf/oneOf, items, minimum/maximum, minLength/maxLength, local $ref to $defs.
Unknown properties are rejected unless additionalProperties is true: a model
inventing an argument is an error worth surfacing.
"""

from __future__ import annotations

from typing import Any

_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,), "integer": (int,), "number": (int, float), "boolean": (bool,),
    "array": (list,), "object": (dict,), "null": (type(None),),
}


def _type_ok(value: Any, t: str) -> bool:
    if t in ("integer", "number") and isinstance(value, bool):
        return False
    if t == "integer" and isinstance(value, float) and value.is_integer():
        return True
    return isinstance(value, _TYPES.get(t, (object,)))


def validate(value: Any, schema: dict[str, Any], path: str = "$", root: dict[str, Any] | None = None) -> list[str]:
    root = root or schema
    if "$ref" in schema:
        ref = schema["$ref"]
        if not ref.startswith("#/$defs/"):
            return []  # unsupported refs are not enforced here; the server still validates
        schema = root.get("$defs", {}).get(ref.split("/")[-1], {})
    errors: list[str] = []
    for key in ("anyOf", "oneOf"):
        if key in schema:
            branches = [validate(value, s, path, root) for s in schema[key]]
            if all(branches):
                errors.append(f"{path}: does not match any allowed form ({'; '.join(b[0] for b in branches if b)})")
            return errors
    t = schema.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        if not any(_type_ok(value, x) for x in types):
            return [f"{path}: expected {' or '.join(types)}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: must be one of {schema['enum']}, got {value!r}")
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: must equal {schema['const']!r}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: must be <= {schema['maximum']}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: shorter than {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: longer than {schema['maxLength']}")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for req in schema.get("required", []):
            if req not in value:
                errors.append(f"{path}: missing required argument '{req}'")
        for k, v in value.items():
            if k in props:
                errors.extend(validate(v, props[k], f"{path}.{k}", root))
            elif schema.get("additionalProperties") is not True:
                errors.append(f"{path}: unknown argument '{k}' (allowed: {sorted(props)})")
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value):
            errors.extend(validate(item, schema["items"], f"{path}[{i}]", root))
    return errors
