// gtextmap — индекс текстового мапа и имён квестов из живой памяти Genshin.
//
// Зачем отдельный инструмент. В gsmap-live.py имя квеста недоступно: в памяти
// лежат только хеши текстмапа, а сам словарь — это Dictionary<uint,string> на
// сотню тысяч записей. Искать его на питоне означает проход по 5.6 ГБ rw-памяти
// с pread на каждые 32 МБ: 130 с на проход, и таких проходов нужно три.
//
// Здесь всё иначе: метаданные IL2CPP (180 МБ) читаются в память один раз, после
// чего имя класса объекта стоит одно чтение из слайса, а не системный вызов.
// Полный скан кучи — секунды.
//
// Что делает:
//   1. находит регион метаданных и грузит его в память;
//   2. одним проходом по rw-регионам собирает объекты Dictionary`2;
//   3. берёт самый большой словарь с текстовыми значениями — это текстмап;
//   4. берёт словари RandomQuestExcelConfig / RandomMainQuestExcelConfig;
//   5. для каждого квеста достаёт id и хеш заголовка, переводит его в строку.
//
// Выход: textmap.tsv (hash<TAB>текст) и questnames.json ({"3021":"Имя", ...}).
// Игра не трогается: только pread() по /proc/<pid>/mem.
//
// Сборка:  rustc -O gtextmap.rs -o gtextmap
// Запуск:
//   ./gtextmap                     # собрать оба индекса
//   ./gtextmap --diag              # что нашлось в куче, без записи файлов
//   ./gtextmap --lookup 0xbd3fa3b0 # перевести хеши в текст
//   ./gtextmap --quest 3021 23023  # имена конкретных квестов
//   ./gtextmap --pid 12345         # если автопоиск не угадал процесс

use std::collections::HashMap;
use std::env;
use std::fs::{self, File};
use std::io::{self, Write};
use std::os::unix::fs::FileExt;

// ---- раскладка IL2CPP этой сборки -------------------------------------------
// Проверено на живой памяти: у Dictionary этой сборки entries/count сдвинуты
// относительно дампа (0x30/0x38 вместо 0x18/0x20).
const KLASS_NAME: u64 = 0x88; // Il2CppClass -> char* name
const DICT_ENTRIES: u64 = 0x30;
const DICT_COUNT: u64 = 0x38;
const DICT_STRIDE: u64 = 24; // Entry { int hashCode; uint key; void* value; }
const DICT_VALUE: u64 = 0x10;

// Поля excel-конфигов квестов (из dump.cs; для этих двух классов дамп совпал).
const RQ_TITLE_HASH: u64 = 0x6C; // RandomQuestExcelConfig._titleTextMapHash
const RMQ_TITLE_HASH: u64 = 0x30; // RandomMainQuestExcelConfig._titleTextMapHash

// У String длина в символах на +0x10, дальше UTF-16.
const STR_LEN: u64 = 0x10;
const STR_CHARS: u64 = 0x14;

const SCAN_CAP: u64 = 512 << 20; // регион больше — резервация, объектов там нет
// Диапазон адресов, где вообще встречаются Il2CppClass: 32-битное зеркало
// метаданных снизу, 64-битное сверху. Всё вне — уже не класс.
const META_LO: u64 = 0x4e00_0000;
const META_HI: u64 = 0x5010_0000_000;
const CHUNK: usize = 32 << 20;

#[derive(Clone)]
struct Region {
    start: u64,
    end: u64,
    perms: String,
    path: String,
}

impl Region {
    fn len(&self) -> u64 {
        self.end - self.start
    }
    // Анонимная память: куча, mmap-арена, метаданные. Файловые отображения
    // (.so, /dev/nvidia, шейдеры) объектов IL2CPP не содержат.
    fn anonymous(&self) -> bool {
        self.path.is_empty() || self.path == "[heap]" || self.path.starts_with("[anon")
    }
}

fn read_maps(pid: i32) -> io::Result<Vec<Region>> {
    let txt = fs::read_to_string(format!("/proc/{pid}/maps"))?;
    let mut out = Vec::new();
    for line in txt.lines() {
        let mut it = line.splitn(6, ' ');
        let range = it.next().unwrap_or("");
        let perms = it.next().unwrap_or("").to_string();
        let _off = it.next();
        let _dev = it.next();
        let _ino = it.next();
        let path = it.next().unwrap_or("").trim().to_string();
        let (a, b) = match range.split_once('-') {
            Some(x) => x,
            None => continue,
        };
        let start = u64::from_str_radix(a, 16).unwrap_or(0);
        let end = u64::from_str_radix(b, 16).unwrap_or(0);
        if end > start {
            out.push(Region { start, end, perms, path });
        }
    }
    Ok(out)
}

fn open_mem(pid: i32) -> io::Result<File> {
    File::open(format!("/proc/{pid}/mem"))
}

fn read_at_full(f: &File, addr: u64, buf: &mut [u8]) -> usize {
    let mut done = 0;
    while done < buf.len() {
        match f.read_at(&mut buf[done..], addr + done as u64) {
            Ok(0) => break,
            Ok(n) => done += n,
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(_) => break,
        }
    }
    done
}

fn read_vec(f: &File, addr: u64, len: usize) -> Vec<u8> {
    let mut v = vec![0u8; len];
    let n = read_at_full(f, addr, &mut v);
    v.truncate(n);
    v
}

fn rd_u64(f: &File, addr: u64) -> Option<u64> {
    let mut b = [0u8; 8];
    if read_at_full(f, addr, &mut b) == 8 {
        Some(u64::from_le_bytes(b))
    } else {
        None
    }
}

fn rd_u32(f: &File, addr: u64) -> Option<u32> {
    let mut b = [0u8; 4];
    if read_at_full(f, addr, &mut b) == 4 {
        Some(u32::from_le_bytes(b))
    } else {
        None
    }
}

fn rd_i32(f: &File, addr: u64) -> Option<i32> {
    rd_u32(f, addr).map(|v| v as i32)
}

/// C-строка по адресу. Длина ограничена: имя класса в IL2CPP короткое, а мусор
/// по кривому указателю не должен тянуть мегабайты.
fn rd_cstr(f: &File, addr: u64) -> Option<String> {
    let b = read_vec(f, addr, 128);
    let end = b.iter().position(|&c| c == 0)?;
    if end == 0 || end > 96 {
        return None;
    }
    let s = &b[..end];
    if !s.iter().all(|&c| (0x20..0x7f).contains(&c)) {
        return None;
    }
    Some(String::from_utf8_lossy(s).into_owned())
}

/// Строка .NET: длина на +0x10, UTF-16 с +0x14.
fn rd_dotnet_string(f: &File, obj: u64) -> Option<String> {
    let n = rd_i32(f, obj + STR_LEN)?;
    if n < 0 || n > 4096 {
        return None;
    }
    let b = read_vec(f, obj + STR_CHARS, n as usize * 2);
    if b.len() != n as usize * 2 {
        return None;
    }
    let units: Vec<u16> = b
        .chunks_exact(2)
        .map(|c| u16::from_le_bytes([c[0], c[1]]))
        .collect();
    Some(String::from_utf16_lossy(&units))
}

fn find_pid(needle: &str) -> Option<i32> {
    let mut best: Option<(usize, i32)> = None;
    for ent in fs::read_dir("/proc").ok()? {
        let ent = ent.ok()?;
        let name = ent.file_name();
        let name = match name.to_str() {
            Some(n) => n,
            None => continue,
        };
        let pid: i32 = match name.parse() {
            Ok(p) => p,
            Err(_) => continue,
        };
        let cmd = match fs::read(format!("/proc/{pid}/cmdline")) {
            Ok(c) => c,
            Err(_) => continue,
        };
        let cmd = String::from_utf8_lossy(&cmd);
        if !cmd.contains(needle) {
            continue;
        }
        let comm = fs::read_to_string(format!("/proc/{pid}/comm")).unwrap_or_default();
        let comm = comm.trim();
        let score = if comm.starts_with("GenshinImpact") {
            0
        } else if cmd.starts_with(needle) {
            1
        } else {
            2
        };
        if best.map_or(true, |(s, _)| score < s) {
            best = Some((score, pid));
        }
    }
    best.map(|(_, p)| p)
}

/// Регион метаданных, загруженный в память.
///
/// Имя класса объекта — это указатель на строку внутри метаданных. Если держать
/// метаданные в слайсе, разрешение имени стоит наносекунды вместо pread, и
/// проход по куче перестаёт быть узким местом.
struct Meta {
    base: u64,
    data: Vec<u8>,
}

impl Meta {
    fn contains(&self, a: u64) -> bool {
        a >= self.base && a < self.base + self.data.len() as u64
    }

    fn bytes(&self, a: u64, len: usize) -> Option<&[u8]> {
        if !self.contains(a) {
            return None;
        }
        let off = (a - self.base) as usize;
        if off + len > self.data.len() {
            return None;
        }
        Some(&self.data[off..off + len])
    }

    fn u64(&self, a: u64) -> Option<u64> {
        let b = self.bytes(a, 8)?;
        Some(u64::from_le_bytes(b.try_into().ok()?))
    }

    fn cstr(&self, a: u64) -> Option<&str> {
        let b = self.bytes(a, 128)?;
        let end = b.iter().position(|&c| c == 0)?;
        if end == 0 || end > 96 {
            return None;
        }
        std::str::from_utf8(&b[..end]).ok()
    }

    /// Имя класса, возможно лежащего вне загруженного региона.
    ///
    /// В процессе два зеркала метаданных: 32-битное (десятки мегабайт) и
    /// 64-битное (181 МБ). Грузится только второе, поэтому для чужих зеркал
    /// имя читается обычным pread.
    fn klass_name_any(&self, f: &File, klass: u64) -> Option<String> {
        if let Some(n) = self.klass_name_direct(klass) {
            return Some(n.to_string());
        }
        let name_ptr = rd_u64(f, klass + KLASS_NAME)?;
        rd_cstr(f, name_ptr)
    }

    /// Имя класса по адресу самого класса: klass+0x88 -> char* name.
    fn klass_name_direct(&self, klass: u64) -> Option<&str> {
        let name_ptr = self.u64(klass + KLASS_NAME)?;
        self.cstr(name_ptr)
    }

    /// Имя класса по адресу объекта: u64(obj) -> klass -> имя.
    fn klass_name_of(&self, obj: u64) -> Option<&str> {
        let k = self.u64(obj)?;
        self.klass_name_direct(k)
    }
}

/// Найти регион метаданных и загрузить его целиком.
///
/// Имя класса в этой сборке лежит не в метаданных, а в файловом отображении
/// (GameAssembly), и копий строки в адресном пространстве несколько: метаданные
/// держат и 64-битное, и 32-битное зеркало. Поэтому сначала собираются ВСЕ
/// вхождения строки, а потом одним проходом ищутся указатели на любое из них.
fn load_meta(f: &File, regions: &[Region]) -> Option<Meta> {
    let needle = b"Dictionary`2\0";

    // Имена классов лежат в первых мегабайтах своих регионов: это статическая
    // часть метаданных. Читать регион целиком не нужно, а файловые отображения
    // (.so, /dev/nvidia) к этому моменту можно вообще не трогать.
    const NAME_PROBE: u64 = 16 << 20;
    let mut occurrences = std::collections::HashSet::new();
    for r in regions.iter().filter(|r| r.perms.starts_with("rw") && r.anonymous()) {
        let mut off = r.start;
        let end = std::cmp::min(r.end, r.start + NAME_PROBE);
        while off < end {
            let n = std::cmp::min(CHUNK as u64, end - off) as usize;
            let d = read_vec(f, off, n);
            if d.len() < needle.len() {
                break;
            }
            let mut from = 0;
            while let Some(i) = find_sub(&d[from..], needle) {
                occurrences.insert(off + (from + i) as u64);
                from += i + 1;
                if from + needle.len() > d.len() {
                    break;
                }
            }
            off += (d.len() - needle.len() + 1) as u64;
        }
    }
    if occurrences.is_empty() {
        eprintln!("  строки имени класса нет в rw-памяти");
        return None;
    }
    eprintln!("  вхождений строки имени: {}", occurrences.len());

    // В процессе два зеркала метаданных: 32-битное (25 МБ) и 64-битное (180 МБ).
    // Живые объекты ссылаются на второе, поэтому берётся класс с наибольшим
    // адресом — тот же приём, что в gsmap-live.py.
    let mut klass: Option<u64> = None;
    for r in regions.iter().filter(|r| r.perms.starts_with("rw") && r.anonymous() && r.len() <= SCAN_CAP) {
        let mut off = r.start;
        while off < r.end {
            let n = std::cmp::min(CHUNK as u64, r.end - off) as usize;
            let d = read_vec(f, off, n);
            if d.len() < 8 {
                break;
            }
            for i in (0..d.len() - 8).step_by(8) {
                let v = u64::from_le_bytes(d[i..i + 8].try_into().unwrap());
                if !occurrences.contains(&v) {
                    continue;
                }
                let k = off + i as u64 - KLASS_NAME;
                let nm = rd_u64(f, k + KLASS_NAME).and_then(|p| rd_cstr(f, p));
                if nm.as_deref() == Some("Dictionary`2") && klass.map_or(true, |old| k > old) {
                    klass = Some(k);
                }
            }
            off += (d.len() - 7) as u64;
        }
    }
    let klass = match klass {
        Some(k) => k,
        None => {
            eprintln!("  указателей на имя класса не нашлось");
            return None;
        }
    };

    let region = regions.iter().find(|r| r.start <= klass && klass < r.end)?;
    if region.len() > (1 << 30) {
        return None;
    }
    eprintln!(
        "  класс Dictionary`2: {} в регионе {}..{}",
        fmt_hex(klass),
        fmt_hex(region.start),
        fmt_hex(region.end)
    );
    let data = read_vec(f, region.start, region.len() as usize);
    if data.len() as u64 != region.len() {
        return None;
    }
    Some(Meta { base: region.start, data })
}

fn find_sub(hay: &[u8], needle: &[u8]) -> Option<usize> {
    if needle.is_empty() || hay.len() < needle.len() {
        return None;
    }
    let first = needle[0];
    let mut i = 0;
    while i + needle.len() <= hay.len() {
        if hay[i] == first && &hay[i..i + needle.len()] == needle {
            return Some(i);
        }
        i += 1;
    }
    None
}

/// Объект Dictionary`2, найденный в куче.
struct Dict {
    addr: u64,
    count: i32,
    entries: u64,
    value_klass: Option<String>,
    sample: Option<String>,
}

/// Раскладки, которые встречаются в этом процессе. Класс `Dictionary`2` в игре
/// не один: у своей mscorlib поля стоят на 0x30/0x38, у стандартной .NET —
/// на 0x18/0x20. Гадать по имени класса нельзя, поэтому раскладка проверяется
/// по данным: настоящая та, у которой значения записей — живые объекты.
const LAYOUTS: [(u64, u64); 4] = [(0x30, 0x38), (0x18, 0x20), (0x20, 0x28), (0x28, 0x30)];

fn probe_layout(f: &File, meta: &Meta, obj: u64, eo: u64, co: u64) -> Option<Dict> {
    let count = match rd_i32(f, obj + co) {
        Some(c) if c > 0 && c < 4_000_000 => c,
        _ => return None,
    };
    let entries = match rd_u64(f, obj + eo) {
        Some(e) if e != 0 => e,
        _ => return None,
    };
    // Проверяем до 64 записей: словарь с большой ёмкостью почти всегда имеет
    // пустые слоты в начале, а имя класса значения — единственный признак,
    // который отличает настоящий словарь от мусора с похожим счётчиком.
    let probe = std::cmp::min(count as u64, 64);
    let mut good = 0;
    let mut value_klass = None;
    let mut sample = None;
    for k in 0..probe {
        let vp = match rd_u64(f, entries + k * DICT_STRIDE + DICT_VALUE) {
            Some(p) if p != 0 => p,
            _ => continue,
        };
        let klass = match rd_u64(f, vp) {
            Some(k) => k,
            None => continue,
        };
        let name = match meta.klass_name_any(f, klass) {
            Some(n) => n,
            None => continue,
        };
        good += 1;
        if value_klass.is_none() {
            value_klass = Some(name.clone());
            if name == "String" {
                sample = rd_dotnet_string(f, vp);
            }
        }
    }
    let need = if probe <= 2 { 1 } else { 2 };
    if good < need {
        return None;
    }
    Some(Dict { addr: obj, count, entries, value_klass, sample })
}

/// Все словари в анонимной куче. Один проход; имена классов разрешаются из
/// загруженных метаданных с мемоизацией по адресу класса.
fn scan_dicts(f: &File, regions: &[Region], meta: &Meta) -> Vec<Dict> {
    let mut name_cache: HashMap<u64, Option<String>> = HashMap::new();
    let mut out = Vec::new();

    for r in regions
        .iter()
        .filter(|r| r.perms.starts_with("rw") && r.anonymous() && r.len() <= SCAN_CAP)
    {
        if meta.contains(r.start) {
            continue; // метаданные уже в памяти и объектов не содержат
        }
        let mut off = r.start;
        while off < r.end {
            let n = std::cmp::min(CHUNK as u64, r.end - off) as usize;
            let d = read_vec(f, off, n);
            if d.len() < 8 {
                break;
            }
            for i in (0..d.len() - 8).step_by(8) {
                let v = u64::from_le_bytes(d[i..i + 8].try_into().unwrap());
                // Класс объекта может лежать в любом из зеркал метаданных.
                if !(META_LO..META_HI).contains(&v) {
                    continue;
                }
                let is_dict = match name_cache.get(&v) {
                    Some(n) => n.as_deref() == Some("Dictionary`2"),
                    None => {
                        // v — уже адрес класса: первый qword объекта.
                        let n = meta.klass_name_any(f, v);
                        let hit = n.as_deref() == Some("Dictionary`2");
                        name_cache.insert(v, n);
                        hit
                    }
                };
                if !is_dict {
                    continue;
                }
                let obj = off + i as u64;
                for (eo, co) in LAYOUTS {
                    if let Some(d) = probe_layout(f, meta, obj, eo, co) {
                        out.push(d);
                        break;
                    }
                }
            }
            off += (d.len() - 7) as u64;
        }
    }
    out
}

/// Адреса объектов заданного класса. Класс ищется по указателю в первом qword
/// объекта; имя разрешается pread-ом с мемоизацией по адресу класса, поэтому
/// проход стоит секунды, а не минуты.
fn find_objects(f: &File, regions: &[Region], want: &str) {
    let mut cache: HashMap<u64, Option<String>> = HashMap::new();
    let mut hits: Vec<u64> = Vec::new();
    let t0 = std::time::Instant::now();
    for r in regions
        .iter()
        .filter(|r| r.perms.starts_with("rw") && r.anonymous() && r.len() <= SCAN_CAP)
    {
        let mut off = r.start;
        while off < r.end {
            let n = std::cmp::min(CHUNK as u64, r.end - off) as usize;
            let d = read_vec(f, off, n);
            if d.len() < 8 {
                break;
            }
            for i in (0..d.len() - 8).step_by(8) {
                let v = u64::from_le_bytes(d[i..i + 8].try_into().unwrap());
                if !(META_LO..META_HI).contains(&v) {
                    continue;
                }
                let name = match cache.get(&v) {
                    Some(n) => n.clone(),
                    None => {
                        let n = rd_u64(f, v + KLASS_NAME).and_then(|np| rd_cstr(f, np));
                        cache.insert(v, n.clone());
                        n
                    }
                };
                if name.as_deref() == Some(want) {
                    hits.push(off + i as u64);
                }
            }
            off += (d.len() - 7) as u64;
        }
    }
    println!(
        "{want}: {} объектов за {:.2} с",
        hits.len(),
        t0.elapsed().as_secs_f64()
    );
    for a in hits.iter() {
        println!("  {}", fmt_hex(*a));
    }
}

// ---- живой трекер квеста ----
// MonoQuestHintText — панель отслеживаемого квеста в HUD. Она держит сразу и
// mainQuestId, и уже разрешённые строки, поэтому имена берутся отсюда, а не из
// текстмапа: текстмап в этой сборке нативный, без таблицы hash->string, и
// разобрать его снаружи нельзя.
//
// Смещения сняты с живой сборки 2026-12-03. Dump/ отдаёт для UI.Text m_Text на
// +0x118, но там лежит уже другой объект: живое значение — на +0xE0.
const QH_CLASS: &str = "MonoQuestHintText";
const QH_STATE: u64 = 0xB0; // uint: тип подсказки (3 — обновление/замена)
const QH_ID: u64 = 0xC0; // uint mainQuestId
const QH_CONFIG: u64 = 0xC8; // uint QuestConfigId = mainQuestId*100 + шаг
const QH_LABEL: u64 = 0x28; // UnityEngine.UI.Text _label
const QH_TITLE: u64 = 0x30; // UnityEngine.UI.Text _title
const QH_DESC: u64 = 0x40; // UnityEngine.UI.Text _description
const UI_TEXT_VALUE: u64 = 0xE0; // UnityEngine.UI.Text.m_Text -> String

fn klass_name_at(f: &File, obj: u64) -> Option<String> {
    let k = rd_u64(f, obj)?;
    let np = rd_u64(f, k + KLASS_NAME)?;
    rd_cstr(f, np)
}

/// Текст UI.Text: строка лежит на +0xE0 (m_Text).
fn ui_text(f: &File, comp: u64) -> Option<String> {
    if comp == 0 || klass_name_at(f, comp).as_deref() != Some("Text") {
        return None;
    }
    let s = rd_u64(f, comp + UI_TEXT_VALUE)?;
    rd_dotnet_string(f, s)
}

struct Hint {
    obj: u64,
    id: u32,
    config: u32,
    state: u32,
    label: Option<String>,
    name: Option<String>,
    objective: Option<String>,
}

/// Прочитать подсказку по адресу объекта. Шаблонов класса в куче десятки, и у
/// них в полях id мусор — поэтому годность проверяется арифметикой configId.
fn read_hint(f: &File, obj: u64) -> Option<Hint> {
    if klass_name_at(f, obj).as_deref() != Some(QH_CLASS) {
        return None;
    }
    let id = rd_u32(f, obj + QH_ID)?;
    let config = rd_u32(f, obj + QH_CONFIG).unwrap_or(0);
    if !(1..10_000_000).contains(&id) || config / 100 != id {
        return None;
    }
    Some(Hint {
        obj,
        id,
        config,
        state: rd_u32(f, obj + QH_STATE).unwrap_or(0),
        label: rd_u64(f, obj + QH_LABEL).and_then(|c| ui_text(f, c)),
        name: rd_u64(f, obj + QH_TITLE).and_then(|c| ui_text(f, c)),
        objective: rd_u64(f, obj + QH_DESC).and_then(|c| ui_text(f, c)),
    })
}

/// Все адреса, где лежит qword == value: анонимная RW-куча до SCAN_CAP.
fn scan_qword(f: &File, regions: &[Region], value: u64) -> Vec<u64> {
    let needle = value.to_le_bytes();
    let mut hits = Vec::new();
    for r in regions
        .iter()
        .filter(|r| r.perms.starts_with("rw") && r.anonymous() && r.len() <= SCAN_CAP)
    {
        let mut off = r.start;
        while off < r.end {
            let n = std::cmp::min(CHUNK as u64, r.end - off) as usize;
            let d = read_vec(f, off, n);
            if d.len() < 8 {
                break;
            }
            let mut from = 0;
            while from + 8 <= d.len() {
                match find_sub(&d[from..], &needle) {
                    Some(i) => {
                        let p = off + (from + i) as u64;
                        if p % 8 == 0 {
                            hits.push(p);
                        }
                        from += i + 1;
                    }
                    None => break,
                }
            }
            off += (d.len() - 7) as u64;
        }
    }
    hits
}

/// Адрес Il2CppClass по имени. Имя ищется во всех читаемых регионах, затем по
/// указателю на строку — сама структура класса (name на +0x88). В процессе два
/// зеркала метаданных, оба валидны по имени; живые объекты принадлежат верхней
/// куче, поэтому берётся старший адрес.
fn find_class(f: &File, regions: &[Region], name: &str) -> Option<u64> {
    let mut needle = name.as_bytes().to_vec();
    needle.push(0);
    let mut names: Vec<u64> = Vec::new();
    for r in regions
        .iter()
        .filter(|r| r.perms.starts_with('r') && r.len() <= (256 << 20))
    {
        let d = read_vec(f, r.start, r.len() as usize);
        let mut from = 0;
        while from + needle.len() <= d.len() {
            match find_sub(&d[from..], &needle) {
                Some(i) => {
                    names.push(r.start + (from + i) as u64);
                    from += i + 1;
                }
                None => break,
            }
        }
    }
    names.sort_unstable();
    names.dedup();
    let mut best: Option<u64> = None;
    for s in names.iter().rev().take(6) {
        for h in scan_qword(f, regions, *s) {
            let k = h.wrapping_sub(KLASS_NAME);
            if rd_u64(f, k + KLASS_NAME).and_then(|np| rd_cstr(f, np)).as_deref() == Some(name) {
                best = Some(best.map_or(k, |b| b.max(k)));
            }
        }
    }
    best
}

fn proc_starttime(pid: i32) -> Option<String> {
    let s = fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
    let tail = s.rsplit_once(") ")?.1;
    tail.split_whitespace().nth(19).map(str::to_string)
}

fn hint_cache_path() -> std::path::PathBuf {
    std::env::temp_dir().join("gsmap-questhint-cache.json")
}

/// Числовое поле плоского JSON: serde в проекте нет, формат здесь свой.
fn json_u64(txt: &str, key: &str) -> Option<u64> {
    let pat = format!("\"{key}\"");
    let i = txt.find(&pat)? + pat.len();
    let rest = &txt[i..];
    let rest = rest.get(rest.find(':')? + 1..)?.trim_start();
    let end = rest.find(|c: char| !c.is_ascii_digit()).unwrap_or(rest.len());
    rest.get(..end)?.parse().ok()
}

fn hint_json(h: &Hint) -> String {
    let opt = |v: &Option<String>| v.as_deref().map(json_str).unwrap_or_else(|| "null".into());
    format!(
        "{{\"ok\":true,\"id\":{},\"config\":{},\"state\":{},\"label\":{},\"name\":{},\"objective\":{}}}",
        h.id,
        h.config,
        h.state,
        opt(&h.label),
        opt(&h.name),
        opt(&h.objective)
    )
}

/// Найти живую панель квеста: кеш по (pid, starttime), иначе скан кучи.
/// Кеш обязателен — скан занимает десятки секунд, а читать панель надо раз в
/// секунду.
fn quest_hint(f: &File, regions: &[Region], pid: i32) -> Option<Hint> {
    let start = proc_starttime(pid).unwrap_or_default();
    let cache = fs::read_to_string(hint_cache_path()).unwrap_or_default();
    let same_proc = json_u64(&cache, "pid") == Some(pid as u64)
        && json_u64(&cache, "start").map(|v| v.to_string()).as_deref() == Some(start.as_str());

    if same_proc {
        if let Some(obj) = json_u64(&cache, "obj") {
            if let Some(hint) = read_hint(f, obj) {
                return Some(hint);
            }
        }
    }

    // Класс переживает перезапуск игры, объект — нет. Поэтому сначала пробуем
    // готовый адрес класса и только потом ищем его по имени.
    let klass = json_u64(&cache, "klass")
        .filter(|k| {
            rd_u64(f, k + KLASS_NAME)
                .and_then(|np| rd_cstr(f, np))
                .as_deref()
                == Some(QH_CLASS)
        })
        .or_else(|| find_class(f, regions, QH_CLASS))?;

    let best = scan_qword(f, regions, klass)
        .into_iter()
        .filter_map(|obj| read_hint(f, obj))
        .filter(|h| h.name.is_some())
        .max_by_key(|h| h.obj)?;

    let body = format!(
        "{{\"pid\":{pid},\"start\":{start},\"klass\":{klass},\"obj\":{}}}\n",
        best.obj
    );
    let _ = fs::write(hint_cache_path(), body);
    Some(best)
}

fn hexdump(f: &File, addr: u64, len: usize) {
    let d = read_vec(f, addr, len);
    for i in (0..d.len()).step_by(16) {
        let row = &d[i..std::cmp::min(i + 16, d.len())];
        let hex: Vec<String> = row.iter().map(|b| format!("{b:02x}")).collect();
        let txt: String = row
            .iter()
            .map(|&b| if (0x20..0x7f).contains(&b) { b as char } else { '.' })
            .collect();
        println!("  {:016x}  {:<47}  {}", addr + i as u64, hex.join(" "), txt);
    }
}

/// Поиск строки в памяти в двух кодировках сразу: .NET держит строки в UTF-16,
/// а нативные таблицы — в UTF-8. Печатается, сколько байт до начала региона,
/// чтобы видеть, лежит ли строка в большом блоке или сама по себе.
fn scan_regions(regions: &[Region], anon_only: bool) -> impl Iterator<Item = &Region> {
    regions
        .iter()
        .filter(move |r| r.perms.starts_with("r") && r.len() <= SCAN_CAP)
        .filter(move |r| !anon_only || r.anonymous())
}

/// Кто ссылается на объект. Для каждой ссылки печатается имя класса в трёх
/// позициях выше: поле может быть на +0x10, +0x18 или +0x20 от начала объекта.
fn find_refs(f: &File, regions: &[Region], target: u64, anon_only: bool) {
    let needle = target.to_le_bytes();
    let t0 = std::time::Instant::now();
    let mut hits: Vec<u64> = Vec::new();
    for r in scan_regions(regions, anon_only) {
        let mut off = r.start;
        while off < r.end {
            let n = std::cmp::min(CHUNK as u64, r.end - off) as usize;
            let d = read_vec(f, off, n);
            if d.len() < 8 {
                break;
            }
            let mut from = 0;
            while from + 8 <= d.len() {
                match find_sub(&d[from..], &needle) {
                    Some(i) => {
                        let p = off + (from + i) as u64;
                        if p % 8 == 0 {
                            hits.push(p);
                        }
                        from += i + 1;
                    }
                    None => break,
                }
            }
            off += (d.len() - 7) as u64;
        }
    }
    println!("{}: {} ссылок за {:.2} с", fmt_hex(target), hits.len(), t0.elapsed().as_secs_f64());
    for p in &hits {
        let mut names = Vec::new();
        for back in [0x0u64, 0x8, 0x10, 0x18, 0x20, 0x28, 0x30, 0x38, 0x40] {
            let obj = p - back;
            let klass = match rd_u64(f, obj) {
                Some(k) => k,
                None => continue,
            };
            let name = rd_u64(f, klass + KLASS_NAME).and_then(|np| rd_cstr(f, np));
            if let Some(n) = name {
                if n.chars().next().map_or(false, |c| c.is_ascii_uppercase()) {
                    names.push(format!("obj-{back:#x}:{n}"));
                }
            }
        }
        println!("  {}  {}", fmt_hex(*p), names.join(" "));
    }
}

fn search_text(f: &File, regions: &[Region], text: &str, anon_only: bool) {
    let mut needles: Vec<(&str, Vec<u8>)> = Vec::new();
    needles.push(("UTF-16LE", text.encode_utf16().flat_map(|u| u.to_le_bytes()).collect()));
    needles.push(("UTF-8", text.as_bytes().to_vec()));

    for (label, needle) in needles {
        let t0 = std::time::Instant::now();
        let mut hits: Vec<(u64, u64, u64)> = Vec::new();
        for r in scan_regions(regions, anon_only) {
            let mut off = r.start;
            while off < r.end {
                let n = std::cmp::min(CHUNK as u64, r.end - off) as usize;
                let d = read_vec(f, off, n);
                if d.len() < needle.len() {
                    break;
                }
                let mut from = 0;
                while from + needle.len() <= d.len() {
                    match find_sub(&d[from..], &needle) {
                        Some(i) => {
                            hits.push((off + (from + i) as u64, r.start, r.end));
                            from += i + 1;
                        }
                        None => break,
                    }
                }
                off += (d.len() - needle.len() + 1) as u64;
            }
        }
        println!(
            "{label}: {} вхождений за {:.2} с",
            hits.len(),
            t0.elapsed().as_secs_f64()
        );
        for (a, rs, re) in hits.iter().take(12) {
            println!(
                "  {}  регион {}..{}  +{} от начала",
                fmt_hex(*a),
                fmt_hex(*rs),
                fmt_hex(*re),
                a - rs
            );
        }
    }
}

/// Где встречается 32-битный хеш и что вокруг: запись словаря опознаётся по
/// hashCode за 8 байт до ключа и указателю на значение через 8 после.
fn search_hash(f: &File, regions: &[Region], h: u32) {
    let needle = h.to_le_bytes();
    let t0 = std::time::Instant::now();
    let mut hits: Vec<u64> = Vec::new();
    for r in scan_regions(regions, true) {
        let mut off = r.start;
        while off < r.end {
            let n = std::cmp::min(CHUNK as u64, r.end - off) as usize;
            let d = read_vec(f, off, n);
            if d.len() < 4 {
                break;
            }
            let mut from = 0;
            while from + 4 <= d.len() {
                match find_sub(&d[from..], &needle) {
                    Some(i) => {
                        hits.push(off + (from + i) as u64);
                        from += i + 1;
                    }
                    None => break,
                }
            }
            off += (d.len() - 3) as u64;
        }
    }
    println!("{:#010x}: {} вхождений за {:.2} с", h, hits.len(), t0.elapsed().as_secs_f64());
    for a in hits.iter().take(24) {
        let hash_before = rd_u32(f, a - 8);
        let value = rd_u64(f, a + 8);
        let vk = value.and_then(|v| rd_u64(f, v)).and_then(|k| rd_cstr(f, k + KLASS_NAME));
        println!(
            "  {}  hash_before={:?} value={:?} klass={:?}",
            fmt_hex(*a),
            hash_before,
            value.map(fmt_hex),
            vk
        );
    }
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    let mut pid_arg: Option<i32> = None;
    let mut diag = false;
    let mut find_text: Option<String> = None;
    let mut around: Option<(u64, usize)> = None;
    let mut hashes: Vec<u32> = Vec::new();
    let mut refs_to: Option<u64> = None;
    let mut objs_of: Option<String> = None;
    let mut anon_only = true;
    let mut lookups: Vec<u32> = Vec::new();
    let mut quests: Vec<u32> = Vec::new();
    let mut out_dir = String::from(".");
    let mut qname = false;

    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--pid" => {
                i += 1;
                pid_arg = args.get(i).and_then(|s| s.parse().ok());
            }
            "--diag" => diag = true,
            "--objs" => {
                i += 1;
                objs_of = args.get(i).cloned();
            }
            "--all-regions" => anon_only = false,
            "--refs" => {
                i += 1;
                refs_to = args.get(i).and_then(|s| {
                    u64::from_str_radix(s.trim_start_matches("0x"), 16).ok()
                });
            }
            "--find" => {
                i += 1;
                find_text = args.get(i).cloned();
            }
            "--around" => {
                let a = args.get(i + 1).and_then(|s| {
                    u64::from_str_radix(s.trim_start_matches("0x"), 16).ok()
                });
                let n = args.get(i + 2).and_then(|s| s.parse().ok()).unwrap_or(0x100usize);
                around = a.map(|a| (a, n));
                i += 2;
            }
            "--hash" => {
                i += 1;
                while i < args.len() && !args[i].starts_with("--") {
                    let t = args[i].trim_start_matches("0x");
                    if let Ok(v) = u32::from_str_radix(t, 16) {
                        hashes.push(v);
                    }
                    i += 1;
                }
                continue;
            }
            "--out" => {
                i += 1;
                if let Some(d) = args.get(i) {
                    out_dir = d.clone();
                }
            }
            "--lookup" => {
                i += 1;
                while i < args.len() && !args[i].starts_with("--") {
                    let s = args[i].trim_start_matches("0x");
                    if let Ok(v) = u32::from_str_radix(s, 16) {
                        lookups.push(v);
                    } else if let Ok(v) = args[i].parse::<u32>() {
                        lookups.push(v);
                    }
                    i += 1;
                }
                continue;
            }
            "--quest" => {
                i += 1;
                while i < args.len() && !args[i].starts_with("--") {
                    if let Ok(v) = args[i].parse::<u32>() {
                        quests.push(v);
                    }
                    i += 1;
                }
                continue;
            }
            "--qname" => qname = true,
            "-h" | "--help" => {
                println!("gtextmap [--pid N] [--diag] [--qname] [--lookup HASH...] [--quest ID...] [--out DIR]");
                return;
            }
            _ => {}
        }
        i += 1;
    }

    let pid = match pid_arg.or_else(|| find_pid("GenshinImpact")) {
        Some(p) => p,
        None => {
            eprintln!("offline: GenshinImpact не запущен");
            std::process::exit(1);
        }
    };
    let f = match open_mem(pid) {
        Ok(f) => f,
        Err(e) => {
            eprintln!("нет доступа к /proc/{pid}/mem: {e} (нужен тот же uid или CAP_SYS_PTRACE)");
            std::process::exit(1);
        }
    };
    let regions = match read_maps(pid) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("не прочитал /proc/{pid}/maps: {e}");
            std::process::exit(1);
        }
    };

    if qname {
        match quest_hint(&f, &regions, pid) {
            Some(h) => println!("{}", hint_json(&h)),
            None => println!("{{\"ok\":false}}"),
        }
        return;
    }
    if let Some((addr, n)) = around {
        hexdump(&f, addr, n);
        return;
    }
    if let Some(name) = objs_of {
        find_objects(&f, &regions, &name);
        return;
    }
    if let Some(target) = refs_to {
        find_refs(&f, &regions, target, anon_only);
        return;
    }
    if let Some(text) = find_text {
        search_text(&f, &regions, &text, anon_only);
        return;
    }
    if !hashes.is_empty() {
        for h in &hashes {
            search_hash(&f, &regions, *h);
        }
        return;
    }

    let t0 = std::time::Instant::now();
    let meta = match load_meta(&f, &regions) {
        Some(m) => m,
        None => {
            eprintln!("не нашёл регион метаданных IL2CPP");
            std::process::exit(1);
        }
    };
    println!(
        "pid={pid} метаданные: {} .. {} ({:.0} МБ) за {:.1} с",
        fmt_hex(meta.base),
        fmt_hex(meta.base + meta.data.len() as u64),
        meta.data.len() as f64 / 1048576.0,
        t0.elapsed().as_secs_f64()
    );

    let t1 = std::time::Instant::now();
    let dicts = scan_dicts(&f, &regions, &meta);
    println!(
        "словарей Dictionary`2 в куче: {} за {:.1} с",
        dicts.len(),
        t1.elapsed().as_secs_f64()
    );

    if diag {
        let mut strd: Vec<&Dict> = dicts
            .iter()
            .filter(|d| d.value_klass.as_deref() == Some("String") && d.count >= 500)
            .collect();
        strd.sort_by_key(|d| -d.count);
        println!("словари uint->String:");
        for d in strd.iter().take(15) {
            println!("  {:>9}  {}  {:?}", d.count, fmt_hex(d.addr), d.sample.as_deref().unwrap_or(""));
        }
        let mut top: Vec<&Dict> = dicts.iter().filter(|d| d.count >= 200).collect();
        top.sort_by_key(|d| -d.count);
        for d in top.iter().take(20) {
            println!(
                "  {:>9}  {}  value={:?}  {:?}",
                d.count,
                fmt_hex(d.addr),
                d.value_klass.as_deref().unwrap_or("?"),
                d.sample.as_deref().unwrap_or("")
            );
        }
        let mut by_val: HashMap<&str, usize> = HashMap::new();
        for d in &dicts {
            if let Some(v) = d.value_klass.as_deref() {
                *by_val.entry(v).or_default() += 1;
            }
        }
        let mut pairs: Vec<(&str, usize)> = by_val.into_iter().collect();
        pairs.sort_by_key(|p| -(p.1 as i64));
        println!("значения по типам (топ-10):");
        for (k, n) in pairs.iter().take(10) {
            println!("  {:>6}  {}", n, k);
        }
        return;
    }

    // Текстмап — самый большой словарь с текстовыми значениями.
    let textmap = dicts
        .iter()
        .filter(|d| d.value_klass.as_deref() == Some("String"))
        .max_by_key(|d| d.count);

    let textmap = match textmap {
        Some(t) => t,
        None => {
            eprintln!("текстмап не найден: ни одного Dictionary<uint,string> в куче");
            std::process::exit(1);
        }
    };
    println!(
        "текстмап: {} записей по {}",
        textmap.count,
        fmt_hex(textmap.addr)
    );

    let t2 = std::time::Instant::now();
    let table = read_textmap(&f, textmap);
    println!(
        "переведено записей: {} за {:.1} с",
        table.len(),
        t2.elapsed().as_secs_f64()
    );

    if !lookups.is_empty() {
        for h in &lookups {
            println!("  {:#010x} -> {}", h, table.get(h).map(|s| s.as_str()).unwrap_or("—"));
        }
    }

    // Имена квестов: excel-конфиги держат хеш заголовка.
    let t3 = std::time::Instant::now();
    let names = quest_names(&f, &dicts, &meta, &table);
    println!(
        "квестов с именем: {} за {:.1} с",
        names.len(),
        t3.elapsed().as_secs_f64()
    );

    if !quests.is_empty() {
        for q in &quests {
            println!(
                "  quest {} -> {}",
                q,
                names.get(q).map(|s| s.as_str()).unwrap_or("—")
            );
        }
        return;
    }

    write_outputs(&out_dir, &table, &names);
}

fn read_textmap(f: &File, d: &Dict) -> HashMap<u32, String> {
    let mut out = HashMap::with_capacity(d.count as usize);
    let total = d.count as u64 * DICT_STRIDE;
    let mut done = 0u64;
    while done < total {
        let n = std::cmp::min(CHUNK as u64, total - done) as usize;
        let buf = read_vec(f, d.entries + done, n);
        if buf.len() < DICT_STRIDE as usize {
            break;
        }
        let mut i = 0;
        while i + DICT_STRIDE as usize <= buf.len() {
            let key = u32::from_le_bytes(buf[i + 8..i + 12].try_into().unwrap());
            let vp = u64::from_le_bytes(buf[i + 16..i + 24].try_into().unwrap());
            // hashCode == 0 значит пустой слот, ключ 0 в текстмапе не встречается.
            if key != 0 && vp != 0 {
                if let Some(s) = rd_dotnet_string(f, vp) {
                    if !s.is_empty() {
                        out.insert(key, s);
                    }
                }
            }
            i += DICT_STRIDE as usize;
        }
        done += (buf.len() as u64) / DICT_STRIDE * DICT_STRIDE;
    }
    out
}

/// id квеста -> имя. Ключ словаря — id, значение — excel-конфиг с хешем заголовка.
fn quest_names(
    f: &File,
    dicts: &[Dict],
    _meta: &Meta,
    table: &HashMap<u32, String>,
) -> HashMap<u32, String> {
    let mut out = HashMap::new();
    for d in dicts {
        let (hash_off, label) = match d.value_klass.as_deref() {
            Some("RandomQuestExcelConfig") => (RQ_TITLE_HASH, "world"),
            Some("RandomMainQuestExcelConfig") => (RMQ_TITLE_HASH, "main"),
            _ => continue,
        };
        let mut got = 0usize;
        let total = d.count as u64 * DICT_STRIDE;
        let mut done = 0u64;
        while done < total {
            let n = std::cmp::min(CHUNK as u64, total - done) as usize;
            let buf = read_vec(f, d.entries + done, n);
            if buf.len() < DICT_STRIDE as usize {
                break;
            }
            let mut i = 0;
            while i + DICT_STRIDE as usize <= buf.len() {
                let key = u32::from_le_bytes(buf[i + 8..i + 12].try_into().unwrap());
                let vp = u64::from_le_bytes(buf[i + 16..i + 24].try_into().unwrap());
                if key != 0 && vp != 0 {
                    if let Some(h) = rd_u32(f, vp + hash_off) {
                        if let Some(name) = table.get(&h) {
                            out.entry(key).or_insert_with(|| name.clone());
                            got += 1;
                        }
                    }
                }
                i += DICT_STRIDE as usize;
            }
            done += (buf.len() as u64) / DICT_STRIDE * DICT_STRIDE;
        }
        if got > 0 {
            println!("  конфиги {} ({}): {} имён", label, fmt_hex(d.addr), got);
        }
    }
    out
}

fn write_outputs(dir: &str, table: &HashMap<u32, String>, names: &HashMap<u32, String>) {
    let tsv = format!("{dir}/textmap.tsv");
    match File::create(&tsv) {
        Ok(fh) => {
            let mut w = io::BufWriter::new(fh);
            let mut keys: Vec<&u32> = table.keys().collect();
            keys.sort();
            for k in keys {
                let s = table[k].replace(['\t', '\n', '\r'], " ");
                let _ = writeln!(w, "{k}\t{s}");
            }
            let _ = w.flush();
            println!("записан {tsv}");
        }
        Err(e) => eprintln!("не записал {tsv}: {e}"),
    }

    let json = format!("{dir}/questnames.json");
    match File::create(&json) {
        Ok(fh) => {
            let mut w = io::BufWriter::new(fh);
            let mut keys: Vec<&u32> = names.keys().collect();
            keys.sort();
            let _ = write!(w, "{{");
            for (n, k) in keys.iter().enumerate() {
                if n > 0 {
                    let _ = write!(w, ",");
                }
                let _ = write!(w, "\"{k}\":{}", json_str(&names[k]));
            }
            let _ = writeln!(w, "}}");
            let _ = w.flush();
            println!("записан {json}");
        }
        Err(e) => eprintln!("не записал {json}: {e}"),
    }
}

fn json_str(s: &str) -> String {
    let mut o = String::with_capacity(s.len() + 2);
    o.push('"');
    for c in s.chars() {
        match c {
            '"' => o.push_str("\\\""),
            '\\' => o.push_str("\\\\"),
            '\n' => o.push_str("\\n"),
            '\r' => o.push_str("\\r"),
            '\t' => o.push_str("\\t"),
            c if (c as u32) < 0x20 => o.push_str(&format!("\\u{:04x}", c as u32)),
            c => o.push(c),
        }
    }
    o.push('"');
    o
}

fn fmt_hex(v: u64) -> String {
    format!("0x{v:x}")
}
