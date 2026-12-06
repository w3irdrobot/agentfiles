#!/usr/bin/env python3
"""Split and check a Maple release manifest.

Maple publishes each release as a JSON envelope holding the manifest text and
its Minisign signature. `split` writes both out byte for byte so minisign can
verify them; `check` then confirms the verified manifest names exactly the
pinned release. Nothing here trusts the manifest before minisign has.
"""

import argparse
import json
import os
from pathlib import Path
import sys

MAX_ENVELOPE_BYTES = 1024 * 1024
ENVELOPE_FIELDS = {"manifest", "signature"}
LINUX_TARGET = "linux-x86_64"
LINUX_DOWNLOAD = "linux-bundle"


class ReleaseError(Exception):
    pass


def write_new(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as target:
        target.write(text)


def split(envelope_path, manifest_path, signature_path):
    data = Path(envelope_path).read_bytes()
    if len(data) > MAX_ENVELOPE_BYTES:
        raise ReleaseError("release envelope is too large")

    envelope = json.loads(data)
    has_expected_fields = (
        isinstance(envelope, dict) and set(envelope) == ENVELOPE_FIELDS
    )
    if not has_expected_fields:
        raise ReleaseError("release envelope must hold exactly a manifest and a signature")

    for field in ENVELOPE_FIELDS:
        if not isinstance(envelope[field], str):
            raise ReleaseError(f"release envelope {field} is not text")

    write_new(manifest_path, envelope["manifest"])
    write_new(signature_path, envelope["signature"])


def check(manifest_path, pins):
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    expected_file = {
        "path": pins.artifact_path,
        "sha256": pins.sha256,
        "size": pins.size,
    }
    expected = {
        "format": "maple-agent-update-v2",
        "product": "maple-agent",
        "channel": "stable",
        "version": pins.version,
        "build": pins.build,
        "source_sha": pins.source_sha,
    }

    for field, value in expected.items():
        actual = manifest.get(field)
        if actual != value:
            raise ReleaseError(f"manifest {field} is {actual!r}, expected {value!r}")

    artifact = manifest.get("artifacts", {}).get(LINUX_TARGET)
    if artifact != expected_file:
        raise ReleaseError(
            f"manifest {LINUX_TARGET} artifact does not match the pinned tarball"
        )

    download = manifest.get("downloads", {}).get(LINUX_DOWNLOAD)
    if download != expected_file:
        raise ReleaseError(
            f"manifest {LINUX_DOWNLOAD} download does not match the pinned tarball"
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    split_parser = commands.add_parser("split")
    split_parser.add_argument("envelope")
    split_parser.add_argument("manifest")
    split_parser.add_argument("signature")

    check_parser = commands.add_parser("check")
    check_parser.add_argument("manifest")
    check_parser.add_argument("--version", required=True)
    check_parser.add_argument("--build", required=True)
    check_parser.add_argument("--source-sha", required=True)
    check_parser.add_argument("--artifact-path", required=True)
    check_parser.add_argument("--sha256", required=True)
    check_parser.add_argument("--size", required=True, type=int)

    args = parser.parse_args()
    if args.command == "split":
        split(args.envelope, args.manifest, args.signature)
    else:
        check(args.manifest, args)


if __name__ == "__main__":
    try:
        main()
    except (ReleaseError, OSError, ValueError) as error:
        print(f"maple release check failed: {error}", file=sys.stderr)
        sys.exit(1)
