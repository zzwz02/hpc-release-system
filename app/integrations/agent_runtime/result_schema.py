"""Validate the JSON schema subset used by executor result contracts."""


def check(value, schema, path="$"):
    kind = schema.get("type")
    if isinstance(kind, list):
        for option in kind:
            try:
                check(value, {**schema, "type": option}, path)
                return
            except ValueError:
                pass
        raise ValueError(f"{path}: expected {kind}")
    types = {
        "object": dict,
        "array": list,
        "string": str,
        "boolean": bool,
        "integer": int,
        "number": (int, float),
        "null": type(None),
    }
    if kind and (
        not isinstance(value, types[kind])
        or kind in ("integer", "number")
        and isinstance(value, bool)
    ):
        raise ValueError(f"{path}: expected {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path}: invalid enum")
    if kind == "object":
        missing = set(schema.get("required", [])) - set(value)
        extra = set(value) - set(schema.get("properties", {}))
        if missing or extra and schema.get("additionalProperties") is False:
            raise ValueError(f"{path}: missing={sorted(missing)}, extra={sorted(extra)}")
        for key, sub in schema.get("properties", {}).items():
            if key in value:
                check(value[key], sub, f"{path}.{key}")
    elif kind == "array":
        if len(value) > schema.get("maxItems", len(value)):
            raise ValueError(f"{path}: too many items")
        for i, item in enumerate(value):
            check(item, schema["items"], f"{path}[{i}]")
    elif kind in ("integer", "number") and value < schema.get("minimum", value):
        raise ValueError(f"{path}: below minimum")
