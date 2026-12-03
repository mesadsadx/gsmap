// tests/smoke.js — прогон web/index.html в фейковом DOM с настоящими данными.
//
// Ловит то, чего не видит `node --check`: отсутствующие элементы, падения draw(),
// пересборку панели «рядом», автоотметку на пустых данных и — главное — поведение
// пирамиды тайлов: fallback на родительский уровень, отсутствие дыр на глубоком
// зуме, крайние тайлы, обрезку очереди при быстром перемещении, битые тайлы.
//
// Требует настоящих web/points.json, markers.json, player.json, transform.json
// и собранной пирамиды web/tiles/ (см. web/maketiles.py). Без них — skip.
//
//     node tests/smoke.js
"use strict";

const fs = require("fs");
const vm = require("vm");
const path = require("path");

const ROOT = path.join(__dirname, "..", "web");

function need(rel) {
  const p = path.join(ROOT, rel);
  if (!fs.existsSync(p)) {
    console.log(`skip: нет ${rel} (соберите данные: fetch_points.py, web/maketiles.py)`);
    process.exit(0);
  }
  return fs.readFileSync(p, "utf8");
}

const html = need("index.html");
const logic = need("logic.js");
const js = html.match(/<script>([\s\S]*)<\/script>/)[1];

const errors = [];
const ids = new Set([...html.matchAll(/id="([^"]+)"/g)].map(m => m[1]));

function ctx2d(rec) {
  const noop = () => {};
  return new Proxy({}, {
    get(t, k) {
      if (k in t) return t[k];
      if (k === "measureText") return () => ({ width: 24 });
      if (k === "drawImage") return (...args) => { rec.push(args); };
      return noop;
    },
    set(t, k, v) { t[k] = v; return true; },
  });
}

function el(tag) {
  const e = {
    tagName: tag || "div",
    id: "",
    style: {},
    dataset: {},
    children: [],
    parentNode: null,
    _rec: [],
    _ctx: null,
    classList: {
      _s: new Set(),
      add(c) { this._s.add(c); },
      remove(c) { this._s.delete(c); },
      toggle(c, v) { if (v === undefined) v = !this._s.has(c); v ? this._s.add(c) : this._s.delete(c); return v; },
      contains(c) { return this._s.has(c); },
    },
    _html: "",
    get innerHTML() { return this._html; },
    set innerHTML(v) { this._html = String(v); this.children = []; },
    textContent: "",
    value: "",
    checked: true,
    width: 0, height: 0,
    addEventListener() {}, removeEventListener() {},
    appendChild(c) { this.children.push(c); c.parentNode = this; return c; },
    removeChild(c) { this.children = this.children.filter(x => x !== c); c.parentNode = null; return c; },
    remove() { if (this.parentNode) this.parentNode.removeChild(this); },
    setPointerCapture() {},
    querySelectorAll(sel) {
      const out = [];
      const ds = /\[data-([\w-]+)(?:="([^"]*)")?\]/.exec(sel || "");
      if (!ds) return out;
      const key = ds[1].replace(/-([a-z])/g, (m, s) => s.toUpperCase());
      for (const c of e.children) {
        if (!Object.prototype.hasOwnProperty.call(c.dataset, key)) continue;
        if (ds[2] === undefined || c.dataset[key] == ds[2]) out.push(c);
      }
      return out;
    },
    querySelector() { return null; },
    closest() { return null; },
    getContext() {
      if (!this._ctx) this._ctx = ctx2d(this._rec);
      return this._ctx;
    },
    getBoundingClientRect() { return { left: 0, top: 0, width: 800, height: 600 }; },
  };
  return e;
}

const elements = new Map();
const document = {
  getElementById(id) {
    if (!ids.has(id)) { errors.push("no element #" + id); return null; }
    if (!elements.has(id)) { const e = el("div"); e.id = id; elements.set(id, e); }
    return elements.get(id);
  },
  createElement(tag) { return el(tag); },
};

// Битые тайлы для проверки обработки ошибок: FakeImage зовёт onerror.
const BROKEN = new Set();
const imageLoads = [];

class FakeImage {
  constructor() { this.naturalWidth = 0; this.naturalHeight = 0; this.complete = false; }
  set src(v) {
    this._src = v;
    imageLoads.push(String(v));
    const isTile = /\/tiles\//.test(String(v));
    setTimeout(() => {
      if (BROKEN.has(String(v))) {
        if (this.onerror) this.onerror(new Error("broken tile"));
        return;
      }
      this.naturalWidth = isTile ? 512 : 11264;
      this.naturalHeight = isTile ? 512 : 9728;
      this.complete = true;
      if (this.onload) this.onload();
    }, 0);
  }
  get src() { return this._src; }
}

const store = new Map();
const localStorage = {
  getItem: k => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: k => store.delete(k),
};

const responses = {
  "transform.json": need("transform.json"),
  "player.json": need("player.json"),
  "markers.json": need("markers.json"),
  "points.json": need("points.json"),
  "tiles/index.json": need("tiles/index.json"),
};

async function fetchStub(url) {
  const key = String(url).replace(/^\.?\//, "");
  if (!(key in responses)) return { ok: false, json: async () => { throw 0; } };
  return { ok: true, json: async () => JSON.parse(responses[key]) };
}

const sandbox = {
  console, document, localStorage,
  Image: FakeImage,
  fetch: fetchStub,
  setTimeout, setInterval: () => 0, clearInterval: () => {}, clearTimeout,
  requestAnimationFrame: cb => setTimeout(cb, 0),
  performance: { now: () => Date.now() },
  innerWidth: 1600, innerHeight: 900, devicePixelRatio: 1,
  navigator: { clipboard: { writeText: async () => {} } },
  confirm: () => false,
  prompt: () => {},
  URL: { createObjectURL: () => "blob:", revokeObjectURL: () => {} },
  Blob: class {},
  Math, JSON, Set, Map, Number, String, Array, Object, Date, isNaN, parseInt, parseFloat,
  addEventListener() {},
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;

// Без этого асинхронный throw уходил в тишину: node печатал ничего и выходил 0.
process.on("uncaughtException", e => {
  console.log("uncaught:", (e && e.stack) || e);
  process.exit(1);
});

vm.createContext(sandbox);
try {
  vm.runInContext(logic, sandbox, { filename: "logic.js" });   // UMD -> sandbox.GSLogic
} catch (e) {
  errors.push("logic.js: " + e.stack);
}
try {
  vm.runInContext(js, sandbox, { filename: "app.js" });
} catch (e) {
  errors.push("app.js: " + e.stack);
}

const probe = expr => vm.runInContext(expr, sandbox);
const run = fn => probe(`(${fn})()`);
const sleep = ms => new Promise(r => setTimeout(r, ms));

function check(name, cond, extra) {
  if (cond) return;
  errors.push(name + (extra !== undefined ? " :: " + extra : ""));
}

store.set("gsmap.pins.v1", JSON.stringify([5, 6, 194, 403, 508, 626, 694, 833]));
store.set("gsmap.pinopts.v1", JSON.stringify({ tracers: true, count: 3, show: true }));

const cv = () => elements.get("cv");

// ctx2d держит ссылку на массив, отданную при первом getContext: подменять
// cv()._rec нельзя, иначе лог пишется в старый массив.
function drawLog() { return cv()._rec; }
function resetDrawLog() { cv()._rec.length = 0; }

// Явно навести камеру: центр карты на зум s.
function centerAt(wx, wz, s) {
  probe(`(function(){
    view.s = ${s};
    const q = worldToPixel(${wx}, ${wz});
    view.ox = innerWidth/2  - q.x * view.s;
    view.oy = innerHeight/2 - q.y * view.s;
  })()`);
}

function clearTiles() {
  probe(`(function(){
    tileCache.clear(); tilePending.clear(); tileFailed.clear();
    tileRetryAt.clear(); tileQueue.length = 0; tileActive = 0;
    tileWanted = { scale: -1, tx0: 0, tx1: -1, ty0: 0, ty1: -1 };
  })()`);
}

function queueKeys() {
  return probe("tileQueue.map(j => j.key)");
}

async function main() {
  await sleep(400);       // boot: index.json -> фон -> точки/маркеры

  // ---------- базовое ----------
  probe("draw()"); probe("updateNear()"); probe("renderNear()");
  check("logic.js загружен", probe("typeof GSLogic") === "object");
  check("позиция опрашивается 30 Гц", probe("PLAYER_POLL_MS") <= 40, probe("PLAYER_POLL_MS"));
  check("сущности реже позиции", probe("MARKERS_POLL_MS") > probe("PLAYER_POLL_MS"),
        probe("MARKERS_POLL_MS") + "/" + probe("PLAYER_POLL_MS"));
  check("сглаживание позиции есть", probe("typeof playerSmooth") === "function");
  check("пины построены", probe("pinnedPts.length") > 0, probe("pinnedPts.length"));
  check("трейсеры есть", probe("tracers.length") > 0, probe("tracers.length"));
  check("дуга/курс живы", probe("!!headingScreen({x:100,y:100})"));

  // ---------- пирамида ----------
  check("index.json тайлов загружен", probe("!!tileIdx"));
  check("основа координат — 11264×9728", probe("IW") === 11264 && probe("IH") === 9728,
        probe("IW") + "x" + probe("IH"));
  check("уровни по возрастанию",
        JSON.stringify(probe("tileScales")) === "[0.25,0.5,1,2]",
        JSON.stringify(probe("tileScales")));
  check("зум 1.0 -> уровень 1.0", probe("tileLevelFor(1).scale") === 1);
  check("зум 8 -> максимум 2.0", probe("tileLevelFor(8).scale") === 2);
  check("зум 0.2 -> 0.25", probe("tileLevelFor(0.2).scale") === 0.25);
  // тот же зум на retina-экране должен поднимать уровень
  const dprLevels = probe(`(function(){
    const save = dpr;
    dpr = 1;   const a = tileLevelFor(1).scale;
    dpr = 1.5; const b = tileLevelFor(1).scale;
    dpr = 2;   const c = tileLevelFor(0.5).scale;
    dpr = save;
    return JSON.stringify([a, b, c]);
  })()`);
  check("dpr 1 / 1.5 / 2 поднимают уровень", dprLevels === "[1,2,1]", dprLevels);

  // ---------- панель «рядом» ----------
  probe("toggleNear()"); probe("renderNear()");
  const rows = elements.get("nearlist").children.length;
  check("строки панели построены", rows > 0, rows);
  const firstRow = elements.get("nearlist").children[0];
  probe("renderNear()");
  check("узлы панели переиспользованы", elements.get("nearlist").children[0] === firstRow);

  // ---------- глобальный фильтр категорий ----------
  centerAt(-1483, 2850, 1.2);
  probe("updateNear(); draw();");
  const g = run(`function(){
    const all = new Set(points.map(p => p.cat));
    const visibleAll = ptsShown;
    const nearCat = nearList.length ? nearList[0].p.cat : null;
    const withMarker = markers.find(m => m.pointId != null && !collected.has(m.pointId));
    const markerCat = withMarker ? withMarker.cat : null;
    let passed = -1, off = null;
    if(markerCat != null){
      filtCats = new Set(all); filtCats.delete(markerCat);
      off = catOn(markerCat);
      passed = 0;
      for(const m of markers){
        if(m.pointId != null && collected.has(m.pointId)) continue;
        if(!catOn(m.cat)) continue;
        if(m.cat === markerCat) passed++;
      }
      draw();
    }
    let visibleFiltered = visibleAll;
    if(nearCat != null){
      filtCats = new Set(all); filtCats.delete(nearCat);
      draw();
      visibleFiltered = ptsShown;
    }
    filtCats = new Set(); draw();
    const none = ptsShown;
    filtCats = null; draw();
    return JSON.stringify({ visibleAll, visibleFiltered, none,
      allAfter: ptsShown, nearCat, markerCat, off, passed });
  }`);
  const f = JSON.parse(g);
  check("видимые статические точки есть", f.visibleAll > 0, g);
  check("фильтр убирает точки из кадра", f.visibleFiltered < f.visibleAll, g);
  check("пустой фильтр — ни одной статической точки", f.none === 0, g);
  check("снятый фильтр возвращает всё", f.allAfter === f.visibleAll, g);
  check("маркер помнит свою категорию", probe("markers.some(m=>m.cat != null)"));
  if (f.markerCat != null) {
    check("выключенная категория не проходит фильтр", f.off === false, g);
    check("живые маркеры категории скрыты", f.passed === 0, g);
  }

  // ---------- неизвестные объекты ----------
  const u = run(`function(){
    const unknown = markers.filter(m => m.cat == null);
    const before = catOn(null);
    $("l-allcats-off").onclick();
    const offKnown = catOn(null);
    const offAll = catOn(1);
    const cats = filtCats ? filtCats.size : -1;
    const boxOff = $("l-showunknown").checked;
    $("l-allcats-on").onclick();
    return JSON.stringify({
      hasUnknown: unknown.length, before, offKnown, offAll, cats, boxOff,
      backOn: catOn(null), backBox: $("l-showunknown").checked,
      backCats: filtCats === null,
    });
  }`);
  const un = JSON.parse(u);
  check("неизвестные сущности есть в данных", un.hasUnknown > 0, u);
  check("по умолчанию неизвестные видны", un.before === true, u);
  check("«отключить все» гасит неизвестные", un.offKnown === false, u);
  check("«отключить все» гасит и известные", un.offAll === false, u);
  check("чекбокс неизвестных снят вместе с категориями", un.boxOff === false, u);
  check("«включить все» возвращает неизвестные", un.backOn === true && un.backCats, u);
  check("и ставит галочку обратно", un.backBox === true, u);

  // отдельно: переключатель сам по себе не трогает категории
  const solo = run(`function(){
    filtCats = null;
    setShowUnknown(false);
    const a = catOn(null), b = catOn(5), cats = filtCats;
    setShowUnknown(true);
    return JSON.stringify({ a, b, catsNull: cats === null, c: catOn(null) });
  }`);
  const so = JSON.parse(solo);
  check("переключатель гасит только неизвестные", so.a === false && so.b === true, solo);
  check("категории при этом не фильтруются", so.catsNull, solo);
  check("обратно включается", so.c === true, solo);

  // ---------- сундуки: доказанное присутствие и забран ----------
  // Живой сундук опознаётся только объектом почти на точке, простоявшим два
  // тика подряд одним eid. Чужой gadget в шести метрах — не сундук, и его
  // исчезновение не должно отмечать точку.
  probe("(function(){ window.__savedMarkers = markers; window.__savedMarkersTs = markersTs; })()");
  const chest = run(`function(){
    const p = points.find(q => groupOf(q.cat) === "Chests" && q.id != null);
    if(!p) return JSON.stringify({ err: "нет сундуков" });
    playerWorld = { wx: p.wx, wy: p.wy, wz: p.wz };
    playerTs = Date.now(); playerStatus = "ok";
    const mk = { wx: p.wx, wy: p.wy, wz: p.wz, type: "gadget",
                 configID: 70290044, eid: 4242, px: 0, py: 0 };
    collected.delete(p.id);
    delete obs[p.id];
    const cidBefore = chestIds["70290044"] | 0;
    markers = []; markersTs = Math.max(Date.now(), lastObservedMarkersTs + 1); updateNear();
    const one = obs[p.id] ? obs[p.id].s : "none";
    markers = [mk]; markersTs = Math.max(Date.now(), lastObservedMarkersTs + 1); updateNear();
    updateNear(); // повторный опрос того же снимка не доказывает присутствие
    const duplicate = obs[p.id] ? obs[p.id].s : "none";
    markersTs = Math.max(Date.now(), lastObservedMarkersTs + 1); updateNear();
    const st = obs[p.id] ? obs[p.id].s : "none";
    const learned = chestIds["70290044"] | 0;
    markers = [];
    for(let i = 0; i < GSLogic.CFG.chestGoneTicks + 2; i++){ markersTs = Math.max(Date.now(), lastObservedMarkersTs + 1); updateNear(); }
    const gone = obs[p.id] ? obs[p.id].s : "none";
    return JSON.stringify({
      id: p.id, cidBefore, learned, st, gone,
      one, duplicate, marked: collected.has(p.id),
      sight: obs[p.id] ? obs[p.id].sight : 0,
    });
  }`);
  const ch = JSON.parse(chest);
  check("нашлась точка сундука", !ch.err, chest);
  check("один тик не объявляет сундук стоящим", ch.one !== "present", chest);
  check("повтор снимка не считается новым наблюдением", ch.duplicate !== "present", chest);
  check("два тика одним eid -> сундук в мире", ch.st === "present", chest);
  check("cid сундука выучен", ch.learned > ch.cidBefore, chest);
  check("исчезновение доказанного сундука -> забран", ch.gone === "gone", chest);
  check("точка отмечена собранной", ch.marked === true, chest);

  // чужой gadget рядом: не сундук, и отметки быть не должно
  const decoy = run(`function(){
    const p = points.find(q => groupOf(q.cat) === "Chests" && q.id != null);
    playerWorld = { wx: p.wx, wy: p.wy, wz: p.wz };
    playerTs = Date.now(); playerStatus = "ok";
    collected.delete(p.id);
    obs[p.id] = GSLogic.newRecord();
    const mk = { wx: p.wx + 6.0, wy: p.wy, wz: p.wz, type: "gadget",
                 configID: 12345678, eid: 777, px: 0, py: 0 };
    for(let i = 0; i < 3; i++){ markers = [mk]; markersTs = Math.max(Date.now(), lastObservedMarkersTs + 1); updateNear(); }
    const st = obs[p.id] ? obs[p.id].s : "none";
    const sight = obs[p.id] ? (obs[p.id].sight | 0) : 0;
    markers = [];
    for(let i = 0; i < GSLogic.CFG.chestGoneTicks + 2; i++){ markersTs = Math.max(Date.now(), lastObservedMarkersTs + 1); updateNear(); }
    return JSON.stringify({ st, sight, marked: collected.has(p.id) });
  }`);
  const dk = JSON.parse(decoy);
  check("gadget в 6 м не считается сундуком", dk.st !== "present" && dk.sight === 0, decoy);
  check("и точка не отмечается собранной", dk.marked === false, decoy);

  // вернуть живые маркеры: дальше по списку на них опираются другие проверки
  probe("(function(){ markers = window.__savedMarkers; markersTs = window.__savedMarkersTs; })()");

  // ---------- тайлы: fallback при пустом кеше ----------
  clearTiles();
  centerAt(0, 0, 6);                       // уровень 2, ничего не загружено
  resetDrawLog();
  probe("draw()");
  const logBg = drawLog();
  check("на глубоком зуме фон всё равно рисуется", logBg.some(a => a.length === 9),
        logBg.length);
  check("фон рисуется источником-кропом", logBg.some(a => a.length === 9 && a[0] && !a[0].naturalWidth === false));
  check("пока тайлов нет — tilesShown = 0", probe("tilesShown") === 0, probe("tilesShown"));
  check("запросы тайлов поставлены", probe("tileQueue.length + tileActive + tileCache.size") > 0);

  // ---------- тайлы: fallback на родительский уровень ----------
  probe(`(function(){
    tileQueue.length = 0; tilePending.clear();
    const l = tileLevels[2];                    // уровень 1.00
    const q = GSLogic.tilesInRect(l, TILE, GSLogic.viewRect(view, innerWidth, innerHeight), 0, IW, IH)[0];
    const im = { complete: true, naturalWidth: 512, naturalHeight: 512, src: "parent-tile" };
    tileCache.set(GSLogic.tileKey(l.scale, q.tx, q.ty), im);
  })()`);
  resetDrawLog();
  probe("draw()");
  const logParent = drawLog();
  check("недостающий тайл прикрыт родителем",
        logParent.some(a => a[0] && a[0].src === "parent-tile"), logParent.length);
  check("родитель рисуется по своему прямоугольнику (5 аргументов)",
        logParent.some(a => a[0] && a[0].src === "parent-tile" && a.length === 5));

  // ---------- тайлы: после загрузки дыры закрываются ----------
  await sleep(60); probe("draw()");
  await sleep(60); probe("draw()");
  await sleep(200);
  probe("draw()");
  check("после загрузки текущий уровень рисуется", probe("tilesShown") > 0, probe("tilesShown"));

  // ---------- тайлы: крайние тайлы ----------
  const edge = run(`function(){
    const l = tileLevels[0];                 // 0.25: 2816×2432 при тайле 512
    const rect = { x0: IW - 300, y0: IH - 300, x1: IW + 500, y1: IH + 500 };
    const tiles = GSLogic.tilesInRect(l, TILE, rect, 0, IW, IH);
    const last = tiles[tiles.length - 1];
    return JSON.stringify({
      n: tiles.length,
      anyPartial: tiles.some(t => t.partial),
      maxX: Math.max.apply(null, tiles.map(t => t.bx1)),
      maxY: Math.max.apply(null, tiles.map(t => t.by1)),
      lastW: last ? (last.bx1 - last.bx0) : -1,
      lastH: last ? (last.by1 - last.by0) : -1,
      fullW: TILE / l.scale,
    });
  }`);
  const ed = JSON.parse(edge);
  check("правый/нижний край даёт неполные тайлы", ed.anyPartial, edge);
  check("край не выходит за карту", ed.maxX <= 11264.0001 && ed.maxY <= 9728.0001, edge);
  check("неполный тайл меньше полного",
        ed.lastW < ed.fullW + 1e-6 || ed.lastH < ed.fullW + 1e-6, edge);

  // рисуем у правого нижнего угла и проверяем, что все вызовы с положительным размером
  centerAt(0, 0, 2);
  probe(`(function(){
    const q = worldToPixel(0, 0);            // правый нижний угол мира
    view.ox = innerWidth  - q.x*view.s - 40;
    view.oy = innerHeight - q.y*view.s - 40;
  })()`);
  await sleep(80); probe("draw()");
  await sleep(80); probe("draw()");
  await sleep(120);
  resetDrawLog();
  probe("draw()");
  const logEdge = drawLog().filter(a => a.length === 5);
  check("у края тайлы всё равно рисуются", logEdge.length > 0, logEdge.length);
  check("нулевых размеров нет",
        logEdge.every(a => a[3] > 0 && a[4] > 0),
        JSON.stringify(logEdge.map(a => [a[3], a[4]]).slice(0, 5)));

  // ---------- тайлы: у крайнего тайла обрезается источник ----------
  const crop = run(`function(){
    const l = tileLevels[0];                 // 0.25
    const rect = { x0: IW - 200, y0: 0, x1: IW + 200, y1: 200 };
    const q = GSLogic.tilesInRect(l, TILE, rect, 0, IW, IH).pop();
    document.getElementById("cv")._rec.length = 0;
    drawTileImage({ complete:true, naturalWidth:512 }, q, l.scale);
    const calls = document.getElementById("cv")._rec.slice();
    return JSON.stringify({
      partial: q.partial,
      args: calls.length ? calls[0].length : 0,
      sw: calls.length ? calls[0][3] : -1,
      dw: calls.length ? calls[0][7] : -1,
    });
  }`);
  const cr = JSON.parse(crop);
  check("крайний тайл считается неполным", cr.partial === true, crop);
  check("источник крайнего тайла обрезается (9 аргументов)", cr.args === 9, crop);
  check("обрезка источника меньше 512", cr.sw > 0 && cr.sw < 512, crop);
  check("dest шире обрезки при зуме > 1", cr.dw > cr.sw, crop);

  // ---------- тайлы: быстрое перемещение ----------
  clearTiles();
  centerAt(-1483, 2850, 2);
  probe("draw()");
  const beforeJump = queueKeys().length;
  centerAt(5000, -3000, 2);               // прыжок на другой конец карты
  probe("draw()");
  const stale = probe(`tileQueue.filter(j => !GSLogic.jobWanted(j, tileWanted)).length`);
  const keys = queueKeys();
  check("после прыжка старых запросов не осталось", stale === 0, stale);
  check("в очереди нет дублей", new Set(keys).size === keys.length, keys.length);
  check("очередь не растёт бесконечно", keys.length < 200, beforeJump + " -> " + keys.length);

  // ---------- тайлы: битый тайл не грузится по кругу ----------
  clearTiles();
  BROKEN.clear();
  centerAt(0, 0, 6);
  probe("(function(){ const q = worldToPixel(0,0); view.ox = -q.x*view.s + 10; view.oy = -q.y*view.s + 10; })()");
  const brokenKey = probe(`(function(){
    const l = tileLevelFor(view.s);
    const q = GSLogic.tilesInRect(l, TILE, GSLogic.viewRect(view, innerWidth, innerHeight), 0, IW, IH)[0];
    return GSLogic.tileKey(l.scale, q.tx, q.ty);
  })()`);
  const brokenSrc = "tiles/" + brokenKey + ".webp";
  BROKEN.add(brokenSrc);
  imageLoads.length = 0;
  probe("draw()");
  await sleep(40);
  probe("draw()");
  await sleep(40);
  probe("draw()");
  await sleep(40);
  const brokeLoads = imageLoads.filter(s => s === brokenSrc).length;
  check("битый тайл запрошен не больше maxAttempts раз", brokeLoads <= 2, brokeLoads);
  check("битый тайл помечен", probe(`tileFailed.get("${brokenKey}") || 0`) >= 1,
        brokenKey + " -> " + probe(`tileFailed.get("${brokenKey}") || 0`));
  check("в очереди его больше нет", queueKeys().indexOf(brokenKey) < 0, queueKeys().slice(0, 5));
  const loadsBefore = imageLoads.filter(s => s === brokenSrc).length;
  probe("draw()");
  await sleep(40);
  probe("draw()");
  await sleep(40);
  const loadsAfter = imageLoads.filter(s => s === brokenSrc).length;
  check("после отказа тайл не запрашивается снова", loadsAfter === loadsBefore,
        loadsBefore + " -> " + loadsAfter);
  check("в полёте не висит", probe(`tilePending.has("${brokenKey}")`) === false);
  BROKEN.clear();

  // ---------- собранная точка гасит маркер ----------
  const before = probe("markers.filter(m=>m.pointId!=null && !collected.has(m.pointId)).length");
  probe("(function(){ const m = markers.find(x=>x.pointId!=null); if(m){ collected.add(m.pointId); saveCollected(); } })()");
  const after = probe("markers.filter(m=>m.pointId!=null && !collected.has(m.pointId)).length");
  check("собранная точка гасит маркер", after < before, before + " -> " + after);

  // ---------- автоотметка ----------
  probe("collected.clear(); obs = {}; saveCollected(); updateNear();");
  check("без наблюдений ничего не отмечено", probe("collected.size") === 0, probe("collected.size"));
  const auto = run(`function(){
    const c = nearList.find(x => x.p.id != null && GSLogic.isAutoGroup(groupOf(x.p.cat)));
    if(!c) return "нет подходящей точки рядом";
    const id = c.p.id;
    obs[id] = { s:"gone", seen:true, hit:0, miss:9, wy:null, t:Date.now() };
    c.rec = obs[id];
    const okAuto = GSLogic.canAutoCollect(obs[id], 1.0, groupOf(c.p.cat));
    return okAuto && !collected.has(id) ? "ok" : "не сработало";
  }`);
  check("автоотметка после наблюдения", auto === "ok", auto);

  console.log("rows:", rows,
              "| pins:", probe("pinsShown"),
              "| tracers:", probe("tracers.length"),
              "| next:", probe("nextList.length"),
              "| tiles:", probe("tilesShown"),
              "| cached:", probe("tileCache.size"),
              "| queue:", probe("tileQueue.length"));
  console.log("errors:", errors.length);
  for (const e of errors) console.log("  ! " + e);
  process.exit(errors.length ? 1 : 0);
}

main().catch(e => {
  console.log("fatal:", e && e.stack || e);
  process.exit(1);
});
