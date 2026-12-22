"""An incoming relative file and its bounded byte stream."""

from dataclasses import dataclass
from typing import IO


@dataclass(frozen=True)
class UploadFile:
    path: str
    stream: IO[bytes]
    size: int
