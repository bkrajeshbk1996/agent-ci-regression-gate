# Agent & LLM CI Regression Gate

A dependency-free Python CLI that compares a test-run trace with a committed JSON
baseline. It checks token cost, p99 workflow latency with baseline-MAD jitter
tolerance, tool retries, and failed runs; reports median and MAD for latency;
and returns `0` for pass, `1` for a regression, or `2` for invalid input/setup.

## 30-second proof

Run the included failing replay and passing check:

```powershell
python -m agent_ci_gate replay --trace fixtures/regression.jsonl --baseline baseline.json
```

```markdown
## Agent & LLM CI regression gate: FAIL

| Metric | Baseline | PR run | Change |
|---|---:|---:|---:|
| Runs | 3 | 2 | n/a |
| Token cost | $0.004890 | $0.006260 | +28.0% |
| Median latency | 900.0 ms | 1550.0 ms | +72.2% |
| Latency MAD | 100.0 ms | 50.0 ms | -50.0% |
| p99 latency | 1000.0 ms | 1600.0 ms | +60.0% |
| Input tokens | 3000 | 3500 | +16.7% |
| Output tokens | 630 | 920 | +46.0% |
| Tool calls | 2 | 3 | +50.0% |
| Tool retries | 0 | 1 | n/a |
| Failed runs | 0 | 1 | n/a |

### Regressions
- cost increased by 28.0% (limit: 20.0%)
- p99 latency increased by 60.0% (limit: 30.0% + 148.3 ms MAD tolerance)
- tool retries increased by 1 (allowed: 0)
- failed runs increased by 1 (allowed: 0)
```

Exit code: `1`.

```powershell
python -m agent_ci_gate check --trace fixtures/healthy.jsonl --baseline baseline.json
```

```markdown
## Agent & LLM CI regression gate: PASS

| Metric | Baseline | PR run | Change |
|---|---:|---:|---:|
| Runs | 3 | 2 | n/a |
| Token cost | $0.004890 | $0.003120 | -36.2% |
| Median latency | 900.0 ms | 900.0 ms | +0.0% |
| Latency MAD | 100.0 ms | 50.0 ms | -50.0% |
| p99 latency | 1000.0 ms | 950.0 ms | -5.0% |
| Input tokens | 3000 | 1950 | -35.0% |
| Output tokens | 630 | 390 | -38.1% |
| Tool calls | 2 | 1 | -50.0% |
| Tool retries | 0 | 0 | n/a |
| Failed runs | 0 | 0 | n/a |
```

Exit code: `0`.

## Install and run

Requires Python 3.10 or later:

```bash
python -m pip install .
agent-ci-gate --version
agent-ci-gate --help
```

For development and tests:

```bash
python -m pip install -e ".[test]"
python -m pytest
python -m agent_ci_gate check --trace run.jsonl --baseline baseline.json --report report.md
```

For a saved failing run, replay it locally without a hosted dashboard:

```bash
python -m agent_ci_gate replay --trace fixtures/regression.jsonl --baseline baseline.json
```

The replay command uses exactly the same normalizer and comparison logic as CI.
It reads only the local trace and baseline. A failing fixture is included as
`fixtures/regression.jsonl`; `fixtures/healthy.jsonl` is a passing example.

## Trace formats

JSONL accepts one JSON object per line:

```json
{"model":"example-model","input_tokens":1200,"output_tokens":250,"tool_calls":[{"name":"search","attempt":1},{"name":"search","attempt":2}],"duration_ms":920,"status":"ok"}
```

`tool_calls` may be a count or an array. A tool call counts as a retry when
`retry`/`is_retry` is `true` or its `attempt` is greater than one. The optional
`tool_retries` field adds an explicit retry count. Each record is one workflow
run. Required fields are `model`, `input_tokens`, `output_tokens`, and
`duration_ms`; `status` defaults to `ok`.

The normalizer also accepts the standard OpenTelemetry JSON trace export shape
(`resourceSpans[].scopeSpans[].spans[]`). It groups spans by trace ID, sums token
usage and tool-call spans, derives workflow duration from the earliest start
and latest end timestamp, and marks a trace failed if any span has error status.
Token usage should be reported on the model-generation span, not duplicated on
parent spans.

## Baseline and thresholds

`baseline.json` is the committed reference set. The schema version is required
to be the integer `1`; `runs` must be a non-empty array. Each run requires a
non-empty `model`, non-negative integer `input_tokens` and `output_tokens`, and
non-negative `duration_ms`. `status` is an optional string defaulting to `ok`.
`tool_calls` is optional and accepts either a non-negative integer count or an
array of tool-call objects. In an array, a call is considered a retry if
`attempt` is greater than one or `retry`/`is_retry` is `true`.
`tool_retries` is an optional explicit retry count; omit it when retry
information is already encoded in the tool-call list.

`thresholds` and `pricing_per_1m_tokens` are optional objects. Missing
threshold values use the defaults shown below. Pricing is a map from model
name to `input` and `output` rates per million tokens; `default` is the
fallback for unlisted models. Define rates for each model when comparing model
swaps. The report's cost uses the same configured rates for baseline and PR
runs.

```json
{
  "schema_version": 1,
  "thresholds": {
    "cost_increase_pct": 20,
    "p99_latency_increase_pct": 30,
    "p99_latency_mad_multiplier": 1.0,
    "max_added_tool_retries": 0,
    "max_added_failed_runs": 0
  },
  "pricing_per_1m_tokens": {
    "default": {"input": 1.0, "output": 3.0}
  },
  "runs": [
    {
      "model": "example-model",
      "input_tokens": 1200,
      "output_tokens": 250,
      "tool_calls": 1,
      "duration_ms": 920,
      "status": "ok"
    }
  ]
}
```

Rates are currency units per one million tokens. The p99 uses the nearest-rank
percentile (`ceil(0.99 * run_count)`). Its allowed value is the baseline p99
increased by `p99_latency_increase_pct`, plus the baseline median absolute
deviation (MAD) multiplied by `1.4826 * p99_latency_mad_multiplier`. This
preserves the p99 regression check while allowing a baseline-scaled amount of
runner jitter; set the multiplier to `0` to disable the allowance. Use several
representative runs in the baseline for meaningful MAD tolerance. If baseline
cost or p99 is zero, any positive increase is a regression. Retry and failure
thresholds are maximum permitted increases in absolute counts.

## Wire a real trace into GitHub Actions

The included [agent-ci-gate.yml](.github/workflows/agent-ci-gate.yml) runs the
tests and uses `fixtures/healthy.jsonl` as a passing smoke fixture. In your
application, make the agent test command export JSONL (one run record per line)
or an OpenTelemetry JSON trace file to a known path in the same job. Change the
workflow's `--trace` value from the demo fixture to that path, for example:

```yaml
- name: Run agent tests and export trace
  run: |
    mkdir -p artifacts
    # Replace this with your test runner's trace-export command.
    your-agent-test-command --trace-output artifacts/pr-run.jsonl
- name: Gate the PR trace
  run: |
    python -m agent_ci_gate check \
      --trace artifacts/pr-run.jsonl \
      --baseline baseline.json \
      --report regression-report.md
```

Keep the baseline and trace in one job, or upload/download the trace artifact
if the test and gate run in separate jobs. The workflow adds a generated report
to the GitHub Actions step summary even when the gate fails.

## Tests

```bash
python -m pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for development guidance,
[SECURITY.md](SECURITY.md) for private vulnerability reporting, and
[CHANGELOG.md](CHANGELOG.md) for release notes. The project is distributed
under the [MIT License](LICENSE).
