"""runit command line interface."""
import argparse
from dataclasses import asdict
import getpass
import json
from pathlib import Path
import shutil
import sys
import tempfile
from .core import DetectionError, docker_available, inspect, resolve_source, run_container


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="runit", description="Inspect and run Python or Node projects in Docker.")
    parser.add_argument("source", help="GitHub URL or local project folder")
    parser.add_argument("--dry-run", action="store_true", help="Print the plan without executing repository code")
    parser.add_argument("--start", help="Override the detected start command")
    parser.add_argument("--port", type=int, help="Override the detected application port")
    parser.add_argument("--yes", action="store_true", help="Skip confirmation (not recommended for untrusted code)")
    args = parser.parse_args(argv)
    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    temp = None
    try:
        path, temp = resolve_source(args.source)
        plan = inspect(path, args.source)
        if args.start:
            plan.start = args.start
        if args.port:
            plan.port = args.port
        print(json.dumps(asdict(plan), indent=2))
        if plan.warnings:
            print("\nNotes:")
            for note in plan.warnings:
                print(f"- {note}")
        if args.dry_run:
            return 0
        docker_error = docker_available()
        if docker_error:
            print(docker_error, file=sys.stderr)
            return 127
        env_values: dict[str, str] = {}
        for key, example in plan.env.items():
            prompt = f"{key} (input hidden; template example is not used as a secret): "
            value = getpass.getpass(prompt)
            if value:
                env_values[key] = value
        return run_container(plan, path, args.yes, args.start, args.port, env_values)
    except (DetectionError, OSError) as exc:
        print(f"runit: {exc}", file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.")
        return 130
    finally:
        if temp:
            temp.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
