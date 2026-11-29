# gsmap — read-only живая карта Genshin Impact 7.2.0

Набор инструментов, которые читают состояние мира Genshin Impact (позиция игрока,
ближайшие сущности) из `/proc/<pid>/mem` и показывают это на большой карте Тейвата
в браузере. Плюс MCP-сервер для LLM и офлайн-утилиты для реверса смещений.

**Принцип: только чтение.** Никаких записей в память игры, инъекций, хуков,
изменения клиента. Всё — `pread()` по `/proc/<pid>/mem`.

## Компоненты

| Файл | Назначение |
|---|---|
| `gsmap-live.py` | основной ридер: arena → InLevelManagers → `LFEMMJADHPE` → игрок + список сущностей; пишет `web/player.json`, `web/markers.json` |
| `fetch_points.py` | выгрузка статических точек интерактивной карты → `web/points.json` (в мировых координатах) |
| `probe_managers.py` | зонд реестра менеджеров (поиск классов) |
| `probe_entity.py` | разовый зонд configID по сущностям |
| `dumpindex.py` | индексатор дампа Il2CppDumper (`dump.cs`) в SQLite |
| `pedis.py` | офлайн PE: RVA → файловое смещение → дизасм (objdump) |
| `gsmap-server.py` | HTTP JSON-бридж (альтернатива файлам) |
| `gsmap-mcp.py` | MCP stdio-сервер (JSON-RPC 2.0, protocol 2024-11-05) |
| `web/index.html` | большая карта + калибровка + диагностика координат |
| `web/radar.html` | локальный радар |
| `web/transform.json` | аффин `world → pixel` |
| `gscan.rs` / `pefind.rs` | утилиты сканирования памяти / PE (собираются в `gscan` / `pefind`) |
| `structures_7_2_0.json` | выжимка структур 7.2.0 |
| `offsets_7_0.hpp` | оффсеты 7.0 (историческая база) |

## Проверенная цепочка (7.2.0)

```
base              = 0x140000000
arena             = u64(base + 0x586B480)
_inLevelManagers  = u64(arena + 0x6DA0)        List<InLevelManager>
entity-manager    = элемент с именем класса LFEMMJADHPE
player            = u64(mgr + 0x78)            GCGEJOPPGAE
entity list       = u64(mgr + 0x188)           List<GCGEJOPPGAE>
entity.pos        = +0x354   Vector3
entity.rot        = +0x430   Quaternion
entity.configID   = +0x48C   uint
```

Классификация по `configID`:
`1xxxxxxx` — аватары, `2xxxxxxx` — монстры, `5/7xxxxxxx` — гаджеты/сундуки,
`8/9xxxxxxx` — спец/прокси, `4xxx` — NPC.

## Координатная система

Игрок (`mgr+0x78`) и сущности (`mgr+0x188`) — **один и тот же класс `GCGEJOPPGAE`**,
позиция в **одном поле `+0x354`**. Это одна система мировых координат.
Калибровочный сдвиг применяется к обоим через единый `transform` (`worldToPixel`).
`web/transform.json` — базовый («до калибровки»), `localStorage["gsmap.transform.v1"]`
— текущий (после калибровки в браузере).

## Карта и калибровка

Официальный API карты (нужны заголовки `User-Agent` + `Referer: https://webstatic.mihoyo.com/`):

```
https://api-takumi.mihoyo.com/common/map_user/ys_obc/v1/map/info?map_id=2&app_sn=ys_obc&lang=zh-cn
```

- `total_size=[22528,20480]`, `origin=[12524,7406]`, тайлы `2048×2048` PNG, сетка 11×10.
- `world → official` (gist, патч 1.6, 1:1):
  `x_pos = -z - 749.9086303710938`, `y_pos = -x + 2329.9357585906982`;
  пиксель = `(x_pos + originX, y_pos + originY)`.
- Регистрация официальных тайлов к `web/maps/teyvat_7.2.webp` через SIFT:
  равномерный масштаб **0.5** (не 0.475!), сдвиг `(2304.04, 1279.79)`,
  602 inlier, медианная невязка **0.4 px**.
- Итоговый `world → webp` (см. `web/transform.json`):
  `px = -0.5*wz + 8190.83`, `py = -0.5*wx + 6147.80`.

Калибровка в `web/index.html`: 1 точка — сдвиг, 2 — по осям, 3+ — полный аффин
(least squares, невязки по точкам). Кнопка **«диаг»** показывает сырые мировые
координаты игрока и ближайших сущностей и их пиксели **до и после** калибровки.

## Слой статических точек

`fetch_points.py` тянет `map/point/list` (map_id=2), конвертирует `(x_pos,y_pos)`
в мировые координаты (`wx = -y_pos + 2329.94`, `wz = -x_pos - 749.91`) и пишет
`web/points.json` (`{labels:{id:имя}, points:[{wx,wz,l,a,z}]}`). Веб-карта
проецирует их тем же `transform`, что и живые сущности, отдельным слоем.

- ~90 332 точки, 722 категории (`label_id` → китайское имя из `label_list`),
  9 `area_id`, 4 `z_level` (0 — поверхность, 1–3 — подземные уровни Сумеру и др.).
- Проверка: 99.7% точек и 99.5% сундуков ложатся на сушу под текущим `transform`.
- Кнопка **«слои»**: статика / живые сущности / игрок, фильтры по `area_id`,
  `z_level` и категориям (поиск + чекбоксы). Статика рисуется под живыми
  маркерами с децимацией по зуму.

```bash
python3 fetch_points.py            # из сети
python3 fetch_points.py --from saved_point_list.json   # из сохранённого ответа
```

## Запуск

```bash
# 1) ридер (PID игры; можно без --pid — найдёт сам)
python3 gsmap-live.py --pid <PID> --loop --interval 0.25

# 2) статичный сервер для web/
cd web && python3 -m http.server 8000

# 3) открыть
#    http://localhost:8000/index.html   — большая карта
#    http://localhost:8000/radar.html   — радар
```

MCP (stdio), пример регистрации в клиенте:

```json
{ "mcpServers": { "gsmap": { "command": "python3",
  "args": ["/path/to/gsmap-mcp.py"] } } }
```

## Большие и сторонние данные (в репозиторий не входят)

`dump_index.sqlite` (~132 MB), `Dump/` (`Assembly-CSharp.txt` ~76 MB),
`web/points.json` (~5 MB) и `web/maps/*.webp` (карта, ~26 MB) — производные/сторонние,
не коммитятся. Генерируются/добываются локально:

```bash
python3 dumpindex.py build Dump/Assembly-CSharp.txt dump_index.sqlite
python3 fetch_points.py
```

Сам дамп получается через Il2CppDumper из `GameAssembly.dll` + `global-metadata.dat`
версии 7.2.0. Ключевые структуры/смещения вынесены в `structures_7_2_0.json`.

Карта: положите цельное изображение Тейвата **11264×9728** в
`web/maps/teyvat_7.2.webp` (под этот размер откалиброван `transform.json`).
Иконки/тайлы и данные точек берутся из публичного API HoYoverse (`fetch_points.py`,
см. заголовки в README выше) — в репозиторий не входят.

## Лицензия

Код — **MIT** (см. `LICENSE`). Карта Тейвата, иконки и данные точек принадлежат
**HoYoverse** и **не** покрываются MIT — они не входят в репозиторий, используются
локально (см. `NOTICE`). Соблюдайте условия HoYoverse при распространении.

## Ограничения

- Смещения актуальны для **7.2.0**; после обновления игры требуют ре-дампа.
- `yaw` в покое может не обновляться (кватернион = identity) — проверять в движении.
- Позиции сущностей в UI опрашиваются каждые `POLL_MS` (живые) и всегда
  пересчитываются текущим `transform`.

## Статус данных и устаревание

`player.json` всегда содержит `ts` (epoch ms) и `status`:

- `ok` — координаты свежие;
- `no_world` — игра запущена, но мир не загружен (меню/загрузка);
- `no_player` — мир есть, указатель игрока пуст;
- `offline` — процесс игры не найден / недоступен.

Ридер сам переоткрывает процесс: `--pid` используется, пока жив, при потере —
авто-поиск (`find_pid` по `comm`). Когда игры нет, ридер пишет heartbeat
`status:"offline"` и продолжает цикл, а не завершается.

Фронтенд считает данные устаревшими, если `now - ts > STALE_MS` (2000 мс):
маркер игрока тускнеет, обводится пунктиром, в HUD (`данные`) — `STALE`/`OFFLINE`,
в скобках возраст. Так замерший маркер не выглядит актуальным.
