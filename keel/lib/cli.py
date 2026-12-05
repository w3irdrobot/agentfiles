"""Entry point for Keel's Python commands; keel/bin/keel-* dispatches here."""

import argparse
from pathlib import Path
import sys

import fleet


def check(argv):
    parser = argparse.ArgumentParser(
        prog="keel-check",
        description="Validate a fleet directory: fleet.yaml and nodes/*.yaml. "
                    "Prints every problem found, or a line saying the fleet is ok.")
    parser.add_argument("fleet_dir", type=Path,
                        help="the fleet directory to validate")
    args = parser.parse_args(argv)

    report = fleet.validate_fleet_dir(args.fleet_dir)
    if report.problems:
        for problem in report.problems:
            print(problem, file=sys.stderr)
        print(f"keel-check: {len(report.problems)} problem(s) in {args.fleet_dir}",
              file=sys.stderr)
        return 1
    print(f"ok: {report.nodes} node(s) in {args.fleet_dir}")
    return 0


COMMANDS = {
    "keel-check": check,
}


def main():
    if len(sys.argv) < 2:
        commands = ", ".join(sorted(COMMANDS))
        print(f"keel: expected a command ({commands})", file=sys.stderr)
        return 2
    command, *argv = sys.argv[1:]
    handler = COMMANDS.get(command)
    if handler is None:
        print(f"keel: unknown command {command!r}", file=sys.stderr)
        return 2
    return handler(argv)


if __name__ == "__main__":
    sys.exit(main())
