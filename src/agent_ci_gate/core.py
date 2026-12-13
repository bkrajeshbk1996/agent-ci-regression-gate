from __future__ import annotations

import json
import math
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


DEFAULT_THRESHOLDS = {
    "cost_increase_pct": 20.0,
    "p99_latency_increase_pct": 30.0,
    "p99_latency_mad_multiplier": 1.0,
    "max_added_tool_retries": 0,
    "max_added_failed_runs": 0,
}
MAD_TO_STDDEV = 1.4826
FAILED_STATUSES = {
    "error",
    "failed",
    "failure",
    "timeout",
    "timed_out",
    "cancelled",
    "canceled",
}


@dataclass
class Run:
    model_usage: dict[str, list[int]]
    tool_calls: int
    tool_retries: int
    duration_ms: float
    status: str


@dataclass
class Metrics:
    run_count: int
    input_tokens: int
    output_tokens: int
    cost: float
    median_latency_ms: float
    latency_mad_ms: float
    p99_latency_ms: float
    tool_calls: int
    tool_retries: int
    failed_runs: int


@dataclass
class Comparison:
    baseline: Metrics
    current: Metrics
    thresholds: dict[str, float]
    regressions: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.regressions


def _number(value: Any, label: str, *, integer: bool = False) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    if (isinstance(value, float) and not math.isfinite(value)) or value < 0:
        raise ValueError(f"{label} must be finite and non-negative")
    if integer and not isinstance(value, int):
        raise ValueError(f"{label} must be an integer")
    return value


def _as_int(value: Any, label: str) -> int:
    number = _number(value, label, integer=True)
    return int(number)


def _otel_int(value: Any, label: str) -> int:
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return _as_int(value, label)


def _tool_counts(record: dict[str, Any]) -> tuple[int, int]:
    calls = record.get("tool_calls", 0)
    retries = _as_int(record.get("tool_retries", 0), "tool_retries")
    if isinstance(calls, bool):
        raise ValueError("tool_calls must be a count or a list")
    if isinstance(calls, int):
        call_count = _as_int(calls, "tool_calls")
    elif isinstance(calls, list):
        call_count = len(calls)
        for index, call in enumerate(calls):
            if not isinstance(call, dict):
                raise ValueError(f"tool_calls[{index}] must be an object")
            attempt = call.get("attempt", 1)
            retry = call.get("retry", call.get("is_retry", False))
            if not isinstance(retry, bool):
                raise ValueError(f"tool_calls[{index}].retry must be a boolean")
            if _as_int(attempt, f"tool_calls[{index}].attempt") > 1 or retry:
                retries += 1
    else:
        raise ValueError("tool_calls must be a count or a list")
    if retries > call_count:
        raise ValueError("tool_retries cannot exceed tool_calls")
    return call_count, retries


def _flat_run(record: dict[str, Any], location: str) -> Run:
    model = record.get("model")
    if not isinstance(model, str) or not model.strip():
        raise ValueError(f"{location}: model must be a non-empty string")
    input_tokens = _as_int(record.get("input_tokens"), f"{location}: input_tokens")
    output_tokens = _as_int(record.get("output_tokens"), f"{location}: output_tokens")
    duration = _number(record.get("duration_ms"), f"{location}: duration_ms")
    status = record.get("status", "ok")
    if not isinstance(status, str) or not status.strip():
        raise ValueError(f"{location}: status must be a non-empty string")
    tool_calls, tool_retries = _tool_counts(record)
    return Run(
        model_usage={model.strip(): [input_tokens, output_tokens]},
        tool_calls=tool_calls,
        tool_retries=tool_retries,
        duration_ms=float(duration),
        status=status.strip().lower(),
    )


def _otel_value(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if key in value:
            return value[key]
    return value


def _attributes(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return {key: _otel_value(item) for key, item in value.items()}
    if isinstance(value, list):
        result = {}
        for item in value:
            if isinstance(item, dict) and isinstance(item.get("key"), str):
                result[item["key"]] = _otel_value(item.get("value"))
        return result
    return {}


def _attr(attrs: dict[str, Any], *names: str) -> Any:
    for name in names:
        if name in attrs:
            return attrs[name]
    return None


def _span_failed(span: dict[str, Any], attrs: dict[str, Any]) -> bool:
    status = span.get("status")
    code = status.get("code") if isinstance(status, dict) else status
    if str(code).upper() in ("2", "ERROR", "FAILED", "STATUS_CODE_ERROR"):
        return True
    value = _attr(attrs, "status", "error", "otel.status_code")
    return str(value).strip().lower() in FAILED_STATUSES | {"true", "2"}


def _otel_run(spans: list[tuple[dict[str, Any], dict[str, Any]]], trace_id: str) -> Run:
    usage: dict[str, list[int]] = {}
    tool_calls = 0
    tool_retries = 0
    starts: list[int] = []
    ends: list[int] = []
    durations: list[float] = []
    failed = False
    for span, resource_attrs in spans:
        attrs = dict(resource_attrs)
        attrs.update(_attributes(span.get("attributes")))
        model = _attr(
            attrs,
            "gen_ai.response.model",
            "gen_ai.request.model",
            "model",
        )
        input_value = _attr(
            attrs, "gen_ai.usage.input_tokens", "input_tokens"
        )
        output_value = _attr(
            attrs, "gen_ai.usage.output_tokens", "output_tokens"
        )
        if input_value is not None or output_value is not None:
            model_name = model.strip() if isinstance(model, str) and model.strip() else "unknown"
            bucket = usage.setdefault(model_name, [0, 0])
            if input_value is not None:
                bucket[0] += _otel_int(input_value, f"trace {trace_id}: input tokens")
            if output_value is not None:
                bucket[1] += _otel_int(output_value, f"trace {trace_id}: output tokens")

        tool_name = _attr(attrs, "gen_ai.tool.name", "tool.name")
        tool_id = _attr(attrs, "gen_ai.tool.call.id", "tool.call.id")
        if tool_name is not None or tool_id is not None:
            tool_calls += 1
            attempt = _attr(attrs, "gen_ai.tool.call.attempt", "tool.attempt", "attempt")
            retry = _attr(attrs, "gen_ai.tool.call.retry", "tool.retry", "retry", "is_retry")
            if (
                attempt is not None and _otel_int(attempt, "tool attempt") > 1
            ) or retry is True:
                tool_retries += 1

        duration_attr = _attr(attrs, "duration_ms")
        if duration_attr is not None:
            durations.append(float(_number(duration_attr, "duration_ms")))
        for source, target in (("startTimeUnixNano", starts), ("endTimeUnixNano", ends)):
            raw = span.get(source)
            if raw is not None:
                target.append(_otel_int(raw, f"trace {trace_id}: {source}"))
        failed = failed or _span_failed(span, attrs)

    if starts and ends:
        duration_ms = max(0.0, (max(ends) - min(starts)) / 1_000_000)
    elif durations:
        duration_ms = max(durations)
    else:
        raise ValueError(f"trace {trace_id}: spans need start/end timestamps or duration_ms")
    if not usage:
        usage["unknown"] = [0, 0]
    if tool_retries > tool_calls:
        raise ValueError(f"trace {trace_id}: retries cannot exceed tool calls")
    return Run(
        model_usage=usage,
        tool_calls=tool_calls,
        tool_retries=tool_retries,
        duration_ms=duration_ms,
        status="error" if failed else "ok",
    )


def _otel_runs(payload: dict[str, Any]) -> list[Run]:
    resource_spans = payload.get("resourceSpans")
    if not isinstance(resource_spans, list):
        raise ValueError("OpenTelemetry export must contain a resourceSpans array")
    grouped: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
    index = 0
    for resource_span in resource_spans:
        if not isinstance(resource_span, dict):
            raise ValueError("resourceSpans entries must be objects")
        raw_resource = resource_span.get("resource")
        resource = _attributes(
            raw_resource.get("attributes") if isinstance(raw_resource, dict) else None
        )
        scope_spans = resource_span.get("scopeSpans", resource_span.get("instrumentationLibrarySpans", []))
        if not isinstance(scope_spans, list):
            raise ValueError("scopeSpans must be an array")
        for scope_span in scope_spans:
            if not isinstance(scope_span, dict) or not isinstance(scope_span.get("spans", []), list):
                raise ValueError("scopeSpans entries must contain a spans array")
            for span in scope_span.get("spans", []):
                if not isinstance(span, dict):
                    raise ValueError("OpenTelemetry spans must be objects")
                index += 1
                trace_id = str(span.get("traceId") or f"span-{index}")
                grouped.setdefault(trace_id, []).append((span, resource))
    if not grouped:
        raise ValueError("OpenTelemetry export contains no spans")
    return [_otel_run(spans, trace_id) for trace_id, spans in grouped.items()]


def parse_trace(path: Path) -> list[Run]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"cannot read trace {path}: {exc}") from exc
    if not text.strip():
        raise ValueError(f"trace {path} is empty")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        payload = None

    if isinstance(payload, dict) and "resourceSpans" in payload:
        return _otel_runs(payload)
    if isinstance(payload, list):
        records = payload
    elif isinstance(payload, dict):
        records = [payload]
    else:
        records = []
    if records:
        runs = []
        for index, record in enumerate(records, start=1):
            if not isinstance(record, dict):
                raise ValueError(f"record {index} must be a JSON object")
            runs.append(_flat_run(record, f"record {index}"))
        return runs

    records = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_number}: invalid JSON: {exc.msg}") from exc
        if not isinstance(record, dict):
            raise ValueError(f"{path}:{line_number}: each JSONL record must be an object")
        records.append((record, line_number))
    if not records:
        raise ValueError(f"trace {path} contains no records")
    return [
        _flat_run(record, f"{path}:{line_number}")
        for record, line_number in records
    ]


def _validate_thresholds(thresholds: Any) -> dict[str, float]:
    if not isinstance(thresholds, dict):
        raise ValueError("thresholds must be a JSON object")
    validated: dict[str, float] = {}
    for key, default in DEFAULT_THRESHOLDS.items():
        value = thresholds.get(key, default)
        validated[key] = float(_number(value, f"threshold {key}"))
    return validated


def load_baseline(path: Path) -> tuple[list[Run], dict[str, Any], dict[str, float]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"cannot read baseline {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid baseline JSON: {exc.msg}") from exc
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ValueError("baseline must be an object with schema_version: 1")
    records = data.get("runs")
    if not isinstance(records, list) or not records:
        raise ValueError("baseline must contain a non-empty runs array")
    runs = []
    for index, record in enumerate(records, start=1):
        if not isinstance(record, dict):
            raise ValueError(f"baseline run {index} must be an object")
        runs.append(_flat_run(record, f"baseline run {index}"))
    pricing = data.get("pricing_per_1m_tokens", {"default": {"input": 0, "output": 0}})
    if not isinstance(pricing, dict) or not pricing:
        raise ValueError("pricing_per_1m_tokens must be a non-empty object")
    for model, rates in pricing.items():
        if not isinstance(rates, dict):
            raise ValueError(f"pricing for {model} must be an object")
        for direction in ("input", "output"):
            if direction not in rates:
                raise ValueError(f"pricing for {model} needs an {direction} rate")
            _number(rates[direction], f"pricing {model}.{direction}")
    return runs, pricing, _validate_thresholds(data.get("thresholds", {}))


def summarize(runs: list[Run], pricing: dict[str, Any]) -> Metrics:
    if not runs:
        raise ValueError("cannot summarize an empty run set")
    input_tokens = sum(tokens[0] for run in runs for tokens in run.model_usage.values())
    output_tokens = sum(tokens[1] for run in runs for tokens in run.model_usage.values())
    cost = 0.0
    for run in runs:
        for model, tokens in run.model_usage.items():
            rates = pricing.get(model, pricing.get("default"))
            if rates is None:
                raise ValueError(
                    f"no token pricing configured for model {model!r}; add it or a default rate"
                )
            cost += (
                tokens[0] * float(rates["input"])
                + tokens[1] * float(rates["output"])
            ) / 1_000_000
    durations = sorted(run.duration_ms for run in runs)
    median_latency = statistics.median(durations)
    latency_mad = statistics.median(
        abs(duration - median_latency) for duration in durations
    )
    p99_index = max(0, math.ceil(0.99 * len(durations)) - 1)
    return Metrics(
        run_count=len(runs),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost=cost,
        median_latency_ms=median_latency,
        latency_mad_ms=latency_mad,
        p99_latency_ms=durations[p99_index],
        tool_calls=sum(run.tool_calls for run in runs),
        tool_retries=sum(run.tool_retries for run in runs),
        failed_runs=sum(run.status in FAILED_STATUSES for run in runs),
    )


def compare(
    baseline_runs: list[Run],
    current_runs: list[Run],
    pricing: dict[str, Any],
    thresholds: dict[str, float],
) -> Comparison:
    baseline = summarize(baseline_runs, pricing)
    current = summarize(current_runs, pricing)
    regressions = []
    for label, old, new, limit_pct in (
        ("cost", baseline.cost, current.cost, thresholds["cost_increase_pct"]),
    ):
        limit = old * (1 + limit_pct / 100)
        if new > limit:
            if old == 0:
                regressions.append(f"{label} increased from 0 to {new:.3f}")
            else:
                change_pct = ((new - old) / old) * 100
                regressions.append(
                    f"{label} increased by {change_pct:.1f}% (limit: {limit_pct:.1f}%)"
                )
    p99_limit_pct = thresholds["p99_latency_increase_pct"]
    mad_tolerance_ms = (
        MAD_TO_STDDEV
        * baseline.latency_mad_ms
        * thresholds["p99_latency_mad_multiplier"]
    )
    p99_limit = (
        baseline.p99_latency_ms * (1 + p99_limit_pct / 100) + mad_tolerance_ms
    )
    if current.p99_latency_ms > p99_limit:
        if baseline.p99_latency_ms == 0:
            regressions.append(
                f"p99 latency increased from 0 to {current.p99_latency_ms:.3f}"
            )
        else:
            change_pct = (
                (current.p99_latency_ms - baseline.p99_latency_ms)
                / baseline.p99_latency_ms
            ) * 100
            regressions.append(
                f"p99 latency increased by {change_pct:.1f}% "
                f"(limit: {p99_limit_pct:.1f}% + {mad_tolerance_ms:.1f} ms MAD tolerance)"
            )
    added_retries = current.tool_retries - baseline.tool_retries
    if added_retries > thresholds["max_added_tool_retries"]:
        regressions.append(
            f"tool retries increased by {added_retries} "
            f"(allowed: {thresholds['max_added_tool_retries']:.0f})"
        )
    added_failures = current.failed_runs - baseline.failed_runs
    if added_failures > thresholds["max_added_failed_runs"]:
        regressions.append(
            f"failed runs increased by {added_failures} "
            f"(allowed: {thresholds['max_added_failed_runs']:.0f})"
        )
    return Comparison(baseline, current, thresholds, regressions)


def markdown_report(comparison: Comparison) -> str:
    baseline = comparison.baseline
    current = comparison.current
    change = lambda old, new: "n/a" if old == 0 else f"{(new - old) / old:+.1%}"
    rows = [
        ("Runs", baseline.run_count, current.run_count, "n/a"),
        ("Token cost", f"${baseline.cost:.6f}", f"${current.cost:.6f}", change(baseline.cost, current.cost)),
        ("Median latency", f"{baseline.median_latency_ms:.1f} ms", f"{current.median_latency_ms:.1f} ms", change(baseline.median_latency_ms, current.median_latency_ms)),
        ("Latency MAD", f"{baseline.latency_mad_ms:.1f} ms", f"{current.latency_mad_ms:.1f} ms", change(baseline.latency_mad_ms, current.latency_mad_ms)),
        ("p99 latency", f"{baseline.p99_latency_ms:.1f} ms", f"{current.p99_latency_ms:.1f} ms", change(baseline.p99_latency_ms, current.p99_latency_ms)),
        ("Input tokens", baseline.input_tokens, current.input_tokens, change(baseline.input_tokens, current.input_tokens)),
        ("Output tokens", baseline.output_tokens, current.output_tokens, change(baseline.output_tokens, current.output_tokens)),
        ("Tool calls", baseline.tool_calls, current.tool_calls, change(baseline.tool_calls, current.tool_calls)),
        ("Tool retries", baseline.tool_retries, current.tool_retries, change(baseline.tool_retries, current.tool_retries)),
        ("Failed runs", baseline.failed_runs, current.failed_runs, change(baseline.failed_runs, current.failed_runs)),
    ]
    result = "PASS" if comparison.passed else "FAIL"
    lines = [
        f"## Agent & LLM CI regression gate: {result}",
        "",
        "| Metric | Baseline | PR run | Change |",
        "|---|---:|---:|---:|",
    ]
    lines.extend(f"| {name} | {old} | {new} | {delta} |" for name, old, new, delta in rows)
    if comparison.regressions:
        lines.extend(["", "### Regressions"])
        lines.extend(f"- {reason}" for reason in comparison.regressions)
    return "\n".join(lines) + "\n"
