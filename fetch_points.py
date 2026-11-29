#!/usr/bin/env python3
"""fetch_points.py — выгрузить точки интерактивной карты (map_id=2) в web/points.json.

Точки конвертируются в МИРОВЫЕ координаты (ту же систему, что player.json/markers.json),
чтобы веб-карта проецировала их тем же transform, что и живые сущности.

Данные берутся из публичного API HoYoverse и НЕ распространяются с репозиторием
(см. NOTICE). Запускать локально.

    python3 fetch_points.py
    python3 fetch_points.py --lang en-us --out web/points.json
"""
import argparse, json, os, subprocess, sys, time
from collections import Counter

API = ("https://api-takumi.mihoyo.com/common/map_user/ys_obc/v1/map/point/list"
       "?map_id=2&app_sn=ys_obc&lang={lang}")
HDR = {"User-Agent": "Mozilla/5.0", "Referer": "https://webstatic.mihoyo.com/"}
HERE = os.path.dirname(os.path.abspath(__file__))

# gist (patch 1.6, 1:1): x_pos = -wz - 749.9086 ; y_pos = -wx + 2329.9358
def to_world(x_pos, y_pos):
    return round(-y_pos + 2329.9357585906982, 2), round(-x_pos - 749.9086303710938, 2)


def fetch(url):
    import urllib.request
    last = None
    for _ in range(6):
        try:
            req = urllib.request.Request(url, headers=HDR)
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            last = e
            time.sleep(1.5)
    try:
        out = subprocess.check_output(
            ["curl", "-sS", "--compressed", "-m", "120",
             "-A", HDR["User-Agent"], "-e", HDR["Referer"], url])
        return json.loads(out.decode("utf-8", "replace"))
    except Exception as e:
        raise RuntimeError(f"fetch failed: urllib={last} curl={e}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", default="zh-cn")
    ap.add_argument("--out", default=os.path.join(HERE, "web", "points.json"))
    ap.add_argument("--from", dest="src", help="читать сохранённый ответ API вместо сети")
    a = ap.parse_args()

    d = json.load(open(a.src, encoding="utf-8")) if a.src else fetch(API.format(lang=a.lang))
    data = d.get("data", {})
    pl = data.get("point_list", [])
    ll = data.get("label_list", [])
    if not pl:
        print("ERR: пустой point_list", file=sys.stderr)
        sys.exit(1)

    labels = {str(l.get("id")): l.get("name") for l in ll if l.get("id") is not None}
    pts = []
    for p in pl:
        xp, yp = p.get("x_pos"), p.get("y_pos")
        if xp is None or yp is None:
            continue
        wx, wz = to_world(float(xp), float(yp))
        pts.append({
            "wx": wx, "wz": wz,
            "l": p.get("label_id"),
            "a": p.get("area_id"),
            "z": p.get("z_level", 0),
        })

    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump({"labels": labels, "points": pts},
              open(a.out, "w", encoding="utf-8"), ensure_ascii=False)
    print(f"wrote {len(pts)} points, {len(labels)} labels -> {a.out}")
    print("area_id:", dict(Counter(x["a"] for x in pts)))
    print("z_level:", dict(Counter(x["z"] for x in pts)))
    print("top labels:", [(labels.get(str(k)), v) for k, v in
                          Counter(x["l"] for x in pts).most_common(10)])


if __name__ == "__main__":
    main()
