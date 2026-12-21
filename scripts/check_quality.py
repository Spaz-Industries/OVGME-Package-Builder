"""Independently enforce line/branch coverage and per-function CRAP.

Run from the repository root after pytest-cov writes coverage.json.
"""

import ast
import json
from pathlib import Path
from typing import Any

from radon.visitors import ComplexityVisitor

MIN_LINE = 80.0
MIN_BRANCH = 80.0
MAX_CRAP = 50.0
SOURCE = Path("src/ovgme_builder")


def crap_score(complexity: int, line_coverage: float) -> float:
    return complexity**2 * (1 - line_coverage / 100) ** 3 + complexity


def coverage_failures(report: dict[str, Any]) -> list[str]:
    totals = report["totals"]
    if not report["meta"]["branch_coverage"] or not totals["num_statements"]:
        return ["Coverage must contain executable statements and branch data."]
    failures: list[str] = []
    for name, metric, threshold in (
        ("Line", "percent_statements_covered", MIN_LINE),
        ("Branch", "percent_branches_covered", MIN_BRANCH),
    ):
        actual = float(totals[metric])
        print(f"{name} coverage: {actual:.2f}% (minimum {threshold:g}%)")
        if actual < threshold:
            failures.append(f"{name} coverage below {threshold:g}%")
    return failures


def function_failures(path: Path, report: dict[str, Any]) -> list[str]:
    regions = {
        region["start_line"]: (name, region) for name, region in report["functions"].items() if name
    }
    failures: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.lineno not in regions:
            failures.append(f"{path}:{node.lineno}: missing function coverage for {node.name}")
            continue
        name, region = regions[node.lineno]
        complexity = int(ComplexityVisitor.from_ast(node).functions[0].complexity)
        summary = region["summary"]
        # An entirely excluded function is not treated as covered.
        covered = float(summary["percent_statements_covered"]) if summary["num_statements"] else 0.0
        score = crap_score(complexity, covered)
        print(f"{path}:{node.lineno} {name}: CRAP {score:.2f}")
        if score > MAX_CRAP:
            failures.append(f"{path}:{node.lineno} {name}: CRAP {score:.2f} exceeds {MAX_CRAP:g}")
    return failures


def main() -> int:
    report = json.loads(Path("coverage.json").read_text(encoding="utf-8"))
    failures = coverage_failures(report)
    files = {Path(name).resolve(): data for name, data in report["files"].items()}
    for path in sorted(SOURCE.rglob("*.py")):
        data = files.get(path.resolve())
        if data is None:
            failures.append(f"Missing coverage report for {path}")
        else:
            failures.extend(function_failures(path, data))
    if failures:
        print("\n".join(failures))
        return 1
    print("All quality gates passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
