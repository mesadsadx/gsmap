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
    chestMinNearby: 3,  // рядом должны читаться другие живые сущности
    autoTicks: 4,       // столько тиков «нет» подряд — и объект считается подобранным
    maxRecords: 5000,   // сколько наблюдений держим в localStorage
  };

  function newRecord() {
    return { s: "unknown", seen: false, hit: 0, miss: 0, wy: null, t: 0 };
  }

  // Глобальный фильтр категорий. Один предикат на все слои: статика, обзорный
  // битмап, пины, трейсеры, живые маркеры и панель «рядом». Раньше фильтр
  // доходил только до статики, поэтому выключенные «цветы» продолжали гореть
  // живыми маркерами у игрока.
  //   filt === null  -> включено всё
  //   cat == null    -> категория неизвестна (живая сущность без wiki-точки),
  //                     фильтру не подчиняется: прятать нечего.
  function catShown(filt, cat) {
    if (!filt) return true;
    if (cat == null) return true;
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

  // Запасной путь для сундуков, которые ридер ни разу не увидел: игрок
  // подошёл вплотную в загруженной области, рядом есть другие живые сущности,
  // но сам gadget стабильно отсутствует. Это не срабатывает на дальних точках.
  function canAutoVisitChest(rec, dist, group, nearbyLive, cfg) {
    const C = cfg || CFG;
    if (group !== "Chests" || !rec) return false;
    if (dist > C.chestVisitR) return false;
    if ((rec.visitMiss || 0) < C.chestVisitTicks) return false;
    return nearbyLive >= C.chestMinNearby;
  }

  function statusLabel(rec, collected, group) {
    if (collected) return group === "Enemies"
      ? { key: "defeated", text: "побеждён" }
      : { key: "collected", text: "собрано" };
    if (!rec || rec.seen !== true) return { key: "unseen", text: "не виден" };
    if (rec.s === "present") return { key: "present", text: "в мире" };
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

  return {
    CFG: CFG,
    GROUP_TYPES: GROUP_TYPES,
    AUTO_GROUPS: AUTO_GROUPS,
    newRecord: newRecord,
    catShown: catShown,
    expectedTypes: expectedTypes,
    isAutoGroup: isAutoGroup,
    findMatch: findMatch,
    observe: observe,
    canAutoCollect: canAutoCollect,
    canAutoVisitChest: canAutoVisitChest,
    statusLabel: statusLabel,
    yawVector: yawVector,
    screenDir: screenDir,
    pruneRecords: pruneRecords,
  };
});
