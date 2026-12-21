from pathlib import Path
from typing import Any

import pytest

from scripts.check_quality import coverage_failures, crap_score, function_failures


def report(line: float, branch: float, *, enabled: bool = True) -> dict[str, Any]:
    return {
        "meta": {"branch_coverage": enabled},
        "totals": {
            "num_statements": 10,
            "percent_statements_covered": line,
            "percent_branches_covered": branch,
        },
    }


@pytest.mark.parametrize(
    ("line", "branch", "failures"), [(80, 80, 0), (79, 100, 1), (100, 79, 1), (79, 79, 2)]
)
def test_separate_coverage_gates(line: float, branch: float, failures: int) -> None:
    assert len(coverage_failures(report(line, branch))) == failures


def test_missing_branch_data_fails_closed() -> None:
    assert coverage_failures(report(100, 100, enabled=False))


def test_crap_formula() -> None:
    assert crap_score(10, 100) == 10
    assert crap_score(10, 0) == 110
    assert crap_score(10, 50) == 22.5


def test_crap_gate_rejects_uncovered_complex_function(tmp_path: Path) -> None:
    path = tmp_path / "example.py"
    path.write_text("def complicated(x):\n" + "    if x: x += 1\n" * 7 + "    return x\n")
    data: dict[str, Any] = {
        "functions": {
            "complicated": {
                "start_line": 1,
                "summary": {
                    "num_statements": 8,
                    "percent_statements_covered": 0,
                },
            }
        }
    }
    assert "exceeds 50" in function_failures(path, data)[0]
    data["functions"]["complicated"]["summary"]["percent_statements_covered"] = 100
    assert not function_failures(path, data)
    assert "missing function coverage" in function_failures(path, {"functions": {}})[0]
