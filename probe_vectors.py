#!/usr/bin/env python3
"""Compare Vector3 fields of live entities without writing game memory.

The offsets are from GCGEJOPPGAE in the 7.2.0 IL2CPP dump. A moving
field is only a candidate for the live position, not proof of its meaning.
"""
import argparse
import importlib.util
import math
import pathlib
import time


ROOT = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("diagnose_player", ROOT / "diagnose_player.py")
diag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diag)
live = diag.live

VECTOR_OFFSETS = (0x354, 0x3C8, 0x3D8, 0x3F0, 0x400)


def read_vectors(mem, ptr):
    found = {}
    for offset in VECTOR_OFFSETS:
        vec = mem.f3(ptr + offset)
        if live.valid_pos(vec):
            found[offset] = vec
    return found


def changes(before, after, minimum=0.05):
    events = []
    for ptr, (cid, fields) in after.items():
        old = before.get(ptr)
        if old is None or cid != old[0]:
            continue
        for offset, xyz in fields.items():
            prior = old[1].get(offset)
            if prior is None:
                continue
            distance = math.dist(xyz, prior)
            if minimum <= distance <= 5000:
                events.append((distance, ptr, cid, offset, xyz))
    return sorted(events, reverse=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int)
    parser.add_argument("--samples", type=int, default=30)
    parser.add_argument("--interval", type=float, default=1)
    args = parser.parse_args()
    if not 2 <= args.samples <= 600 or not 0.1 <= args.interval <= 60:
        parser.error("samples must be 2..600; interval 0.1..60")

    mem, pid = live.open_game(args.pid)
    if mem is None:
        parser.error("Game unavailable or /proc/PID/mem access denied")
    previous = {}
    summary = {}
    print(f"READ ONLY pid={pid} offsets={','.join(hex(v) for v in VECTOR_OFFSETS)}",
          flush=True)
    print("Stand still for 3 seconds, then walk continuously. Top changed fields follow.",
          flush=True)
    try:
        for i in range(args.samples):
            s = diag.snapshot(mem)
            if s is None:
                print(f"sample {i+1}: world unavailable", flush=True)
                previous = {}
            else:
                # Scan the whole current entity list: player+0x354 may be
                # stale and cannot safely be used to select nearby entities.
                selected = [s["player_ptr"], s["alternate_ptr"]]
                selected.extend(s["tracked"])
                readings = {}
                for ptr in dict.fromkeys(p for p in selected if p):
                    cid = mem.u32(ptr + live.ENT_CONFIGID)
                    readings[ptr] = (cid, read_vectors(mem, ptr))
                events = changes(previous, readings)
                print(f"sample {i+1:02d} entities={s['entity_count']} "
                      f"candidate_vectors={len(readings)} changed={len(events)}", flush=True)
                for distance, ptr, cid, offset, xyz in events[:10]:
                    print(f"  ptr={hex(ptr)} cid={cid} field={hex(offset)} "
                          f"delta={distance:.2f} pos={diag.fmt_pos(xyz)}", flush=True)
                for distance, ptr, cid, offset, _ in events:
                    item = summary.setdefault((ptr, cid, offset), [0, 0.0])
                    item[0] += 1
                    item[1] += distance
                previous = readings
            if i + 1 < args.samples:
                time.sleep(args.interval)
    except KeyboardInterrupt:
        print("Stopped")
    finally:
        print("\nMOVING VECTOR FIELDS (ranked by repeated changes):")
        for (ptr, cid, offset), (count, meters) in sorted(
            summary.items(), key=lambda item: (item[1][0], item[1][1]), reverse=True
        )[:25]:
            print(f"  ptr={hex(ptr)} cid={cid} field={hex(offset)} "
                  f"samples={count} accumulated_delta={meters:.1f}")
        if not summary:
            print("  None detected in the sampled fields; live position may be elsewhere.")
        mem.f.close()


if __name__ == "__main__":
    main()
