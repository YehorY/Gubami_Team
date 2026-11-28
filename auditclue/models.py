"""Shared data models."""

from pathlib import Path

from pydantic import BaseModel


class Document(BaseModel):
    """A PBC document saved locally. `entry_ids` are the IDs of the request that returned it."""

    document_id: str
    filename: str
    content_type: str
    entry_ids: list[str]
    path: Path
    sha256: str | None = None
