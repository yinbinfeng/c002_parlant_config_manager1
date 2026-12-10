"""Versioned artifact manifest for canonical package handoffs."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List


@dataclass(frozen=True)
class ArtifactRef:
    path: str
    sha256: str
    size_bytes: int
    producer: str
    schema_version: str = "1"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ArtifactManifest:
    package_root: str
    artifacts: List[ArtifactRef] = field(default_factory=list)
    manifest_version: str = "1"
    generated_at: str = field(default_factory=lambda: datetime.now().isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "manifest_version": self.manifest_version,
            "generated_at": self.generated_at,
            "package_root": self.package_root,
            "artifact_count": len(self.artifacts),
            "artifacts": [item.to_dict() for item in self.artifacts],
        }


def build_artifact_manifest(
    package_root: Path,
    *,
    producer: str,
    files: Iterable[Path] | None = None,
) -> ArtifactManifest:
    """Build a deterministic file inventory for a package directory."""

    root = Path(package_root)
    candidates = (
        [Path(path) for path in files]
        if files is not None
        else sorted(path for path in root.rglob("*") if path.is_file())
    )
    artifacts: List[ArtifactRef] = []
    for path in candidates:
        if not path.is_file():
            continue
        content = path.read_bytes()
        artifacts.append(
            ArtifactRef(
                path=path.relative_to(root).as_posix(),
                sha256=hashlib.sha256(content).hexdigest(),
                size_bytes=len(content),
                producer=producer,
            )
        )
    artifacts.sort(key=lambda item: item.path)
    return ArtifactManifest(package_root=str(root), artifacts=artifacts)


def write_artifact_manifest(manifest: ArtifactManifest, destination: Path) -> Path:
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return destination
