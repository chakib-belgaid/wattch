"""CLI entry point for `wattch-impact` (calibrate & run, ADR 0004)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .estimator import ImpactEstimator
from .model import LocalKnnBackgroundModel
from .runner import ImpactRunner, calibrate_host
from .schema import CalibrationPoint


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wattch-impact",
        description=(
            "Measure whole-package energy impact of a target workload using "
            "milestone-only wattch-powerd RAPL + cgroup v2 telemetry (ADR 0004)."
        ),
    )
    parser.add_argument(
        "--socket",
        default=None,
        help="Path to wattch-powerd Unix socket (default: auto-detect).",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    cal = sub.add_parser(
        "calibrate",
        help="Run a compact wakeup x duty host calibration sweep and save model JSON.",
    )
    cal.add_argument(
        "--model",
        required=True,
        type=Path,
        help="Output path for the fitted LocalKnnBackgroundModel JSON.",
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
        "--quiet",
        action="store_true",
        help="Suppress per-point stderr progress lines.",
    )

    run = sub.add_parser(
        "run",
        help="Run a command in an isolated cgroup and emit a JSON ImpactRecord.",
    )
    run.add_argument(
        "--model",
        type=Path,
        default=None,
        help="Path to a calibrated host model JSON (omit for level-only Approach A).",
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
        "--output",
        type=Path,
        default=None,
        help="Optional file path to write JSON ImpactRecord (also prints to stdout).",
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
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.subcommand == "calibrate":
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
            progress_cb=_progress,
        )
        args.model.parent.mkdir(parents=True, exist_ok=True)
        model.save(args.model)
        summary = {
            "model_path": str(args.model),
            "model_digest": model.model_digest,
            "points": model.n_samples,
            "ood_threshold": model.ood_threshold,
            "use_cpu_frac": model.use_cpu_frac,
        }
        print(json.dumps(summary, indent=2))
        return 0

    if args.subcommand == "run":
        cmd = list(args.command)
        if cmd and cmd[0] == "--":
            cmd = cmd[1:]
        if not cmd:
            parser.error("run requires a target command (e.g. `wattch-impact run -- sleep 1`)")

        model = LocalKnnBackgroundModel.load(args.model) if args.model is not None else None
        estimator = ImpactEstimator(model=model, anchor_gap_tol_w=args.anchor_gap_tol)
        runner = ImpactRunner(socket_path=args.socket, estimator=estimator)

        import subprocess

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
        payload = res.record.to_dict()
        payload["exit_code"] = res.exit_code
        payload["cgroup_path"] = res.cgroup_path
        encoded = json.dumps(payload, indent=2)
        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(encoded + "\n", encoding="utf-8")
        print(encoded)
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
