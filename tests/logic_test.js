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
ok(L.canAutoVisitChest(visitChest, 3.0, "Chests", 5), "визит вплотную + активный мир -> сундук отмечается");
ok(!L.canAutoVisitChest(visitChest, 5.0, "Chests", 5), "слишком далеко — не отмечаем");
ok(!L.canAutoVisitChest(visitChest, 3.0, "Puzzle Chest", 5), "головоломочный сундук не отмечаем этим способом");
ok(!L.canAutoVisitChest(visitChest, 3.0, "Chests", 0), "без живых сущностей рядом область может быть выгружена");
ok(!L.canAutoVisitChest(L.newRecord(), 3.0, "Chests", 5), "без подтверждённых тиков визита не отмечаем");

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

console.log(`passed ${passed}, failed ${failed}`);
process.exit(failed ? 1 : 0);
