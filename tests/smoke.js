// tests/smoke.js — прогон web/index.html в фейковом DOM с настоящими данными.
//
// Ловит то, чего не видит `node --check`: отсутствующие элементы, падения draw(),
// пересборку панели «рядом», автоотметку на пустых данных, выбор уровня тайлов
// и то, что выключенная категория гаснет во всех слоях.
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

function ctx2d() {
  const noop = () => {};
  return new Proxy({}, {
    get(t, k) {
      if (k in t) return t[k];
      if (k === "measureText") return () => ({ width: 24 });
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
      const attr = "data-" + ds[1];
      for (const c of e.children) {
        if (Object.prototype.hasOwnProperty.call(c.dataset, ds[1].replace(/-([a-z])/g, (m, s) => s.toUpperCase()))) {
          if (ds[2] === undefined || c.dataset[ds[1].replace(/-([a-z])/g, (m, s) => s.toUpperCase())] == ds[2]) out.push(c);
        }
      }
      void attr;
      return out;
    },
    querySelector() { return null; },
    closest() { return null; },
    getContext() { return ctx2d(); },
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

class FakeImage {
  constructor() { this.naturalWidth = 0; this.naturalHeight = 0; this.complete = false; }
  set src(v) {
    this._src = v;
    const isTile = /\/tiles\//.test(String(v));
    setTimeout(() => {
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

process.on("uncaughtException", e => { errors.push("uncaught: " + e.stack); });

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

// Пины: маленький набор, чтобы проверять слой и трейсеры.
store.set("gsmap.pins.v1", JSON.stringify([5, 6, 194, 403, 508, 626, 694, 833]));
store.set("gsmap.pinopts.v1", JSON.stringify({ tracers: true, count: 3, show: true }));

function check(name, cond, extra) {
  if (cond) return;
  errors.push(name + (extra !== undefined ? " :: " + extra : ""));
}

setTimeout(() => {
  try {
    probe("draw()"); probe("updateNear()"); probe("renderNear()");

    check("logic.js загружен", probe("typeof GSLogic") === "object");
    check("POLL_MS = 100", probe("POLL_MS") === 100, probe("POLL_MS"));
    check("пины построены", probe("pinnedPts.length") > 0, probe("pinnedPts.length"));
    check("трейсеры есть", probe("tracers.length") > 0, probe("tracers.length"));
    check("слой пинов отрисован", probe("pinsShown") > 0, probe("pinsShown"));
    check("heading через GSLogic", probe("!!headingScreen({x:100,y:100})"));

    // ---- пирамида тайлов ----
    check("index.json тайлов загружен", probe("!!tileIdx"));
    check("основа координат — 11264×9728", probe("IW") === 11264 && probe("IH") === 9728,
          probe("IW") + "x" + probe("IH"));
    check("уровни по возрастанию",
          JSON.stringify(probe("tileLevels.map(l=>l.scale)")) === "[0.25,0.5,1,2]",
          JSON.stringify(probe("tileLevels.map(l=>l.scale)")));
    check("зум 1.0 -> уровень 1.0", probe("tileLevelFor(1).scale") === 1,
          probe("tileLevelFor(1).scale"));
    check("зум 8 -> максимум 2.0", probe("tileLevelFor(8).scale") === 2,
          probe("tileLevelFor(8).scale"));
    check("зум 0.2 -> 0.25", probe("tileLevelFor(0.2).scale") === 0.25,
          probe("tileLevelFor(0.2).scale"));

    probe("view.s = 1.0; view.ox = -4000; view.oy = -3500; draw();");
    check("тайлы запрошены", probe("tileCache.size + tilePending.size") > 0,
          probe("tileCache.size + tilePending.size"));

    // ---- панель «рядом»: узлы переиспользуются ----
    probe("toggleNear()");
    probe("renderNear()");
    const rows = elements.get("nearlist").children.length;
    check("строки панели построены", rows > 0, rows);
    const firstRow = elements.get("nearlist").children[0];
    probe("renderNear()");
    check("узлы панели переиспользованы",
          elements.get("nearlist").children[0] === firstRow);

    // ---- глобальный фильтр категорий ----
    // Смотрим туда, где точно есть точки: центр на игроке, зум 1.2.
    probe(`(function(){
      if(player){ view.s = 1.2;
        view.ox = innerWidth/2 - player.px * view.s;
        view.oy = innerHeight/2 - player.py * view.s; }
      updateNear(); draw();
    })()`);
    const g = probe(`(function(){
      const all = new Set(points.map(p => p.cat));
      const visibleAll = ptsShown;
      // категория, которая точно в кадре — из ближайших к игроку
      const nearCat = nearList.length ? nearList[0].p.cat : null;
      const withMarker = markers.find(m => m.pointId != null && !collected.has(m.pointId));
      const markerCat = withMarker ? withMarker.cat : null;

      let passed = -1;
      if(markerCat != null){
        filtCats = new Set(all); filtCats.delete(markerCat);
        const off = catOn(markerCat);
        passed = 0;
        for(const m of markers){
          if(m.pointId != null && collected.has(m.pointId)) continue;
          if(!catOn(m.cat)) continue;
          if(m.cat === markerCat) passed++;
        }
        draw();
        var offState = { off: off, passed: passed, markerCat: markerCat };
      }

      let visibleFiltered = visibleAll;
      if(nearCat != null){
        filtCats = new Set(all); filtCats.delete(nearCat);
        draw();
        visibleFiltered = ptsShown;
      }

      filtCats = new Set();
      draw();
      const none = ptsShown;

      filtCats = null;
      draw();
      return JSON.stringify(Object.assign({ visibleAll: visibleAll,
        visibleFiltered: visibleFiltered, none: none, nearCat: nearCat,
        allAfter: ptsShown }, offState || {}));
    })()`);
    const parsed = JSON.parse(g);
    check("видимые точки есть", parsed.visibleAll > 0, g);
    check("фильтр убирает точки из кадра", parsed.visibleFiltered < parsed.visibleAll, g);
    check("пустой фильтр — ни одной статической точки", parsed.none === 0, g);
    check("снятый фильтр возвращает всё", parsed.allAfter === parsed.visibleAll, g);
    if (parsed.markerCat !== undefined) {
      check("выключенная категория не проходит фильтр", parsed.off === false, g);
      check("живые маркеры категории скрыты", parsed.passed === 0, g);
    }
    check("маркер помнит свою категорию", probe("markers.some(m=>m.cat != null)"));

    // ---- собранная точка гасит маркер ----
    const before = probe("markers.filter(m=>m.pointId!=null && !collected.has(m.pointId)).length");
    probe("(function(){ const m = markers.find(x=>x.pointId!=null); if(m){ collected.add(m.pointId); saveCollected(); } })()");
    const after = probe("markers.filter(m=>m.pointId!=null && !collected.has(m.pointId)).length");
    check("собранная точка гасит маркер", after < before, before + " -> " + after);
    probe("draw()");

    // ---- автоотметка без наблюдений не срабатывает ----
    probe("collected.clear(); obs = {}; saveCollected(); updateNear();");
    check("на пустых наблюдениях ничего не отмечено", probe("collected.size") === 0,
          probe("collected.size"));

    const auto = probe(`(function(){
      const c = nearList.find(x => x.p.id != null && GSLogic.isAutoGroup(groupOf(x.p.cat)));
      if(!c) return "нет подходящей точки рядом";
      const id = c.p.id;
      obs[id] = { s:"gone", seen:true, hit:0, miss:9, wy:null, t:Date.now() };
      c.rec = obs[id];
      const okAuto = GSLogic.canAutoCollect(obs[id], 1.0, groupOf(c.p.cat));
      return okAuto && !collected.has(id) ? "ok" : "не сработало";
    })()`);
    check("автоотметка после наблюдения", auto === "ok", auto);

    console.log("hplay:", elements.get("hplay").textContent);
    console.log("hnear:", elements.get("hnear").textContent);
  } catch (e) {
    errors.push("checks: " + e.stack);
  }

  setTimeout(() => {
    check("тайлы отрисованы", probe("tilesShown") > 0, probe("tilesShown"));
    console.log("rows:", elements.get("nearlist").children.length,
                "| pins:", probe("pinsShown"),
                "| tracers:", probe("tracers.length"),
                "| tiles:", probe("tilesShown"),
                "| cached:", probe("tileCache.size"));
    console.log("errors:", errors.length);
    for (const e of errors) console.log("  ! " + e);
    process.exit(errors.length ? 1 : 0);
  }, 300);
}, 400);
