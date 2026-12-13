import json
import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from agent_ci_gate.core import Run, compare, load_baseline, parse_trace
from agent_ci_gate.cli import main


ROOT = Path(__file__).resolve().parents[1]


class TraceTests(unittest.TestCase):
    def test_jsonl_trace_and_otel_export_normalize(self):
        with tempfile.TemporaryDirectory() as folder:
            trace = Path(folder) / "trace.json"
            trace.write_text(
                json.dumps(
                    {
                        "resourceSpans": [
                            {
                                "scopeSpans": [
                                    {
                                        "spans": [
                                            {
                                                "traceId": "abc",
                                                "startTimeUnixNano": "1000000",
                                                "endTimeUnixNano": "1000000000",
                                                "attributes": [
                                                    {
                                                        "key": "gen_ai.request.model",
                                                        "value": {"stringValue": "example-model"},
                                                    },
                                                    {
                                                        "key": "gen_ai.usage.input_tokens",
                                                        "value": {"intValue": "30"},
                                                    },
                                                ],
                                            },
                                            {
                                                "traceId": "abc",
                                                "startTimeUnixNano": "10000000",
                                                "endTimeUnixNano": "50000000",
                                                "status": {"code": "STATUS_CODE_ERROR"},
                                                "attributes": [
                                                    {
                                                        "key": "tool.name",
                                                        "value": {"stringValue": "search"},
                                                    },
                                                    {
                                                        "key": "tool.attempt",
                                                        "value": {"intValue": 2},
                                                    },
                                                ],
                                            },
                                        ]
                                    }
                                ]
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            runs = parse_trace(trace)
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0].model_usage["example-model"], [30, 0])
            self.assertEqual(runs[0].tool_calls, 1)
            self.assertEqual(runs[0].tool_retries, 1)
            self.assertEqual(runs[0].duration_ms, 999)
            self.assertEqual(runs[0].status, "error")

    def test_rejects_invalid_jsonl_record_with_line_number(self):
        with tempfile.TemporaryDirectory() as folder:
            trace = Path(folder) / "broken.jsonl"
            trace.write_text('{"model":"x"}\nnope\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"broken.jsonl:2: invalid JSON"):
                parse_trace(trace)


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.baseline_runs, self.pricing, self.thresholds = load_baseline(
            ROOT / "baseline.json"
        )

    def test_local_replay_fails_on_cost_latency_retry_and_failure_regression(self):
        current = parse_trace(ROOT / "fixtures" / "regression.jsonl")
        result = compare(
            self.baseline_runs, current, self.pricing, self.thresholds
        )
        self.assertFalse(result.passed)
        self.assertEqual(len(result.regressions), 4)

    def test_healthy_fixture_passes(self):
        current = parse_trace(ROOT / "fixtures" / "healthy.jsonl")
        result = compare(
            self.baseline_runs, current, self.pricing, self.thresholds
        )
        self.assertTrue(result.passed)

    def test_p99_mad_tolerance_absorbs_jitter_but_rejects_large_shift(self):
        baseline = [
            Run({"example-model": [1000, 100]}, 0, 0, duration, "ok")
            for duration in (100, 110, 120, 130, 140)
        ]
        jittered = [
            Run({"example-model": [1000, 100]}, 0, 0, duration, "ok")
            for duration in (100, 120, 140, 160, 190)
        ]
        tolerated = compare(baseline, jittered, self.pricing, self.thresholds)
        self.assertTrue(tolerated.passed)
        self.assertEqual(tolerated.baseline.latency_mad_ms, 10)
        self.assertEqual(tolerated.current.median_latency_ms, 140)

        regressed = [
            Run({"example-model": [1000, 100]}, 0, 0, duration, "ok")
            for duration in (100, 120, 140, 180, 260)
        ]
        rejected = compare(baseline, regressed, self.pricing, self.thresholds)
        self.assertFalse(rejected.passed)
        self.assertIn("p99 latency increased", rejected.regressions[0])

    def test_cli_returns_one_for_regression_and_writes_markdown(self):
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "report.md"
            code = main(
                [
                    "replay",
                    "--trace",
                    str(ROOT / "fixtures" / "regression.jsonl"),
                    "--baseline",
                    str(ROOT / "baseline.json"),
                    "--report",
                    str(report),
                ]
            )
            self.assertEqual(code, 1)
            self.assertIn("Agent & LLM CI regression gate: FAIL", report.read_text())

    def test_cli_returns_zero_for_healthy_trace(self):
        code = main(
            [
                "check",
                "--trace",
                str(ROOT / "fixtures" / "healthy.jsonl"),
                "--baseline",
                str(ROOT / "baseline.json"),
            ]
        )
        self.assertEqual(code, 0)

    def test_cli_returns_two_for_empty_and_malformed_trace_inputs(self):
        cases = (
            ("empty.jsonl", ""),
            ("broken.jsonl", '{"model":"example-model"}\nnot-json\n'),
            ("broken-otel.json", '{"resourceSpans":[]}'),
        )
        with tempfile.TemporaryDirectory() as folder:
            for name, content in cases:
                with self.subTest(name=name):
                    trace = Path(folder) / name
                    trace.write_text(content, encoding="utf-8")
                    stderr = io.StringIO()
                    with redirect_stderr(stderr):
                        code = main(
                            [
                                "check",
                                "--trace",
                                str(trace),
                                "--baseline",
                                str(ROOT / "baseline.json"),
                            ]
                        )
                    self.assertEqual(code, 2)
                    self.assertIn("agent-ci-gate:", stderr.getvalue())

    def test_cli_version_option(self):
        stdout = io.StringIO()
        with redirect_stdout(stdout), self.assertRaises(SystemExit) as result:
            main(["--version"])
        self.assertEqual(result.exception.code, 0)
        self.assertIn("agent-ci-gate 0.1.0", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
