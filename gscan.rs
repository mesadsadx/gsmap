use std::env;
use std::fs::{self, File};
use std::io::{self, Write, BufWriter};
use std::os::unix::fs::FileExt;
use std::time::Duration;

#[derive(Clone)]
struct Region { start: u64, end: u64, perms: String, path: String }

fn read_maps(pid: i32) -> io::Result<Vec<Region>> {
    let txt = fs::read_to_string(format!("/proc/{pid}/maps"))?;
    let mut out = Vec::new();
    for line in txt.lines() {
        let mut it = line.splitn(6, ' ');
        let range = it.next().unwrap_or("");
        let perms = it.next().unwrap_or("").to_string();
        let _off = it.next(); let _dev = it.next(); let _ino = it.next();
        let path = it.next().unwrap_or("").trim().to_string();
        let (a, b) = match range.split_once('-') { Some(x) => x, None => continue };
        let start = u64::from_str_radix(a, 16).unwrap_or(0);
        let end = u64::from_str_radix(b, 16).unwrap_or(0);
        if end > start { out.push(Region { start, end, perms, path }); }
    }
    Ok(out)
}

fn open_mem(pid: i32) -> io::Result<File> { File::open(format!("/proc/{pid}/mem")) }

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

fn find_pid(needle: &str) -> Option<i32> {
    let mut best: Option<(usize, i32)> = None;
    for ent in fs::read_dir("/proc").ok()? {
        let ent = ent.ok()?;
        let name = ent.file_name(); let name = name.to_str()?;
        let pid: i32 = match name.parse() { Ok(p) => p, Err(_) => continue };
        let cmd = match fs::read(format!("/proc/{pid}/cmdline")) { Ok(c) => c, Err(_) => continue };
        let cmd = String::from_utf8_lossy(&cmd);
        if !cmd.contains(needle) { continue; }
        let comm = fs::read_to_string(format!("/proc/{pid}/comm")).unwrap_or_default();
        let comm = comm.trim();
        let score = if comm.starts_with("GenshinImpact") { 0 } else if cmd.starts_with(needle) { 1 } else { 2 };
        if best.map_or(true, |(s, _)| score < s) { best = Some((score, pid)); }
    }
    best.map(|(_, p)| p)
}

fn hexdump(f: &File, addr: u64, len: usize) -> io::Result<()> {
    let mut buf = vec![0u8; len];
    let n = read_at_full(f, addr, &mut buf);
    if n == 0 { return Err(io::Error::new(io::ErrorKind::Other, "no bytes (unmapped?)")); }
    for (i, chunk) in buf[..n].chunks(16).enumerate() {
        let a = addr + (i * 16) as u64;
        let mut hex = String::new(); let mut asc = String::new();
        for &b in chunk { hex.push_str(&format!("{b:02x} ")); asc.push(if (32..127).contains(&b) { b as char } else { '.' }); }
        println!("{a:012x}  {:<48} |{asc}|", hex);
    }
    Ok(())
}

fn plausible(x: f32, y: f32, z: f32) -> bool {
    let fin = |v: f32| v.is_finite() && v.abs() <= 50000.0;
    let nz = |v: f32| v.abs() >= 1.0;
    fin(x) && fin(y) && fin(z) && (nz(x) || nz(y) || nz(z))
}

fn collect(pid: i32, range: Option<(u64, u64)>) -> io::Result<Vec<(u64, [f32; 3])>> {
    let regions = read_maps(pid)?;
    let f = open_mem(pid)?;
    let chunk = 1 << 20;
    let mut out: Vec<(u64, [f32; 3])> = Vec::new();
    let mut buf = vec![0u8; chunk];
    for r in regions.iter().filter(|r| r.perms.starts_with("rw") && range.map_or(true, |(a,b)| r.start >= a && r.end <= b)) {
        let mut base = r.start;
        while base < r.end {
            let want = ((r.end - base) as usize).min(chunk);
            let n = read_at_full(&f, base, &mut buf[..want]);
            if n >= 12 {
                let mut off = 0usize;
                while off + 12 <= n {
                    let x = f32::from_le_bytes(buf[off..off+4].try_into().unwrap());
                    let y = f32::from_le_bytes(buf[off+4..off+8].try_into().unwrap());
                    let z = f32::from_le_bytes(buf[off+8..off+12].try_into().unwrap());
                    if plausible(x, y, z) { out.push((base + off as u64, [x, y, z])); }
                    off += 4;
                }
            }
            base += want as u64;
        }
    }
    Ok(out)
}

fn region_triples(f: &File, r: &Region) -> Vec<(u64, [f32; 3])> {
    let chunk = 1 << 20;
    let mut out: Vec<(u64, [f32; 3])> = Vec::new();
    let mut buf = vec![0u8; chunk];
    let mut base = r.start;
    while base < r.end {
        let want = ((r.end - base) as usize).min(chunk);
        let n = read_at_full(f, base, &mut buf[..want]);
        if n >= 12 {
            let mut off = 0usize;
            while off + 12 <= n {
                let x = f32::from_le_bytes(buf[off..off+4].try_into().unwrap());
                let y = f32::from_le_bytes(buf[off+4..off+8].try_into().unwrap());
                let z = f32::from_le_bytes(buf[off+8..off+12].try_into().unwrap());
                if plausible(x, y, z) { out.push((base + off as u64, [x, y, z])); }
                off += 4;
            }
        }
        base += want as u64;
    }
    out
}

fn heat(pid: i32, secs: u64) -> io::Result<()> {
    let regions = read_maps(pid)?;
    let f = open_mem(pid)?;
    let mut cands: Vec<Region> = regions.iter()
        .filter(|r| r.perms.starts_with("rw") && r.path.is_empty())
        .filter(|r| { let sz = r.end-r.start; sz >= (1<<20) && sz <= (220<<20) })
        .cloned().collect();
    cands.sort_by(|a,b| (b.end-b.start).cmp(&(a.end-a.start)));
    cands.truncate(24);
    eprintln!("heat: {} regions, sleeping {}s", cands.len(), secs);
    let mut a: Vec<Vec<(u64,[f32;3])>> = Vec::new();
    for r in &cands { let mut v = region_triples(&f, r); v.sort_unstable_by_key(|(x,_)| *x); a.push(v); }
    std::thread::sleep(Duration::from_secs(secs));
    let mut rows = Vec::new();
    for (r, av) in cands.iter().zip(a.iter()) {
        let mut b = region_triples(&f, r); b.sort_unstable_by_key(|(x,_)| *x);
        let mut ch = 0u64;
        for (addr, nb) in &b {
            if let Ok(i) = av.binary_search_by_key(addr, |(x,_)| *x) { if av[i].1 != *nb { ch += 1; } }
        }
        rows.push((ch, av.len() as u64, r.start, r.end));
    }
    rows.sort_by(|x,y| y.0.cmp(&x.0));
    println!("{:>9} {:>10} {:>6}  region", "movers", "total", "pct");
    for (ch, tot, s, e) in rows {
        let pct = if tot>0 { 100.0*ch as f64/tot as f64 } else { 0.0 };
        println!("{ch:>9} {tot:>10} {pct:>5.1}%  {s:012x}-{e:012x}", );
    }
    Ok(())
}

fn track(pid: i32, frames: u32, interval_ms: u64, range: (u64,u64)) -> io::Result<()> {
    use std::collections::HashMap;
    let regions = read_maps(pid)?;
    let f = open_mem(pid)?;
    let regs: Vec<Region> = regions.iter()
        .filter(|r| r.perms.starts_with("rw") && r.path.is_empty())
        .filter(|r| r.start >= range.0 && r.end <= range.1)
        .cloned().collect();
    if regs.is_empty() { return Err(io::Error::new(io::ErrorKind::Other,"no regions in range")); }
    let mut first: HashMap<u64,[f32;3]> = HashMap::new();
    let mut last: HashMap<u64,[f32;3]> = HashMap::new();
    let mut changes: HashMap<u64,u32> = HashMap::new();
    eprintln!("track: {} regions, {} frames @ {}ms", regs.len(), frames, interval_ms);
    for fr in 0..frames {
        for r in &regs {
            for (addr, v) in region_triples(&f, r) {
                if let Some(prev) = last.get(&addr) {
                    let d = ((v[0]-prev[0]).powi(2) + (v[2]-prev[2]).powi(2)).sqrt();
                    if d > 0.001 && d < 200.0 { *changes.entry(addr).or_insert(0) += 1; }
                } else {
                    first.insert(addr, v);
                }
                last.insert(addr, v);
            }
        }
        if fr % 10 == 0 { eprintln!("  frame {fr}/{}", frames); }
        std::thread::sleep(Duration::from_millis(interval_ms));
    }
    let mut rows: Vec<(f32,u32,u64,[f32;3],[f32;3])> = Vec::new();
    for (addr, lv) in &last {
        if let Some(fv) = first.get(addr) {
            let net = ((lv[0]-fv[0]).powi(2) + (lv[2]-fv[2]).powi(2)).sqrt();
            let ch = *changes.get(addr).unwrap_or(&0);
            if ch >= frames/2 && net > 3.0 {
                rows.push((net, ch, *addr, *fv, *lv));
            }
        }
    }
    rows.sort_by(|a,b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));
    let log="/tmp/opencode/track.log";
    {
        let mut w = BufWriter::new(File::create(log)?);
        for (net,ch,addr,fv,lv) in &rows {
            writeln!(w, "{addr:012x} net={net:.2} ch={ch} ({:.2},{:.2},{:.2}) -> ({:.2},{:.2},{:.2})",
                fv[0],fv[1],fv[2], lv[0],lv[1],lv[2])?;
        }
        w.flush()?;
    }
    println!("# trackers (net>3, changed>half): {}  log={log}", rows.len());
    for (net,ch,addr,fv,lv) in rows.iter().take(30) {
        println!("{addr:012x} net={net:8.2} ch={ch:3}  ({:>10.2},{:>10.2},{:>10.2}) -> ({:>10.2},{:>10.2},{:>10.2})",
            fv[0],fv[1],fv[2], lv[0],lv[1],lv[2]);
    }
    Ok(())
}

fn window_scan(f: &File, regs: &[Region], frames: u32, iv: u64) -> std::collections::HashMap<u64,([f32;3],[f32;3])> {
    use std::collections::HashMap;
    let mut m: HashMap<u64,([f32;3],[f32;3])> = HashMap::new();
    for fr in 0..frames {
        for r in regs {
            for (addr, v) in region_triples(f, r) {
                m.entry(addr).and_modify(|e| e.1 = v).or_insert((v, v));
            }
        }
        if fr + 1 < frames { std::thread::sleep(Duration::from_millis(iv)); }
    }
    m
}

fn hunt(pid: i32, range: (u64,u64)) -> io::Result<()> {
    let regions = read_maps(pid)?;
    let f = open_mem(pid)?;
    let regs: Vec<Region> = regions.iter()
        .filter(|r| r.perms.starts_with("rw") && r.path.is_empty())
        .filter(|r| r.start >= range.0 && r.end <= range.1)
        .cloned().collect();
    if regs.is_empty() { return Err(io::Error::new(io::ErrorKind::Other,"no regions")); }

    eprintln!("PHASE A - stand still (3s)...");
    let a = window_scan(&f, &regs, 24, 120);

    eprintln!("\n==============================================");
    eprintln!("   >>>  WALK NOW - hold W, do NOT turn camera  <<<");
    eprintln!("==============================================\n");
    std::thread::sleep(Duration::from_millis(1200));

    let b = window_scan(&f, &regs, 40, 120);

    let net = |p: ([f32;3],[f32;3])| -> f32 {
        ((p.1[0]-p.0[0]).powi(2) + (p.1[2]-p.0[2]).powi(2)).sqrt()
    };
    let mut cands: Vec<(f32,f32,u64,[f32;3],[f32;3])> = Vec::new();
    for (addr, bp) in &b {
        if let Some(ap) = a.get(addr) {
            let na = net(*ap);
            let nb = net(*bp);
            if na < 1.5 && nb > 15.0 {
                cands.push((nb, na, *addr, bp.0, bp.1));
            }
        }
    }
    cands.sort_by(|x,y| y.0.partial_cmp(&x.0).unwrap_or(std::cmp::Ordering::Equal));
    let log="/tmp/opencode/hunt.log";
    {
        let mut w = BufWriter::new(File::create(log)?);
        for (nb,na,addr,fv,lv) in &cands {
            writeln!(w, "{addr:012x} netB={nb:.2} netA={na:.2} ({:.2},{:.2},{:.2}) -> ({:.2},{:.2},{:.2})",
                fv[0],fv[1],fv[2], lv[0],lv[1],lv[2])?;
        }
        w.flush()?;
    }
    println!("# PLAYER CANDIDATES (still->moving): {}  log={log}", cands.len());
    for (nb,na,addr,fv,lv) in cands.iter().take(30) {
        println!("{addr:012x} netB={nb:8.2} netA={na:5.2}  ({:>10.2},{:>10.2},{:>10.2}) -> ({:>10.2},{:>10.2},{:>10.2})",
            fv[0],fv[1],fv[2], lv[0],lv[1],lv[2]);
    }
    Ok(())
}

fn scan(pid: i32, out_path: &str) -> io::Result<()> {
    let v = collect(pid, None)?;
    let mut w = BufWriter::new(File::create(out_path)?);
    for (a, t) in &v { writeln!(w, "{a:x} {} {} {}", t[0], t[1], t[2])?; }
    w.flush()?;
    eprintln!("scan: {} triples -> {out_path}", v.len());
    Ok(())
}

fn watch(pid: i32, secs: u64, thresh: f32, range: Option<(u64,u64)>) -> io::Result<()> {
    eprintln!("snapshot A ...");
    let mut a = collect(pid, range)?;
    a.sort_unstable_by_key(|(addr, _)| *addr);
    eprintln!("  A: {} triples, waiting {}s", a.len(), secs);
    std::thread::sleep(Duration::from_secs(secs));
    eprintln!("snapshot B ...");
    let b = collect(pid, range)?;
    eprintln!("  B: {} triples", b.len());

    let mut hits: Vec<(u64, [f32; 3], [f32; 3], f32, f32)> = Vec::new();
    for (addr, nb) in &b {
        if let Ok(idx) = a.binary_search_by_key(addr, |(x, _)| *x) {
            let ob = a[idx].1;
            let dx = nb[0] - ob[0];
            let dy = nb[1] - ob[1];
            let dz = nb[2] - ob[2];
            let h = (dx * dx + dz * dz).sqrt();
            let world = |v: f32| v.is_finite() && v.abs() < 12000.0;
            let height = |v: f32| v.is_finite() && v.abs() < 5000.0;
            let sane = world(ob[0]) && world(ob[2]) && height(ob[1])
                    && world(nb[0]) && world(nb[2]) && height(nb[1]);
            if sane && h > thresh && h < 145.0 && dy.abs() < 80.0 {
                hits.push((*addr, ob, *nb, h, dy));
            }
        }
    }
    hits.sort_by(|x, y| y.3.partial_cmp(&x.3).unwrap_or(std::cmp::Ordering::Equal));
    let log = "/tmp/opencode/watch.log";
    {
        let mut w = BufWriter::new(File::create(log)?);
        for (addr, o, n, h, dy) in &hits {
            writeln!(w, "{addr:012x}  ({:.3},{:.3},{:.3}) -> ({:.3},{:.3},{:.3})  h={:.3} dy={:.3}",
                o[0],o[1],o[2], n[0],n[1],n[2], h, dy)?;
        }
        w.flush()?;
    }
    let gt10 = hits.iter().filter(|h| h.3 > 10.0).count();
    let gt30 = hits.iter().filter(|h| h.3 > 30.0).count();
    println!("# movers h>{thresh}: {}   h>10: {gt10}   h>30: {gt30}   (log: {log})", hits.len());
    for (addr, o, n, h, _dy) in hits.iter().take(40) {
        println!("{addr:012x}  ({:>10.2},{:>10.2},{:>10.2}) -> ({:>10.2},{:>10.2},{:>10.2})  h={h:.2}",
            o[0],o[1],o[2], n[0],n[1],n[2]);
    }
    Ok(())
}

fn main() {
    let args: Vec<String> = env::args().collect();
    let err = |m: &str| io::Error::new(io::ErrorKind::Other, m.to_string());
    let res: io::Result<()> = match args.get(1).map(|s| s.as_str()) {
        Some("heap") => (|| {
            let pid: i32 = args[2].parse().map_err(|_| err("pid"))?;
            let regions = read_maps(pid)?;
            let mut v: Vec<(u64,u64,String)> = regions.iter()
                .filter(|r| r.perms.starts_with("rw") && r.path.is_empty())
                .map(|r| (r.end-r.start, r.start, format!("{:012x}-{:012x}", r.start, r.end))).collect();
            v.sort_by(|a,b| b.0.cmp(&a.0));
            for (sz,s,e) in v.iter().take(20) { println!("{:>10} MB  {}  ({:#x})", sz/1024/1024, e, s); }
            Ok(())
        })(),
        Some("info") => (|| {
            let pid: i32 = args[2].parse().map_err(|_| err("bad pid"))?;
            let regions = read_maps(pid)?;
            println!("pid {pid}  regions {}", regions.len());
            for r in &regions {
                if r.path.contains("Genshin") && (r.path.ends_with(".exe") || r.path.ends_with(".dll")) {
                    println!("  {:012x}-{:012x} {} {}", r.start, r.end, r.perms, r.path.rsplit('/').next().unwrap_or(""));
                }
            }
            Ok(())
        })(),
        Some("find") => match find_pid(args.get(2).map(|s| s.as_str()).unwrap_or("GenshinImpact.exe")) {
            Some(p) => { println!("{p}"); Ok(()) } None => Err(err("no pid")) },
        Some("read") => (|| {
            let pid: i32 = args[2].parse().map_err(|_| err("pid"))?;
            let addr = u64::from_str_radix(args[3].trim_start_matches("0x"), 16).map_err(|_| err("addr"))?;
            let len: usize = args.get(4).and_then(|s| s.parse().ok()).unwrap_or(64);
            hexdump(&open_mem(pid)?, addr, len)
        })(),
        Some("scan") => (|| { let pid: i32 = args[2].parse().map_err(|_| err("pid"))?; scan(pid, args.get(3).map(|s| s.as_str()).unwrap_or("/tmp/gscan_scan.txt")) })(),
        Some("hunt") => (|| {
            let pid: i32 = args[2].parse().map_err(|_| err("pid"))?;
            let a = u64::from_str_radix(args.get(3).map(|s|s.as_str()).unwrap_or("0x1a8e0000").trim_start_matches("0x"),16).unwrap_or(0);
            let b = u64::from_str_radix(args.get(4).map(|s|s.as_str()).unwrap_or("0x22e80000").trim_start_matches("0x"),16).unwrap_or(0);
            hunt(pid, (a,b))
        })(),
        Some("track") => (|| {
            let pid: i32 = args[2].parse().map_err(|_| err("pid"))?;
            let frames: u32 = args.get(3).and_then(|s| s.parse().ok()).unwrap_or(40);
            let iv: u64 = args.get(4).and_then(|s| s.parse().ok()).unwrap_or(120);
            let a = u64::from_str_radix(args.get(5).map(|s|s.as_str()).unwrap_or("0x1a8e0000").trim_start_matches("0x"),16).unwrap_or(0);
            let b = u64::from_str_radix(args.get(6).map(|s|s.as_str()).unwrap_or("0x22e80000").trim_start_matches("0x"),16).unwrap_or(0);
            track(pid, frames, iv, (a,b))
        })(),
        Some("heat") => (|| { let pid: i32 = args[2].parse().map_err(|_| err("pid"))?; let secs: u64 = args.get(3).and_then(|s| s.parse().ok()).unwrap_or(4); heat(pid, secs) })(),
        Some("watch") => (|| {
            let pid: i32 = args[2].parse().map_err(|_| err("pid"))?;
            let secs: u64 = args.get(3).and_then(|s| s.parse().ok()).unwrap_or(6);
            let thresh: f32 = args.get(4).and_then(|s| s.parse().ok()).unwrap_or(2.0);
            let range = match (args.get(5), args.get(6)) {
                (Some(a), Some(b)) => Some((u64::from_str_radix(a.trim_start_matches("0x"),16).unwrap_or(0),
                                            u64::from_str_radix(b.trim_start_matches("0x"),16).unwrap_or(0))),
                _ => None,
            };
            watch(pid, secs, thresh, range)
        })(),
        _ => { eprintln!("usage:\n  gscan find [needle]\n  gscan info <pid>\n  gscan read <pid> <hexaddr> [len]\n  gscan scan <pid> [out]\n  gscan watch <pid> [secs]"); Ok(()) }
    };
    if let Err(e) = res { eprintln!("error: {e}"); std::process::exit(1); }
}
