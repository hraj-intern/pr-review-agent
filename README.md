# AI PR Review Agent

Multi-agent pull-request reviewer built on **Google ADK** and the **GitHub MCP server**.
It analyses a PR (code checks + specialised AI reviewers), proposes findings in a single PR comment,
and lets humans decide what gets published with `/ai-review` commands.

- **Code checks (no tokens):** secrets, injection sinks with request-input taint, insecure config,
  ruff (Python) / Biome (JS/TS) using the repo's own config, duplicate code, test-coverage gaps
  from CI artifacts, affected components (APIs, dependencies, modules, infra).
- **AI reviewers (Gemini + Groq, key pool):** triage/summary, correctness, security,
  maintainability, test gaps, plus a verifier for High/Critical findings. Findings whose quoted
  evidence is not in the diff are discarded.
- **Human in the loop:** nothing is posted inline without a command. The `ai-review/gate` commit
  status fails only on code-detected or AI-verified **Critical** issues; maintainers can override.
  The bot never approves a PR.

## Use it in a repository

1. Copy `examples/workflows/ai-review.yml` and `examples/workflows/ai-review-command.yml` into the
   repo's `.github/workflows/`.
2. Add repository secrets `GEMINI_KEY_1..3` and/or `GROQ_KEY_1..3` (any subset works; with none,
   the review runs code-checks only).
3. Optional: make `ai-review/gate` a required status check in branch protection.
4. Optional: `.github/ai-review.yml` on the default branch (`mode: propose|auto`,
   `extra_ignore_globs`, `limits`).

PR commands: `/ai-review publish [F1 F3 | all]`, `dismiss F3 <reason>`, `explain F3`, `rerun`,
`override <reason>` (maintainers), `help`.

## Run locally

```bash
pip install -r pr_review_agent/requirements.txt
cp pr_review_agent/.env.example pr_review_agent/.env   # add GITHUB_TOKEN + model keys
adk run pr_review_agent "review https://github.com/owner/repo/pull/12"   # chat / ADK
python -m pr_review_agent review --pr owner/repo#12                       # CLI, read-only
python -m pr_review_agent review --pr owner/repo#12 --post                # post proposal + gate
python -m pytest                                                          # tests
```

## Security notes

The review workflow uses `pull_request_target` and therefore must never check out or execute PR
code: it checks out the base branch only, reads the diff through the GitHub API, and lints file
contents in an isolated temp directory. PR text is treated as untrusted data in every prompt, and
secrets quoted by the models are redacted before anything is posted.
