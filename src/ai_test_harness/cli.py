"""Command-line interface: ai-test-harness <command> [options]."""

import argparse
import os
import sys

from ai_test_harness.preflight import check_target
from ai_test_harness.runner import (
    base_url_for,
    run_specs,
    select_scenarios,
    write_github_summary,
)
from ai_test_harness.specs_loader import SpecError, load_specs
from ai_test_harness.target import TargetError, available_targets, load_target

OUTCOMES = ("pass", "product_bug", "test_defect", "infra_error")
TARGET_HELP = "target name (default: $HARNESS_TARGET, or the only target available)"

# Exit codes: CI and scripts rely on them.
EXIT_PASS = 0
EXIT_FINDINGS = 1
EXIT_USAGE = 2  # usage/configuration error, like argparse itself
EXIT_UNREACHABLE = 3  # the pre-flight probe got no usable answer from the target


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ai-test-harness",
        description="AI-powered test harness: LLM planning, Playwright execution, "
        "deterministic evaluation.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser(
        "run", help="plan, execute and evaluate a target's scenarios"
    )
    run.add_argument("--target", help=TARGET_HELP)
    run.add_argument(
        "--only", default="", help="run only scenarios whose id contains this"
    )
    run.add_argument(
        "--record",
        action="store_true",
        help="write passing / product_bug plans to the target's plans/ (commit them to approve)",
    )
    run.add_argument(
        "--skip-preflight",
        action="store_true",
        help="do not probe the target before running",
    )

    scenarios = commands.add_parser(
        "scenarios", help="list a target's scenarios (no LLM)"
    )
    scenarios.add_argument("--target", help=TARGET_HELP)

    commands.add_parser("targets", help="list the available targets")
    return parser


def _print_results(finals: list[dict]) -> None:
    for final in finals:
        verdict = final["verdict"]
        retried = ", retried after infra_error" if final.get("infra_retried") else ""
        source = f", plan: {final['plan_source']}" if final.get("plan_source") else ""
        print(
            f"{verdict.outcome:12} {verdict.scenario_id}  "
            f"(attempts: {final['attempts']}{source}{retried})"
        )
        if verdict.outcome != "pass":
            reason = verdict.reason[:1000].replace("\n", "\n             ")
            print(f"             {reason}")
    outcomes = [f["verdict"].outcome for f in finals]
    print(
        f"\n{len(finals)} scenarios: "
        + ", ".join(f"{outcomes.count(o)} {o}" for o in OUTCOMES)
    )


def _append_to_github_summary(markdown: str) -> None:
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as summary:
            summary.write(markdown + "\n")


def _preflight(target) -> bool:
    url = base_url_for(target).rstrip("/") + target.preflight_path
    result = check_target(url)
    if result.ok:
        return True
    message = f"{result.url} did not answer after {result.attempts} attempts ({result.detail})"
    print(f"error: target unreachable: {message}", file=sys.stderr)
    _append_to_github_summary(
        f"## ai-test-harness · {target.name}\n\n"
        f"**Target unreachable**: {message}. No scenarios were run."
    )
    return False


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "targets":
            for name in available_targets():
                target = load_target(name)
                print(f"{target.name:16} {target.base_url}")
            return EXIT_PASS

        target = load_target(args.target)
        if args.command == "scenarios":
            for scenario in load_specs(target.specs_dir):
                print(scenario.id)
            return EXIT_PASS

        if not select_scenarios(target, args.only or None):
            what = (
                f"match --only '{args.only}'" if args.only else f"in {target.specs_dir}"
            )
            print(f"error: no scenarios {what}", file=sys.stderr)
            return EXIT_USAGE

        if not args.skip_preflight and not _preflight(target):
            return EXIT_UNREACHABLE

        finals = run_specs(target, only=args.only or None, record=args.record)
    except (TargetError, SpecError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE

    _print_results(finals)
    write_github_summary(finals, title=f"ai-test-harness · {target.name}")
    # Non-zero exit code when anything did not pass: CI relies on this.
    return (
        EXIT_PASS
        if all(f["verdict"].outcome == "pass" for f in finals)
        else EXIT_FINDINGS
    )
