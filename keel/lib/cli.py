"""Entry point for Keel's Python commands; keel/bin/keel-* dispatches here."""

import argparse
import getpass
from pathlib import Path
import sys

import configure
import create
import fleet
import fleet_secrets
import verify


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


def read_token():
    """Read a token without echo on a terminal, or from a pipe."""
    if sys.stdin.isatty():
        return getpass.getpass("Bitwarden machine token: ")
    return sys.stdin.readline()


def onboard(argv):
    parser = argparse.ArgumentParser(
        prog="keel-onboard",
        description="Store this fleet's Bitwarden machine token encrypted to "
                    "this machine's YubiKey, then prove it can fetch a secret.")
    parser.add_argument("fleet_dir", type=Path,
                        help="the fleet directory whose token to store")
    parser.add_argument("--replace", action="store_true",
                        help="replace a token that is already stored")
    args = parser.parse_args(argv)

    try:
        fleet_secrets.onboard(
            args.fleet_dir,
            read_token=read_token,
            replace=args.replace)
    except fleet_secrets.SecretsError as error:
        print(f"keel-onboard: {error}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("keel-onboard: no token read", file=sys.stderr)
        return 1
    return 0


def create_command(argv):
    parser = argparse.ArgumentParser(
        prog="keel-create",
        description="Turn an aws node file into OpenTofu input, show the "
                    "plan, and apply it on confirmation, leaving encrypted "
                    "state in the fleet directory.")
    parser.add_argument("fleet_dir", type=Path,
                        help="the fleet directory to create the node in")
    parser.add_argument("node",
                        help="the node to create, by node file name")
    parser.add_argument("--reopen-ssh", action="store_true",
                        help="reopen the bootstrap SSH rule for this node "
                             "after keel-configure closed it")
    args = parser.parse_args(argv)

    try:
        return create.create(args.fleet_dir, args.node,
                             reopen_ssh=args.reopen_ssh)
    except (create.CreateError, fleet_secrets.SecretsError) as error:
        print(f"keel-create: {error}", file=sys.stderr)
        return 1


COMMANDS = {
    "keel-check": check,
    "keel-configure": configure.configure,
    "keel-create": create_command,
    "keel-onboard": onboard,
    "keel-verify": verify.verify,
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
