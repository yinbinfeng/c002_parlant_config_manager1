"""Deterministic package preprocessing performed before read-only validation."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List

from json_repair import repair_json


@dataclass
class JsonPreprocessReport:
    files_checked: int = 0
    auto_fixed: List[str] = field(default_factory=list)
    parse_errors: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def preprocess_json_files(
    files: Iterable[Path],
    *,
    write_repairs: bool,
) -> JsonPreprocessReport:
    """Strictly parse JSON files and optionally persist deterministic repairs."""

    paths = [Path(path) for path in files]
    report = JsonPreprocessReport(files_checked=len(paths))
    for path in paths:
        raw = ""
        parse_error_type = "JSONDecodeError"
        parse_error_message = "invalid JSON"
        try:
            raw = path.read_text(encoding="utf-8")
            json.loads(raw)
            continue
        except Exception as error:
            parse_error_type = type(error).__name__
            parse_error_message = str(error)

        try:
            repaired = repair_json(raw)
            json.loads(repaired)
            if write_repairs:
                path.write_text(repaired, encoding="utf-8")
                report.auto_fixed.append(str(path))
            else:
                report.parse_errors.append(
                    f"{path}: repaired_ok_but_not_written "
                    "(enable step8_auto_fix_json to write back)"
                )
        except Exception as repair_error:
            report.parse_errors.append(
                f"{path}: {parse_error_type}: {parse_error_message} | "
                f"repair_failed: {type(repair_error).__name__}: {repair_error}"
            )
    return report
