#!/usr/bin/env python3
"""Measure UDS download time and throughput into slot 2 on vcan.

For each ISO-TP flow-control setting of the firmware (block size BS and
STmin that the server puts in its flow-control frames, set with the
native_sim options -uds_bs / -uds_stmin) the DUT is started fresh, put in
the programming session and unlocked; then a pseudo-random test image is
erased + downloaded + verified (CRC-32) a few times per image size.

Measured (host wall clock unless noted):
  erase_s      RoutineControl 0xFF00 request to its final response
  transfer_s   RequestDownload request to the RequestTransferExit response
               (includes the server's read-back CRC check)
  transfer_dut_s  the same span on the DUT clock (fixture truth)
Computed, not measured:
  frames       CAN frames of the transfer (SF/FF/CF/FC per ISO 15765-2)
  bus_500k_s   frames x 111 bit / 500 kbit/s (8-byte classic frames without
               stuff bits): what a 500 kbit/s bus alone would need
  stmin_floor_s  consecutive-frame gaps x STmin: what STmin alone forces

vcan has no bit timing, so the measured numbers show the software path
(python-can, can-isotp, the Zephyr ISO-TP stack, flash simulator writes),
not a physical bus.

    tools/run_uds_bench.py --can-if vcan_uds0 --out results/uds/bench
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import platform
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from hilstation.dut.motor_dut import MotorControllerDut  # noqa: E402
from hilstation.dut.uds_tester import (  # noqa: E402
    SLOT2_ADDR,
    UdsTester,
    crc32,
    make_test_image,
    security_key,
)

EXE = ROOT / "build" / "dut" / "zephyr" / "zephyr.exe"
FRAME_BITS = 111  # 8-byte classic CAN data frame incl. 3-bit IFS, no stuff bits
BITRATE = 500_000

# (BS, STmin ms, image sizes in KiB)
MATRIX = [
    (0, 0, (64, 256)),
    (8, 0, (64, 256)),
    (32, 0, (64, 256)),
    (8, 1, (64, 256)),
    (8, 5, (64,)),
]


def isotp_frames(payload_len: int, bs: int) -> tuple[int, int, int]:
    """(frames, consecutive frames, CF gaps that STmin applies to) for one
    request of payload_len bytes and its single-frame response."""
    if payload_len <= 7:
        return 2, 0, 0
    cfs = math.ceil((payload_len - 6) / 7)
    fcs = 1 if bs == 0 else 1 + (cfs - 1) // bs
    # STmin applies between consecutive frames; the first CF of each block
    # follows a flow-control frame instead
    gaps = cfs - fcs
    return 1 + cfs + fcs + 1, cfs, max(gaps, 0)


def transfer_model(size: int, block_len: int, bs: int, stmin_ms: int) -> dict:
    frames, _, gaps = isotp_frames(11, bs)   # RequestDownload (11 bytes, segmented)
    left = size
    while left > 0:
        n = min(block_len, left)
        f, _, g = isotp_frames(n + 2, bs)
        frames += f
        gaps += g
        left -= n
    frames += 2                    # RequestTransferExit + response (single frames)
    return {"frames": frames, "bus_500k_s": frames * FRAME_BITS / BITRATE,
            "stmin_floor_s": gaps * stmin_ms / 1000.0}


def _enter_programming(uds) -> None:
    for s in (0x01, 0x03, 0x02):   # leaving programming also aborts an open download
        assert uds.session(s).positive
    seed = uds.request(b"\x27\x01")
    key = security_key(int.from_bytes(seed.data[2:6], "big"))
    assert uds.request(b"\x27\x02" + key.to_bytes(4, "big")).positive


def run_config(can_if: str, bs: int, stmin: int, sizes, reps: int, log) -> list[dict]:
    dut = MotorControllerDut.launch_native_sim(
        EXE, can_if=can_if, vm=12.0, extra_args=[f"-uds_bs={bs}", f"-uds_stmin={stmin}"])
    rows = []
    try:
        dut.wait_boot()
        st = dut.uds_status()
        assert (st["bs"], st["stmin"]) == (bs, stmin), st
        with UdsTester(can_if) as uds:
            _enter_programming(uds)
            for kib in sizes:
                image = make_test_image(kib * 1024, seed=kib)
                for rep in range(1, reps + 1):
                    uds.request(b"\x3E\x80")
                    err0 = dut.uds_status()["isotp_rx_err"]
                    row = {"bs": bs, "stmin_ms": stmin, "size_kib": kib, "rep": rep}
                    try:
                        res = uds.download(SLOT2_ADDR, image, dut_clock=dut.sim_time)
                    except RuntimeError as e:
                        # e.g. a TransferData request lost in the ISO-TP layer:
                        # no response within P2
                        row.update({"crc_ok": False, "error": str(e).strip() or repr(e)})
                        rows.append(row)
                        time.sleep(1.5)   # let the server's N_Cr (1 s) timeout run out
                        row["isotp_rx_err"] = dut.uds_status()["isotp_rx_err"] - err0
                        log(f"BS {bs:2d} STmin {stmin} ms  {kib:3d} KiB  rep {rep}: FAILED {e} "
                            f"(server ISO-TP rx errors +{row['isotp_rx_err']})")
                        _enter_programming(uds)
                        continue
                    ok = res.exit_reply.positive and \
                        int.from_bytes(res.exit_reply.data[1:5], "big") == crc32(image)
                    state = uds.slot2_status()
                    model = transfer_model(res.size, res.block_len, bs, stmin)
                    row.update({
                        "block_len": res.block_len, "blocks": res.blocks,
                        "erase_s": round(res.erase_s, 4), "erase_0x78": res.erase_pending,
                        "transfer_s": round(res.transfer_s, 4),
                        "transfer_dut_s": round(res.t_dut_transfer_s, 4),
                        "throughput_kib_s": round(res.throughput_kib_s, 2),
                        "exit_0x78": res.exit_reply.pending,
                        "crc_ok": ok and state[0] == 3,
                        "frames": model["frames"],
                        "bus_500k_s": round(model["bus_500k_s"], 4),
                        "stmin_floor_s": round(model["stmin_floor_s"], 4),
                        "isotp_rx_err": dut.uds_status()["isotp_rx_err"] - err0,
                        "error": "",
                    })
                    rows.append(row)
                    log(f"BS {bs:2d} STmin {stmin} ms  {kib:3d} KiB  rep {rep}: "
                        f"{row['transfer_s']:.3f} s ({row['throughput_kib_s']:.1f} KiB/s), "
                        f"DUT {row['transfer_dut_s']:.3f} s, erase {row['erase_s']:.3f} s, "
                        f"CRC {'ok' if row['crc_ok'] else 'FAIL'}")
    finally:
        dut.close()
    return rows


def summarize(rows: list[dict]) -> list[dict]:
    out = []
    keys = sorted({(r["size_kib"], r["bs"], r["stmin_ms"]) for r in rows})
    for kib, bs, stmin in keys:
        allg = [r for r in rows if (r["size_kib"], r["bs"], r["stmin_ms"]) == (kib, bs, stmin)]
        g = [r for r in allg if r["crc_ok"]]
        s = {"size_kib": kib, "bs": bs, "stmin_ms": stmin, "reps": len(allg), "ok": len(g),
             "errors": sorted({re.sub(r"TransferData \d+", "TransferData", r["error"])
                               for r in allg if r.get("error")})}
        if g:
            t = [r["transfer_s"] for r in g]
            s.update({
                "transfer_s_median": round(statistics.median(t), 3),
                "transfer_s_min": round(min(t), 3), "transfer_s_max": round(max(t), 3),
                "throughput_kib_s_median": round(kib / statistics.median(t), 1),
                "transfer_dut_s_median": round(statistics.median(r["transfer_dut_s"] for r in g),
                                               3),
                "erase_s_median": round(statistics.median(r["erase_s"] for r in g), 3),
                "frames": g[0]["frames"],
                "bus_500k_s": round(g[0]["bus_500k_s"], 3),
                "bus_500k_kib_s": round(kib / g[0]["bus_500k_s"], 1),
                "stmin_floor_s": round(g[0]["stmin_floor_s"], 3),
            })
        out.append(s)
    return out


def write_md(summary: list[dict], meta: dict, path: Path) -> None:
    lines = [
        "# UDS download into slot 2 on vcan: time and throughput",
        "",
        f"Measured {meta['date_utc']} on {meta['host']} with `{meta['command']}`.",
        "Zephyr native_sim firmware, virtual CAN (vcan, no bit timing), python-can +",
        "can-isotp + udsoncan tester. Each row: median of "
        f"{meta['reps']} downloads (erase, RequestDownload, TransferData x n, "
        "RequestTransferExit with CRC-32 read-back check).",
        "",
        "| image | BS | STmin | transfer (median, min-max) | throughput | DUT clock | erase | "
        "frames | 500 kbit/s bus alone (computed) | STmin floor (computed) | CRC ok |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in summary:
        if not s["ok"]:
            lines.append(f"| {s['size_kib']} KiB | {s['bs']} | {s['stmin_ms']} ms | "
                         f"all {s['reps']} downloads failed | | | | | | | "
                         f"0/{s['reps']} |")
            continue
        lines.append(
            f"| {s['size_kib']} KiB | {s['bs']} | {s['stmin_ms']} ms | "
            f"{s['transfer_s_median']:.3f} s "
            f"({s['transfer_s_min']:.3f}-{s['transfer_s_max']:.3f}) | "
            f"{s['throughput_kib_s_median']:.1f} KiB/s | {s['transfer_dut_s_median']:.3f} s | "
            f"{s['erase_s_median']:.3f} s | {s['frames']} | "
            f"{s['bus_500k_s']:.3f} s ({s['bus_500k_kib_s']:.1f} KiB/s) | "
            f"{s['stmin_floor_s']:.3f} s | {s['ok']}/{s['reps']} |")
    lines += [
        "",
        "Transfer = RequestDownload request to RequestTransferExit response, host wall",
        "clock. DUT clock = the same span on the firmware's simulated clock. Erase",
        "includes the modelled 20 ms per 4 KiB block (CONFIG_MOTOR_UDS_ERASE_DELAY_MS).",
        "The two computed columns are not measurements: frames x 111 bit at 500 kbit/s",
        "(8-byte frames, no stuff bits) and consecutive-frame gaps x STmin.",
        "STmin is applied by the tester (can-isotp) on the host clock. native_sim paces",
        "its simulated clock to real time but falls behind when the host is busy, so",
        "the DUT-clock column can come out below the STmin floor in the long runs.",
        "Medians are over the downloads that passed; failed downloads are listed below.",
        "",
    ]
    for s in summary:
        for e in s["errors"]:
            lines.append(f"- {s['size_kib']} KiB, BS {s['bs']}, STmin {s['stmin_ms']} ms: "
                         f"{s['reps'] - s['ok']} of {s['reps']} failed: `{e}`")
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def plot(summary: list[dict], path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    sizes = sorted({s["size_kib"] for s in summary})
    fig, axes = plt.subplots(1, len(sizes), figsize=(5.2 * len(sizes), 3.4), sharex=True)
    axes = [axes] if len(sizes) == 1 else list(axes)
    xmax = max(s["throughput_kib_s_median"] for s in summary if s["ok"]) * 1.25
    for ax, kib in zip(axes, sizes):
        g = [s for s in summary if s["size_kib"] == kib and s["ok"]]
        labels = [f"BS {s['bs']}, STmin {s['stmin_ms']} ms" for s in g]
        vals = [s["throughput_kib_s_median"] for s in g]
        y = range(len(g))
        ax.barh(list(y), vals, height=0.6, color="#257de0")
        for yi, v, s in zip(y, vals, g):
            failed = s["reps"] - s["ok"]
            note = f"  ({failed} of {s['reps']} failed)" if failed else ""
            ax.text(v + xmax * 0.01, yi, f"{v:.1f}{note}", va="center", fontsize=9,
                    color="#191919")
        ax.set_yticks(list(y), labels, fontsize=9, color="#191919")
        ax.invert_yaxis()
        ax.set_xlim(0, xmax)
        ax.set_title(f"{kib} KiB image", fontsize=10, color="#191919", loc="left")
        ax.set_xlabel("median throughput [KiB/s], host wall clock", fontsize=9,
                      color="#666666")
        ax.grid(axis="x", color="#e5e5e5", linewidth=0.8)
        ax.set_axisbelow(True)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.tick_params(colors="#666666", labelsize=9, length=0)
    fig.suptitle("UDS download into slot 2 over ISO-TP on vcan (Zephyr native_sim)",
                 fontsize=10, color="#191919", x=0.01, ha="left")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--can-if", default="vcan0")
    ap.add_argument("--out", default="out/uds_bench")
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--quick", action="store_true", help="64 KiB, BS 8 STmin 0 only (CI)")
    ap.add_argument("--only-bs", type=int, default=None, help="run one block size only")
    ap.add_argument("--render-only", action="store_true",
                    help="rewrite throughput.md/.png from throughput.json in --out")
    args = ap.parse_args()
    if args.render_only:
        data = json.loads((Path(args.out) / "throughput.json").read_text(encoding="utf-8"))
        write_md(data["summary"], data["meta"], Path(args.out) / "throughput.md")
        plot(data["summary"], Path(args.out) / "throughput.png")
        return 0
    if not EXE.exists():
        print(f"{EXE} missing (firmware/build_dut.sh)", file=sys.stderr)
        return 2
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    matrix = [(8, 0, (64,))] if args.quick else MATRIX
    if args.only_bs is not None:
        matrix = [m for m in matrix if m[0] == args.only_bs]
    rows: list[dict] = []
    t0 = time.monotonic()
    for bs, stmin, sizes in matrix:
        rows += run_config(args.can_if, bs, stmin, sizes, args.reps, print)
    summary = summarize(rows)
    meta = {
        "date_utc": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
        "host": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python": platform.python_version(),
        "command": "tools/run_uds_bench.py " + " ".join(sys.argv[1:]),
        "reps": args.reps, "can_if": args.can_if, "frame_bits": FRAME_BITS,
        "bitrate_for_computed_columns": BITRATE, "wall_s": round(time.monotonic() - t0, 1),
    }
    with open(out / "throughput.csv", "w", newline="", encoding="utf-8") as fh:
        fields = list(dict.fromkeys(k for r in rows for k in r))
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    (out / "throughput.json").write_text(json.dumps({"meta": meta, "summary": summary},
                                                    indent=1), encoding="utf-8")
    write_md(summary, meta, out / "throughput.md")
    plot(summary, out / "throughput.png")
    bad = [r for r in rows if not r["crc_ok"]]
    print(f"{len(rows)} downloads, {len(bad)} CRC failures, {meta['wall_s']} s -> {out}")
    # the full matrix records failed downloads as results; --quick (CI) must pass
    return 1 if bad and args.quick else 0


if __name__ == "__main__":
    sys.exit(main())
