"""诊断会话结构化存档元数据与可追溯签名（Schema 5.0）。"""

from __future__ import annotations

from pydantic import Field

from .common import EvidenceRef, StateModel


class ArchiveState(StateModel):
    """会话级结构化存档元数据（包含全链路证据溯源链与 SHA-256 指纹，不生成文本报告）。"""

    archived_at: str = ""
    archive_sha256: str = ""
    traceability: list[EvidenceRef] = Field(default_factory=list)


__all__ = ["ArchiveState"]
