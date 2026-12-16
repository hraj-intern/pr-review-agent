"""Stage: render the proposal comment (Markdown + hidden state) and write local outputs.

Posting to GitHub and setting the gate status are separate stages (P5); this stage has no side
effects other than local files / the Actions job summary.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from google.adk.agents.invocation_context import InvocationContext
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from ..hitl import state as hidden
from ..schemas import SEVERITY_ORDER, CoverageResult
from .base import Stage

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
CAT_TITLES = {"security": "Security", "correctness": "Correctness & bugs", "test_ci": "Tests & CI",
              "maintainability": "Maintainability & refactoring", "duplication": "Duplicate code",
              "style": "Style & conventions"}
MAX_COMMENT = 65_000          # GitHub hard limit is 65,536 characters
STATE_FIELD_CAP = 600


def e_md(s: str) -> str:
    """Neutralise PR-controlled text: no @-mentions, no HTML/comment injection, single line."""
    s = re.sub(r"\s+", " ", str(s or ""))
    s = s.replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"@(?=\w)", "@\u200b", s)


def e_code(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).replace("`", "ˋ").replace("<!--", "<!−−")


def e_block(s: str) -> str:
    """Code example inside a fenced block in a list item: indent, and make fences unclosable."""
    lines = str(s or "").replace("```", "ˋˋˋ").replace("<!--", "<!−−").splitlines()[:25]
    return "\n".join("  " + ln for ln in lines)


def discussion(st: dict) -> dict:
    threads = st.get("review_threads") or []
    human = [t for t in threads if not t.get("fp")]
    return {"open": sum(1 for t in human if not t.get("resolved")),
            "resolved": sum(1 for t in human if t.get("resolved")),
            "bot": sum(1 for t in threads if t.get("fp"))}


def reviewer_rows(st: dict) -> list[tuple[str, str]]:
    rows = []
    for name, r in (st.get("reviewers") or {}).items():
        if r.get("skipped"):
            text = f"skipped ({r['skipped']})"
        elif not r.get("ok"):
            text = f"⚠️ unavailable ({r.get('error', 'error')}) — review incomplete for this area"
        elif "kept" in r:
            text = f"{r['kept']} finding(s)" + (f", {r['dropped']} rejected by validation" if r.get("dropped") else "")
        elif "checked" in r:
            text = f"checked {r['checked']}, {r['false_positives']} false positive(s) removed"
        else:
            text = "ok"
        rows.append((name.replace("_", " "), text))
    return rows


_env = Environment(loader=FileSystemLoader(TEMPLATES), undefined=StrictUndefined,
                   trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True)
_env.filters["e_md"] = e_md
_env.filters["e_code"] = e_code
_env.filters["e_block"] = e_block


def build_state(st: dict, findings: list[dict], cap: int) -> dict:
    prior = (st.get("prior") or {}).get("state") or {}
    return {
        "head_sha": st["pr"]["head_sha"],
        "gate": (st.get("result") or {}).get("gate", "success"),
        "blocking": (st.get("result") or {}).get("blocking", []),
        "dismissed": prior.get("dismissed", {}),
        # inline comments already posted on earlier commits are never re-posted
        "published": prior.get("published", {}),
        "override": None,      # an override applies to one commit; new commits need a new decision
        "findings": [{k: (v[:cap] if isinstance(v, str) else v) for k, v in f.items()
                      if k in ("id", "fp", "cat", "sev", "src", "path", "line", "end_line",
                               "title", "impact", "fix", "example", "verified")}
                     for f in findings],
    }


def render(st: dict) -> str:
    findings = (st.get("findings") or [])
    files = (st.get("files") or [])
    by_cat: dict[str, list] = {}
    for f in sorted(findings, key=lambda f: SEVERITY_ORDER[f["sev"]]):
        by_cat.setdefault(f["cat"], []).append(f)
    order = ["security", "correctness", "test_ci", "maintainability", "duplication", "style"]
    counts = {s: sum(1 for f in findings if f["sev"] == s) for s in SEVERITY_ORDER}
    cov = CoverageResult.model_validate(st.get("coverage") or {})
    ctx = dict(
        skip=st.get("skip") if not findings else None,
        result=st.get("result") or {}, counts=counts, summary=st.get("summary"),
        code_only=not st.get("llm_findings"),
        reviewed=[f for f in files if not f.get("ignored_reason")],
        skipped=[f for f in files if f.get("ignored_reason")],
        ci=st.get("ci") or {"status": "unavailable", "failed_jobs": []},
        coverage=cov.model_dump() | {"percent": cov.percent},
        by_cat=[(c, by_cat[c]) for c in order if c in by_cat], cat_titles=CAT_TITLES,
        suppressed_count=(st.get("suppressed_count") or 0), head_sha=(st.get("pr") or {}).get("head_sha", ""),
        triage=st.get("triage") or {}, usage=st.get("llm_usage"), reviewer_rows=reviewer_rows(st),
        commits=st.get("commits") or [], discussion=discussion(st), lint_notes=st.get("lint_notes") or [],
        components=st.get("components") or {"modules": [], "apis": [], "dependencies": [], "infra": [],
                                            "new_imports": []},
    )
    # degrade the hidden state before ever exceeding GitHub's comment size limit
    for cap in (STATE_FIELD_CAP, 200, 60):
        body = _env.get_template("proposal.md.j2").render(
            **ctx, hidden_state=hidden.encode(build_state(st, findings, cap)) if st.get("pr") else "")
        if len(body) <= MAX_COMMENT:
            return body
    return body[:MAX_COMMENT]


class RenderStage(Stage):
    skippable: bool = False   # also renders "skipped" notices

    async def run(self, ctx: InvocationContext):
        st = ctx.session.state
        if st.get("skip") and not st.get("pr"):
            return {}, None      # ingest already told the user what's missing
        body = render(dict(st))
        out_dir = Path(os.environ.get("AI_REVIEW_OUT", "."))
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "ai-review-proposal.md").write_text(body, encoding="utf-8")
        readable = hidden._RX.sub("", body).lstrip()   # the state blob is for the bot, not for people
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write(readable)
        return {"proposal_md": body}, readable
