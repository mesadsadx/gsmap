#!/usr/bin/env python3
"""fetch_points.py — выгрузить интерактивную карту Teyvat (map_id=2) в web/.

Тянет три вещи и кладёт их рядом с ридером:

    web/points.json      точки в МИРОВЫХ координатах (та же система, что player.json)
    web/icons/<id>.png   иконки всех категорий (719 штук)
    web/labels.json      дерево категорий: группа -> лист -> {имя, иконка}

Данные берутся из публичного API HoYoverse и НЕ распространяются с репозиторием
(см. NOTICE). Запускать локально.

    python3 fetch_points.py                      # ru-независимо: en-us
    python3 fetch_points.py --lang zh-cn
    python3 fetch_points.py --from-points raw.json --from-tree tree.json
    python3 fetch_points.py --no-icons           # только точки

Ключ точки `i` (id из API) стабилен между патчами — по нему фронт помнит,
что уже собрано.
"""
import argparse, json, os, sys, time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

HOST = "https://sg-public-api.hoyolab.com/common/map_user/ys_obc/v1/map"
API_POINTS = HOST + "/point/list?map_id=2&app_sn=ys_obc&lang={lang}"
API_TREE = HOST + "/label/tree?map_id=2&app_sn=ys_obc&lang={lang}"
HDR = {"User-Agent": "Mozilla/5.0", "Referer": "https://act.hoyolab.com/"}
HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")
ICONS = os.path.join(WEB, "icons")

# gist (patch 1.6, 1:1): x_pos = -wz - 749.9086 ; y_pos = -wx + 2329.9358
def to_world(x_pos, y_pos):
    return round(-y_pos + 2329.9357585906982, 2), round(-x_pos - 749.9086303710938, 2)


def fetch(url, tries=6):
    import subprocess
    import urllib.request
    last = None
    for _ in range(tries):
        try:
            req = urllib.request.Request(url, headers=HDR)
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            last = e
            time.sleep(1.5)
    try:
        out = subprocess.check_output(
            ["curl", "-sS", "--compressed", "-m", "180",
             "-A", HDR["User-Agent"], "-e", HDR["Referer"], url])
        return json.loads(out.decode("utf-8", "replace"))
    except Exception as e:
        raise RuntimeError(f"fetch failed: urllib={last} curl={e}")


def fetch_bytes(url, tries=4):
    import urllib.request
    last = None
    for _ in range(tries):
        try:
            req = urllib.request.Request(url, headers=HDR)
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception as e:
            last = e
            time.sleep(1.0)
    raise RuntimeError(f"icon failed: {url}: {last}")


def flatten(tree):
    """tree -> {leaf_id: {n: name, g: group_id}}, {group_id: name}"""
    leaves, groups = {}, {}
    for g in tree:
        groups[g["id"]] = g["name"]
        for c in (g.get("children") or []):
            leaves[c["id"]] = {"n": c["name"], "g": g["id"],
                               "i": c.get("icon") or ""}
    return leaves, groups


def download_icons(leaves, used, workers=16):
    os.makedirs(ICONS, exist_ok=True)
    todo = []
    for lid in sorted(used):
        leaf = leaves.get(lid)
        if not leaf or not leaf.get("i"):
            continue
        dst = os.path.join(ICONS, f"{lid}.png")
        if os.path.exists(dst) and os.path.getsize(dst) > 0:
            continue
        todo.append((leaf["i"], dst))
    if not todo:
        return 0, 0
    ok = bad = 0

    def one(job):
        url, dst = job
        try:
            data = fetch_bytes(url)
            if not data:
                return False
            tmp = dst + ".part"
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, dst)
            return True
        except Exception:
            return False

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for r in ex.map(one, todo):
            ok += 1 if r else 0
            bad += 0 if r else 1
    return ok, bad


def normalize_icons(max_px=48, workers=16):
    """Иконки с CDN приходят ~128 px и весят ~100 КБ каждая. На 719 штук это 73 МБ
    и заметная просадка при первой отрисовке. Даунскейл до max_px и перезапись."""
    try:
        from PIL import Image
    except ImportError:
        return 0
    todo = [f for f in os.listdir(ICONS) if f.endswith(".png")]
    done = 0

    def one(name):
        path = os.path.join(ICONS, name)
        try:
            with Image.open(path) as im:
                if max(im.size) <= max_px:
                    return False
                im = im.convert("RGBA")
                im.thumbnail((max_px, max_px), Image.LANCZOS)
                im.save(path, "PNG", optimize=True)
            return True
        except Exception:
            return False

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for r in ex.map(one, todo):
            done += 1 if r else 0
    return done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", default="en-us")
    ap.add_argument("--out", default=os.path.join(WEB, "points.json"))
    ap.add_argument("--from-points", dest="src_points", help="сохранённый ответ point/list")
    ap.add_argument("--from-tree", dest="src_tree", help="сохранённый ответ label/tree")
    ap.add_argument("--no-icons", action="store_true")
    ap.add_argument("--icon-px", type=int, default=48, help="макс. сторона иконки, px")
    a = ap.parse_args()

    if a.src_points:
        d = json.load(open(a.src_points, encoding="utf-8"))
    else:
        d = fetch(API_POINTS.format(lang=a.lang))
    if a.src_tree:
        t = json.load(open(a.src_tree, encoding="utf-8"))
    else:
        t = fetch(API_TREE.format(lang=a.lang))

    data = d.get("data", {})
    pl = data.get("point_list", [])
    if not pl:
        print("ERR: пустой point_list", file=sys.stderr)
        return 1
    tree = t.get("data", {}).get("tree", [])
    if not tree:
        print("ERR: пустое дерево категорий", file=sys.stderr)
        return 1

    leaves, groups = flatten(tree)
    pts = []
    for p in pl:
        xp, yp = p.get("x_pos"), p.get("y_pos")
        if xp is None or yp is None:
            continue
        wx, wz = to_world(float(xp), float(yp))
        pts.append({
            "i": p.get("id"),
            "wx": wx, "wz": wz,
            "l": p.get("label_id"),
            "a": p.get("area_id"),
            "z": p.get("z_level", 0),
        })

    used = {x["l"] for x in pts}
    labels = {str(lid): leaves[lid] for lid in used if lid in leaves}
    missing = sorted(lid for lid in used if lid not in leaves)
    if missing:
        print(f"WARN: {len(missing)} меток без описания в дереве: {missing[:8]}",
              file=sys.stderr)

    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    payload = {
        "v": 2,
        "lang": a.lang,
        "groups": {str(k): v for k, v in groups.items()},
        "labels": labels,
        "points": pts,
    }
    json.dump(payload, open(a.out, "w", encoding="utf-8"),
              ensure_ascii=False, separators=(",", ":"))
    json.dump(payload["groups"], open(os.path.join(WEB, "groups.json"), "w",
                                      encoding="utf-8"), ensure_ascii=False)
    print(f"wrote {len(pts)} points, {len(labels)} labels, {len(groups)} groups -> {a.out}")

    if not a.no_icons:
        ok, bad = download_icons(leaves, used)
        shrunk = normalize_icons(a.icon_px)
        have = sum(1 for lid in used if os.path.exists(os.path.join(ICONS, f"{lid}.png")))
        print(f"icons: +{ok} new, {bad} failed, {shrunk} ужато до {a.icon_px}px, "
              f"{have}/{len(used)} on disk -> {ICONS}")

    print("area_id:", dict(Counter(x["a"] for x in pts)))
    print("z_level:", dict(Counter(x["z"] for x in pts)))
    print("top labels:", [(labels[str(k)]["n"], v) for k, v in
                          Counter(x["l"] for x in pts).most_common(8)
                          if str(k) in labels])
    return 0


if __name__ == "__main__":
    sys.exit(main())
