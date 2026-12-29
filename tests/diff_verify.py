#!/usr/bin/env python3
"""
Differential verification & benchmark suite for blood-bzip2 vs Apple ARM64e /usr/bin/bzip2.

Verifies:
  1. blood-bzip2 (-1, -5, -9) -> /usr/bin/bzip2 -d == 100% byte-identical original
  2. /usr/bin/bzip2 (-1, -5, -9) -> blood-bzip2 -d == 100% byte-identical original
  3. Concatenated multi-stream .bz2 interoperability (both directions)
  4. blood-bzip2 -t accepts valid streams and rejects corrupt/truncated/flipped-bit streams
  5. Compression ratio & throughput (MB/s) comparison vs /usr/bin/bzip2
"""

from __future__ import annotations

import glob
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BLOOD_BZ2 = str(ROOT / "blood-bzip2")
SYS_BZ2 = "/usr/bin/bzip2"


def run_bin(cmd: list[str], data: bytes) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(cmd, input=data, capture_output=True, check=False)


def build_payloads() -> list[tuple[str, bytes]]:
    rng = random.Random(0xB21D_2026)

    prose_para = (
        "The Burrows-Wheeler Transform rearranges a block of characters into runs of similar "
        "symbols without losing information, enabling Move-To-Front coding and multi-table "
        "canonical Huffman compression to approach the entropy rate of structured text. "
        "Reconstructed cleanly in pure Blood 0.0.25 from stripped Apple Silicon ARM64e Mach-O.\n"
    ).encode("utf-8")

    # Gather actual Blood source files from src/
    blood_src = bytearray()
    for path in sorted(glob.glob(str(ROOT / "src" / "*.blood"))):
        blood_src.extend(Path(path).read_bytes())

    # Structured JSON payload (~122 KB)
    records = [
        {
            "id": i,
            "name": f"func_0x{0x100000000 + i * 16:x}",
            "arch": "arm64e",
            "insns": (i * 37) % 811 + 4,
            "blocks": (i * 13) % 97 + 1,
            "tags": ["macho", "pac", "bzip2", f"wave-{i % 6}"],
            "verified": (i % 2) == 0,
        }
        for i in range(920)
    ]
    json_bytes = json.dumps(records, separators=(",", ":")).encode("utf-8")

    # 260 KB multi-block payload (spans >= 3 blocks at -1)
    multi = bytearray()
    for idx in range(260):
        if idx % 3 == 0:
            multi.extend(prose_para * 3)
        elif idx % 3 == 1:
            multi.extend(bytes((j * 17 + idx) & 0xFF for j in range(1000)))
        else:
            multi.extend(b"Z" * 300 + b"0123456789abcdef" * 44)
    multi_bytes = bytes(multi[:260_000])

    # Real Mach-O binary (/usr/bin/bzip2 itself!)
    macho_bytes = Path(SYS_BZ2).read_bytes()

    # ~1.05 MB mixed corpus for multi-block -1/-5/-9 benchmarking
    corpus = bytearray()
    while len(corpus) < 1_050_000:
        corpus.extend(prose_para * 8)
        corpus.extend(blood_src)
        corpus.extend(json_bytes[:40_000])
    corpus_bytes = bytes(corpus[:1_050_000])

    return [
        ("empty", b""),
        ("single_byte", b"Z"),
        ("rle1_4", b"A" * 4),
        ("rle1_255", b"B" * 255),
        ("rle1_256", b"C" * 256),
        ("rle1_260", b"D" * 260),
        ("rle1_1000", b"E" * 1000),
        ("all_256_bytes", bytes(range(256)) * 16),
        ("english_prose_80k", (prose_para * 300)[:80_000]),
        ("blood_source", bytes(blood_src)),
        ("json_records_120k", json_bytes),
        ("random_64k", rng.randbytes(65_536)),
        ("multiblock_260k", multi_bytes),
        ("periodic_120k", b"ABCDE" * 24_000),
        ("macho_usr_bin_bzip2", macho_bytes),
        ("mixed_corpus_1mb", corpus_bytes),
    ]


def verify_differential(payloads: list[tuple[str, bytes]]) -> int:
    levels = [1, 5, 9]
    checks = 0
    print("=== Differential Verification Matrix (blood-bzip2 <-> /usr/bin/bzip2) ===")
    print(f"{'Payload':22s} {'Orig':>9s} {'Lvl':>3s} {'Blood B':>9s} {'Sys B':>9s} {'Ratio':>7s} {'Status':>8s}")
    print("-" * 74)

    for name, raw in payloads:
        for lvl in levels:
            flag = f"-{lvl}"

            # 1. blood-bzip2 -> /usr/bin/bzip2 -d
            enc_blood = run_bin([BLOOD_BZ2, flag], raw)
            assert enc_blood.returncode == 0, f"blood-bzip2 {flag} failed on {name}: {enc_blood.stderr}"

            dec_sys = run_bin([SYS_BZ2, "-d"], enc_blood.stdout)
            assert dec_sys.returncode == 0, f"/usr/bin/bzip2 -d failed on blood-bzip2 output ({name} {flag}): {dec_sys.stderr}"
            assert dec_sys.stdout == raw, f"BYTE MISMATCH blood->sys on {name} {flag}"
            checks += 1

            # 2. /usr/bin/bzip2 -> blood-bzip2 -d
            enc_sys = run_bin([SYS_BZ2, flag], raw)
            assert enc_sys.returncode == 0, f"/usr/bin/bzip2 {flag} failed on {name}"

            dec_blood = run_bin([BLOOD_BZ2, "-d"], enc_sys.stdout)
            assert dec_blood.returncode == 0, f"blood-bzip2 -d failed on /usr/bin/bzip2 output ({name} {flag}): {dec_blood.stderr}"
            assert dec_blood.stdout == raw, f"BYTE MISMATCH sys->blood on {name} {flag}"
            checks += 1

            # 3. blood-bzip2 -t validates both streams
            t1 = run_bin([BLOOD_BZ2, "-t"], enc_blood.stdout)
            assert t1.returncode == 0, f"blood-bzip2 -t rejected own stream ({name} {flag})"
            t2 = run_bin([BLOOD_BZ2, "-t"], enc_sys.stdout)
            assert t2.returncode == 0, f"blood-bzip2 -t rejected sys stream ({name} {flag})"
            checks += 2

            ratio = (len(enc_blood.stdout) / len(raw) * 100.0) if raw else 0.0
            if lvl == 9:
                print(
                    f"{name:22s} {len(raw):9d}  -{lvl} {len(enc_blood.stdout):9d} {len(enc_sys.stdout):9d} {ratio:6.2f}% {'OK':>8s}"
                )

    # 4. Concatenated multi-stream .bz2 (mixed blood-bzip2 + empty + /usr/bin/bzip2)
    p1 = b"Stream one compressed by blood-bzip2! " * 200
    p2 = b""
    p3 = b"Stream three compressed by Apple ARM64e /usr/bin/bzip2!\n" * 200
    s1 = run_bin([BLOOD_BZ2, "-1"], p1).stdout
    s2 = run_bin([BLOOD_BZ2, "-5"], p2).stdout
    s3 = run_bin([SYS_BZ2, "-9"], p3).stdout
    concat_stream = s1 + s2 + s3
    expected_concat = p1 + p2 + p3

    dec_cat_blood = run_bin([BLOOD_BZ2, "-d"], concat_stream)
    assert dec_cat_blood.returncode == 0 and dec_cat_blood.stdout == expected_concat, "concat decode failed (blood)"
    dec_cat_sys = run_bin([SYS_BZ2, "-d"], concat_stream)
    assert dec_cat_sys.returncode == 0 and dec_cat_sys.stdout == expected_concat, "concat decode failed (sys)"
    t_cat = run_bin([BLOOD_BZ2, "-t"], concat_stream)
    assert t_cat.returncode == 0, "concat -t failed"
    checks += 3
    print(f"\nConcatenated multi-stream (blood -1 + empty -5 + sys -9): OK ({len(concat_stream)} B -> {len(expected_concat)} B)")

    # 5. CLI file-mode cross-verification (-k, -f, -t, -d, .bz2 suffix)
    import tempfile
    with tempfile.TemporaryDirectory(prefix="blood-bzip2-diff-") as tmpdir:
        p_orig = Path(tmpdir) / "payload.bin"
        p_bz2 = Path(tmpdir) / "payload.bin.bz2"
        sample_bin = payloads[9][1]  # blood_source
        p_orig.write_bytes(sample_bin)
        assert subprocess.run([BLOOD_BZ2, "-k5", str(p_orig)], check=False).returncode == 0
        assert p_orig.exists() and p_bz2.exists()
        assert subprocess.run([SYS_BZ2, "-t", str(p_bz2)], check=False).returncode == 0
        p_orig.unlink()
        assert subprocess.run([SYS_BZ2, "-d", str(p_bz2)], check=False).returncode == 0
        assert p_orig.read_bytes() == sample_bin
        # Reverse direction: /usr/bin/bzip2 compresses, blood-bzip2 -t and -d restore
        assert subprocess.run([SYS_BZ2, "-9", str(p_orig)], check=False).returncode == 0
        assert subprocess.run([BLOOD_BZ2, "-t", str(p_bz2)], check=False).returncode == 0
        assert subprocess.run([BLOOD_BZ2, "-d", str(p_bz2)], check=False).returncode == 0
        assert p_orig.read_bytes() == sample_bin
        checks += 4
    print("CLI file-mode interoperability (-k, -5/-9, -t, -d, suffix handling): OK")

    # 6. Negative corruption tests (blood-bzip2 -t and -d MUST reject with non-zero exit!)
    sample = run_bin([BLOOD_BZ2, "-1"], b"Integrity verification payload " * 100).stdout
    corrupt_cases = [
        ("empty_input", b""),
        ("bad_magic", b"GZh1" + sample[4:]),
        ("bad_level", b"BZh0" + sample[4:]),
        ("truncated_head", sample[:6]),
        ("truncated_tail", sample[:-2]),
        ("flipped_block_crc", sample[:11] + bytes([sample[11] ^ 0x01]) + sample[12:]),
        ("flipped_mid_bit", sample[: len(sample) // 2] + bytes([sample[len(sample) // 2] ^ 0x10]) + sample[len(sample) // 2 + 1 :]),
        ("flipped_stream_crc", sample[:-1] + bytes([sample[-1] ^ 0x80])),
        ("trailing_garbage", sample + b"GARBAGE"),
    ]
    for cname, cdata in corrupt_cases:
        rt = run_bin([BLOOD_BZ2, "-t"], cdata)
        rd = run_bin([BLOOD_BZ2, "-d"], cdata)
        assert rt.returncode != 0, f"blood-bzip2 -t unexpectedly accepted {cname}"
        assert rd.returncode != 0, f"blood-bzip2 -d unexpectedly accepted {cname}"
        checks += 2
    print(f"Corruption rejection matrix ({len(corrupt_cases)} malformed inputs x [-t, -d]): OK")
    print(f"\nTOTAL DIFFERENTIAL CHECKS PASSED: {checks}")
    return checks


def run_benchmarks(payloads: list[tuple[str, bytes]]) -> None:
    bench_names = {"english_prose_80k", "json_records_120k", "macho_usr_bin_bzip2", "mixed_corpus_1mb"}
    bench_items = [(n, d) for n, d in payloads if n in bench_names]
    iters = 3

    print("\n=== Benchmarks: blood-bzip2 (pure Blood -O3) vs /usr/bin/bzip2 (-9) ===")
    print(
        f"{'Workload':22s} {'Size':>9s} {'Blood Comp':>11s} {'Sys Comp':>10s} "
        f"{'Blood Dec':>11s} {'Sys Dec':>10s} {'Ratio B/S':>13s}"
    )
    print("-" * 92)

    for name, raw in bench_items:
        mb = len(raw) / (1024.0 * 1024.0)

        # Warm up + measure compress (blood)
        comp_b = run_bin([BLOOD_BZ2, "-9"], raw).stdout
        t0 = time.perf_counter()
        for _ in range(iters):
            comp_b = run_bin([BLOOD_BZ2, "-9"], raw).stdout
        dt_bc = (time.perf_counter() - t0) / iters

        # Compress (sys)
        comp_s = run_bin([SYS_BZ2, "-9"], raw).stdout
        t0 = time.perf_counter()
        for _ in range(iters):
            comp_s = run_bin([SYS_BZ2, "-9"], raw).stdout
        dt_sc = (time.perf_counter() - t0) / iters

        # Decompress (blood)
        t0 = time.perf_counter()
        for _ in range(iters):
            out = run_bin([BLOOD_BZ2, "-d"], comp_s).stdout
            assert len(out) == len(raw)
        dt_bd = (time.perf_counter() - t0) / iters

        # Decompress (sys)
        t0 = time.perf_counter()
        for _ in range(iters):
            out = run_bin([SYS_BZ2, "-d"], comp_b).stdout
            assert len(out) == len(raw)
        dt_sd = (time.perf_counter() - t0) / iters

        rb = len(comp_b) / len(raw) * 100.0
        rs = len(comp_s) / len(raw) * 100.0
        print(
            f"{name:22s} {len(raw):9d} {mb / dt_bc:8.2f} MB/s {mb / dt_sc:7.2f} MB/s "
            f"{mb / dt_bd:8.2f} MB/s {mb / dt_sd:7.2f} MB/s {rb:5.2f}%/{rs:5.2f}%"
        )


def main() -> int:
    if not os.path.exists(BLOOD_BZ2):
        print(f"error: {BLOOD_BZ2} not found; build with `blood build --release --opt 3 -o ./blood-bzip2`", file=sys.stderr)
        return 1
    payloads = build_payloads()
    verify_differential(payloads)
    run_benchmarks(payloads)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
