"""Lightweight CLI for `wattch-impact`: status, calibrate, run, and ABBA compare (ADR 0004).

Designed as a zero-overhead alternative to persistent MCP servers for terminal
users, CI energy budgets, coding agents, and the VS Code Energy Tests extension.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import statistics
import subprocess
import sys
from pathlib import Path
from typing import Any

from ..client import WattchClient
from .estimator import ImpactEstimator
from .model import LocalKnnBackgroundModel
from .runner import CGROUP_ROOT, ImpactRunner, SourceMap, calibrate_host
from .schema import CalibrationPoint, ImpactRecord, ValidityStatus

CLI_SCHEMA_VERSION = 1


def default_model_path() -> Path:
    cache_root = os.environ.get("XDG_CACHE_HOME")
    base = Path(cache_root) if cache_root else (Path.home() / ".cache")
    return base / "wattch" / "host_model.json"


def quick_calibration_schedule(n_cpus: int) -> list[tuple[str, int, float, float]]:
    """Compact ~26 s calibration sweep tailored for interactive laptop / IDE use."""
    w2 = min(2, max(1, n_cpus))
    w4 = min(4, max(1, n_cpus))
    w_hi = min(max(4, n_cpus // 2), 8)
    return [
        ("bg-1", 0, 0.0, 0.0),
        ("bg-2", 0, 0.0, 0.0),
        ("wake-200", 1, 200.0, 0.0),
        ("wake-1000", 1, 1000.0, 0.0),
        ("c1-d25", 1, 100.0, 0.25),
        ("c1-d50", 1, 100.0, 0.50),
        ("c1-d100", 1, 0.0, 1.0),
        (f"c{w2}-d50", w2, 100.0, 0.50),
        (f"c{w2}-d100", w2, 0.0, 1.0),
        (f"c{w4}-d100", w4, 0.0, 1.0),
        (f"c{w_hi}-d100", w_hi, 0.0, 1.0),
        ("bg-3", 0, 0.0, 0.0),
    ]


def _resolve_model(
    explicit_path: Path | None, no_model: bool
) -> tuple[LocalKnnBackgroundModel | None, Path | None]:
    if no_model:
        return None, None
    if explicit_path is not None:
        return LocalKnnBackgroundModel.load(explicit_path), explicit_path
    cached = default_model_path()
    if cached.is_file():
        return LocalKnnBackgroundModel.load(cached), cached
    return None, None


def _fmt_opt(val: float | None, fmt: str = ".2f", suffix: str = "") -> str:
    if val is None:
        return "n/a"
    return f"{val:{fmt}}{suffix}"


def _format_record_text(payload: dict[str, Any]) -> str:
    lvl = payload["level"]
    drf = payload["drift_adjusted"]
    tc = payload.get("target_counters") or {}
    reasons = payload.get("reasons") or []
    badge = payload["validity"]
    if reasons:
        badge = f"{badge} ({', '.join(reasons)})"

    lines = [
        f"wattch-impact [{badge}]  run={payload['run_id']}  boundary={payload['boundary']}",
        f"  measured : {payload['measured_pkg_w']:.2f} W  ({payload['measured_pkg_j']:.2f} J over {payload['duration_s']:.2f} s, exit={payload.get('exit_code', 0)})",
        f"  level (A): {_fmt_opt(lvl['impact_w'], '+.2f', ' W')}  ({_fmt_opt(lvl['impact_j'], '+.2f', ' J')})  ± {_fmt_opt(lvl['uncertainty_w'], '.2f', ' W')}  [base {_fmt_opt(lvl['baseline_w'], '.2f', ' W')}]",
        f"  drift (B): {_fmt_opt(drf['impact_w'], '+.2f', ' W')}  ({_fmt_opt(drf['impact_j'], '+.2f', ' J')})  ± {_fmt_opt(drf['uncertainty_w'], '.2f', ' W')}  [base {_fmt_opt(drf['baseline_w'], '.2f', ' W')}]",
    ]
    extras: list[str] = []
    if "tgt_cpu_frac" in tc:
        extras.append(f"tgt_cpu={tc['tgt_cpu_frac']:.3f}")
    if "rest_cpu_frac" in tc:
        extras.append(f"rest_cpu={tc['rest_cpu_frac']:.3f}")
    if tc.get("tgt_wake_s", 0.0) > 0:
        extras.append(f"tgt_wake={tc['tgt_wake_s']:.1f}/s")
    if "gpu_w" in tc:
        extras.append(f"gpu={tc['gpu_w']:.2f} W")
    if "horizon_impact_j" in tc:
        extras.append(
            f"horizon({tc.get('horizon_duration_s', 0):.1f}s)={tc['horizon_impact_j']:+.2f} J"
        )
    if extras:
        lines.append("  counters : " + "  ".join(extras))
    if payload.get("budget_joules") is not None:
        if payload.get("budget_passed"):
            st = "PASS"
        elif payload.get("budget_reason"):
            st = f"FAIL ({payload['budget_reason']})"
        else:
            st = "OVER BUDGET"
        lines.append(
            f"  budget   : {st} (limit {payload['budget_joules']:.2f} J)"
        )
    lines.append(f"  claim    : {payload['claim_wording']}")
    return "\n".join(lines)


def _format_compare_text(report: dict[str, Any]) -> str:
    sa = report["summary"]["a"]
    sb = report["summary"]["b"]
    delta = report["delta"]
    pct = _fmt_opt(delta["pct_change_j"], "+.1f", "%")
    est_label = "drift_adjusted" if report.get("model_path") is not None else "level"
    status = "VALID" if report.get("comparison_valid", True) else "INVALID"
    reasons = report.get("comparison_reasons") or []
    lines = [
        f"wattch-impact compare [{status}] (ABBA x {report['abba_blocks']}, {len(report['runs'])} runs)",
        f"  A: {report['cmd_a']}",
        f"     median {est_label}: {_fmt_opt(sa['impact_j'], '+.2f', ' J')}  ({_fmt_opt(sa['impact_w'], '+.2f', ' W')}, {sa['duration_s']:.2f} s, valid {sa['valid_count']}/{sa['count']}, usable {sa['usable_count']}/{sa['count']}, failed_exit {sa.get('failed_exit_count', 0)})",
        f"  B: {report['cmd_b']}",
        f"     median {est_label}: {_fmt_opt(sb['impact_j'], '+.2f', ' J')}  ({_fmt_opt(sb['impact_w'], '+.2f', ' W')}, {sb['duration_s']:.2f} s, valid {sb['valid_count']}/{sb['count']}, usable {sb['usable_count']}/{sb['count']}, failed_exit {sb.get('failed_exit_count', 0)})",
        f"  delta (B - A): {_fmt_opt(delta['impact_j'], '+.2f', ' J')} ({pct})  |  {_fmt_opt(delta['impact_w'], '+.2f', ' W')}  |  B lower {delta['b_lower_pairs']}/{delta['total_pairs']} pairs",
    ]
    if reasons:
        lines.append(f"  reasons: {', '.join(reasons)}")
    return "\n".join(lines)


def _format_status_text(report: dict[str, Any]) -> str:
    d = report["daemon"]
    m = report["model"]
    lines = []
    if d["connected"]:
        lines.append(
            f"daemon : CONNECTED  {d['name']} {d['version']} (proto {d['protocol_version']})  socket={d['socket']}"
        )
        lines.append(
            f"sources: {d['source_count']} total  boundary={d['boundary']} ({d['boundary_temporality']}, {d['boundary_unit']})  cgroup_v2={d['cgroup_v2_available']}"
        )
    else:
        lines.append(f"daemon : UNREACHABLE  socket={d['socket']}  error={d['error']}")
    if m["exists"]:
        lines.append(
            f"model  : READY  path={m['path']}  digest={m['digest']}  points={m['points']}  loo_medAE={_fmt_opt(m['loo_med_ae_w'], '.2f', ' W')}"
        )
    else:
        lines.append(
            f"model  : NOT CALIBRATED  expected={m['path']}  (run `wattch-impact calibrate --quick`)"
        )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wattch-impact",
        description=(
            "Measure counterfactual whole-package energy impact via wattch-powerd "
            "(Linux RAPL + cgroup v2 or macOS apple-powermetrics, ADR 0004)."
        ),
    )
    parser.add_argument(
        "--socket",
        default=None,
        help="Path to wattch-powerd Unix socket (default: auto-detect).",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    st = sub.add_parser(
        "status",
        help="Check wattch-powerd connectivity, available sources, and cached host model.",
    )
    st.add_argument(
        "--model",
        type=Path,
        default=None,
        help="Model path to inspect (default: ~/.cache/wattch/host_model.json).",
    )
    st.add_argument(
        "--format",
        choices=["json", "text"],
        default="json",
        help="Output format (default: json).",
    )

    cal = sub.add_parser(
        "calibrate",
        help="Run a wakeup x duty host calibration sweep and save model JSON.",
    )
    cal.add_argument(
        "--model",
        type=Path,
        default=None,
        help="Output path for model JSON (default: ~/.cache/wattch/host_model.json).",
    )
    cal.add_argument(
        "--quick",
        action="store_true",
        help="Use compact 12-point (~26 s) calibration schedule for interactive/laptop use.",
    )
    cal.add_argument(
        "--point-duration-s",
        type=float,
        default=2.0,
        help="Measurement duration per calibration point in seconds (default: 2.0).",
    )
    cal.add_argument(
        "--settle-s",
        type=float,
        default=0.25,
        help="Settle delay before each calibration point in seconds (default: 0.25).",
    )
    cal.add_argument(
        "--cgroup-path",
        default=None,
        help="Optional existing empty cgroup v2 path to force perf_filtered switch alignment.",
    )
    cal.add_argument(
        "--format",
        choices=["json", "text"],
        default="json",
        help="Output format (default: json).",
    )
    cal.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress per-point stderr progress lines.",
    )

    run = sub.add_parser(
        "run",
        help="Run a command and emit its counterfactual ImpactRecord.",
    )
    run.add_argument(
        "--model",
        type=Path,
        default=None,
        help="Path to calibrated host model JSON (default: auto-load cached model if present).",
    )
    run.add_argument(
        "--no-model",
        action="store_true",
        help="Ignore cached host model and run Approach A (level-only).",
    )
    run.add_argument(
        "--pre-s",
        type=float,
        default=3.0,
        help="Pre-run baseline window duration in seconds (default: 3.0).",
    )
    run.add_argument(
        "--post-s",
        type=float,
        default=3.0,
        help="Post-run recovery baseline window duration in seconds (default: 3.0).",
    )
    run.add_argument(
        "--cgroup-path",
        default=None,
        help="Optional existing cgroup v2 leaf path (default: auto-create transient leaf).",
    )
    run.add_argument(
        "--run-id",
        default=None,
        help="Optional explicit run identifier.",
    )
    run.add_argument(
        "--guard-check-s",
        type=float,
        default=0.25,
        help="Seconds after spawn for one high-switch-rate ceiling check (0 to disable).",
    )
    run.add_argument(
        "--anchor-gap-tol",
        type=float,
        default=None,
        help="Optional pre/post anchor gap tolerance in Watts (default: auto-scaled from model LOO noise).",
    )
    run.add_argument(
        "--budget-j",
        type=float,
        default=None,
        help="Optional energy budget in Joules (exits 1 if exceeded, 2 if INVALID or target fails).",
    )
    run.add_argument(
        "--format",
        choices=["json", "text"],
        default="json",
        help="Output format (default: json).",
    )
    run.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional file path to write JSON ImpactRecord.",
    )
    run.add_argument(
        "--quiet-target",
        action="store_true",
        help="Redirect target command stdout/stderr to /dev/null.",
    )
    run.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="Target command to run (prefix with `--`).",
    )

    cmp_p = sub.add_parser(
        "compare",
        help="Balanced ABBA A/B energy-impact comparison of two commands.",
    )
    cmp_p.add_argument("--cmd-a", required=True, help="Baseline command A.")
    cmp_p.add_argument("--cmd-b", required=True, help="Candidate command B.")
    cmp_p.add_argument(
        "--shell",
        action="store_true",
        help="Execute commands via `/bin/sh -c` instead of shlex splitting.",
    )
    cmp_p.add_argument(
        "--repeats",
        type=int,
        default=1,
        help="Number of ABBA blocks (each block runs A, B, B, A; default: 1).",
    )
    cmp_p.add_argument(
        "--pre-s",
        type=float,
        default=3.0,
        help="Pre-run baseline window per run in seconds (default: 3.0).",
    )
    cmp_p.add_argument(
        "--post-s",
        type=float,
        default=3.0,
        help="Post-run recovery window per run in seconds (default: 3.0).",
    )
    cmp_p.add_argument("--model", type=Path, default=None)
    cmp_p.add_argument("--no-model", action="store_true")
    cmp_p.add_argument("--cgroup-path", default=None)
    cmp_p.add_argument("--guard-check-s", type=float, default=0.25)
    cmp_p.add_argument("--anchor-gap-tol", type=float, default=None)
    cmp_p.add_argument("--format", choices=["json", "text"], default="json")
    cmp_p.add_argument("--output", type=Path, default=None)
    cmp_p.add_argument("--quiet-target", action="store_true")
    return parser


def _cmd_status(args: argparse.Namespace) -> int:
    daemon_info: dict[str, Any] = {
        "connected": False,
        "socket": args.socket or "auto",
        "name": None,
        "version": None,
        "protocol_version": None,
        "source_count": 0,
        "boundary": None,
        "boundary_unit": None,
        "boundary_temporality": None,
        "is_interval_power": None,
        "cgroup_v2_available": CGROUP_ROOT.is_dir(),
        "error": None,
    }
    try:
        with WattchClient(args.socket, client_name="wattch-impact-status") as client:
            daemon_info["connected"] = True
            daemon_info["socket"] = client.socket_path
            daemon_info["name"] = client.hello.daemon_name
            daemon_info["version"] = client.hello.daemon_version
            daemon_info["protocol_version"] = client.protocol_version
            daemon_info["source_count"] = len(client.sources)
            try:
                smap = SourceMap.from_sources(client.sources)
                daemon_info["boundary"] = smap.pkg_energy.source_path
                daemon_info["boundary_unit"] = smap.pkg_energy.unit
                daemon_info["boundary_temporality"] = smap.pkg_energy.temporality
                daemon_info["is_interval_power"] = smap.is_interval_power
            except Exception as exc:
                daemon_info["error"] = str(exc)
    except Exception as exc:
        daemon_info["error"] = str(exc)

    mpath = args.model if args.model is not None else default_model_path()
    model_info: dict[str, Any] = {
        "exists": False,
        "path": str(mpath),
        "digest": None,
        "points": 0,
        "loo_mae_w": None,
        "loo_med_ae_w": None,
        "ood_threshold": None,
    }
    if mpath.is_file():
        try:
            m = LocalKnnBackgroundModel.load(mpath)
            model_info.update(
                {
                    "exists": True,
                    "digest": m.model_digest,
                    "points": m.n_samples,
                    "loo_mae_w": m.loo_mae_w,
                    "loo_med_ae_w": m.loo_med_ae_w,
                    "ood_threshold": m.ood_threshold,
                }
            )
        except Exception as exc:
            model_info["error"] = str(exc)

    report = {
        "schema_version": CLI_SCHEMA_VERSION,
        "daemon": daemon_info,
        "model": model_info,
    }
    if args.format == "text":
        print(_format_status_text(report))
    else:
        print(json.dumps(report, indent=2))
    return 0 if daemon_info["connected"] else 1


def _cmd_calibrate(args: argparse.Namespace) -> int:
    model_path = args.model if args.model is not None else default_model_path()
    n_cpus = max(1, os.cpu_count() or 1)
    sched = quick_calibration_schedule(n_cpus) if args.quick else None

    def _progress(pt: CalibrationPoint) -> None:
        if not args.quiet:
            cpu_str = "None" if pt.cpu_frac is None else f"{pt.cpu_frac:.3f}"
            print(
                f"[calibrate] {pt.label:18s} pkg_w={pt.pkg_w:6.2f} W  "
                f"wake_s={pt.wake_s:8.1f}/s  cpu_frac={cpu_str}",
                file=sys.stderr,
                flush=True,
            )

    model = calibrate_host(
        socket_path=args.socket,
        point_duration_s=args.point_duration_s,
        settle_s=args.settle_s,
        cgroup_path=args.cgroup_path,
        schedule=sched,
        progress_cb=_progress,
    )
    model_path.parent.mkdir(parents=True, exist_ok=True)
    model.save(model_path)
    summary = {
        "schema_version": CLI_SCHEMA_VERSION,
        "model_path": str(model_path),
        "model_digest": model.model_digest,
        "points": model.n_samples,
        "loo_mae_w": model.loo_mae_w,
        "loo_med_ae_w": model.loo_med_ae_w,
        "ood_threshold": model.ood_threshold,
        "use_cpu_frac": model.use_cpu_frac,
    }
    if args.format == "text":
        print(
            f"Calibrated host model -> {model_path} "
            f"(digest={model.model_digest}, points={model.n_samples}, "
            f"loo_medAE={_fmt_opt(model.loo_med_ae_w, '.2f', ' W')})"
        )
    else:
        print(json.dumps(summary, indent=2))
    return 0


def _cmd_run(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        parser.error("run requires a target command (e.g. `wattch-impact run -- sleep 1`)")

    model, model_path = _resolve_model(args.model, args.no_model)
    estimator = ImpactEstimator(model=model, anchor_gap_tol_w=args.anchor_gap_tol)
    runner = ImpactRunner(socket_path=args.socket, estimator=estimator)

    out_redir = subprocess.DEVNULL if args.quiet_target else None
    res = runner.run_command(
        cmd,
        run_id=args.run_id,
        pre_s=args.pre_s,
        post_s=args.post_s,
        cgroup_path=args.cgroup_path,
        guard_check_s=args.guard_check_s if args.guard_check_s > 0 else None,
        stdout=out_redir,
        stderr=out_redir,
    )
    payload: dict[str, Any] = {
        "schema_version": CLI_SCHEMA_VERSION,
        **res.record.to_dict(),
        "exit_code": res.exit_code,
        "cgroup_path": res.cgroup_path,
        "model_path": str(model_path) if model_path is not None else None,
        "command": cmd,
    }

    rc = 2 if res.record.validity == ValidityStatus.INVALID else 0
    if args.budget_j is not None:
        payload["budget_joules"] = args.budget_j
        if res.exit_code != 0:
            payload["budget_passed"] = False
            payload["budget_reason"] = "workload_failed_exit"
            rc = 2
        elif res.record.validity == ValidityStatus.INVALID:
            payload["budget_passed"] = False
            payload["budget_reason"] = "invalid_measurement"
            rc = 2
        else:
            est_j = (
                res.record.drift_adjusted.impact_j
                if res.record.drift_adjusted.impact_j is not None
                else res.record.level.impact_j
            )
            passed = est_j is not None and est_j <= args.budget_j
            payload["budget_passed"] = passed
            if not passed:
                rc = 1

    encoded = json.dumps(payload, indent=2)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
    if args.format == "text":
        print(_format_record_text(payload))
    else:
        print(encoded)
    return rc


def _is_usable_compare_run(rec: ImpactRecord, exit_code: int) -> bool:
    return (
        exit_code == 0
        and rec.validity != ValidityStatus.INVALID
        and rec.drift_adjusted.impact_j is not None
    )


def _summarize_arm(
    runs: list[tuple[ImpactRecord, int]],
    *,
    balanced_runs: list[tuple[ImpactRecord, int]] | None = None,
) -> dict[str, Any]:
    def _med(xs: list[float]) -> float | None:
        return statistics.median(xs) if xs else None

    cohort = runs if balanced_runs is None else balanced_runs
    usable = [
        r
        for r, ec in cohort
        if r.validity != ValidityStatus.INVALID and ec == 0
    ]
    imp_j = [r.drift_adjusted.impact_j for r in usable if r.drift_adjusted.impact_j is not None]
    imp_w = [r.drift_adjusted.impact_w for r in usable if r.drift_adjusted.impact_w is not None]
    lvl_j = [r.level.impact_j for r in usable if r.level.impact_j is not None]
    lvl_w = [r.level.impact_w for r in usable if r.level.impact_w is not None]
    durs = [r.duration_s for r in usable]
    return {
        "count": len(runs),
        "usable_count": len(usable),
        "valid_count": sum(1 for r, ec in runs if r.validity == ValidityStatus.VALID and ec == 0),
        "degraded_count": sum(
            1 for r, ec in runs if r.validity == ValidityStatus.DEGRADED and ec == 0
        ),
        "invalid_count": sum(1 for r, _ec in runs if r.validity == ValidityStatus.INVALID),
        "failed_exit_count": sum(1 for _r, ec in runs if ec != 0),
        "impact_j": _med(imp_j),
        "impact_w": _med(imp_w),
        "level_impact_j": _med(lvl_j),
        "level_impact_w": _med(lvl_w),
        "duration_s": _med(durs) or 0.0,
    }


def _cmd_compare(args: argparse.Namespace) -> int:
    if args.repeats < 1:
        raise ValueError("--repeats must be >= 1")
    argv_a = ["/bin/sh", "-c", args.cmd_a] if args.shell else shlex.split(args.cmd_a)
    argv_b = ["/bin/sh", "-c", args.cmd_b] if args.shell else shlex.split(args.cmd_b)

    model, model_path = _resolve_model(args.model, args.no_model)
    estimator = ImpactEstimator(model=model, anchor_gap_tol_w=args.anchor_gap_tol)
    runner = ImpactRunner(socket_path=args.socket, estimator=estimator)
    out_redir = subprocess.DEVNULL if args.quiet_target else None

    # Balanced ABBA schedule removes linear thermal/background drift across arms.
    order = ["a", "b", "b", "a"] * args.repeats
    runs_out: list[dict[str, Any]] = []
    recs_a: list[tuple[ImpactRecord, int]] = []
    recs_b: list[tuple[ImpactRecord, int]] = []
    for idx, arm in enumerate(order, start=1):
        argv = argv_a if arm == "a" else argv_b
        res = runner.run_command(
            argv,
            run_id=f"cmp-{idx:02d}-{arm}",
            pre_s=args.pre_s,
            post_s=args.post_s,
            cgroup_path=args.cgroup_path,
            guard_check_s=args.guard_check_s if args.guard_check_s > 0 else None,
            stdout=out_redir,
            stderr=out_redir,
        )
        if arm == "a":
            recs_a.append((res.record, res.exit_code))
        else:
            recs_b.append((res.record, res.exit_code))
        runs_out.append(
            {
                "arm": arm,
                "index": idx,
                "exit_code": res.exit_code,
                **res.record.to_dict(),
            }
        )

    failed_any = any(ec != 0 for _r, ec in (*recs_a, *recs_b))
    invalid_any = any(r.validity == ValidityStatus.INVALID for r, _ec in (*recs_a, *recs_b))
    comparison_reasons: list[str] = []
    if failed_any:
        comparison_reasons.append("workload_failed_exit")
    if invalid_any:
        comparison_reasons.append("invalid_measurements_excluded")

    # Preserve ABBA temporal-drift balance: only complete 4-run [A, B, B, A] blocks
    # contribute to the balanced comparison cohort and delta statistics.
    balanced_a: list[tuple[ImpactRecord, int]] = []
    balanced_b: list[tuple[ImpactRecord, int]] = []
    usable_blocks = 0
    usable_pairs = 0
    b_lower = 0
    if not failed_any:
        for blk in range(args.repeats):
            a1, a2 = recs_a[2 * blk], recs_a[2 * blk + 1]
            b1, b2 = recs_b[2 * blk], recs_b[2 * blk + 1]
            if all(_is_usable_compare_run(r, ec) for r, ec in (a1, b1, b2, a2)):
                usable_blocks += 1
                balanced_a.extend((a1, a2))
                balanced_b.extend((b1, b2))
                for (ra, _eca), (rb, _ecb) in ((a1, b1), (a2, b2)):
                    usable_pairs += 1
                    if rb.drift_adjusted.impact_j < ra.drift_adjusted.impact_j:  # type: ignore[operator]
                        b_lower += 1
        if 0 < usable_blocks < args.repeats:
            comparison_reasons.append("incomplete_abba_blocks_excluded")

    sum_a = _summarize_arm(recs_a, balanced_runs=balanced_a)
    sum_b = _summarize_arm(recs_b, balanced_runs=balanced_b)

    if failed_any or usable_blocks == 0:
        d_j = None
        d_w = None
        pct_j = None
    else:
        d_j = (
            sum_b["impact_j"] - sum_a["impact_j"]
            if (sum_a["impact_j"] is not None and sum_b["impact_j"] is not None)
            else None
        )
        d_w = (
            sum_b["impact_w"] - sum_a["impact_w"]
            if (sum_a["impact_w"] is not None and sum_b["impact_w"] is not None)
            else None
        )
        pct_j = (
            (100.0 * d_j / abs(sum_a["impact_j"]))
            if (d_j is not None and sum_a["impact_j"] is not None and abs(sum_a["impact_j"]) > 1e-6)
            else None
        )

    if usable_blocks == 0 or d_j is None:
        comparison_reasons.append("insufficient_balanced_blocks")

    comparison_valid = (not failed_any) and (usable_blocks >= 1) and (d_j is not None)

    report: dict[str, Any] = {
        "schema_version": CLI_SCHEMA_VERSION,
        "design": "ABBA",
        "abba_blocks": args.repeats,
        "cmd_a": args.cmd_a,
        "cmd_b": args.cmd_b,
        "model_path": str(model_path) if model_path is not None else None,
        "comparison_valid": comparison_valid,
        "comparison_reasons": comparison_reasons,
        "summary": {"a": sum_a, "b": sum_b},
        "delta": {
            "impact_j": d_j,
            "impact_w": d_w,
            "pct_change_j": pct_j,
            "b_lower_pairs": b_lower,
            "total_pairs": usable_pairs,
        },
        "runs": runs_out,
    }
    encoded = json.dumps(report, indent=2)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
    if args.format == "text":
        print(_format_compare_text(report))
    else:
        print(encoded)
    return 0 if comparison_valid else 2


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.subcommand == "status":
        return _cmd_status(args)
    if args.subcommand == "calibrate":
        return _cmd_calibrate(args)
    if args.subcommand == "run":
        return _cmd_run(parser, args)
    if args.subcommand == "compare":
        return _cmd_compare(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
