#!/usr/bin/env python3
"""Read-only player pointer diagnostic for Genshin 7.2.0.

Samples the manager player pointer, the entity-list membership and positions.
Does NOT write game memory or modify player.json/markers.json.

Run while walking/teleporting:
    python3 diagnose_player.py --samples 30 --interval 1
"""
import argparse
import importlib.util
import math
import pathlib
import time


ROOT = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("gsmap_live", ROOT / "gsmap-live.py")
live = importlib.util.module_from_spec(spec)
spec.loader.exec_module(live)


def snapshot(mem):
    arena = mem.u64(mem.base + live.ARENA_SLOT)
    if not arena:
        return None
    managers_ptr = mem.u64(arena + live.OFF_INLEVEL)
    if not managers_ptr:
        return None
    managers = mem.list_of(managers_ptr)
    mgr = next((p for p in managers if mem.klass_name(p) == live.MGR_NAME), None)
    if not mgr:
        return None
    player_ptr = mem.u64(mgr + live.OFF_PLAYER)
    # Assembly-CSharp.txt (7.2.0): LFEMMJADHPE+0x120 is another
    # GCGEJOPPGAE reference. Its meaning has NOT yet been established.
    alternate_ptr = mem.u64(mgr + 0x120)
    entities_ptr = mem.u64(mgr + live.OFF_ENTITIES)
    entities = mem.list_of(entities_ptr) if entities_ptr else []
    pos = mem.f3(player_ptr + live.ENT_POS) if player_ptr else None
    if not live.valid_pos(pos):
        pos = None
    player_cid = mem.u32(player_ptr + live.ENT_CONFIGID) if player_ptr else None
    alternate_pos = mem.f3(alternate_ptr + live.ENT_POS) if alternate_ptr else None
    if not live.valid_pos(alternate_pos):
        alternate_pos = None
    alternate_cid = mem.u32(alternate_ptr + live.ENT_CONFIGID) if alternate_ptr else None
    positions = []
    tracked = {}
    for ptr in entities:
        p = mem.f3(ptr + live.ENT_POS)
        if live.valid_pos(p) and not all(abs(v) < 0.01 for v in p):
            positions.append((ptr, p))
            tracked[ptr] = (mem.u32(ptr + live.ENT_CONFIGID), p)
    nearest = []
    if pos:
        nearest = sorted(
            ((math.dist(pos, p), ptr, p) for ptr, p in positions if ptr != player_ptr),
            key=lambda row: row[0],
        )[:3]
    return {
        "manager": mgr, "player_ptr": player_ptr, "player_cid": player_cid,
        "player_pos": pos, "in_list": player_ptr in entities,
        "alternate_ptr": alternate_ptr, "alternate_pos": alternate_pos,
        "alternate_cid": alternate_cid, "alternate_in_list": alternate_ptr in entities,
        "entity_count": len(entities), "nearest": nearest, "tracked": tracked,
    }


def update_motion(motion, previous, current):
    """Accumulate displacement for pointers seen in consecutive snapshots."""
    if not previous or not current:
        return []
    changed = []
    for ptr, (cid, pos) in current["tracked"].items():
        old = previous["tracked"].get(ptr)
        if old is None or old[0] != cid:
            continue
        dist = math.dist(pos, old[1])
        if dist < 0.05:
            continue
        item = motion.setdefault(ptr, {"cid": cid, "meters": 0.0, "moves": 0,
                                       "first": old[1], "last": pos})
        item["meters"] += dist
        item["moves"] += 1
        item["last"] = pos
        changed.append((dist, ptr, cid, pos))
    return sorted(changed, reverse=True)


def fmt_ptr(ptr):
    return hex(ptr) if ptr else "NULL"


def fmt_pos(pos):
    return "({:.2f}, {:.2f}, {:.2f})".format(*pos) if pos else "INVALID"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pid", type=int, help="Optional game PID (auto-detect by default)")
    ap.add_argument("--samples", type=int, default=30)
    ap.add_argument("--interval", type=float, default=1.0)
    args = ap.parse_args()
    if not 1 <= args.samples <= 3600 or not 0.1 <= args.interval <= 60:
        ap.error("samples must be 1..3600 and interval 0.1..60")

    mem, pid = live.open_game(args.pid)
    if mem is None:
        ap.error("Game process is unavailable; check PID and /proc permissions")
    print(f"READ-ONLY diagnostic: pid={pid}, base={fmt_ptr(mem.base)}", flush=True)
    print("Walk/teleport during sampling. Unchanged position alone is not an error.", flush=True)
    previous = None
    motion = {}
    try:
        for i in range(args.samples):
            current = snapshot(mem)
            stamp = time.strftime("%H:%M:%S")
            if current is None:
                print(f"[{stamp}] #{i+1}: no world/manager", flush=True)
            else:
                pos = current["player_pos"]
                old = previous["player_pos"] if previous else None
                delta = math.dist(pos, old) if pos and old else None
                change = f"delta={delta:.2f}m" if delta is not None else "delta=unknown"
                print(
                    f"[{stamp}] #{i+1} manager={fmt_ptr(current['manager'])} "
                    f"player={fmt_ptr(current['player_ptr'])} "
                    f"cid={current['player_cid']} in_entity_list={current['in_list']} "
                    f"pos={fmt_pos(pos)} {change} "
                    f"entities={current['entity_count']}", flush=True,
                )
                alt_old = previous["alternate_pos"] if previous else None
                alt_pos = current["alternate_pos"]
                alt_delta = math.dist(alt_pos, alt_old) if alt_pos and alt_old else None
                print(f"    manager+0x120={fmt_ptr(current['alternate_ptr'])} "
                      f"cid={current['alternate_cid']} "
                      f"in_entity_list={current['alternate_in_list']} "
                      f"pos={fmt_pos(alt_pos)} "
                      f"delta={f'{alt_delta:.2f}m' if alt_delta is not None else 'unknown'}",
                      flush=True)
                for dist, ptr, entity_pos in current["nearest"]:
                    print(f"    entity={fmt_ptr(ptr)} distance={dist:.1f}m "
                          f"pos={fmt_pos(entity_pos)}", flush=True)
                changed = update_motion(motion, previous, current)
                if changed:
                    print(f"    MOVING {len(changed)} entities (top 5 per sample):", flush=True)
                    for dist, ptr, cid, entity_pos in changed[:5]:
                        print(f"      ptr={fmt_ptr(ptr)} cid={cid} moved={dist:.2f}m "
                              f"pos={fmt_pos(entity_pos)}", flush=True)
            previous = current
            if i + 1 < args.samples:
                time.sleep(args.interval)
    except KeyboardInterrupt:
        print("Stopped")
    finally:
        print("\nTOP MOVERS (same pointer and configID across adjacent samples):")
        ranked = sorted(motion.items(), key=lambda row: (row[1]["moves"], row[1]["meters"]),
                        reverse=True)
        for ptr, item in ranked[:20]:
            print(f"  ptr={fmt_ptr(ptr)} cid={item['cid']} "
                  f"moving_samples={item['moves']} distance={item['meters']:.1f}m "
                  f"first={fmt_pos(item['first'])} last={fmt_pos(item['last'])}")
        if not ranked:
            print("  No moving entities observed. Try walking for the entire sample window.")
        mem.f.close()


if __name__ == "__main__":
    main()
