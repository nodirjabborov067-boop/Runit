"""Command line interface."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import shutil
import sys
from .core import DetectionError, inspect, resolve_source, run_container


def main() -> int:
    parser = argparse.ArgumentParser(prog="runit", description="Inspect and run Python or Node projects in Docker.")
    parser.add_argument("source", help="GitHub URL or local project folder")
    parser.add_argument("--dry-run", action="store_true", help="Print the plan without running project commands")
    parser.add_argument("-y", "--yes", action="store_true", help="Skip the run confirmation prompt")
    args = parser.parse_args()
    temp = None
    try:
        path, temp = resolve_source(args.source)
        plan = inspect(path, args.source)
        print(json.dumps(asdict(plan), indent=2))
        if plan.warnings:
            print("\nNotes:")
            for warning in plan.warnings:
                print(f"- {warning}")
        if args.dry_run:
            return 0
        if not shutil.which("docker"):
            print("Docker was not found. Install Docker and start its daemon, then try again.", file=sys.stderr)
            return 127
        return run_container(plan, path, args.yes)
    except (DetectionError, OSError) as exc:
        print(f"runit: {exc}", file=sys.stderr)
        return 2
    finally:
        if temp:
            temp.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
