# Real security scanner measurements

Executed 2026-12-05, approximately 21:48 UTC (repeated after the OpenAPI repair at 21:50 UTC and final required-header correction at 22:00 UTC), in
`/Users/tarunkarnati/Desktop/gatehouse`, branch `master`, HEAD
`71cd8e1545d7ada7310c38ab5e54ebabea073ba7`.

## Installation and versions

- `uvx --python 3.12 semgrep --version`: exit 0; Semgrep `1.188.0`.
  Installed in the uv tool cache, not application dependencies.
- `brew install gitleaks`: exit 0; Gitleaks `8.30.1`.
- `gitleaks version`: exit 0; `8.30.1`.

## Semgrep

Successful exact command:

```sh
uvx --python 3.12 semgrep --config auto app/ --json --output harness/measurements/semgrep.json
```

- Exit 0; 0 findings, 0 errors; 0 confirmed real findings and 0 false positives.
- Registry auto configuration downloaded successfully. The scanner selected
  1,074 community rules and ran 290 applicable rules on 73 Python files (72 before the docs-only OpenAPI repair);
  reported approximately 100% parsed lines, no fixpoint timeouts.
- Raw JSON: `semgrep.json`. There are no finding snippets or secret values to redact.
- Initial attempt with the same command plus `--metrics off` exited 2:
  auto configuration requires metrics. Retried without that flag; the report
  above is the successful real scan, not an empty placeholder from the failure.
- Limitations: OSS/community static analysis only; auto configuration is
  network-dependent and mutable. Scope is `app/` with git-aware filtering;
  final `paths.scanned` includes the new `app/openapi.py`. This is not a
  dependency, dynamic, or exhaustive security audit.
  Registry auto configuration used Semgrep's default metrics behavior.

## Gitleaks

Successful exact command:

```sh
gitleaks detect --source . --log-opts='--all' --redact --report-format json --report-path harness/measurements/gitleaks.json
```

- Exit 0; 0 findings, 0 confirmed real findings and 0 false positives.
- Scanned 18 non-merge commits, approximately 1,410,742 bytes, in 252 ms.
  `git rev-list --count --all` returns 20; `--no-merges` returns 18, matching
  Gitleaks' patch history coverage. Repository is not shallow.
- Raw redacted JSON: `gitleaks.json` (`[]`). `--redact` uses 100% redaction.
- All locally available refs were requested, not just uncommitted changes.
  No config overrides, local `.gitleaks*` files, or scanner environment override
  variables were found; built-in rules were used.
- Limitations: history scan does not scan untracked/uncommitted working-tree
  contents, unreachable/deleted objects, unavailable remote refs, or merge
  commits as independent patch targets. Default archive traversal is disabled.
  A clean result means no matches against the configured rules, not proof that
  the repository contains no secrets.

## Exact staged P5 diff

```sh
gitleaks protect --staged --redact --report-format json --report-path harness/measurements/gitleaks-staged.json
```

- Exit 0; **0 findings**, approximately **115,242 bytes** scanned in **60 ms**.
- This covers staged new/modified P5 source, tests, documentation and artifacts,
  complementing the history scan. The CLI's “0 commits scanned” is expected
  for a staged-diff scan; it reported nonzero scanned bytes.
- Raw redacted JSON: `gitleaks-staged.json` (`[]`).

## Scope and integrity

No finding suppression or scanner-driven application changes were made.
Scanner installation used uv's tool cache and Homebrew, not application
dependencies. P5 separately adds dev requirements, measurement scripts,
tests/docs and the opt-in schema repair recorded in the harness log.
Existing untracked PB4 scratch was left intact.
