from __future__ import annotations

import argparse
import json
from pathlib import Path

from .artifacts_store import ARCHITECTURES, RunRecord, verify_run


def _write_json_atomic(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def rebuild_index(store_root: Path) -> dict:
    store = Path(store_root)
    records: list[RunRecord] = []
    runs_path = store / "runs"
    if runs_path.is_dir():
        for path in sorted(runs_path.iterdir(), key=lambda item: item.name):
            if not path.is_dir() or path.name.startswith("."):
                continue
            try:
                records.append(verify_run(path))
            except (OSError, ValueError, KeyError, json.JSONDecodeError):
                continue
    index = {
        "schema_version": 1,
        "runs": [
            {
                "run_id": record.run_id,
                "path": f"runs/{record.run_id}",
                "window_samples": record.manifest["config"]["window_samples"],
                "window_ms": record.manifest["config"]["window_ms"],
                "selected_architecture": record.manifest["selected_architecture"],
                "dataset_sha256": record.manifest["dataset_sha256"],
                "source_sha256": record.manifest["source_sha256"],
            }
            for record in sorted(records, key=lambda item: item.run_id)
        ],
    }
    _write_json_atomic(store / "index.json", index)
    return index


def update_latest_alias(store_root: Path, record: RunRecord) -> Path:
    store = Path(store_root)
    verified = verify_run(record.path)
    window_ms = int(verified.manifest["config"]["window_ms"])
    alias_path = store / "aliases" / f"latest-w{window_ms:04d}ms.json"
    _write_json_atomic(alias_path, {
        "schema_version": 1,
        "run_id": verified.run_id,
        "run_path": f"runs/{verified.run_id}",
        "window_samples": verified.manifest["config"]["window_samples"],
        "window_ms": window_ms,
        "selected_architecture": verified.manifest["selected_architecture"],
    })
    return alias_path


def promote_model(store_root: Path, run_id: str, architecture: str) -> Path:
    if architecture not in ARCHITECTURES:
        raise ValueError(f"unknown architecture: {architecture}")
    store = Path(store_root)
    record = verify_run(store / "runs" / run_id)
    relative_model = record.manifest["models"][architecture]
    checksums = json.loads(
        (record.path / "checksums.json").read_text(encoding="utf-8")
    )
    promoted_path = store / "aliases" / "promoted.json"
    _write_json_atomic(promoted_path, {
        "schema_version": 1,
        "run_id": run_id,
        "architecture": architecture,
        "model_path": f"runs/{run_id}/{relative_model}",
        "sha256": checksums[relative_model],
    })
    return promoted_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage demo model runs")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("list", "rebuild"):
        child = subparsers.add_parser(command)
        child.add_argument("--store", type=Path, default=Path("demo_model/artifacts"))
    promote = subparsers.add_parser("promote")
    promote.add_argument("--store", type=Path, default=Path("demo_model/artifacts"))
    promote.add_argument("--run-id", required=True)
    promote.add_argument("--architecture", choices=ARCHITECTURES, required=True)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "promote":
        result = promote_model(args.store, args.run_id, args.architecture)
        print(result)
    else:
        print(json.dumps(rebuild_index(args.store), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
