// tests/logic_test.js — регрессии для web/logic.js.
// Запускается из tests/test_web_logic.py через node; exit code != 0 = провал.
"use strict";

const path = require("path");
const L = require(path.join(__dirname, "..", "web", "logic.js"));

let failed = 0, passed = 0;

function eq(actual, expected, name) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected);
  if (a === e) { passed++; return; }
  failed++;
  console.log(`FAIL ${name}\n  expected ${e}\n  actual   ${a}`);
}
function ok(cond, name) {
  if (cond) { passed++; return; }
  failed++;
  console.log(`FAIL ${name}`);
}

// ---------- тип объекта ----------
eq(L.expectedTypes("Chests"), ["gadget"], "сундук ждёт gadget");
eq(L.expectedTypes("Enemies"), ["monster"], "враг ждёт monster");
eq(L.expectedTypes("Guide"), null, "неизвестная группа — тип не проверяем");
eq(L.expectedTypes("Nope"), null, "чужое имя — тип не проверяем");

// ---------- присутствие: тип ----------
const point = { wx: 100, wz: 100 };
const mk = (wx, wz, type, wy) => ({ wx, wz, type, wy });

// монстр вплотную к точке-сундуку не должен считаться сундуком
eq(L.findMatch(point, "Chests", [mk(101, 100, "monster", 10)], null, { wy: 10 }), null,
   "монстр не закрывает сундук");
ok(L.findMatch(point, "Chests", [mk(101, 100, "gadget", 10)], null, { wy: 10 }) !== null,
   "gadget закрывает сундук");
// враг закрывает точку врага
ok(L.findMatch(point, "Enemies", [mk(101, 100, "monster", 10)], null, { wy: 10 }) !== null,
   "monster закрывает точку врага");
// неизвестная группа: любой тип подходит
ok(L.findMatch(point, "Guide", [mk(101, 100, "monster", 10)], null, { wy: 10 }) !== null,
   "для группы без типа подходит любой");

// ---------- присутствие: высота ----------
// сущность в 100 ед. по вертикали — другой этаж, не наша точка
eq(L.findMatch(point, "Chests", [mk(100, 100, "gadget", 210)], null, { wy: 10 }), null,
   "другой этаж не считается (по игроку)");
eq(L.findMatch(point, "Chests", [mk(100, 100, "gadget", 210)],
               { wy: 10 }, { wy: 210 }), null,
   "другой этаж не считается (по выученной высоте)");
ok(L.findMatch(point, "Chests", [mk(100, 100, "gadget", 18)],
               { wy: 10 }, { wy: 10 }) !== null,
   "та же высота +-12 ед. считается");

// ---------- присутствие: радиус ----------
eq(L.findMatch(point, "Chests", [mk(100 + 9.5, 100, "gadget", 10)], null, { wy: 10 }), null,
   "9.5 ед. — уже не наша точка");
ok(L.findMatch(point, "Chests", [mk(100 + 8.9, 100, "gadget", 10)], null, { wy: 10 }) !== null,
   "8.9 ед. — наша точка");

// ---------- устойчивость состояния ----------
let rec = L.newRecord();
rec = L.observe(rec, true, 10);
eq(rec.s, "unknown", "1 тик присутствия — ещё не present");
rec = L.observe(rec, true, 10);
eq(rec.s, "unknown", "2 тика — ещё не present");
rec = L.observe(rec, true, 10);
eq(rec.s, "present", "3 тика — present");
eq(rec.seen, true, "seen выставлен");

// мигание: один пропуск не должен переводить в gone
rec = L.observe(rec, false);
eq(rec.s, "present", "один пропуск — ещё present");
rec = L.observe(rec, true, 10);
eq(rec.s, "present", "вернулся — present");

// устойчивое исчезновение
for (let i = 0; i < 3; i++) rec = L.observe(rec, false);
eq(rec.s, "gone", "3 пропуска подряд — gone");
eq(rec.miss, 3, "счётчик пропусков");

// ---------- автоотметка ----------
const cfg = L.CFG;
ok(L.canAutoCollect(rec, 3.0, "Chests") === false, "gone, но пропусков мало для автоотметки");
for (let i = 0; i < cfg.autoTicks; i++) rec = L.observe(rec, false);
ok(L.canAutoCollect(rec, 3.0, "Chests") === true, "видели + исчез + вплотную -> собрано");
 ok(L.canAutoCollect(rec, 9.0, "Chests") === false, "далеко — ресурс не отмечаем");
ok(L.canAutoCollect(rec, 23.0, "Enemies") === true, "побеждённый враг отмечается в радиусе боя");
ok(L.canAutoCollect(rec, 25.0, "Enemies") === false, "враг далеко — исчезновение не считаем победой");
ok(L.canAutoCollect(rec, 3.0, "Waypoints") === false, "телепорт автоотметкой не трогаем");
ok(L.canAutoCollect(L.newRecord(), 1.0, "Chests") === false, "никогда не видели — не отмечаем");
const visitChest = Object.assign(L.newRecord(), { visitMiss: L.CFG.chestVisitTicks });
ok(L.canVisitEmptyChest(visitChest, 3.0, "Chests", 1), "визит вплотную + живой сундук рядом -> отмечается");
ok(!L.canVisitEmptyChest(visitChest, 5.0, "Chests", 1), "слишком далеко — не отмечаем");
ok(!L.canVisitEmptyChest(visitChest, 3.0, "Puzzle Chest", 1), "головоломочный сундук не отмечаем этим способом");
ok(!L.canVisitEmptyChest(visitChest, 3.0, "Chests", 0), "ни одного живого сундука рядом -> область может быть выгружена");
ok(!L.canVisitEmptyChest(L.newRecord(), 3.0, "Chests", 1), "без подтверждённых тиков визита не отмечаем");

// «никогда не видели» не превращается в gone даже после сотни пропусков
let never = L.newRecord();
for (let i = 0; i < 100; i++) never = L.observe(never, false);
eq(never.s, "unknown", "непогруженная сущность остаётся unknown");
ok(L.canAutoCollect(never, 0.5, "Chests") === false, "unknown не отмечается");

// ---------- глобальный фильтр категорий ----------
// Семантика: null — включено всё; пустое множество — не видно ничего;
// неизвестная категория (живая сущность без wiki-точки) не прячется.
ok(L.catShown(null, 5) === true, "фильтр не задан — всё видно");
const someCats = new Set([5, 7]);
ok(L.catShown(someCats, 5) === true, "включённая категория видна");
ok(L.catShown(someCats, 9) === false, "выключенная категория не видна");
ok(L.catShown(new Set(), 5) === false, "пустой фильтр — ничего не видно");
ok(L.catShown(someCats, null) === true, "неизвестная категория не прячется");
ok(L.catShown(new Set(), null) === true, "и при пустом фильтре тоже");
ok(L.catShown(someCats, 0) === false, "нулевая категория фильтруется как обычная");

// ---------- подписи ----------
eq(L.statusLabel(L.newRecord(), false).key, "unseen", "не видели");
eq(L.statusLabel({ seen: true, s: "present" }, false).key, "present", "в мире");
eq(L.statusLabel({ seen: true, s: "gone" }, false).key, "gone", "исчез");
eq(L.statusLabel({ seen: true, s: "gone" }, true).key, "collected", "собрано важнее");
eq(L.statusLabel({ seen: true, s: "gone" }, true, "Enemies"),
   { key: "defeated", text: "побеждён" }, "для врага отдельная подпись");

// ---------- курс ----------
const near = (a, b) => Math.abs(a - b) < 1e-6;
const v0 = L.yawVector(0);
ok(near(v0.dx, 0) && near(v0.dz, 1), "0° = +Z");
const v90 = L.yawVector(90);
ok(near(v90.dx, 1) && near(v90.dz, 0), "90° = +X");
const v180 = L.yawVector(180);
ok(near(v180.dx, 0) && near(v180.dz, -1), "180° = -Z");
const v270 = L.yawVector(270);
ok(near(v270.dx, -1) && near(v270.dz, 0), "270° = -X");

// аффин карты: 1 ед. мира = 0.5 px, оси развёрнуты (как в transform.json)
const T = { a: 0, b: -0.5, c: 0, d: -0.5, e: 0, f: 0 };
const d0 = L.screenDir(0, T);
ok(near(d0.x, -1) && near(d0.y, 0), "курс 0° -> экран влево (по аффину)");
const d90 = L.screenDir(90, T);
ok(near(d90.x, 0) && near(d90.y, -1), "курс 90° -> экран вверх (по аффину)");
// нормировка не зависит от масштаба
const T2 = { a: 0, b: -3.7, c: 0, d: -3.7, e: 0, f: 0 };
const d90b = L.screenDir(90, T2);
ok(near(d90b.x, 0) && near(d90b.y, -1), "нормировка при другом масштабе");
eq(L.screenDir(null, T), null, "нет курса — нет вектора");
eq(L.screenDir(10, { a: 0, b: 0, d: 0, e: 0 }), null, "вырожденный аффин — null");

// ---------- обрезка наблюдений ----------
const many = {};
for (let i = 0; i < 10; i++) many["p" + i] = { t: i };
const pruned = L.pruneRecords(many, 4);
eq(Object.keys(pruned).length, 4, "обрезка до лимита");
eq(Object.keys(pruned), ["p6", "p7", "p8", "p9"], "остаются самые свежие");
eq(Object.keys(L.pruneRecords(many, 99)).length, 10, "под лимитом не режем");

// ---------- сундуки: строгое опознание ----------
// Один тик с объектом ничего не доказывает: близкий котёл/факел не должен
// превращаться в «сундук стоит», иначе его исчезновение ложно закроет точку.
let cr = L.newRecord();
cr = L.observeChest(cr, true, 100, 0xAAA);
ok(cr.seen !== true, "один тик одним объектом ещё не доказательство");
ok(cr.s !== "present", "и состояние не present");

cr = L.observeChest(cr, true, 100, 0xAAA);
ok(cr.seen === true && cr.s === "present", "два тика одним eid -> сундук стоит");
eq(cr.sight, 1, "одна сессия доказанного присутствия");

// Отсутствующий идентификатор не доказывает, что объект тот же самый.
let noId = L.observeChest(L.newRecord(), true, 100, null);
noId = L.observeChest(noId, true, 100, null);
ok(!noId.seen, "без eid повторные наблюдения не подтверждают сундук");

// два разных объекта подряд — это не «сундук стоит», а мимо пробежали
let ce = L.newRecord();
ce = L.observeChest(ce, true, 100, 0xAAA);
ce = L.observeChest(ce, true, 100, 0xBBB);
ce = L.observeChest(ce, true, 100, 0xCCC);
ok(ce.seen !== true, "разные eid подряд не дают доказательства");
ok(!L.canAutoLootChest(ce, 2.0), "и забранным такой сундук не считается");

// доказали, что стоит, потом он исчез
let cg = L.observeChest(L.newRecord(), true, 100, 0xAAA);
cg = L.observeChest(cg, true, 100, 0xAAA);
ok(!L.canAutoLootChest(cg, 2.0), "пока стоит — не забран");
for (let i = 0; i < L.CFG.chestGoneTicks; i++) cg = L.observeChest(cg, false, null, null);
eq(cg.s, "gone", "после восьми пропусков — исчез");
ok(L.canAutoLootChest(cg, 2.0), "доказанный сундук исчез рядом -> забран");
ok(!L.canAutoLootChest(cg, 9.0), "исчез далеко — не наша отметка");
ok(!L.canAutoLootChest(Object.assign({}, cg, { sight: 0 }), 2.0),
   "без доказанного присутствия отметки нет");

// «никогда не видели» не становится забранным
let cu = L.newRecord();
for (let i = 0; i < 20; i++) cu = L.observeChest(cu, false, null, null);
ok(cu.s !== "gone" && !L.canAutoLootChest(cu, 1.0), "не видели -> не отмечаем");

// строгий радиус: gadget в пяти метрах — не сундук
const chestPoint = { wx: 0, wz: 0 };
const gadgetAt = (d, cid, eid) => ({ wx: d, wz: 0, wy: 100, type: "gadget", configID: cid, eid });
ok(L.findChestMatch(chestPoint, [gadgetAt(5, 70290044, 1)], null, null, {}) === null,
   "gadget в 5 м от точки — не сундук");
ok(L.findChestMatch(chestPoint, [gadgetAt(2.5, 70290044, 1)], null, null, {}) !== null,
   "gadget вплотную — кандидат в сундук");
ok(L.findChestMatch(chestPoint, [{ wx: 1, wz: 0, type: "monster", configID: 20010201 }], null, null, {}) === null,
   "монстр сундуком не считается");

// выученные cid получают больший допуск
let table = {};
ok(!L.chestCidKnown(table, 70290044), "в пустой таблице cid не выучен");
for (let i = 0; i < L.CFG.chestLearnHits; i++) table = L.learnChestCid(table, 70290044, 2.0);
ok(L.chestCidKnown(table, 70290044), "три голоса — cid выучен");
eq(L.chestMatchR(table, 70290044), L.CFG.chestKnownR, "выученный cid ищется шире");
eq(L.chestMatchR(table, 12345678), L.CFG.chestR, "незнакомый — строго");
ok(L.findChestMatch(chestPoint, [gadgetAt(4.0, 70290044, 1)], null, null, table) !== null,
   "выученный сундук находится и в 4 м");
ok(!L.findChestMatch(chestPoint, [gadgetAt(6.0, 70290044, 1)], null, null, table),
   "но не в шести");
table = L.learnChestCid(table, 70290044, 9.0);
eq(table["70290044"], L.CFG.chestLearnHits, "далёкий объект cid не учит");

ok(L.isChestGroup("Chests") && L.isChestGroup("Puzzle Chest"), "обе группы — сундучные");
ok(!L.isChestGroup("Ores"), "руда — не сундук");

// ---------- пирамида тайлов: геометрия ----------
const SC = [0.25, 0.5, 1, 2];
eq(L.levelIndexFor(SC, 1, 1), 2, "зум 1, dpr 1 -> уровень 1.0");
eq(L.levelIndexFor(SC, 1, 1.5), 3, "зум 1, dpr 1.5 -> уровень 2.0 (резкость под retina)");
eq(L.levelIndexFor(SC, 0.5, 1), 1, "зум 0.5, dpr 1 -> 0.5");
eq(L.levelIndexFor(SC, 0.5, 2), 2, "зум 0.5, dpr 2 -> 1.0");
eq(L.levelIndexFor(SC, 8, 1), 3, "дальше максимума — максимум");
eq(L.levelIndexFor(SC, 0.1, 1), 0, "ближе минимума — минимум");
eq(L.levelIndexFor([], 1, 1), -1, "нет уровней — -1");

// видимый прямоугольник при ox/oy и масштабе
const vr = L.viewRect({ s: 2, ox: -100, oy: -50 }, 800, 600);
eq([vr.x0, vr.y0, vr.x1, vr.y1], [50, 25, 450, 325], "viewRect в базовых пикселях");
eq(L.viewRect({ s: 0, ox: 0, oy: 0 }, 800, 600), null, "нулевой зум — null");

// тайлы в кадре: полный набор, сортировка по близости к центру
const LV = { scale: 1, w: 11264, h: 9728, nx: 22, ny: 19, tile: 512 };
const rect = { x0: 0, y0: 0, x1: 1200, y1: 700 };
const ts = L.tilesInRect(LV, 512, rect, 0, 11264, 9728);
eq(ts.length, 6, "кадр 1200×700 -> 3×2 тайла");
ok(ts.every(t => t.vis), "все тайлы кадра видимы");
eq(ts[0].tx, 1, "первый по близости — над центром кадра");
ok(ts[0].d <= ts[ts.length - 1].d, "сортировка по расстоянию до центра");

// крайние тайлы: карта не кратна 512 на уровне 0.25
const LV0 = { scale: 0.25, w: 2816, h: 2432, nx: 6, ny: 5 };
const edgeT = L.tilesInRect(LV0, 512, { x0: 11000, y0: 9500, x1: 12000, y1: 10000 }, 0, 11264, 9728);
const last = edgeT[edgeT.length - 1];
ok(edgeT.some(t => t.partial), "у уровня 0.25 есть неполные тайлы");
ok(last.bx1 <= 11264 + 1e-9 && last.by1 <= 9728 + 1e-9, "край не выходит за карту");
ok((last.by1 - last.by0) < 512 / 0.25 + 1e-9, "неполный тайл ниже полного");

// ключи и фильтрация очереди
eq(L.tileKey(1, 3, 4), "1.00/3_4", "ключ тайла");
const want = { scale: 1, tx0: 2, tx1: 5, ty0: 2, ty1: 4 };
ok(L.jobWanted({ scale: 1, tx: 3, ty: 3 }, want), "задание в кадре — нужно");
ok(!L.jobWanted({ scale: 1, tx: 9, ty: 3 }, want), "задание за кадром — нет");
ok(!L.jobWanted({ scale: 2, tx: 3, ty: 3 }, want), "другой уровень — нет");
const sp = L.splitQueue([
  { scale: 1, tx: 3, ty: 3 },
  { scale: 1, tx: 40, ty: 3 },
  { scale: 2, tx: 3, ty: 3 },
], want);
eq(sp.keep.length, 1, "splitQueue оставляет нужное");
eq(sp.drop.length, 2, "splitQueue выбрасывает устаревшее");
eq(L.wantedRect(1, []), { scale: 1, tx0: 0, tx1: -1, ty0: 0, ty1: -1 }, "пустой кадр — пустой запрос");
eq(L.wantedRect(1, [{ tx: 2, ty: 3 }, { tx: 5, ty: 7 }]),
   { scale: 1, tx0: 2, tx1: 5, ty0: 3, ty1: 7 }, "габарит запроса");

// ---------- неизвестные объекты ----------
eq(L.catShown(null, null, true), true, "filt=null, неизвестные включены");
eq(L.catShown(null, null, false), false, "filt=null, неизвестные выключены — скрыто");
eq(L.catShown(new Set([5]), null, true), true, "неизвестные не зависят от списка категорий");
eq(L.catShown(new Set([5]), 5, false), true, "известная категория при выключенных неизвестных видна");
eq(L.catShown(new Set([5]), 6, true), false, "выключенная категория скрыта");

// ---------- квесты ----------
eq(L.questStateLabel(2), "в процессе", "состояние 2 — в процессе");
eq(L.questStateLabel(3), "завершён", "состояние 3 — завершён");
eq(L.questStateLabel(9), "?", "неизвестное состояние — без выдумки");
eq(L.questStateLabel(null), "?", "нет состояния — без выдумки");
eq(L.questStep(2302301, 23023), 1, "шаг из configId");
eq(L.questStep(302014, 3020), 14, "шаг 14 из configId");
eq(L.questStep(23023, 23023), null, "configId без шага — шаг не выдумываем");
eq(L.questStep(null, 23023), null, "нет configId — шаг не выдумываем");
eq(L.questLine({ id: 23023, present: true, config: 2302301, state: 2, finish: [], fail: [] }),
   "23023 · шаг 1 · в процессе", "строка активного квеста");
eq(L.questLine({ id: 3020, present: false }), "3020 — не в сцене",
   "квеста нет в текущей сцене");
eq(L.questLine({ id: 3020, present: true, config: 302014, state: 2,
                 finish: [1, 2], fail: [7] }),
   "3020 · шаг 14 · в процессе · отметки 2 · провалы 1", "отметки прогресса в строке");
eq(L.questLine({ id: 3021, present: true, config: 302116, state: 3,
                 finish: [], fail: [], name: "Тайна знойной пустыни",
                 objective: "Отправляйтесь вглубь руин" }),
   "Тайна знойной пустыни (3021) · шаг 16 · завершён · Отправляйтесь вглубь руин",
   "имя и текущая цель из HUD-панели игры");
eq(L.questLine({ id: 3021, present: true, config: 302116, state: 2,
                 finish: [], fail: [], name: "", objective: "" }),
   "3021 · шаг 16 · в процессе", "пустое имя — только id, без пустых хвостов");
eq(L.questLine({ id: 3021, present: false, name: "Тайна знойной пустыни" }),
   "3021 — не в сцене", "без актёра строку не раздуваем");
eq(L.questLine(null), null, "нет данных — нет строки");

// ---------- следующая цель ----------
const tgt = (id, d) => ({ p: { id, wx: 0, wz: 0 }, d });
eq(L.rankTargets([tgt(1, 5), tgt(2, 9), tgt(3, 12)], new Set(), 2)
     .map(c => c.p.id), [1, 2], "маршрут: ближайшие несобранные, не больше лимита");
eq(L.rankTargets([tgt(1, 5), tgt(2, 9), tgt(3, 12)], new Set([1]), 2)
     .map(c => c.p.id), [2, 3], "маршрут: собранное выпадает, следующий поднимается");
eq(L.rankTargets([tgt(1, 5), tgt(2, 9)], new Set(), 5).length, 2,
   "маршрут: лимит больше списка — отдаём сколько есть");
eq(L.rankTargets([tgt(null, 5), { p: null, d: 3 }, tgt(2, 9), null], new Set(), 3)
     .map(c => c.p.id), [2], "маршрут: без id и без точки — мимо");
eq(L.rankTargets([tgt(1, NaN), tgt(2, 4)], new Set(), 3).map(c => c.p.id), [2],
   "маршрут: кривое расстояние — мимо");
eq(L.rankTargets([tgt(1, -1)], new Set(), 3), [], "маршрут: отрицательное расстояние — мимо");
eq(L.rankTargets(null, new Set(), 3), [], "маршрут: нет кандидатов — пусто");
eq(L.rankTargets([tgt(1, 5)], new Set(), 0).length, 1,
   "маршрут: нулевой лимит трактуем как 1, а не как «ничего»");

// пеленг считается через аффин: единичная матрица -> экранные координаты
const ident = { a: 1, b: 0, c: 0, d: 0, e: 1, f: 0 };
eq(Math.round(L.screenAngle(ident, 1, 0)), 0, "пеленг: вправо = 0°");
eq(Math.round(L.screenAngle(ident, 0, 1)), 90, "пеленг: вниз = 90°");
eq(Math.round(L.screenAngle(ident, -1, 0)), 180, "пеленг: влево = 180°");
eq(L.screenAngle(ident, 0, 0), null, "пеленг: нулевой вектор — null");
eq(L.screenAngle(null, 1, 1), null, "пеленг: без аффина — null");
eq(L.arrowFor(0), "→", "стрелка: вправо");
eq(L.arrowFor(90), "↓", "стрелка: вниз");
eq(L.arrowFor(180), "←", "стрелка: влево");
eq(L.arrowFor(-90), "↑", "стрелка: вверх, отрицательный угол");
eq(L.arrowFor(359), "→", "стрелка: 359° заворачивается вправо");
eq(L.arrowFor(44), "↘", "стрелка: ближайшее из восьми");
eq(L.arrowFor(NaN), "", "стрелка: нет угла — пусто");

console.log(`passed ${passed}, failed ${failed}`);
process.exit(failed ? 1 : 0);
