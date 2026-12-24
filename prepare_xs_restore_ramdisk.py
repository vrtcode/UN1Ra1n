#!/usr/bin/env python3
"""Build a patched, unsigned XS 22H390 restore ramdisk offline on macOS.

Only a private copy of the manifest-verified APFS image is mounted writable.
No device, TSS, erase, or boot command is invoked here.
"""

from __future__ import annotations

import argparse
import json
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from patch_ramdisk_bins import TARGETS
from prepare_xs_boot import PROFILE_ID, RESTORE_RAMDISK_SHA256, sha256_file, verify_stage


ROOT = Path(__file__).resolve().parent
IM4P_NAME = "RestoreRamDisk.patched.im4p"


def require_patch_records(patches: list[dict]) -> None:
    expected = {
        (name, patch.id, patch.offset, f"0x{patch.original:08x}", f"0x{patch.replacement:08x}")
        for name, target in TARGETS.items() for patch in target["patches"]
    }
    actual = {
        (item["component"], item["id"], item["offset"],
         item["original"], item["replacement"])
        for item in patches
    }
    if len(patches) != len(expected) or actual != expected:
        raise RuntimeError("XS restore ramdisk patch inventory is incomplete")


def command(*args: object) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run([str(arg) for arg in args], check=True, capture_output=True)


def mount_writable(image: Path, mountpoint: Path) -> str:
    result = command("hdiutil", "attach", "-plist", "-readwrite", "-nobrowse",
                     "-mountpoint", mountpoint, image)
    document = plistlib.loads(result.stdout)
    for entry in document.get("system-entities", []):
        if entry.get("mount-point") == str(mountpoint) and entry.get("dev-entry"):
            return entry["dev-entry"]
    raise RuntimeError("hdiutil attached the APFS image without the requested mount point")


def build(stage: Path, img4: Path, ldid: Path, output: Path) -> dict:
    source_record = verify_stage(stage)
    if source_record["serial"]:
        raise RuntimeError("XS restore ramdisk build requires the default non-serial offline stage")
    if not img4.is_file() or not ldid.is_file():
        raise RuntimeError("img4 and ldid executables are required")
    if output.exists():
        raise RuntimeError(f"output already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="xra1n-xs-ramdisk-", dir=output.parent) as temporary:
        work = Path(temporary)
        image = work / "RestoreRamDisk.work.dmg"
        shutil.copy2(stage / "RestoreRamDisk.raw.dmg", image)
        if sha256_file(image) != RESTORE_RAMDISK_SHA256:
            raise RuntimeError("XS pristine APFS copy changed")

        mountpoint = work / "mount"
        mountpoint.mkdir()
        device: str | None = None
        try:
            device = mount_writable(image, mountpoint)
            command(sys.executable, ROOT / "patch_ramdisk_bins.py", mountpoint,
                    "--ldid", ldid, "--records", work / "patches.json")
            command(sys.executable, ROOT / "patch_ramdisk_bins.py", mountpoint,
                    "--verify-patched")
            binary_hashes = {
                name: sha256_file(mountpoint / target["path"])
                for name, target in TARGETS.items()
            }
        finally:
            if device is not None:
                command("hdiutil", "detach", device)

        publish = work / "publish"
        publish.mkdir()
        im4p = publish / IM4P_NAME
        command(img4, "-i", stage / "RestoreRamDisk.stock.im4p", "-o", im4p,
                "-R", image)
        roundtrip = work / "roundtrip.dmg"
        command(img4, "-i", im4p, "-o", roundtrip)
        raw_hash = sha256_file(image)
        if sha256_file(roundtrip) != raw_hash or raw_hash == RESTORE_RAMDISK_SHA256:
            raise RuntimeError("patched XS ramdisk Image4 round trip failed")
        shutil.copy2(work / "patches.json", publish / "patches.json")
        patches = json.loads((publish / "patches.json").read_text())
        require_patch_records(patches)
        record = {
            "schema": 1,
            "profileID": PROFILE_ID,
            "bootable": False,
            "status": "patched offline restore ramdisk; no AP ticket or XS boot verification",
            "sourceStageSHA256": sha256_file(stage / "stage.json"),
            "sourceRawSHA256": RESTORE_RAMDISK_SHA256,
            "patchedRawSHA256": raw_hash,
            "patchedBinarySHA256": binary_hashes,
            "artifacts": {
                path.name: {"bytes": path.stat().st_size, "sha256": sha256_file(path)}
                for path in sorted(publish.iterdir()) if path.is_file()
            },
        }
        (publish / "ramdisk.json").write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
        publish.rename(output)
    verify_output(output)
    return record


def verify_output(output: Path) -> dict:
    record = json.loads((output / "ramdisk.json").read_text())
    if (record.get("schema") != 1 or record.get("profileID") != PROFILE_ID
            or record.get("bootable") is not False
            or record.get("sourceRawSHA256") != RESTORE_RAMDISK_SHA256):
        raise RuntimeError("XS ramdisk record has the wrong profile or source")
    artifacts = record.get("artifacts")
    if not isinstance(artifacts, dict) or set(artifacts) != {IM4P_NAME, "patches.json"}:
        raise RuntimeError("XS ramdisk output inventory is incomplete")
    if {path.name for path in output.iterdir()} != set(artifacts) | {"ramdisk.json"}:
        raise RuntimeError("XS ramdisk output has missing or unexpected files")
    for name, expected in artifacts.items():
        path = output / name
        if path.stat().st_size != expected["bytes"] or sha256_file(path) != expected["sha256"]:
            raise RuntimeError(f"XS ramdisk output changed: {name}")
    patches = json.loads((output / "patches.json").read_text())
    require_patch_records(patches)
    with (output / IM4P_NAME).open("rb") as stream:
        header = stream.read(80)
    if b"\x16\x04IM4P" not in header or b"\x16\x04rdsk" not in header:
        raise RuntimeError("XS ramdisk output has the wrong Image4 payload type")
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", type=Path, help="verified XS offline stage")
    parser.add_argument("--img4", type=Path, help="reviewed img4 executable")
    parser.add_argument("--ldid", type=Path, help="ldid executable for ad-hoc signing")
    parser.add_argument("--output", type=Path, required=True, help="new output directory")
    parser.add_argument("--check", action="store_true", help="verify an existing output")
    args = parser.parse_args()
    output = args.output.resolve()
    if args.check:
        if args.stage or args.img4 or args.ldid:
            parser.error("--check accepts only --output")
        record = verify_output(output)
        print(f"[+] verified XS restore ramdisk: {output}; bootable: {record['bootable']}")
        return
    if not args.stage or not args.img4 or not args.ldid:
        parser.error("--stage, --img4, and --ldid are required to build")
    record = build(args.stage.resolve(), args.img4.resolve(), args.ldid.resolve(), output)
    print(f"[+] XS restore ramdisk: {output}; bootable: {record['bootable']}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, KeyError, ValueError, plistlib.InvalidFileException,
            subprocess.CalledProcessError) as error:
        raise SystemExit(f"[!] {error}") from error
