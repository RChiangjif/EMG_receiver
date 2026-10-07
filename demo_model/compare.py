from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Sequence

from .artifacts_store import ARCHITECTURES, verify_run
from .preprocessing import window_samples_for_seconds


def _write_json_atomic(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def compare_runs(store_root: Path, run_ids: Sequence[str]) -> dict:
    store = Path(store_root)
    records = [verify_run(store / "runs" / run_id) for run_id in run_ids]
    dataset_hashes = {record.manifest["dataset_sha256"] for record in records}
    if len(dataset_hashes) != 1:
        raise ValueError("dataset fingerprints differ")
    records.sort(key=lambda item: (
        int(item.manifest["config"]["window_samples"]),
        item.run_id,
    ))
    rows: list[dict] = []
    for record in records:
        metrics = json.loads(
            (record.path / "metrics.json").read_text(encoding="utf-8")
        )["architectures"]
        checksums = json.loads(
            (record.path / "checksums.json").read_text(encoding="utf-8")
        )
        window_samples = int(record.manifest["config"]["window_samples"])
        for architecture in ARCHITECTURES:
            model_relative = record.manifest["models"][architecture]
            values = metrics[architecture]
            rows.append({
                "run_id": record.run_id,
                "window_samples": window_samples,
                "window_seconds": window_samples / 250.0,
                "architecture": architecture,
                "event_precision": values["event_precision"],
                "event_recall": values["event_recall"],
                "event_f1": values["event_f1"],
                "walking_false_triggers_per_minute": values[
                    "walking_false_triggers_per_minute"
                ],
                "threshold": values["threshold"],
                "parameter_count": values["parameter_count"],
                "npz_bytes": values["npz_bytes"],
                "p50_ms": values["p50_ms"],
                "p95_ms": values["p95_ms"],
                "model_path": f"runs/{record.run_id}/{model_relative}",
                "sha256": checksums[model_relative],
            })
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    windows = "-vs-".join(
        f"w{int(record.manifest['config']['window_ms']):04d}ms"
        for record in records
    )
    dataset_sha256 = next(iter(dataset_hashes))
    comparison_id = f"{timestamp}-{windows}-{dataset_sha256[:8]}"
    report = {
        "schema_version": 1,
        "comparison_id": comparison_id,
        "dataset_sha256": dataset_sha256,
        "runs": [
            {
                "run_id": record.run_id,
                "manifest": record.manifest,
            }
            for record in records
        ],
        "rows": rows,
    }
    _write_json_atomic(store / "comparisons" / f"{comparison_id}.json", report)
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Compare demo model runs")
    parser.add_argument("--store", type=Path, default=Path("demo_model/artifacts"))
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--run-id", action="append", dest="run_ids")
    selection.add_argument("--latest-windows", nargs="+", type=float)
    return parser


def _latest_run_ids(store: Path, window_seconds) -> tuple[str, ...]:
    values = []
    for seconds in window_seconds:
        window_ms = window_samples_for_seconds(seconds) * 4
        alias = json.loads(
            (store / "aliases" / f"latest-w{window_ms:04d}ms.json").read_text(
                encoding="utf-8"
            )
        )
        values.append(str(alias["run_id"]))
    return tuple(values)


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    run_ids = (
        tuple(args.run_ids)
        if args.run_ids
        else _latest_run_ids(args.store, args.latest_windows)
    )
    print(json.dumps(compare_runs(args.store, run_ids), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
