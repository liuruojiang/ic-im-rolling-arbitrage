"""Collect dated IC/IM fear evidence on the trading morning after a signal."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import uuid
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import ic_im_fear_grid_v1 as fear
import poe_ic_im_mainline_v1_4_bot as strategy

BEIJING = ZoneInfo("Asia/Shanghai")
OUTPUT = Path(__file__).resolve().parent / "outputs" / "icim_preopen_fear"
REPOSITORY = "liuruojiang/codex-daily-automation-probe"
WORKFLOW = "ic-im-v1-4-daily-digest.yml"
ACTOR = "liuruojiang"
GH = Path("E:/Codex/Runtime/GitHubCLI2106/bin/gh.exe")
GIT = Path("E:/Codex/Runtime/Git256/cmd/git.exe")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def collect(*, now, fetch=fear.fetch_score):
    start = now().astimezone(BEIJING)
    receipt = {"started_at": start.isoformat(), "execution_day": start.date().isoformat()}
    try:
        strategy._require_official_exchange_calendar(start.date(), "盘前恐慌取数")
        if not strategy._is_exchange_trading_day(start.date()):
            return dict(receipt, status="non_trading_day")
        if not time(9) <= start.time() < time(9, 30):
            return dict(receipt, status="outside_preopen_window")
        signal_day = fear.previous_exchange_session(start.date())
        receipt["signal_date"] = signal_day.isoformat()
        if signal_day >= fear.VALUATION_ONLY_FROM:
            return dict(receipt, status="valuation_only_no_observation")
        observation = fetch(signal_day, "close")
        receipt["observation"] = observation
        finished = now().astimezone(BEIJING)
        receipt["finished_at"] = finished.isoformat()
        # The formal validator binds cross-day observations to their creation
        # time. This timestamp describes evidence generation, never a prior close.
        fear.validate_source_evidence(
            {**observation, "market_date": signal_day.isoformat(), "close_confirmed": True,
             "signal_generated_at": finished.isoformat(), "signal_generation_timing": "retrospective_replay"},
            validation_clock=finished,
        )
        if (finished.date() != start.date() or finished.time() >= time(9, 30)
                or not start.replace(microsecond=0) <= datetime.fromisoformat(observation["fear_fetch_started_at"])
                <= datetime.fromisoformat(observation["fear_retrieved_at"]) <= finished):
            return dict(receipt, status="missed_cutoff")
        if (observation.get("fear_greed_index") is None or observation.get("fear_fallback_applied") is not False
                or observation.get("fear_data_date") != signal_day.isoformat()
                or observation.get("fear_strategy_metric") != "legacy_six_component_sentiment"):
            return dict(receipt, status="pending")
        return dict(receipt, status="available")
    except Exception as exc:
        return dict(receipt, status="unavailable", error=f"{type(exc).__name__}: {exc}")


def write_receipt(folder: Path, receipt: dict, *, raw_sources=None) -> Path:
    directory = folder / receipt["execution_day"]
    directory.mkdir(parents=True, exist_ok=True)
    identity = uuid.uuid4().hex
    temporary = directory / (identity + ".tmp")
    target = directory / (receipt["started_at"][11:19].replace(":", "") + "-" + identity + ".json")
    # The raw inputs stay on the host. A receipt becomes visible only after
    # all of its successfully retrieved original source bytes are durable.
    if raw_sources:
        for name, raw in raw_sources.items():
            if name not in {"csv", "page"}:
                raise ValueError("Unexpected source archive member")
            suffix = ".csv" if name == "csv" else ".html"
            with target.with_suffix(suffix).open("xb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.rename(target)
    return target


def collect_archived(*, now, folder: Path):
    raw_sources = {}

    def archive_get(url, limit):
        raw = fear._bounded_get(url, limit)
        raw_sources["csv" if url == fear.CSV_URL else "page"] = raw
        return raw

    receipt = collect(now=now, fetch=lambda day, mode: fear._fetch_score_uncached(day, mode, read=archive_get))
    receipt["raw_sha256"] = {name: hashlib.sha256(raw).hexdigest() for name, raw in raw_sources.items()}
    if receipt["status"] == "available":
        observation = receipt["observation"]
        if any(receipt["raw_sha256"].get(name) != observation.get(f"fear_{name}_sha256")
               for name in observation["fear_available_sources"]):
            receipt["status"] = "unavailable"
            receipt["error"] = "Original source bytes differ from the validated observation"
    return receipt, write_receipt(folder, receipt, raw_sources=raw_sources)


def verified_dispatch_pin(root: Path, expected_sha: str, manifest_name: str) -> str:
    if not re.fullmatch(r"[a-f0-9]{40}", expected_sha):
        raise ValueError("Expected an immutable strategy commit")
    manifest = Path(manifest_name)
    if manifest.parent != Path("docs") or manifest.is_absolute():
        raise ValueError("Unexpected strategy release manifest path")

    def git(*args):
        return subprocess.check_output([str(GIT), "-C", str(root), *args], timeout=10,
                                       creationflags=NO_WINDOW)

    if git("rev-parse", "HEAD").decode().strip() != expected_sha:
        raise ValueError("Preopen collector differs from its installed strategy commit")
    raw = (root / manifest).read_bytes()
    if raw != git("show", expected_sha + ":" + manifest.as_posix()):
        raise ValueError("Preopen strategy manifest differs from its immutable commit")
    inventory = json.loads(raw)
    files = inventory["files"]
    if not {"run_icim_preopen_fear.py", "ic_im_fear_grid_v1.py"} <= files.keys():
        raise ValueError("Preopen collector and fetcher are absent from the installed strategy manifest")
    for name, digest in {**files, **inventory.get("support_files", {})}.items():
        relative = Path(name)
        path = (root / relative).resolve(strict=True)
        if not path.is_relative_to(root.resolve()) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("Installed preopen source differs from manifest: " + name)
    return expected_sha


def dispatch_inputs(receipt, strategy_sha, *, now):
    if receipt["status"] != "available":
        raise ValueError("Only a qualified source receipt may be transmitted")
    clock = now().astimezone(BEIJING)
    finished = datetime.fromisoformat(receipt["finished_at"])
    if clock.date().isoformat() != receipt["execution_day"] or clock.time() >= time(9, 30) or finished > clock:
        raise ValueError("Dispatch deadline exceeded")
    observation = json.loads(json.dumps(receipt["observation"], ensure_ascii=False, allow_nan=False))
    # Source exceptions can contain machine-specific details. Keep their
    # identity and complete local evidence, but transmit only public values.
    generic = "本机来源请求或验证失败，完整原始证据保留本机"
    source_errors = observation.get("fear_source_errors", {})
    for value in source_errors.values():
        if value:
            observation["fear_source_warning"] = observation["fear_source_warning"].replace(str(value), generic)
    observation["fear_source_errors"] = {key: generic for key in source_errors}
    composite = observation.get("fear_composite_reference")
    if composite:
        composite["errors"] = {key: generic for key in composite.get("errors", {})}
    envelope = {key: receipt[key] for key in ("execution_day", "signal_date", "started_at", "finished_at")}
    envelope.update(schema="icim_preopen_observation_v1", strategy_sha=strategy_sha, observation=observation)
    encoded = json.dumps(envelope, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > 16384:
        raise ValueError("Preopen observation exceeded the bounded public payload")
    return {
        "preopen": True,
        "dispatch_key": "icim-preopen-" + receipt["execution_day"],
        "preopen_observation": encoded,
        "publication_mode": "close_confirmed",
    }


def dispatch_receipt(receipt, strategy_sha, *, now, run=subprocess.run):
    inputs = dispatch_inputs(receipt, strategy_sha, now=now)
    actor = run([str(GH), "api", "user", "--jq", ".login"], check=True, capture_output=True,
                text=True, encoding="utf-8", timeout=15, creationflags=NO_WINDOW).stdout.strip()
    if actor != ACTOR:
        raise RuntimeError("Configured GitHub actor is not the authorized preopen identity")
    inputs = dispatch_inputs(receipt, strategy_sha, now=now)
    result = run([str(GH), "workflow", "run", WORKFLOW, "--repo", REPOSITORY, "--ref", "main", "--json"],
                 input=json.dumps(inputs, ensure_ascii=False, allow_nan=False), check=True,
                 capture_output=True, text=True, encoding="utf-8", timeout=20,
                 creationflags=NO_WINDOW)
    # GitHub may omit a run URL; successful dispatch is merely an accepted
    # request. The official artifact is confirmed separately by consumers.
    urls = re.findall(r"https://github\.com/liuruojiang/codex-daily-automation-probe/actions/runs/\d+",
                      result.stdout)
    return {"status": "request_accepted_not_confirmed", "requested_at": now().isoformat(),
            "execution_day": receipt["execution_day"], "workflow_run": urls[0] if len(urls) == 1 else None}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=OUTPUT)
    parser.add_argument("--dispatch-sha")
    parser.add_argument("--dispatch-manifest")
    args = parser.parse_args()
    now = lambda: datetime.now(BEIJING)
    if bool(args.dispatch_sha) != bool(args.dispatch_manifest):
        parser.error("Dispatch requires both immutable commit and manifest")
    if args.dispatch_sha:
        verified_dispatch_pin(Path(__file__).resolve().parent, args.dispatch_sha, args.dispatch_manifest)
    receipt, path = collect_archived(now=now, folder=args.out)
    if args.dispatch_sha and receipt["status"] == "available":
        dispatch_at = now()
        try:
            result = dispatch_receipt(receipt, args.dispatch_sha, now=now)
        except Exception as exc:
            # Unknown dispatch outcome is not retried from the same attempt.
            # The independently configured 09:20 slot remains available.
            result = {"status": "request_failed_or_unknown", "error_type": type(exc).__name__,
                      "requested_at": dispatch_at.isoformat()}
        with path.with_suffix(".dispatch.json").open("x", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        if result["status"] != "request_accepted_not_confirmed":
            return 2
    return 0 if receipt["status"] in {"available", "non_trading_day", "outside_preopen_window", "valuation_only_no_observation"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
