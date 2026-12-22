"""Typed package-use-case ports injected at the application boundary."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ovgme_builder.domain.package import PackageMetadata, PackagePlan, TargetProfile


@dataclass(frozen=True)
class PackageService:
    """Independent preview/build/import use cases backed by injected adapters."""

    preview: Callable[[Path, PackageMetadata], PackagePlan]
    export: Callable[[Path, PackageMetadata, Path], Path]
    import_archive: Callable[[Path, TargetProfile, Path], PackagePlan]
