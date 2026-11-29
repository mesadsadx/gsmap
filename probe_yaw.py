#!/usr/bin/env python3
"""probe_yaw.py — живая проверка курса, только чтение.

Сравнивает yaw из фокуса камеры (ALBPNDBDGPM+0x20C) с направлением реального
шага: персонаж бежит туда, куда смотрит камера, поэтому на каждом шаге разница
должна быть около нуля. Если медиана около 180° — знак в yaw_from_camera
перевёрнут.

    python3 probe_yaw.py            # 20 секунд, ходи в четырёх направлениях
    python3 probe_yaw.py --sec 60

В память игры не пишет: только pread() по /proc/<pid>/mem.
"""
import argparse
import importlib.util
import math
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("gsmap_live",
                                              os.path.join(HERE, "gsmap-live.py"))
live = importlib.util.module_from_spec(spec)
spec.loader.exec_module(live)


def wrap(a):
    return (a + 540.0) % 360.0 - 180.0


def anchor_pair(m):
    arena = m.u64(m.base + live.ARENA_SLOT)
    if not arena:
        return None, None
    for g in m.list_of(m.u64(arena + live.OFF_INLEVEL)):
        if m.klass_name(g) == live.ANCHOR_MGR:
            return m.f3(g + live.ANCHOR_OFF), m.f3(g + live.ANCHOR_CAM)
    return None, None


def main():
    ap = argparse.ArgumentParser(description="проверка знака курса (read-only)")
    ap.add_argument("--sec", type=float, default=20.0, help="сколько секунд слушать")
    ap.add_argument("--step", type=float, default=0.5, help="минимальный шаг, ед.")
    ap.add_argument("--hz", type=float, default=16.0, help="частота выборки")
    args = ap.parse_args()

    pid = live.find_pid()
    m = live.Mem(pid)
    print(f"pid {pid}, база {hex(m.base)}")
    print(f"слушаю {args.sec:.0f} с — иди в четырёх направлениях")

    # Накопительная база шага: не сравниваем только соседние тики,
    # иначе при 16 Гц и медленной ходьбе каждый delta может быть < --step.
    segment_start = None
    last_anchor = None
    last_motion_ts = time.monotonic()
    samples = []
    t_end = time.time() + args.sec
    while time.time() < t_end:
        p, c = anchor_pair(m)
        now = time.monotonic()
        if p and c and not live.is_zero(p):
            if last_anchor is not None:
                tick_dx, tick_dz = p[0] - last_anchor[0], p[2] - last_anchor[2]
                if math.hypot(tick_dx, tick_dz) >= 0.02:
                    last_motion_ts = now
            last_anchor = p

            # После остановки начинаем новый отрезок, чтобы не смешивать
            # направление предыдущего прохода с новым направлением.
            if segment_start is None or now - last_motion_ts > 0.75:
                segment_start = p

            dx, dz = p[0] - segment_start[0], p[2] - segment_start[2]
            if math.hypot(dx, dz) >= args.step:
                move = math.degrees(math.atan2(dx, dz))
                cam = live.yaw_from_camera(p, c)
                if cam is not None:
                    samples.append((move, cam, wrap(move - cam)))
                segment_start = p
        time.sleep(1.0 / max(1.0, args.hz))

    if not samples:
        print("шагов не было: стой и иди, а не телепортируйся")
        return 1

    diffs = [s[2] for s in samples]
    med = statistics.median(diffs)
    print(f"\nшагов: {len(diffs)}   медиана(шаг - курс) = {med:+.1f}°")
    print(f"разброс: {statistics.pstdev(diffs):.1f}°")

    buckets = {}
    for move, cam, d in samples:
        k = int(round(d / 30.0)) * 30
        buckets[k] = buckets.get(k, 0) + 1
    for k in sorted(buckets):
        print(f"  {k:+4d}°  {'#' * buckets[k]}")

    ok = abs(med) <= 25.0
    flipped = abs(abs(med) - 180.0) <= 25.0
    if ok:
        print("\nзнак верный: курс совпадает с направлением шага")
    elif flipped:
        print("\nЗНАК ПЕРЕВЁРНУТ: медиана около 180°, правь yaw_from_camera")
    else:
        print("\nнеоднозначно: слишком мало шагов или персонаж крутится на месте")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
