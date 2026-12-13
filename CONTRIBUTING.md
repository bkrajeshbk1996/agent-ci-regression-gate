# Contributing

Bug reports and focused pull requests are welcome. Never add real credentials,
customer data, private prompts, or production traces; use synthetic fixtures.

## Changes

- Add or update a normalizer in `src/agent_ci_gate/core.py` and cover valid and
  malformed input with a focused test.
- Keep fixtures small and self-contained. JSONL fixtures use one workflow run
  per line; OpenTelemetry fixtures use the documented `resourceSpans` export
  shape.
- When changing comparison behavior, update the baseline threshold defaults,
  tests, and README schema together. Preserve exit codes: `0` pass, `1`
  regression, and `2` invalid input or setup.
- Keep runtime dependencies minimal and explain any new dependency.

## Validate locally

Requires Python 3.10 or later:

```bash
python -m pip install -e ".[test]"
python -m pytest
python -m agent_ci_gate check --trace fixtures/healthy.jsonl --baseline baseline.json
```

The GitHub Actions workflow runs the test suite and healthy-fixture smoke check
on Ubuntu and Windows.
