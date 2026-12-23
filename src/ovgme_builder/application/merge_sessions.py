"""Merge-specific adapter for the shared staging lifecycle."""

from ovgme_builder.application.staging import StagedOperation, StagingSessions
from ovgme_builder.domain.merge import MergePreview


class MergeStage(StagedOperation[MergePreview, None]):
    pass


class MergeSessions(StagingSessions[MergePreview, None]):
    def __init__(self) -> None:
        super().__init__(MergeStage)
