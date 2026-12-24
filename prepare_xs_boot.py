#!/usr/bin/env python3
"""Prepare unsigned XS 22H390 iBoot, DeviceTree, and kernel inputs offline.

This command never contacts a phone or TSS and never creates a bootable,
ticketed set. Its input must match the pinned Apple D321AP IPSW components.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import patch_kernel_xs
from boot_stage import require_stage_args
from patch_devicetree import NORMAL_PATCHES, RESTORE_PATCHES, apply_patches, parse, resolve_path


ROOT = Path(__file__).resolve().parent
PROFILE_ID = "iphone11,2-d321ap-22H390"
MANIFEST_SHA256 = "ce612e630dfa58c1049be9bcbeff3f1b43ec07e1a1b2bc053bf93c5daa2e412d"
IPSW_SHA256 = "52b81bed6e898dd58910fa9f624df50ff6e0a1f8497c8402e533f42850c9f68f"
IBOOT_SHA256 = "b87bc04a5568b76cb43bf0d2de5455bd3d296814920bfd339473fbb9cd674f17"
DEVICE_TREE_SHA256 = "134a0cf0cb16653b218c698dd3d8270222fe6850ef62d3b0c24474e647757efe"
RESTORE_RAMDISK_SHA256 = "bf03bfdb2a18d39e360606ff99b870a7346de91097470437e475613619107a3d"
EXPECTED_PATHS = {
    "iBSS": "Firmware/dfu/iBSS.d321.RELEASE.im4p",
    "iBEC": "Firmware/dfu/iBEC.d321.RELEASE.im4p",
    "KernelCache": "kernelcache.release.iphone11",
    "DeviceTree": "Firmware/all_flash/DeviceTree.d321ap.im4p",
    "SEP": "Firmware/all_flash/sep-firmware.d321.RELEASE.im4p",
    "RestoreLogo": "Firmware/all_flash/applelogo@3x~iphone.im4p",
    "ANE": "Firmware/ane/h11_ane_fw_quin.im4p",
    "AOP": "Firmware/AOP/aopfw-iphone11aop.RELEASE.im4p",
    "AVE": "Firmware/ave/AppleAVE2FW_H11.im4p",
    "GFX": "Firmware/agx/armfw_g11p.im4p",
    "ISP": "Firmware/isp_bni/adc-petra-d3x.im4p",
    "RestoreTrustCache": "Firmware/094-32147-046.dmg.trustcache",
    "SIO": "Firmware/SmartIOFirmware_ASCv2.im4p",
    "WCHFirmwareUpdater": "Firmware/WirelessPower/WirelessPower.iphone11.im4p",
    "AudioCodecFirmware": "Firmware/D321_CallanFirmware.im4p",
    "Ap,HapticAssets": "Firmware/D321_HapticAssets.im4p",
    "Multitouch": "Firmware/D321_Multitouch.im4p",
    "RestoreRamDisk": "094-32147-046.dmg",
}
STAGES = (
    ("iBSS", "restore"), ("iBEC", "ibec"),
    ("iBSS", "ramdisk"), ("iBEC", "ramdisk"),
    ("iBSS", "normal"), ("iBEC", "normal"),
)


def sha256(data: bytes | bytearray) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def stock_name(name: str) -> str:
    return f"{name}.stock.{'trustcache' if name == 'RestoreTrustCache' else 'im4p'}"


def identity(manifest_bytes: bytes) -> dict:
    if sha256(manifest_bytes) != MANIFEST_SHA256:
        raise RuntimeError("BuildManifest is not the pinned XS 22H390 manifest")
    manifest = plistlib.loads(manifest_bytes)
    if manifest.get("ProductBuildVersion") != "22H390" or manifest.get("ProductVersion") != "18.7.12":
        raise RuntimeError("unexpected XS build or version")
    matches = [item for item in manifest["BuildIdentities"]
               if item.get("Info", {}).get("DeviceClass") == "d321ap"
               and item.get("Info", {}).get("Variant") == "Customer Erase Install (IPSW)"]
    if len(matches) != 1:
        raise RuntimeError("expected one D321AP erase-install identity")
    selected = matches[0]
    if int(selected["ApBoardID"], 0) != 0x0E or int(selected["ApChipID"], 0) != 0x8020:
        raise RuntimeError("D321AP board or chip ID mismatch")
    items = selected["Manifest"]
    for name, expected in EXPECTED_PATHS.items():
        if items[name]["Info"]["Path"] != expected:
            raise RuntimeError(f"unexpected XS {name} path")
    for normal, restore in (("KernelCache", "RestoreKernelCache"),
                            ("DeviceTree", "RestoreDeviceTree"), ("SEP", "RestoreSEP")):
        if items[normal]["Info"]["Path"] != items[restore]["Info"]["Path"]:
            raise RuntimeError(f"XS normal and restore {normal} differ")
    return items


def run_img4(binary: Path, source: Path, target: Path, *args: str) -> None:
    subprocess.run([str(binary), "-i", str(source), "-o", str(target), *args],
                   check=True, stdout=subprocess.DEVNULL)
    if not target.is_file() or target.stat().st_size == 0:
        raise RuntimeError(f"img4 produced no output for {source.name}")


def write_artifacts(ipsw: Path, img4: Path, stage: Path, serial: bool) -> dict:
    with zipfile.ZipFile(ipsw) as archive:
        manifest_bytes = archive.read("BuildManifest.plist")
        items = identity(manifest_bytes)
        (stage / "BuildManifest.plist").write_bytes(manifest_bytes)
        source_hashes = {}
        for name, path in EXPECTED_PATHS.items():
            data = archive.read(path)
            # Apple records the RestoreLogo digest with the rlgo Image4 type,
            # while the shared IPSW file still carries the logo type.
            if name != "RestoreLogo" and hashlib.sha384(data).digest() != items[name]["Digest"]:
                raise RuntimeError(f"XS {name} does not match BuildManifest digest")
            target = stage / stock_name(name)
            target.write_bytes(data)
            source_hashes[name] = sha256(data)

    normalized_logo = stage / "RestoreLogo.rlgo.im4p"
    run_img4(img4, stage / stock_name("RestoreLogo"), normalized_logo, "-T", "rlgo")
    if hashlib.sha384(normalized_logo.read_bytes()).digest() != items["RestoreLogo"]["Digest"]:
        raise RuntimeError("XS RestoreLogo rlgo digest does not match BuildManifest")

    restore_ramdisk = stage / "RestoreRamDisk.raw.dmg"
    run_img4(img4, stage / stock_name("RestoreRamDisk"), restore_ramdisk)
    if sha256_file(restore_ramdisk) != RESTORE_RAMDISK_SHA256:
        raise RuntimeError("XS RestoreRamDisk is not the pinned 22H390 APFS image")

    for name in ("iBSS", "iBEC"):
        raw = stage / f"{name}.raw"
        run_img4(img4, stage / f"{name}.stock.im4p", raw)
        if sha256(raw.read_bytes()) != IBOOT_SHA256:
            raise RuntimeError(f"XS {name} is not the pinned 22H390 iBoot")

    for name, mode in STAGES:
        raw = stage / f"{name}.{mode}.raw"
        shutil.copy2(stage / f"{name}.raw", raw)
        result = subprocess.run(
            [sys.executable, str(ROOT / "patch_iboot.py"), str(raw), mode,
             "--serial" if serial else "--no-serial"],
            check=True, capture_output=True, text=True,
        )
        (stage / f"{name}.{mode}.patch.log").write_text(result.stdout)
        patched = Path(str(raw) + ".patched")
        require_stage_args(patched, mode, serial)
        if patched.read_bytes() == raw.read_bytes():
            raise RuntimeError(f"XS {name} {mode} patch made no changes")
        raw.unlink()

    dt_raw = stage / "DeviceTree.raw"
    run_img4(img4, stage / "DeviceTree.stock.im4p", dt_raw)
    if sha256(dt_raw.read_bytes()) != DEVICE_TREE_SHA256:
        raise RuntimeError("XS DeviceTree is not the pinned D321AP image")
    for mode, patches in (("restore", RESTORE_PATCHES), ("normal", NORMAL_PATCHES)):
        tree = parse(dt_raw.read_bytes())
        notes = apply_patches(tree, patches)
        output = stage / f"DeviceTree.{mode}.raw"
        output.write_bytes(tree.encode())
        checked = parse(output.read_bytes())
        if resolve_path(checked, "/defaults").find_prop("content-protect"):
            raise RuntimeError(f"XS {mode} DeviceTree still has content protection")
        if mode == "normal":
            if resolve_path(checked, "/defaults").find_prop("no-effaceable-storage"):
                raise RuntimeError("XS normal DeviceTree enables no-effaceable-storage")
            ephemeral = resolve_path(checked, "/chosen").find_prop("ephemeral-storage")
            if ephemeral is not None and any(ephemeral.value):
                raise RuntimeError("XS normal DeviceTree enables ephemeral storage")
            diagnostics = resolve_path(checked, "/product").find_prop("boot-ios-diagnostics")
            if diagnostics is None or diagnostics.value != struct.pack("<I", 1):
                raise RuntimeError("XS normal DeviceTree lacks diagnostics flag")
        (stage / f"DeviceTree.{mode}.patch.log").write_text("\n".join(notes) + "\n")

    kernel_raw = stage / "kernelcache.raw"
    run_img4(img4, stage / "KernelCache.stock.im4p", kernel_raw)
    patched_kernel, kernel_plan = patch_kernel_xs.resolve(kernel_raw)
    patched_raw = stage / "kernelcache.patched.raw"
    patched_raw.write_bytes(patched_kernel)
    kernel_im4p = stage / "kernelcache.patched.im4p"
    run_img4(img4, patched_raw, kernel_im4p, "-A", "-T", "krnl")
    roundtrip = stage / "kernelcache.roundtrip.raw"
    run_img4(img4, kernel_im4p, roundtrip)
    if roundtrip.read_bytes() != patched_raw.read_bytes():
        raise RuntimeError("XS kernel IM4P round trip changed its payload")
    roundtrip.unlink()

    artifact_hashes = {p.name: {"bytes": p.stat().st_size, "sha256": sha256(p.read_bytes())}
                       for p in sorted(stage.iterdir()) if p.is_file() and p.name != "stage.json"}
    return {
        "schema": 1,
        "profileID": PROFILE_ID,
        "serial": serial,
        "bootable": False,
        "status": "offline XS inputs only; no TSS ticket, restore, or device boot verified",
        "sourceIPSW_SHA256": IPSW_SHA256,
        "img4_SHA256": sha256_file(img4),
        "sourceComponents": source_hashes,
        "kernelPatchCount": kernel_plan["patchCount"],
        "artifacts": artifact_hashes,
    }


def verify_stage(stage: Path) -> dict:
    record = json.loads((stage / "stage.json").read_text())
    if (record.get("schema") != 1 or record.get("profileID") != PROFILE_ID
            or record.get("bootable") is not False
            or record.get("sourceIPSW_SHA256") != IPSW_SHA256
            or record.get("kernelPatchCount") != 145):
        raise RuntimeError("XS stage metadata is incomplete or has the wrong profile")
    artifacts = record.get("artifacts")
    if not isinstance(artifacts, dict):
        raise RuntimeError("XS stage artifact inventory is missing")
    actual = {path.name for path in stage.iterdir() if path.is_file()}
    if actual != set(artifacts) | {"stage.json"}:
        raise RuntimeError("XS stage contains missing or unexpected files")
    for name, expected in artifacts.items():
        path = stage / name
        if (path.stat().st_size != expected["bytes"]
                or sha256(path.read_bytes()) != expected["sha256"]):
            raise RuntimeError(f"XS stage artifact changed: {name}")
    items = identity((stage / "BuildManifest.plist").read_bytes())
    if set(record.get("sourceComponents", {})) != set(EXPECTED_PATHS):
        raise RuntimeError("XS stage source component inventory is incomplete")
    for name in EXPECTED_PATHS:
        source = (stage / stock_name(name)).read_bytes()
        if ((name != "RestoreLogo" and hashlib.sha384(source).digest() != items[name]["Digest"])
                or sha256(source) != record["sourceComponents"][name]):
            raise RuntimeError(f"XS stage stock component digest mismatch: {name}")
    if hashlib.sha384((stage / "RestoreLogo.rlgo.im4p").read_bytes()).digest() != items["RestoreLogo"]["Digest"]:
        raise RuntimeError("XS stage normalized RestoreLogo digest mismatch")
    kernel_plan = json.loads(patch_kernel_xs.PLAN.read_text())
    for name, digest in (("BuildManifest.plist", MANIFEST_SHA256),
                         ("iBSS.raw", IBOOT_SHA256), ("iBEC.raw", IBOOT_SHA256),
                         ("DeviceTree.raw", DEVICE_TREE_SHA256),
                         ("RestoreRamDisk.raw.dmg", RESTORE_RAMDISK_SHA256),
                         ("kernelcache.raw", kernel_plan["sourceKernelSHA256"]),
                         ("kernelcache.patched.raw", kernel_plan["patchedKernelSHA256"])):
        if sha256((stage / name).read_bytes()) != digest:
            raise RuntimeError(f"XS stage pinned digest mismatch: {name}")
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ipsw", type=Path, help="stock XS 18.7.12 IPSW")
    parser.add_argument("--img4", type=Path, help="reviewed img4 executable")
    parser.add_argument("--output", required=True, type=Path, help="new output directory")
    parser.add_argument("--check", action="store_true", help="verify an existing output without writing")
    parser.add_argument("--serial", action="store_true", help="add serial=3 boot argument")
    args = parser.parse_args()
    target = args.output.resolve()
    if args.check:
        if args.ipsw is not None or args.img4 is not None or args.serial:
            parser.error("--check accepts only --output")
        record = verify_stage(target)
        print(f"[+] verified XS offline stage: {target}; artifacts: {len(record['artifacts'])}")
        return
    if args.ipsw is None or args.img4 is None:
        parser.error("--ipsw and --img4 are required to build")
    if not args.ipsw.is_file() or not args.img4.is_file() or not os.access(args.img4, os.X_OK):
        raise RuntimeError("IPSW or executable img4 is missing")
    if sha256_file(args.ipsw) != IPSW_SHA256:
        raise RuntimeError("IPSW is not the pinned Apple XS 18.7.12 archive")
    if target.exists():
        raise RuntimeError(f"output already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="xra1n-xs-", dir=target.parent) as temp:
        stage = Path(temp)
        record = write_artifacts(args.ipsw, args.img4, stage, args.serial)
        (stage / "stage.json").write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
        stage.rename(target)
    verify_stage(target)
    print(f"[+] XS offline stage: {target}")
    print(f"[+] kernel patches: {record['kernelPatchCount']}; bootable: false")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, KeyError, ValueError, zipfile.BadZipFile,
            subprocess.CalledProcessError) as error:
        raise SystemExit(f"[!] {error}") from error
