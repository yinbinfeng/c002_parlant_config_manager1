"""Transactional, allowlisted patches for API3 five-block definitions."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any, Dict, Iterable, Mapping, MutableMapping, Sequence, Tuple


class DefinitionDeltaError(ValueError):
    """Raised when a DefinitionDelta violates its declared authority."""


def definition_hash(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def definition_resource_hashes(definition: Mapping[str, Any]) -> Dict[str, str]:
    return {
        str(key): definition_hash(value)
        for key, value in definition.items()
    }


def _tokens(path: str) -> list[str]:
    raw = str(path or "").strip()
    if raw in {"", "/"}:
        return []
    if not raw.startswith("/"):
        raise DefinitionDeltaError(f"path must be a JSON pointer: {raw}")
    return [part.replace("~1", "/").replace("~0", "~") for part in raw[1:].split("/")]


def _parent(root: Any, tokens: Sequence[str]) -> Tuple[Any, str]:
    if not tokens:
        raise DefinitionDeltaError("root replacement is not allowed")
    current = root
    for token in tokens[:-1]:
        if isinstance(current, list):
            try:
                current = current[int(token)]
            except (ValueError, IndexError) as error:
                raise DefinitionDeltaError(f"invalid list path segment: {token}") from error
        elif isinstance(current, MutableMapping):
            if token not in current:
                raise DefinitionDeltaError(f"path does not exist: {token}")
            current = current[token]
        else:
            raise DefinitionDeltaError(f"path crosses scalar at: {token}")
    return current, tokens[-1]


def _apply_operation(resource: Any, operation: Mapping[str, Any]) -> None:
    op = str(operation.get("op") or "").strip()
    parent, key = _parent(resource, _tokens(str(operation.get("path") or "")))
    if isinstance(parent, list):
        if key == "-" and op == "add":
            parent.append(deepcopy(operation.get("value")))
            return
        try:
            index = int(key)
        except ValueError as error:
            raise DefinitionDeltaError(f"invalid list index: {key}") from error
        if op == "remove":
            if index < 0 or index >= len(parent):
                raise DefinitionDeltaError(f"list index out of range: {index}")
            parent.pop(index)
        elif op in {"set", "replace"}:
            if index < 0 or index >= len(parent):
                raise DefinitionDeltaError(f"list index out of range: {index}")
            parent[index] = deepcopy(operation.get("value"))
        elif op == "add":
            if index < 0 or index > len(parent):
                raise DefinitionDeltaError(f"list insert index out of range: {index}")
            parent.insert(index, deepcopy(operation.get("value")))
        else:
            raise DefinitionDeltaError(f"unsupported operation: {op}")
        return
    if not isinstance(parent, MutableMapping):
        raise DefinitionDeltaError(f"path parent is not mutable: {key}")
    if op == "remove":
        if key not in parent:
            raise DefinitionDeltaError(f"remove path does not exist: {key}")
        del parent[key]
    elif op in {"set", "replace", "add"}:
        if op == "replace" and key not in parent:
            raise DefinitionDeltaError(f"replace path does not exist: {key}")
        parent[key] = deepcopy(operation.get("value"))
    else:
        raise DefinitionDeltaError(f"unsupported operation: {op}")


def apply_definition_delta(
    definition: Mapping[str, Any],
    delta: Mapping[str, Any],
    *,
    allowed_resources: Iterable[str],
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Apply a cross-resource patch atomically and verify untouched resources."""

    original = deepcopy(dict(definition or {}))
    current_hash = definition_hash(original)
    result_hash = str(delta.get("result_definition_hash") or "")
    if result_hash and current_hash == result_hash:
        return original, {
            "delta_id": str(delta.get("delta_id") or ""),
            "applied": False,
            "idempotent_replay": True,
            "definition_hash": current_hash,
            "changed_resources": [],
        }
    expected_hash = str(delta.get("base_definition_hash") or "")
    if expected_hash and expected_hash != current_hash:
        raise DefinitionDeltaError(
            f"base definition hash mismatch: expected={expected_hash} actual={current_hash}"
        )
    allowed = {str(item) for item in allowed_resources if str(item)}
    operations = [item for item in (delta.get("operations") or []) if isinstance(item, Mapping)]
    if not operations:
        raise DefinitionDeltaError("delta has no operations")
    candidate = deepcopy(original)
    touched: set[str] = set()
    before_hashes = definition_resource_hashes(original)
    for operation in operations:
        resource = str(operation.get("resource") or "").strip()
        if resource not in allowed:
            raise DefinitionDeltaError(f"resource is not allowlisted: {resource}")
        if resource not in candidate:
            raise DefinitionDeltaError(f"resource does not exist: {resource}")
        _apply_operation(candidate[resource], operation)
        touched.add(resource)
    after_hashes = definition_resource_hashes(candidate)
    unauthorized = sorted(
        resource
        for resource, before_hash in before_hashes.items()
        if resource not in touched and after_hashes.get(resource) != before_hash
    )
    if unauthorized:
        raise DefinitionDeltaError(
            "untouched resources changed: " + ", ".join(unauthorized)
        )
    final_hash = definition_hash(candidate)
    if result_hash and result_hash != final_hash:
        raise DefinitionDeltaError(
            f"result definition hash mismatch: expected={result_hash} actual={final_hash}"
        )
    return candidate, {
        "delta_id": str(delta.get("delta_id") or ""),
        "applied": True,
        "idempotent_replay": False,
        "base_definition_hash": current_hash,
        "definition_hash": final_hash,
        "changed_resources": sorted(touched),
        "before_resource_hashes": before_hashes,
        "after_resource_hashes": after_hashes,
        "invalidates": sorted(
            {str(item) for item in (delta.get("invalidates") or []) if str(item)}
        ),
    }


__all__ = [
    "DefinitionDeltaError",
    "apply_definition_delta",
    "definition_hash",
    "definition_resource_hashes",
]
