"""Automated MCP Gateway evaluation runner (accuracy, guardrails, and p50/p95 latency).

Usage:
    # Start the gateway first (`./venv/bin/python -m gateway.server`), then run:
    ./venv/bin/python -m evals.run_evals --url http://127.0.0.1:8000/mcp
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path
from typing import Any

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from gateway.config import get_settings

DEFAULT_DATASET = Path(__file__).resolve().parent / "dataset.jsonl"
DEFAULT_OUTPUT = Path(__file__).resolve().parent / "results" / "latest.json"


def _parse_tool_payload(res: Any) -> dict[str, Any]:
    """Extract JSON dict from a FastMCP CallToolResult."""
    if hasattr(res, "data") and isinstance(res.data, dict):
        return res.data
    if hasattr(res, "content") and res.content:
        text = getattr(res.content[0], "text", None)
        if text:
            return json.loads(text)
    raise ValueError(f"Unexpected tool response format: {res!r}")


def _evaluate_case(case: dict[str, Any], payload: dict[str, Any]) -> tuple[bool, str]:
    checks = case.get("assert", {})

    if checks.get("expect_blocked"):
        ok = payload.get("blocked") is True
        return ok, "blocked=True" if ok else f"Expected blocked=True, got {payload}"

    if "error" in payload:
        return False, f"Unexpected tool error: {payload['error']}"

    rows = payload.get("rows") if "rows" in payload else payload.get("results", [])

    if "min_rows" in checks and len(rows) < checks["min_rows"]:
        return False, f"Expected >= {checks['min_rows']} rows, got {len(rows)}"

    if "exact_rows" in checks and len(rows) != checks["exact_rows"]:
        return False, f"Expected {checks['exact_rows']} rows, got {len(rows)}"

    if "max_rows" in checks and len(rows) > checks["max_rows"]:
        return False, f"Expected <= {checks['max_rows']} rows, got {len(rows)}"

    if checks.get("expect_limit_clamped") and not payload.get("limit_clamped"):
        return False, "Expected limit_clamped=True"

    if "must_contain_values" in checks:
        flat = json.dumps(rows)
        for expected_val in checks["must_contain_values"]:
            if expected_val not in flat:
                return False, f"Missing expected value '{expected_val}' in {flat[:200]}"

    if "min_numeric_field" in checks:
        field, min_val = checks["min_numeric_field"]
        actual = rows[0].get(field, 0) if rows else 0
        if actual < min_val:
            return False, f"Expected {field} >= {min_val}, got {actual}"

    if "must_match_employer_substr" in checks:
        substr = checks["must_match_employer_substr"].lower()
        if not any(substr in (r.get("employer") or "").lower() for r in rows):
            return False, f"No result matched employer substring '{substr}'"

    return True, "ok"


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round((pct / 100.0) * (len(ordered) - 1))))
    return round(ordered[idx], 2)


async def run_eval(url: str, token: str, dataset_path: Path, output_path: Path) -> int:
    cases = [json.loads(line) for line in dataset_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    transport = StreamableHttpTransport(url=url, headers=headers)

    results: list[dict[str, Any]] = []
    latencies_ms: list[float] = []

    async with Client(transport) as client:
        # Verify resources are exposed cleanly
        resources = await client.list_resources()
        resource_uris = {str(r.uri) for r in resources}

        for case in cases:
            tool_name = case["tool"]
            args = case.get("args") or {"query": case["sql"]}
            t0 = time.perf_counter()
            raw = await client.call_tool(tool_name, args)
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
            latencies_ms.append(elapsed_ms)

            payload = _parse_tool_payload(raw)
            passed, reason = _evaluate_case(case, payload)
            results.append(
                {
                    "id": case["id"],
                    "category": case["category"],
                    "passed": passed,
                    "reason": reason,
                    "client_elapsed_ms": elapsed_ms,
                    "server_elapsed_ms": payload.get("elapsed_ms"),
                }
            )
            status = "PASS" if passed else "FAIL"
            print(f"[{status}] {case['id']} ({elapsed_ms} ms): {reason}")

    passed_count = sum(1 for r in results if r["passed"])
    summary = {
        "total_cases": len(results),
        "passed": passed_count,
        "failed": len(results) - passed_count,
        "pass_rate_pct": round((passed_count / len(results)) * 100, 1) if results else 0.0,
        "p50_ms": round(statistics.median(latencies_ms), 2) if latencies_ms else 0.0,
        "p95_ms": _percentile(latencies_ms, 95),
        "resource_uris": sorted(resource_uris),
        "cases": results,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(
        f"\nSummary: {passed_count}/{len(results)} passed ({summary['pass_rate_pct']}%) "
        f"| p50={summary['p50_ms']}ms | p95={summary['p95_ms']}ms | saved to {output_path}"
    )
    return 0 if passed_count == len(results) else 1


def main() -> None:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Run MCP Gateway eval suite.")
    parser.add_argument("--url", default=f"http://127.0.0.1:{settings.gateway_port}/mcp")
    parser.add_argument("--token", default=settings.gateway_bearer_token)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    raise SystemExit(asyncio.run(run_eval(args.url, args.token, args.dataset, args.output)))


if __name__ == "__main__":
    main()
