"""Render retained benchmark evidence as Markdown. Pass one or more artifact paths."""

import argparse
import json
import os
from pathlib import Path
from statistics import median

from benchmarks.fixed_rate import _percentile_ms
from benchmarks.run_benchmark import load_artifact, validate_artifact

LABELS = {
    "pounce": "Pounce",
    "pounce-async": "Pounce async",
    "uvicorn": "Uvicorn",
    "uvicorn-native": "Uvicorn uvloop + httptools",
    "uvicorn-h11": "Uvicorn asyncio + h11",
    "granian": "Granian",
    "hypercorn": "Hypercorn",
}


def summarize(data: dict) -> list[dict]:
    """Recompute from samples, retaining failures across all trials and ranges."""
    validate_artifact(data)
    groups: dict[str, list[dict]] = {}
    for row in data["samples"]:
        if (row["workers"], row["workload"]) != (data["workers"], data["workload"]):
            raise ValueError("Expected a single worker count and workload per artifact")
        groups.setdefault(row["server"], []).append(row)
    targets = data["comparison_target"] or []
    expected = {"pounce", *([targets] if isinstance(targets, str) else targets)}
    if set(groups) != expected or len({len(rows) for rows in groups.values()}) != 1:
        raise ValueError("Missing server or unequal trial counts")
    results = []
    for server, rows in groups.items():
        entries = [r for r in data["raw_output"] if r["server"] == server]
        indices = sorted(r["sample_index"] for r in rows)
        if (
            len(rows) < 3
            or indices != list(range(1, len(rows) + 1))
            or indices != sorted(r["sample_index"] for r in entries)
        ):
            raise ValueError(f"Missing or duplicate trials or raw outputs for {server}")
        if any(not r["peak_rss_bytes"] for r in rows):
            raise ValueError(f"Missing process telemetry for {server}")
        raw = [json.loads(entry["stdout"]) for entry in entries]
        drops = sum(r.get("dropped", 0) for r in raw)
        errors = sum(row["errors"] for row in rows) - drops
        if data["load_tool"] == "pounce-fixed-rate":
            intended = data["duration_seconds"] * data["target_rps"]
            for r in raw:
                if r["completed"] + r["transport_errors"] + r["dropped"] != intended:
                    raise ValueError("Incomplete fixed-rate accounting")
            if errors != sum(
                r["status_errors"] + r["response_errors"] + r["transport_errors"] for r in raw
            ):
                raise ValueError("Errors disagree with fixed-rate driver")
            rates = [
                (r["completed"] - r["status_errors"] - r["response_errors"]) / r["elapsed_seconds"]
                for r in raw
            ]
        else:
            if data["load_tool"] != "oha":
                raise ValueError("Unsupported benchmark driver")
            failures = sum(
                sum(r["errorDistribution"].values())
                + sum(r["statusCodeDistribution"].values())
                - r["statusCodeDistribution"]["200"]
                for r in raw
            )
            if failures != errors:
                raise ValueError("Errors disagree with oha")
            rates = [r["statusCodeDistribution"]["200"] / r["summary"]["total"] for r in raw]
        p99 = [r["p99_latency_ms"] for r in rows]
        result = {
            "server": LABELS[server],
            "trials": len(rows),
            "rate": median(rates),
            "min_rate": min(rates),
            "max_rate": max(rates),
            "p50": median(r["p50_latency_ms"] for r in rows),
            "p99": median(p99),
            "low": min(p99),
            "high": max(p99),
            "p999": median(r["p999_latency_ms"] for r in rows),
            "rss": median(r["peak_rss_bytes"] for r in rows) / 2**20,
            "drops": drops,
            "errors": errors,
        }
        if data["load_tool"] == "oha":
            result["cpu"] = median(r["successes_per_cpu_second"] for r in rows)
        if data["workload"] == "mixed":
            if any(len(r["first_ns"]) != data["streams"] for r in raw):
                raise ValueError("Expected one first event per stream in each trial")
            if any(len(r["gaps_ns"]) != data["streams"] * 30 for r in raw):
                raise ValueError("Expected 30 gaps per stream in each trial")
            result["first_median"] = median(median(r["first_ns"]) for r in raw) / 1e6
            result["first"] = median(_percentile_ms(r["first_ns"], 0.99) for r in raw)
            result["gap"] = median(_percentile_ms(r["gaps_ns"], 0.99) for r in raw)
        results.append(result)
    return results


def render(paths: list[Path], *, links: bool = True) -> str:
    lines = [
        "# HTTP/1.1 benchmark results",
        "",
        "Medians describe the measured trials. Brackets give the full trial range. "
        "Latency is in milliseconds, throughput counts successful requests per second "
        "and RSS is the peak sum across server processes in MiB. Drops count unsent requests. "
        "Drops and other errors are totals over all trials. "
        "CPU efficiency counts successes per server CPU second."
        + (
            " See the [method and interpretation](README.md#benchmark-results) before comparing rows."
            if links
            else ""
        ),
        "",
    ]
    # List the sustained Linux comparisons before the local profiles.
    for path in sorted(paths, key=lambda p: (not p.name.startswith("python-"), p.name)):
        data = load_artifact(path)
        rows = summarize(data)
        if data["worker_mode"] == "thread (sync)":
            for row in rows:
                if row["server"] == "Pounce":
                    row["server"] = "Pounce sync"
        runtime = "3.14t" if data["python_gil_mode"] == "free-threaded" else "3.14"
        load = f"{data['target_rps']:,} req/s target" if data.get("target_rps") else "uncapped"
        extras = {
            "cpu": "Req/CPU s",
            "first_median": "First SSE median",
            "first": "First SSE p99",
            "gap": "SSE gap p99",
        }
        extra = [k for k in extras if k in rows[0]]
        workload = data["workload"]
        system = data["os"].split("-")[0]
        label = data["created_at"][:10]
        if links:
            label = f"[{label} artifact]({os.path.relpath(path, 'benchmarks')})"
        workers = "worker" if data["workers"] == 1 else "workers"
        if data["load_tool"] == "oha" and data["target_rps"]:
            window = f"{data['target_rps'] * data['duration_seconds']:,} requests"
        else:
            window = f"{data['duration_seconds']} s"
        notes = []
        if workload == "mixed":
            notes = [
                "First events precede page traffic. Rates, page latency and drops cover "
                "only page requests. First SSE p99 is the slowest of 32 starts per trial.",
                "",
            ]
        lines.extend(
            [
                f"## {system} · Python {runtime} · {workload}",
                "",
                label + f" · {data['workers']} {workers} · {data['connections']} HTTP connections"
                f" · {load} · {rows[0]['trials']} trials of {window}"
                + (f" · {data['streams']} additional streams" if workload == "mixed" else ""),
                "",
                *notes,
                "| Server | Req/s [range] | p50 | p99 [range] | p99.9 | RSS | Drops | Other errors |"
                + "".join(f" {extras[k]} |" for k in extra),
                "|---|" + "---:|" * (7 + len(extra)),
            ]
        )
        lines.extend(
            (
                "| {server} | {rate:,.0f} [{min_rate:,.0f} to {max_rate:,.0f}] | {p50:.3f} | "
                "{p99:.3f} [{low:.3f} to {high:.3f}] | {p999:.3f} | {rss:.1f} | {drops} | {errors} |"
            ).format(**row)
            + "".join(f" {row[k]:,.0f} |" if k == "cpu" else f" {row[k]:.3f} |" for k in extra)
            for row in rows
        )
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--no-links", action="store_true")
    args = parser.parse_args()
    print(render(args.paths, links=not args.no_links), end="")
