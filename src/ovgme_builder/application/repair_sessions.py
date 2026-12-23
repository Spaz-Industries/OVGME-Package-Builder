"""Repair uses the same staged review and cancel/commit contract as update merging."""

from ovgme_builder.application.staging import StagedOperation, StagingSessions
from ovgme_builder.domain.repair import RepairDiagnosis, RepairPreview


class RepairSessions(StagingSessions[RepairPreview, RepairDiagnosis]):
    def __init__(self) -> None:
        super().__init__(StagedOperation[RepairPreview, RepairDiagnosis])
