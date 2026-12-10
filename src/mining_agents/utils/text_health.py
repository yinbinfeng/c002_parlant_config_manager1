"""Generic text-health normalization for API inputs.

The checks in this module are intentionally domain-agnostic.  They only look
for encoding artifacts and Unicode shape signals; they do not inspect business
terms, industry names, brands, or workflow labels.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Tuple
import re


_REPLACEMENT_CHAR = "\ufffd"
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

# Common artifacts produced when UTF-8 text is decoded through another legacy
# charset.  These are encoding-shape markers, not business vocabulary.
_MOJIBAKE_MARKERS = (
    "Ã",
    "Â",
    "â",
    "ï¼",
    "ð",
    "锛",
    "鈥",
    "鑻",
    "鍥",
    "鎴",
    "瀹",
    "绋",
)


@dataclass(frozen=True)
class TextHealth:
    length: int
    cjk_count: int
    replacement_count: int
    control_count: int
    marker_count: int

    @property
    def cjk_ratio(self) -> float:
        if self.length <= 0:
            return 0.0
        return self.cjk_count / self.length

    @property
    def bad_ratio(self) -> float:
        if self.length <= 0:
            return 0.0
        return (self.replacement_count + self.control_count + self.marker_count) / self.length


def text_health(text: str) -> TextHealth:
    value = str(text or "")
    cjk_count = sum(1 for char in value if "\u4e00" <= char <= "\u9fff")
    replacement_count = value.count(_REPLACEMENT_CHAR)
    control_count = len(_CONTROL_RE.findall(value))
    marker_count = sum(value.count(marker) for marker in _MOJIBAKE_MARKERS)
    return TextHealth(
        length=len(value),
        cjk_count=cjk_count,
        replacement_count=replacement_count,
        control_count=control_count,
        marker_count=marker_count,
    )


def _candidate_repairs(text: str) -> List[Tuple[str, str]]:
    candidates: List[Tuple[str, str]] = []
    for source_encoding, target_encoding in (
        ("gbk", "utf-8"),
        ("latin1", "utf-8"),
    ):
        try:
            repaired = text.encode(source_encoding).decode(target_encoding)
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if repaired and repaired != text:
            candidates.append((f"{source_encoding}->{target_encoding}", repaired))
    return candidates


def normalize_text_health(text: str) -> Tuple[str, Dict[str, Any]]:
    """Repair obvious mojibake only when generic health metrics improve."""

    original = str(text or "")
    before = text_health(original)
    if not original:
        return original, {"changed": False, "reason": "empty"}

    best_name = ""
    best_value = original
    best_health = before
    for name, candidate in _candidate_repairs(original):
        current = text_health(candidate)
        bad_improved = current.bad_ratio + 0.02 < best_health.bad_ratio
        cjk_improved = current.cjk_ratio > best_health.cjk_ratio + 0.05
        replacement_improved = current.replacement_count < best_health.replacement_count
        structural_improved = (
            cjk_improved
            and current.bad_ratio <= best_health.bad_ratio
            and current.control_count <= best_health.control_count
            and current.replacement_count <= best_health.replacement_count
            and current.length < best_health.length
        )
        if bad_improved or replacement_improved or structural_improved:
            best_name = name
            best_value = candidate
            best_health = current

    if best_value == original:
        return original, {
            "changed": False,
            "reason": "no_better_candidate",
            "before": before.__dict__,
        }

    return best_value, {
        "changed": True,
        "repair": best_name,
        "before": before.__dict__,
        "after": best_health.__dict__,
    }


def normalize_payload_text_health(value: Any, *, path: str = "") -> Tuple[Any, List[Dict[str, Any]]]:
    """Recursively normalize strings in JSON-like payloads."""

    reports: List[Dict[str, Any]] = []
    if isinstance(value, str):
        normalized, report = normalize_text_health(value)
        if report.get("changed"):
            report = dict(report)
            report["path"] = path
            reports.append(report)
        return normalized, reports
    if isinstance(value, list):
        out = []
        for index, item in enumerate(value):
            normalized, child_reports = normalize_payload_text_health(
                item,
                path=f"{path}[{index}]" if path else f"[{index}]",
            )
            out.append(normalized)
            reports.extend(child_reports)
        return out, reports
    if isinstance(value, dict):
        out: Dict[Any, Any] = {}
        for key, item in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            normalized, child_reports = normalize_payload_text_health(item, path=child_path)
            out[key] = normalized
            reports.extend(child_reports)
        return out, reports
    return value, reports
