#!/usr/bin/env python3
"""
probe_quest.py — разовый read-only зонд по квестам Genshin 7.x.

Показывает, какой квест сейчас в фокусе и в каком он состоянии, не трогая игру:
только pread() по /proc/<pid>/mem.

Чтение живёт в gsmap-live.py (класс QuestWatch) — здесь только вывод. Держать
вторую копию разбора памяти в отдельном файле уже пробовали: она разошлась с
ридером на форме массива прогресса и молча отдавала пустые списки.

Цепочка, подтверждённая на живой сборке:

    arena               = u64(base + 0x586B480)
    ActorManager        = элемент реестра in-level/global по имени класса
    questActorDic       = u64(ActorManager + 0x30)     Dictionary<uint, QuestActor>
        .entries        = u64(dic + 0x30)              массив Entry[]
        .count          = i32(dic + 0x38)
        шаг             = 24 байта, ключ +0x08 (uint), значение +0x10 (указатель)
    QuestActor._quest   = u64(actor + 0x118)            QuestProxy
    QuestProxy:
        +0x20  configId  uint   (mainId*100 + sub, напр. 2302301)
        +0x24  questId   uint   (23023 — совпал с ключом словаря 120/120)
        +0x2C  state     uint   (1 — не начат, 2 — в процессе)
        +0xB0  finishProgressList   (DKHEEHDOEIK<uint>: +0x10 UInt32[], +0x18 count)
        +0xD0  failProgressList

    UserLocalDataItem   (контейнер сохранений пользователя)
        +0xD8  trackingMainQuestIDList  List<uint> — то, что висит в HUD

Внимание: у этой сборки Dictionary и QuestProxy разложены НЕ так, как в
Dump/ (дамп старее клиента). Оффсеты выше сняты с живой памяти.

Контейнер сохранений доступен только через статику (ссылок из кучи на него
нет), поэтому его адрес находится сканом кучи — один раз на запуск игры.
Кеш: /tmp/gsmap-quest-cache.json.

    python3 probe_quest.py            # один отчёт и выход
    python3 probe_quest.py --watch    # обновлять раз в секунду
    python3 probe_quest.py --all      # все квест-актёры сцены, не только фокус
"""
import argparse
import importlib.util
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "gsmap_live", os.path.join(HERE, "gsmap-live.py"))
live = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(live)

STATE_LABEL = {0: "не выдан", 1: "не начат", 2: "в процессе",
               3: "завершён", 4: "провален"}


def describe(row):
    if not row.get("present"):
        return f"qid={row['id']} — актёра нет в сцене"
    step = live_qstep(row.get("config"), row["id"])
    state = STATE_LABEL.get(row.get("state"), "?")
    parts = [f"qid={row['id']}", f"config={row.get('config')}"]
    if step is not None:
        parts.append(f"шаг {step}")
    parts.append(state)
    if row.get("finish"):
        parts.append(f"отметки {row['finish']}")
    if row.get("fail"):
        parts.append(f"провалы {row['fail']}")
    return "  ".join(parts)


def live_qstep(config, quest_id):
    """configId = questId*100 + шаг. Не сходится — шаг не выдумываем."""
    if not isinstance(config, int) or not isinstance(quest_id, int):
        return None
    if quest_id <= 0 or config < quest_id * 100:
        return None
    step = config - quest_id * 100
    return step if 0 <= step < 100 else None


def all_proxies(qw):
    """Все QuestProxy текущей сцены: id, config, состояние."""
    m = qw.m
    am = qw._managers().get(live.MGR_QUEST)
    if not am:
        return []
    out = []
    for qid, actor in m.dict_pairs(m.u64(am + live.QUEST_DIC), "QuestActor"):
        q = m.u64(actor + live.ACTOR_QUEST)
        if not q or m.klass_name(q) != "QuestProxy":
            continue
        out.append({"id": qid, "present": True,
                    "config": m.u32(q + live.Q_CONFIG_ID),
                    "state": m.u32(q + live.Q_STATE),
                    "finish": qw._progress(m.u64(q + live.Q_FINISH)),
                    "fail": qw._progress(m.u64(q + live.Q_FAIL))})
    return sorted(out, key=lambda r: r["id"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--watch", action="store_true", help="обновлять раз в секунду")
    ap.add_argument("--all", action="store_true",
                    help="показать всех квест-актёров сцены, не только фокус")
    a = ap.parse_args()

    pid = live.find_pid()
    if not pid:
        print("offline: GenshinImpact не запущен")
        return 1
    m = live.Mem(pid)
    print(f"pid={pid} base=0x{m.base:x}")

    qw = live.QuestWatch(m, pid)
    t0 = time.time()
    ok = qw._resolve()
    print(f"контейнер сохранений: {'0x%x' % qw.save if ok else 'не найден'}"
          f"  ({time.time() - t0:.1f} c)")
    if ok:
        print(f"класс: 0x{qw.klass:x}  "
              f"trackingMainQuestIDList = {m.list_u32(m.u64(qw.save + live.ULD_TRACKED))}")

    while True:
        rows = qw.read() if ok else []
        if not rows and ok:
            print("  фокус пуст: в игре не выбран отслеживаемый квест")
        for r in rows:
            print(" ", describe(r))
        if a.all:
            every = all_proxies(qw)
            print(f"  всего квест-актёров в сцене: {len(every)}")
            for r in every[:40]:
                print("   ", describe(r))
        if not a.watch:
            return 0
        time.sleep(1.0)


if __name__ == "__main__":
    sys.exit(main())
