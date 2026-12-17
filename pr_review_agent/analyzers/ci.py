"""CI status summarisation and test heuristics (deterministic)."""

from __future__ import annotations

import os
import re

from ..schemas import CIInfo, FileChange, Finding
from .filters import is_test_file

# Our own checks must not count as "CI" (avoids waiting on ourselves).
SELF_CHECK_NAMES = re.compile(r"(?i)ai[-_ ]?review")
FAILED = {"failure", "timed_out", "startup_failure", "action_required"}

SKIP_MARKERS = re.compile(
    r"(@pytest\.mark\.skip\b|@unittest\.skip|pytest\.skip\(|\b(it|describe|test)\.(skip|only)\(|"
    r"\bx(it|describe)\(|\bf(it|describe)\(|@Disabled\b|@Ignore\b|t\.Skip\()")
SOURCE_LANGS = {"python", "javascript", "typescript", "java", "kotlin", "go", "ruby", "php",
                "csharp", "rust", "scala", "swift", "c", "cpp"}


def is_self(check: dict) -> bool:
    """Our own job must never count as CI (seen live: the job 'review' waited 10 min for itself).
    In Actions the current run is identified by GITHUB_RUN_ID, which appears in the check's URL."""
    run_id = os.environ.get("GITHUB_RUN_ID")
    if run_id and f"/runs/{run_id}/" in str(check.get("details_url") or ""):
        return True
    if (job := os.environ.get("GITHUB_JOB")) and check.get("name") == job and check.get("status") != "completed":
        return True
    return bool(SELF_CHECK_NAMES.search(check.get("name", "")))


def summarise_checks(checks: list[dict]) -> CIInfo:
    relevant = [c for c in checks if not is_self(c)]
    if not relevant:
        return CIInfo(status="unavailable", note="No CI checks found for the head commit.")
    if any(c.get("status") != "completed" for c in relevant):
        status = "pending"
    elif any(c.get("conclusion") in FAILED for c in relevant):
        status = "failed"
    else:
        status = "passed"
    return CIInfo(status=status, checks=relevant)


def test_heuristics(files: list[FileChange], added_text: dict[str, list[tuple[int, str]]]) -> list[Finding]:
    out: list[Finding] = []
    active = [f for f in files if not f.ignored_reason]
    src = [f for f in active if f.language in SOURCE_LANGS and not is_test_file(f.path)
           and f.status != "removed" and f.additions >= 10]
    tests_touched = any(is_test_file(f.path) for f in active)
    if src and not tests_touched:
        out.append(Finding(
            cat="test_ci", sev="Medium", rule="tests/none-changed",
            title=f"{len(src)} source file(s) changed with no test changes",
            evidence=", ".join(f.path for f in src[:8]),
            impact="New or changed behaviour may be untested; regressions will not be caught by CI.",
            fix="Add or update tests covering the changed behaviour.", conf=0.6))
    for f in active:
        if not is_test_file(f.path):
            continue
        for no, text in added_text.get(f.path, []):
            if SKIP_MARKERS.search(text):
                focus = ".only(" in text or re.search(r"\bf(it|describe)\(", text)
                out.append(Finding(
                    cat="test_ci", sev="High" if focus else "Medium", rule="tests/skip-or-only",
                    path=f.path, line=no,
                    title="Focused test (`.only`) silently disables the rest of the suite" if focus
                    else "Test skipped/disabled",
                    evidence=text.strip()[:200],
                    impact="Reduces effective test coverage without failing CI.",
                    fix="Remove the marker, or link an issue explaining why the test is disabled.",
                    conf=0.9))
    removed_tests = [f.path for f in files if f.status == "removed" and is_test_file(f.path)]
    if removed_tests:
        out.append(Finding(
            cat="test_ci", sev="Medium", rule="tests/deleted",
            title=f"{len(removed_tests)} test file(s) deleted", evidence=", ".join(removed_tests[:8]),
            impact="Coverage may drop; confirm the tested code was removed too.",
            fix="Keep or replace the tests unless the code under test was deleted.", conf=0.7))
    return out
