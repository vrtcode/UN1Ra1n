#!/usr/bin/env python3
"""Apply the hash-locked, offline XS 22H390 kernel patch plan.

This builds an unsigned kernel payload. It does not contact a device or Apple.
The plan is a static XR-to-XS rebase; successful validation is not a boot test.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path


ROOT = Path(__file__).resolve().parent
PLAN = ROOT / "xs/kernel_patch_plan.json"
PROFILE_ID = "iphone11,2-d321ap-22H390"


def sha256(data: bytes | bytearray) -> str:
    return hashlib.sha256(data).hexdigest()


def resolve(source: Path) -> tuple[bytearray, dict]:
    plan = json.loads(PLAN.read_text())
    if plan.get("schema") != 1 or plan.get("profileID") != PROFILE_ID:
        raise RuntimeError("XS kernel patch plan has the wrong schema or profile")
    patches = plan.get("patches")
    if not isinstance(patches, list) or len(patches) != plan.get("patchCount"):
        raise RuntimeError("XS kernel patch inventory is incomplete")

    original = source.read_bytes()
    if sha256(original) != plan.get("sourceKernelSHA256"):
        raise RuntimeError("source is not the pinned XS 22H390 kernelcache")

    # Validate the entire plan before changing even the in-memory image.
    spans: list[tuple[int, int, str]] = []
    decoded: list[tuple[int, bytes]] = []
    ids: set[str] = set()
    for patch in patches:
        patch_id = patch["id"]
        offset = patch["offset"]
        if not isinstance(patch_id, str) or patch_id in ids:
            raise RuntimeError(f"duplicate or invalid patch id: {patch_id!r}")
        ids.add(patch_id)
        if not isinstance(offset, int) or offset < 0:
            raise RuntimeError(f"invalid offset for {patch_id}")
        before = bytes.fromhex(patch["original"])
        after = bytes.fromhex(patch["replacement"])
        if not before or len(before) != len(after) or before == after:
            raise RuntimeError(f"invalid pre/post image for {patch_id}")
        end = offset + len(before)
        if end > len(original) or original[offset:end] != before:
            raise RuntimeError(f"pre-image mismatch for {patch_id} at {offset:#x}")
        spans.append((offset, end, patch_id))
        decoded.append((offset, after))

    spans.sort()
    for previous, current in zip(spans, spans[1:]):
        if previous[1] > current[0]:
            raise RuntimeError(f"overlapping XS patches: {previous[2]} and {current[2]}")

    output = bytearray(original)
    for offset, after in decoded:
        output[offset:offset + len(after)] = after
    if sha256(output) != plan.get("patchedKernelSHA256"):
        raise RuntimeError("XS patched kernel digest differs from the reviewed plan")
    return output, plan


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="decompressed XS 22H390 kernelcache")
    parser.add_argument("--check", action="store_true", help="validate without writing")
    parser.add_argument("--output", type=Path, help="output raw patched kernelcache")
    args = parser.parse_args()
    if args.check and args.output is not None:
        parser.error("--check and --output are mutually exclusive")
    if not args.check and args.output is None:
        parser.error("provide --output or --check")

    patched, plan = resolve(args.source)
    print(f"[+] validated {len(plan['patches'])} XS kernel records")
    print(f"[+] patched SHA-256: {plan['patchedKernelSHA256']}")
    if args.check:
        return

    target = args.output.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(patched)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    print(f"[+] wrote unsigned XS kernel payload: {target}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, KeyError, ValueError) as error:
        raise SystemExit(f"[!] {error}") from error
