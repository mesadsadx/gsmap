// web/logic.js — чистая логика карты, без DOM и без сети.
//
// Здесь то, что легко проверить тестом и легко испортить правкой «на глаз»:
// присутствие объекта в мире (тип, высота, устойчивость), состояние
// «собран / не собран», перевод курса в экранный вектор.
//
// Грузится до инлайн-скрипта index.html; в node отдаётся через module.exports,
// поэтому tests/test_web_logic.py гоняет эти же функции без браузера.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.GSLogic = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  // Ожидаемый тип живой сущности по корневой группе wiki-точки.
  // null — тип не проверяем: лучше не узнать объект, чем принять чужой.
  const GROUP_TYPES = {
    "Chests": ["gadget"],
    "Puzzle Chest": ["gadget"],
    "Enemies": ["monster"],
    "Local Specialties": ["gadget"],
    "Ores": ["gadget"],
    "Wood": ["gadget"],
    "Animals": ["gadget"],
    "Fishing": ["gadget"],
    "Inventory / Materials": ["gadget"],
    "Experience": ["gadget"],
    "Special Items": ["special", "gadget"],
    "Waypoints": ["gadget", "special"],
    "Landmarks": ["gadget", "special"],
  };

  // Группы, где «объект исчез» действительно значит «подобрано».
  // Телепорты, ориентиры и головоломки так не отмечаются никогда.
  const AUTO_GROUPS = new Set([
    "Chests", "Puzzle Chest", "Special Items", "Local Specialties",
    "Ores", "Wood", "Animals", "Fishing", "Inventory / Materials",
    "Experience", "Enemies",
  ]);

  const CFG = {
    presentR: 9.0,      // сущность ближе этого по горизонтали = объект стоит в мире
    heightR: 30.0,      // допуск по высоте, пока своя высота точки неизвестна
    learnR: 12.0,       // после первого наблюдения высота точки известна точнее
    confirmTicks: 3,    // столько тиков подряд состояние должно подтвердиться
    autoR: 3.5,         // ресурсы/сундуки: вплотную к точке
    enemyAutoR: 24.0,   // враги: после боя игрок не обязан стоять точно на спавне
    chestVisitR: 4.0,   // сундук: игрок подошёл вплотную, но gadget не обнаружен
    chestVisitTicks: 8, // отсутствие подтверждено 8 свежими тиками
    autoTicks: 4,       // столько тиков «нет» подряд — и объект считается подобранным
    maxRecords: 5000,   // сколько наблюдений держим в localStorage

    // Сундуки опознаются строже остальных: у них есть точное место в данных, и
    // на 9 м вокруг обычно полно чужих gadget'ов (котлы, горшки, костры).
    chestR: 3.0,        // сущность должна стоять почти точно на точке
    chestKnownR: 4.5,   // cid уже выучен как сундучный — допуск чуть шире
    chestProofTicks: 2, // столько тиков подряд ОДНИМ объектом = он реально стоит
    chestGoneTicks: 8,  // столько «нет» подряд после доказанного сундука = забран
    chestLearnR: 2.5,   // ближе — cid считается кандидатом в сундучные
    chestLearnHits: 3,  // столько подтверждений — cid выучен
    chestAreaR: 60.0,   // радиус, в котором ищем другие сундуки («область прогружена»)
  };

  function newRecord() {
    return { s: "unknown", seen: false, hit: 0, miss: 0, wy: null, t: 0 };
  }

  // Глобальный фильтр категорий. Один предикат на все слои: статика, обзорный
  // битмап, пины, трейсеры, живые маркеры и панель «рядом». Раньше фильтр
  // доходил только до статики, поэтому выключенные «цветы» продолжали гореть
  // живыми маркерами у игрока.
  //   filt === null  -> включено всё
  //   cat == null    -> категория неизвестна (живая сущность без wiki-точки):
  //                     у неё нет пункта в списке категорий, поэтому её держит
  //                     отдельный переключатель allowUnknown («неизвестные
  //                     объекты», по умолчанию включён).
  function catShown(filt, cat, allowUnknown) {
    if (cat == null) return allowUnknown !== false;
    if (!filt) return true;
    return filt.has(cat);
  }

  function expectedTypes(group) {
    return Object.prototype.hasOwnProperty.call(GROUP_TYPES, group)
      ? GROUP_TYPES[group]
      : null;
  }

  function isAutoGroup(group) {
    return AUTO_GROUPS.has(group);
  }

  // Группы, где объект — сундук: их опознаём по отдельным, строгим правилам.
  const CHEST_GROUPS = new Set(["Chests", "Puzzle Chest"]);
  function isChestGroup(group) {
    return CHEST_GROUPS.has(group);
  }

  // ---- таблица «какие configID бывают сундуками» ----
  // Заполняется сама: когда сущность стоит в 2.5 м от wiki-точки сундука, её
  // cid получает голос. Три голоса — cid считается сундучным. До этого работаем
  // по одной геометрии, поэтому холодный старт тоже опознаёт сундуки.
  function learnChestCid(table, cid, dist, cfg) {
    const C = cfg || CFG;
    if (cid == null || !(dist <= C.chestLearnR)) return table || {};
    const out = table && typeof table === "object" ? table : {};
    const key = String(cid);
    const n = (out[key] | 0) + 1;
    if (n <= 255) out[key] = n;
    return out;
  }

  function chestCidKnown(table, cid, cfg) {
    const C = cfg || CFG;
    if (!table || cid == null) return false;
    return (table[String(cid)] | 0) >= C.chestLearnHits;
  }

  function chestMatchR(table, cid, cfg) {
    const C = cfg || CFG;
    return chestCidKnown(table, cid, cfg) ? C.chestKnownR : C.chestR;
  }

  // Строгий поиск сундука: только gadget/special, только рядом с точкой.
  // Выученные сундучные cid получают чуть больший допуск, случайные — нет.
  function findChestMatch(point, markers, rec, player, table, cfg) {
    const C = cfg || CFG;
    const known = rec && typeof rec.wy === "number";
    const refY = known ? rec.wy : (player && typeof player.wy === "number" ? player.wy : null);
    const heightR = known ? C.learnR : C.heightR;
    let best = null, bestD = Infinity, bestR = 0;
    for (const m of markers) {
      if (m.type !== "gadget" && m.type !== "special") continue;
      if (typeof m.wx !== "number" || typeof m.wz !== "number") continue;
      const r = chestMatchR(table, m.configID, C);
      const d2 = (m.wx - point.wx) ** 2 + (m.wz - point.wz) ** 2;
      if (d2 > r * r) continue;
      if (refY !== null && typeof m.wy === "number" && Math.abs(m.wy - refY) > heightR) continue;
      if (d2 < bestD) { bestD = d2; bestR = r; best = m; }
    }
    return best ? { marker: best, dist: Math.sqrt(bestD), r: bestR } : null;
  }

  // Ищет живую сущность, которая может быть этой точкой.
  // Порядок проверок: тип -> горизонталь -> высота. Высота берётся от
  // запомненной высоты точки, если она уже наблюдалась, иначе от игрока:
  // сущность с другого этажа не должна закрывать точку на этом.
  function findMatch(point, group, markers, rec, player, cfg) {
    const C = cfg || CFG;
    const allowed = expectedTypes(group);
    const R2 = C.presentR * C.presentR;
    const known = rec && typeof rec.wy === "number";
    const refY = known ? rec.wy : (player && typeof player.wy === "number" ? player.wy : null);
    const heightR = known ? C.learnR : C.heightR;
    let best = null, bestD = Infinity;
    for (const m of markers) {
      if (allowed && allowed.indexOf(m.type) < 0) continue;
      if (typeof m.wx !== "number" || typeof m.wz !== "number") continue;
      const dx = m.wx - point.wx, dz = m.wz - point.wz;
      const d2 = dx * dx + dz * dz;
      if (d2 > R2) continue;
      if (refY !== null && typeof m.wy === "number" && Math.abs(m.wy - refY) > heightR) continue;
      if (d2 < bestD) { bestD = d2; best = m; }
    }
    return best;
  }

  // Состояние точки. present — «сущность нужного типа стоит на месте».
  // Наблюдение «был -> исчез» отличается от «никогда не видели»:
  // без seen запись навсегда остаётся unknown и не может стать collected.
  function observe(rec, present, wy, cfg) {
    const C = cfg || CFG;
    const r = Object.assign(newRecord(), rec || {});
    if (present) {
      r.hit += 1;
      r.miss = 0;
      if (r.seen || r.hit >= C.confirmTicks) { r.s = "present"; r.seen = true; }
      if (typeof wy === "number") r.wy = wy;
    } else {
      r.miss += 1;
      r.hit = 0;
      if (!r.seen) r.s = "unknown";
      else if (r.miss >= C.confirmTicks) r.s = "gone";
    }
    return r;
  }

  // Состояние сундука. Отличие от observe(): «в мире» ставится только после
  // того, как ОДИН И ТОТ ЖЕ объект (eid) простоял на точке два тика подряд.
  // Иначе близкий котёл или факел на секунду выдавался за сундук, и потом
  // «исчезновение» этого gadget'а ложно отмечало сундук собранным.
  function observeChest(rec, present, wy, eid, cfg) {
    const C = cfg || CFG;
    const r = Object.assign(newRecord(), rec || {});
    if (present) {
      r.miss = 0;
      r.hit += 1;
      if (eid != null && r.inst === eid) r.instN = (r.instN | 0) + 1;
      else { r.inst = eid == null ? null : eid; r.instN = 1; }
      const proof = eid != null && r.instN >= C.chestProofTicks;
      if (proof) {
        // sight — число отдельных «сессий» доказанного присутствия, а не тиков:
        // по нему видно, что сундук действительно стоял, а не мелькнул однажды.
        if (r.s !== "present") r.sight = (r.sight | 0) + 1;
        r.s = "present";
        r.seen = true;
      }
      if (typeof wy === "number") r.wy = wy;
    } else {
      r.hit = 0;
      r.inst = null;
      r.instN = 0;
      r.miss += 1;
      if (!r.seen) r.s = "unknown";
      else if (r.miss >= C.chestGoneTicks) r.s = "gone";
    }
    return r;
  }

  // Сундук забран: его доказанно видели, он стабильно исчез, и мы всё ещё рядом.
  // Без доказанного «видели» отметка не ставится вообще.
  function canAutoLootChest(rec, dist, cfg) {
    const C = cfg || CFG;
    if (!rec || rec.seen !== true) return false;
    if (rec.s !== "gone") return false;
    if (rec.miss < C.chestGoneTicks) return false;
    if ((rec.sight | 0) < 1) return false;       // ни разу не доказан — не отмечаем
    return dist <= C.chestR + 1.0;
  }

  // Сундук, которого ридер ни разу не увидел (выгрузился раньше, чем попал в
  // кадр). Отмечаем только если в этой же области ДРУГИЕ сундуки реально
  // видны — значит мир прогружен, а не пуст. areaLive приходит от вызывающего.
  function canVisitEmptyChest(rec, dist, group, areaLive, cfg) {
    const C = cfg || CFG;
    if (group !== "Chests") return false;      // у «Puzzle Chest» точка — якорь, не сундук
    if (!rec || rec.seen === true) return false;
    if (dist > C.chestVisitR) return false;
    if ((rec.visitMiss || 0) < C.chestVisitTicks) return false;
    return (areaLive | 0) >= 1;
  }

  // Автоотметка. Только: видели раньше, сейчас стабильно нет, стоим вплотную,
  // группа вообще подлежит сбору. Отсутствие без наблюдения не считается.
  function canAutoCollect(rec, dist, group, cfg) {
    const C = cfg || CFG;
    if (!rec || rec.seen !== true) return false;
    if (rec.s !== "gone") return false;
    if (rec.miss < C.autoTicks) return false;
    if (!isAutoGroup(group)) return false;
    const radius = group === "Enemies" ? C.enemyAutoR : C.autoR;
    return dist <= radius;
  }

  function statusLabel(rec, collected, group) {
    if (collected) return group === "Enemies"
      ? { key: "defeated", text: "побеждён" }
      : { key: "collected", text: "собрано" };
    if (!rec || rec.seen !== true) return { key: "unseen", text: "не виден" };
    if (rec.s === "present") return { key: "present", text: "в мире" };
    if (isChestGroup(group)) return { key: "gone", text: "исчез" };
    return { key: "gone", text: "исчез" };
  }

  // Курс: 0° = +Z, 90° = +X. Вектор мира -> вектор экрана через линейную
  // часть аффина, поэтому стрелка верна при любом масштабе и после калибровки.
  function yawVector(yawDeg) {
    const a = yawDeg * Math.PI / 180;
    return { dx: Math.sin(a), dz: Math.cos(a) };
  }

  function screenDir(yawDeg, t) {
    if (!t || typeof yawDeg !== "number") return null;
    const v = yawVector(yawDeg);
    const x = t.a * v.dx + t.b * v.dz;
    const y = t.d * v.dx + t.e * v.dz;
    const len = Math.hypot(x, y);
    if (!(len > 1e-12)) return null;
    return { x: x / len, y: y / len };
  }

  // Обрезка наблюдений: держим самые свежие, чтобы localStorage не рос вечно.
  function pruneRecords(records, limit) {
    const max = limit || CFG.maxRecords;
    const keys = Object.keys(records || {});
    if (keys.length <= max) return records;
    keys.sort((a, b) => (records[a].t || 0) - (records[b].t || 0));
    const drop = keys.length - max;
    const out = {};
    for (let i = drop; i < keys.length; i++) out[keys[i]] = records[keys[i]];
    return out;
  }

  // ---------- пирамида тайлов ----------
  // Вся геометрия уровня — здесь, без DOM: её гоняют и браузер, и node-тесты.
  const TILEP = {
    margin: 1,          // сколько тайлов в запас грузим вокруг кадра
    maxAttempts: 2,     // попыток на тайл, дальше он считается битым
    retryMs: 4000,      // пауза между попытками
  };

  // Индекс уровня: кратчайший, у которого пиксель не меньше пикселя устройства.
  // Нет такого — самый крупный уровень.
  function levelIndexFor(scales, s, dpr) {
    if (!scales || !scales.length) return -1;
    const scale = (typeof s === "number" && s > 0) ? s : 0;
    const rat = (typeof dpr === "number" && dpr > 0) ? dpr : 1;
    const need = scale * rat;
    for (let i = 0; i < scales.length; i++) if (scales[i] >= need) return i;
    return scales.length - 1;
  }

  // Видимый прямоугольник в пикселях базового изображения.
  function viewRect(view, w, h) {
    if (!view || !(view.s > 0)) return null;
    return {
      x0: -view.ox / view.s,
      y0: -view.oy / view.s,
      x1: (w - view.ox) / view.s,
      y1: (h - view.oy) / view.s,
    };
  }

  // Тайлы уровня, попадающие в прямоугольник (margin — запас в целых тайлах).
  // Каждый тайл отдаёт СВОЙ прямоугольник в базовых пикселях: у крайних правых
  // и нижних он меньше tile/scale, тянуть их как полноразмерные нельзя.
  //   vis — пересекается с кадром (рисуем), иначе только грузим
  //   d   — расстояние до центра кадра, для приоритета загрузки
  function tilesInRect(level, tile, rect, margin, mapW, mapH) {
    const out = [];
    if (!level || !rect || !(tile > 0)) return out;
    const k = level.scale;
    const nx = level.nx, ny = level.ny;
    if (!(k > 0) || !(nx > 0) || !(ny > 0)) return out;
    const m = margin > 0 ? Math.floor(margin) : 0;
    const cx = (rect.x0 + rect.x1) / 2, cy = (rect.y0 + rect.y1) / 2;
    const tx0 = Math.max(0, Math.floor(rect.x0 * k / tile) - m);
    const tx1 = Math.min(nx - 1, Math.floor((rect.x1 * k - 1e-6) / tile) + m);
    const ty0 = Math.max(0, Math.floor(rect.y0 * k / tile) - m);
    const ty1 = Math.min(ny - 1, Math.floor((rect.y1 * k - 1e-6) / tile) + m);
    const full = tile / k;
    for (let ty = ty0; ty <= ty1; ty++) {
      const by0 = ty * tile / k;
      const by1 = Math.min((ty + 1) * tile, level.h) / k;
      if (!(by1 > by0)) continue;
      for (let tx = tx0; tx <= tx1; tx++) {
        const bx0 = tx * tile / k;
        const bx1 = Math.min((tx + 1) * tile, level.w) / k;
        if (!(bx1 > bx0)) continue;
        const ex = (bx0 + bx1) / 2 - cx, ey = (by0 + by1) / 2 - cy;
        out.push({
          tx: tx, ty: ty,
          bx0: bx0, by0: by0, bx1: bx1, by1: by1,
          partial: (bx1 - bx0) < full - 1e-6 || (by1 - by0) < full - 1e-6,
          vis: bx1 > rect.x0 && bx0 < rect.x1 && by1 > rect.y0 && by0 < rect.y1,
          d: ex * ex + ey * ey,
        });
      }
    }
    out.sort(function (a, b) { return a.d - b.d; });
    return out;
  }

  function tileKey(scale, tx, ty) {
    return scale.toFixed(2) + "/" + tx + "_" + ty;
  }

  // Задание очереди живо, только если это тот же уровень и тайл ещё в кадре
  // (с запасом). Всё остальное — устарело: пользователь уже уехал.
  function jobWanted(job, want) {
    if (!job || !want) return false;
    if (job.scale !== want.scale) return false;
    return job.tx >= want.tx0 && job.tx <= want.tx1 &&
           job.ty >= want.ty0 && job.ty <= want.ty1;
  }

  function splitQueue(jobs, want) {
    const keep = [], drop = [];
    const list = jobs || [];
    for (let i = 0; i < list.length; i++) {
      if (jobWanted(list[i], want)) keep.push(list[i]);
      else drop.push(list[i]);
    }
    return { keep: keep, drop: drop };
  }

  // Прямоугольник запроса: все тайлы из tilesInRect, включая запас.
  function wantedRect(scale, tiles) {
    if (!tiles || !tiles.length) return { scale: scale, tx0: 0, tx1: -1, ty0: 0, ty1: -1 };
    let tx0 = Infinity, tx1 = -1, ty0 = Infinity, ty1 = -1;
    for (let i = 0; i < tiles.length; i++) {
      const q = tiles[i];
      if (q.tx < tx0) tx0 = q.tx;
      if (q.tx > tx1) tx1 = q.tx;
      if (q.ty < ty0) ty0 = q.ty;
      if (q.ty > ty1) ty1 = q.ty;
    }
    return { scale: scale, tx0: tx0, tx1: tx1, ty0: ty0, ty1: ty1 };
  }

  // ---- квесты ----
  // Состояния из дизассемблера QuestState. Живьём видел 0..2: завершённый квест
  // снимает своего актёра из словаря, поэтому 3/4 остаются непроверенными, пока
  // их не увидят один раз на экране.
  const QUEST_STATES = {
    0: "не выдан", 1: "не начат", 2: "в процессе", 3: "завершён", 4: "провален",
  };

  function questStateLabel(state) {
    if (!Number.isInteger(state)) return "?";
    return Object.prototype.hasOwnProperty.call(QUEST_STATES, state)
      ? QUEST_STATES[state] : "?";
  }

  // configId = questId*100 + номер шага. 2302301 при 23023 -> шаг 1.
  // Если арифметика не сходится, шаг не выдумываем.
  function questStep(configId, questId) {
    if (!Number.isInteger(configId) || !Number.isInteger(questId)) return null;
    if (questId <= 0 || configId < questId * 100) return null;
    const step = configId - questId * 100;
    return step >= 0 && step < 100 ? step : null;
  }

  // Строка для панели. Имя приходит из HUD-панели игры (gtextmap --qname):
  // текстмап в этой сборке нативный, хеш -> строка снаружи не читается.
  // finish/fail — массивы отметок прогресса; семантику списка (что именно
  // считает игра) ещё не калибровали, поэтому показываем только количество.
  function questLine(row) {
    if (!row || !Number.isInteger(row.id)) return null;
    if (row.present === false) return row.id + " — не в сцене";
    const named = typeof row.name === "string" && row.name.length > 0;
    const parts = [named ? row.name + " (" + row.id + ")" : String(row.id)];
    const step = questStep(row.config, row.id);
    if (step !== null) parts.push("шаг " + step);
    parts.push(questStateLabel(row.state));
    const marks = Array.isArray(row.finish) ? row.finish.length : 0;
    if (marks) parts.push("отметки " + marks);
    const fails = Array.isArray(row.fail) ? row.fail.length : 0;
    if (fails) parts.push("провалы " + fails);
    if (typeof row.objective === "string" && row.objective) parts.push(row.objective);
    return parts.join(" · ");
  }

  // ---- следующая цель ----
  // Маршрут по несобранному. Кандидаты приходят уже отсортированными по
  // расстоянию (это делает updateNear), поэтому здесь только отсев: нет id —
  // точку нельзя отличить от соседки, «собрано» — мимо, кривое расстояние —
  // мимо. Никакой собственной сортировки: два разных порядка в одном файле
  // всегда расходятся.
  function rankTargets(cands, collected, limit) {
    const out = [];
    const cap = Number.isInteger(limit) && limit > 0 ? limit : 1;
    if (!Array.isArray(cands)) return out;
    for (const c of cands) {
      if (!c || !c.p) continue;
      if (!Number.isInteger(c.p.id)) continue;
      if (collected && collected.has(c.p.id)) continue;
      if (!Number.isFinite(c.d) || c.d < 0) continue;
      out.push(c);
      if (out.length >= cap) break;
    }
    return out;
  }

  // Пеленг на цель в экранных градусах: 0 — вправо, 90 — вниз. Через линейную
  // часть аффина, как screenDir, поэтому верно после любой калибровки.
  function screenAngle(t, dx, dz) {
    if (!t || !Number.isFinite(dx) || !Number.isFinite(dz)) return null;
    const x = t.a * dx + t.b * dz;
    const y = t.d * dx + t.e * dz;
    if (!(Math.abs(x) > 1e-12) && !(Math.abs(y) > 1e-12)) return null;
    return Math.atan2(y, x) * 180 / Math.PI;
  }

  // Восемь направлений — этого хватает, чтобы понять «цель слева позади»,
  // и не нужен ни вращающийся компас, ни расчёт курса игрока.
  const ARROWS = ["→", "↘", "↓", "↙", "←", "↖", "↑", "↗"];

  function arrowFor(deg) {
    if (!Number.isFinite(deg)) return "";
    const a = ((deg % 360) + 360) % 360;
    return ARROWS[Math.round(a / 45) % 8];
  }

  return {
    CFG: CFG,
    TILEP: TILEP,
    rankTargets: rankTargets,
    screenAngle: screenAngle,
    arrowFor: arrowFor,
    GROUP_TYPES: GROUP_TYPES,
    AUTO_GROUPS: AUTO_GROUPS,
    newRecord: newRecord,
    catShown: catShown,
    expectedTypes: expectedTypes,
    questStateLabel: questStateLabel,
    questStep: questStep,
    questLine: questLine,
    isChestGroup: isChestGroup,
    learnChestCid: learnChestCid,
    chestCidKnown: chestCidKnown,
    chestMatchR: chestMatchR,
    findChestMatch: findChestMatch,
    observeChest: observeChest,
    canAutoLootChest: canAutoLootChest,
    canVisitEmptyChest: canVisitEmptyChest,
    isAutoGroup: isAutoGroup,
    findMatch: findMatch,
    observe: observe,
    canAutoCollect: canAutoCollect,
    statusLabel: statusLabel,
    yawVector: yawVector,
    screenDir: screenDir,
    pruneRecords: pruneRecords,
    levelIndexFor: levelIndexFor,
    viewRect: viewRect,
    tilesInRect: tilesInRect,
    tileKey: tileKey,
    jobWanted: jobWanted,
    splitQueue: splitQueue,
    wantedRect: wantedRect,
  };
});
