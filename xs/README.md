# iPhone XS / D321AP port, iOS 18.7.12 (22H390)

This profile uses the Apple IPSW for `iPhone11,2,iPhone11,4,iPhone11,6` and
selects only the `d321ap` Customer Erase Install identity (`ApBoardID=0x0E`,
`ApChipID=0x8020`). The XR `n841ap` identity and its prebuilt artifacts are not
interchangeable with this profile.

## Kernel payload

`kernel_patch_plan.json` rebases the current 145-record XR kernel plan onto the
decompressed XS `kernelcache.release.iphone11`. The source SHA-256 is
`181893658858bf8a66d2bc60a54da70eb9f7324b1ddbd07295e178b0d9674782`.
All records are pinned to exact source bytes and the complete patched digest.

- 90 sites match a unique 8–64 byte XR context in the XS kernel.
- 46 more sites have the same original bytes at the offset derived from a
  nearby unique match; each has at least 8 matching adjacent 4-byte words in
  the 128-byte surrounding window.
- Nine sites were reviewed separately: the sandbox callback pointer, the
  relocated AMFI log/developer-mode/dyld instructions, the debugger pair, and
  three AKS code/data regions. The AKS differences are PC-relative references
  in otherwise matching instructions. The sandbox pointer is retargeted to the
  XS `file_check_mmap` stub at `0x2f83dbc`.

Offline validation and output:

```sh
python3 patch_kernel_xs.py /path/to/decompressed-xs-kernelcache --check
python3 patch_kernel_xs.py /path/to/decompressed-xs-kernelcache \
  --output /path/to/private/kernelcache.xs.patched.raw
```

The output is an **unsigned raw kernel payload**. An IM4P round trip has been
checked locally, but no XS boot, restore, SEP, Face ID, passcode, or userland
runtime test has been performed. The XR restore and normal-boot runners still
reject XS; this kernel plan alone is not a runnable XS jailbreak.

The XS iBSS/iBEC from the same IPSW also passed XRa1n's offline ASN.1,
Image4-auth, boot-argument, and recovery-nonce resolvers in restore, ramdisk,
and normal modes. Their source hash is
`b87bc04a5568b76cb43bf0d2de5455bd3d296814920bfd339473fbb9cd674f17`.
The XS DeviceTree parsed and has the expected `/defaults/content-protect`
property, but its modified form has not been booted.

## Combined offline stage

`prepare_xs_boot.py` reads the stock XS IPSW, checks its exact BuildManifest
and full archive digest (`52b81bed6e898dd58910fa9f624df50ff6e0a1f8497c8402e533f42850c9f68f`),
checks selected component digests, prepares six iBSS/iBEC variants, patches the
XS DeviceTree, and emits the kernel payload above. It also stages the D321AP
ANE/AOP/AVE/GFX/ISP/SIO/WCH firmware, D321 audio codec, haptic assets and
multitouch firmware, trust cache, SEP and restore logo from that manifest,
plus the stock RestoreRamDisk. Apple's RestoreLogo source uses the `logo` type; the manifest
SHA-384 matches only after the reviewed `img4 -T rlgo` conversion, which the
builder checks explicitly. It writes to a new directory
and cannot call the XR erase or boot runners.

```sh
python3 prepare_xs_boot.py --ipsw /path/to/XS_18.7.12_22H390_Restore.ipsw \
  --img4 /path/to/reviewed/img4 --output work/xs-22H390-offline
python3 prepare_xs_boot.py --output work/xs-22H390-offline --check
```

`stage.json` contains the exact component and output hashes and marks the stage
`bootable: false`. A fresh XS AP ticket, ticketed firmware images, patched
restore ramdisk, XS userland payloads, and hardware validation remain open work.

The stock XS and XR 22H390 BuildManifests select the same RestoreRamDisk path
and SHA-384. Its extracted APFS image has SHA-256
`bf03bfdb2a18d39e360606ff99b870a7346de91097470437e475613619107a3d`.
Mounted read-only, its `restored_external` and `asr` binaries match the exact
input hashes in `patch_ramdisk_bins.py`; the patcher's `--check` passed on
both. This establishes reusable stock binary pre-images, not a patched or
booted XS ramdisk.

`prepare_xs_restore_ramdisk.py` copies that pinned APFS image, mounts only the
private copy writable on macOS, applies the reviewed two-binary patch plan with
`ldid`, verifies the patched instructions, and repacks the Image4 payload. The
result still has no AP ticket or device boot evidence.

```sh
python3 prepare_xs_restore_ramdisk.py --stage work/xs-22H390-offline \
  --img4 /path/to/reviewed/img4 --ldid /path/to/ldid \
  --output work/xs-22H390-restore-ramdisk
python3 prepare_xs_restore_ramdisk.py \
  --output work/xs-22H390-restore-ramdisk --check
```

## Legacy-iOS-Kit comparison

The [hxhlb A12/A13 module](https://github.com/hxhlb/Legacy-iOS-Kit/blob/main/resources/modules/a12a13.sh)
maps `iPhone11,2` to D321, `iphone11aop`, `g11p`, `adc-petra-d3x`, and the
D321 audio/haptic/multitouch files. These names were checked against this
22H390 D321AP BuildManifest before staging. Its tethered restore path limits
the target to iOS 14.0 beta 4–16.6.1 for A12, so its restore procedure does
not establish an iOS 18.7.12 boot path. The older
[Pingzi610 fork](https://github.com/Pingzi610/Legacy-iOS-Kit) documents only
limited A7–A11 64-bit support and has no XS/iOS 18 recipe.
