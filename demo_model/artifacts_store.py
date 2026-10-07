from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import shutil
import subprocess
from typing import Sequence

from .architectures import load_parameters


ARCHITECTURES = ("logistic", "mlp", "cnn")
REPORT_NAMES = (
    "metrics.json",
    "labels.csv",
    "exclusions.csv",
    "oof_predictions.csv",
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_write(path: Path, value) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


@dataclass(frozen=True)
class ExperimentConfig:
    window_samples: int
    epochs: int
    seed: int

    @property
    def window_ms(self) -> int:
        return self.window_samples * 4

    def to_json(self) -> dict[str, int]:
        return {
            "window_samples": self.window_samples,
            "window_ms": self.window_ms,
            "epochs": self.epochs,
            "seed": self.seed,
        }


@dataclass(frozen=True)
class FileFingerprint:
    path: str
    sha256: str
    bytes: int

    def to_json(self) -> dict[str, str | int]:
        return {
            "path": self.path,
            "sha256": self.sha256,
            "bytes": self.bytes,
        }


@dataclass(frozen=True)
class DatasetFingerprint:
    session_ids: tuple[str, ...]
    files: tuple[FileFingerprint, ...]
    sha256: str


def fingerprint_sessions(session_paths: Sequence[Path]) -> DatasetFingerprint:
    files: list[FileFingerprint] = []
    sessions = tuple(sorted((Path(path) for path in session_paths), key=lambda p: p.name))
    for session in sessions:
        candidates = (
            session / "exg" / "samples.csv",
            session / "plugins" / "mediapipe_body_state" / "predictions.csv",
        )
        for path in candidates:
            if path.is_file():
                files.append(FileFingerprint(
                    path=f"{session.name}/{path.relative_to(session).as_posix()}",
                    sha256=_sha256_file(path),
                    bytes=path.stat().st_size,
                ))
    files.sort(key=lambda item: item.path)
    aggregate = hashlib.sha256()
    for item in files:
        aggregate.update(item.path.encode("utf-8"))
        aggregate.update(b"\0")
        aggregate.update(item.sha256.encode("ascii"))
        aggregate.update(b"\n")
    return DatasetFingerprint(
        session_ids=tuple(session.name for session in sessions),
        files=tuple(files),
        sha256=aggregate.hexdigest(),
    )


@dataclass(frozen=True)
class RunPaths:
    root: Path

    @property
    def models(self) -> Path:
        return self.root / "models"

    def model(self, architecture: str) -> Path:
        return self.models / architecture / "model.npz"

    def parameters(self, architecture: str) -> Path:
        return self.models / architecture / "parameters.json"

    @property
    def metrics(self) -> Path:
        return self.root / "metrics.json"

    @property
    def labels(self) -> Path:
        return self.root / "labels.csv"

    @property
    def exclusions(self) -> Path:
        return self.root / "exclusions.csv"

    @property
    def oof_predictions(self) -> Path:
        return self.root / "oof_predictions.csv"


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    path: Path
    manifest: dict


def _source_sha256() -> str:
    digest = hashlib.sha256()
    source_root = Path(__file__).parent
    paths = list(source_root.glob("*.py"))
    paths.extend(source_root.glob("architectures/**/*.py"))
    paths.extend(source_root.glob("architectures/**/parameters.json"))
    for path in sorted(paths):
        digest.update(path.relative_to(source_root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\n")
    return digest.hexdigest()


def _git_state() -> dict[str, str | bool]:
    project = Path(__file__).resolve().parent.parent
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=project,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    dirty = bool(subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=project,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip())
    return {"commit": commit, "dirty": dirty}


def _environment() -> dict[str, str]:
    names = ("numpy", "scipy", "torch")
    versions: dict[str, str] = {"python": platform.python_version()}
    for name in names:
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = "not-installed"
    return versions


class RunWriter:
    def __init__(
        self,
        store_root: Path,
        run_id: str,
        config: ExperimentConfig,
        dataset: DatasetFingerprint,
    ) -> None:
        self.store_root = store_root
        self.run_id = run_id
        self.config = config
        self.dataset = dataset
        self.source_sha256 = _source_sha256()
        self.git = _git_state()
        self.environment = _environment()
        self.paths = RunPaths(store_root / "runs" / ".staging" / run_id)
        for architecture in ARCHITECTURES:
            self.paths.model(architecture).parent.mkdir(parents=True)
            parameters = load_parameters(architecture)
            parameters["experiment"] = config.to_json() | {"run_id": run_id}
            _json_write(self.paths.parameters(architecture), parameters)
        (store_root / "runs").mkdir(parents=True, exist_ok=True)

    def finalize(self, selected_architecture: str) -> RunRecord:
        artifact_paths = [
            *(self.paths.model(architecture) for architecture in ARCHITECTURES),
            *(self.paths.parameters(architecture) for architecture in ARCHITECTURES),
            self.paths.metrics,
            self.paths.labels,
            self.paths.exclusions,
            self.paths.oof_predictions,
        ]
        missing = [path.name for path in artifact_paths if not path.is_file()]
        if missing:
            raise ValueError(f"run is missing artifacts: {', '.join(missing)}")
        checksums = {
            path.relative_to(self.paths.root).as_posix(): _sha256_file(path)
            for path in artifact_paths
        }
        _json_write(self.paths.root / "checksums.json", checksums)
        manifest = {
            "schema_version": 1,
            "status": "complete",
            "run_id": self.run_id,
            "created_at_utc": self.run_id.split("-w", 1)[0],
            "config": self.config.to_json(),
            "session_ids": list(self.dataset.session_ids),
            "dataset_files": [item.to_json() for item in self.dataset.files],
            "dataset_sha256": self.dataset.sha256,
            "source_sha256": self.source_sha256,
            "git": self.git,
            "environment": self.environment,
            "selected_architecture": selected_architecture,
            "models": {
                architecture: self.paths.model(architecture).relative_to(self.paths.root).as_posix()
                for architecture in ARCHITECTURES
            },
            "parameters": {
                architecture: self.paths.parameters(architecture).relative_to(self.paths.root).as_posix()
                for architecture in ARCHITECTURES
            },
            "reports": {name: name for name in REPORT_NAMES},
        }
        _json_write(self.paths.root / "manifest.json", manifest)
        final_path = self.store_root / "runs" / self.run_id
        self.paths.root.replace(final_path)
        return RunRecord(self.run_id, final_path, manifest)

    def abort(self) -> None:
        if self.paths.root.is_dir():
            shutil.rmtree(self.paths.root)


def begin_run(
    store_root: Path,
    config: ExperimentConfig,
    dataset: DatasetFingerprint,
) -> RunWriter:
    root = Path(store_root)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    run_id = (
        f"{timestamp}-w{config.window_ms:04d}ms-e{config.epochs:04d}"
        f"-s{config.seed}-{dataset.sha256[:8]}"
    )
    return RunWriter(root, run_id, config, dataset)


def verify_run(run_path: Path) -> RunRecord:
    path = Path(run_path)
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    try:
        config = manifest["config"]
        models = manifest["models"]
        parameters = manifest.get("parameters", {})
        reports = manifest["reports"]
        valid = (
            manifest["schema_version"] == 1
            and manifest["status"] == "complete"
            and manifest["run_id"] == path.name
            and set(config) == {"window_samples", "window_ms", "epochs", "seed"}
            and set(models) == set(ARCHITECTURES)
            and (not parameters or set(parameters) == set(ARCHITECTURES))
            and set(reports) == set(REPORT_NAMES)
            and manifest["selected_architecture"] in ARCHITECTURES
            and isinstance(manifest["dataset_sha256"], str)
            and isinstance(manifest["source_sha256"], str)
            and all(isinstance(value, str) for value in models.values())
            and all(isinstance(value, str) for value in parameters.values())
            and all(isinstance(value, str) for value in reports.values())
        )
    except (KeyError, TypeError):
        valid = False
    if not valid:
        raise ValueError("invalid manifest")
    checksums = json.loads((path / "checksums.json").read_text(encoding="utf-8"))
    required_paths = set(models.values()) | set(parameters.values()) | set(reports.values())
    if not isinstance(checksums, dict) or set(checksums) != required_paths:
        raise ValueError("invalid checksum inventory")
    for relative_path, expected in checksums.items():
        artifact_path = path / relative_path
        try:
            actual = _sha256_file(artifact_path)
        except OSError as error:
            raise ValueError(f"missing artifact: {relative_path}") from error
        if actual != expected:
            raise ValueError(f"checksum mismatch: {relative_path}")
    return RunRecord(str(manifest["run_id"]), path, manifest)
