# Changelog

## v0.1.0 - 2026-12-13

- Normalize JSONL workflow records and OpenTelemetry JSON trace exports.
- Compare token cost, p99 latency with baseline-MAD jitter tolerance, retries,
  and failed-run counts against a versioned JSON baseline.
- Provide local replay, Markdown reports, and CI exit codes: `0` pass, `1`
  regression, `2` invalid input or setup.
- Include a sample GitHub Actions workflow and synthetic healthy/regression
  fixtures.

Known limitations: token prices must be configured by the user; the included
workflow uses a demo fixture until replaced with an application's generated
trace; nearest-rank p99 is coarse for small run counts; and OpenTelemetry
normalization supports the documented trace-export fields rather than every
possible vendor-specific extension.
