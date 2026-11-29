use std::env;
use std::fs;
use std::io::{self};

#[derive(Clone)]
struct Sec { name: String, va: u64, vsize: u64, rawptr: u64, rawsize: u64 }

struct Pe { data: Vec<u8>, image_base: u64, secs: Vec<Sec> }

fn rd_u16(d:&[u8],o:usize)->u64{ (d[o] as u64) | ((d[o+1] as u64)<<8) }
fn rd_u32(d:&[u8],o:usize)->u64{ rd_u16(d,o) | (rd_u16(d,o+2)<<16) }
fn rd_u64(d:&[u8],o:usize)->u64{ rd_u32(d,o) | (rd_u32(d,o+4)<<32) }

impl Pe {
    fn load(path:&str)->io::Result<Pe>{
        let data = fs::read(path)?;
        if data.len()<0x40 || &data[0..2]!=b"MZ" { return Err(io::Error::new(io::ErrorKind::Other,"not MZ")); }
        let e_lfanew = rd_u32(&data,0x3C) as usize;
        if &data[e_lfanew..e_lfanew+4]!=b"PE\0\0" { return Err(io::Error::new(io::ErrorKind::Other,"no PE")); }
        let coff = e_lfanew+4;
        let nsec = rd_u16(&data, coff+2) as usize;
        let optsize = rd_u16(&data, coff+16) as usize;
        let opt = coff+20;
        let magic = rd_u16(&data,opt);
        let image_base = if magic==0x20B { rd_u64(&data,opt+24) } else { rd_u32(&data,opt+28) };
        let secbase = opt+optsize;
        let mut secs=Vec::new();
        for i in 0..nsec {
            let s=secbase+i*40;
            let name=String::from_utf8_lossy(&data[s..s+8]).trim_end_matches('\0').to_string();
            let vsize=rd_u32(&data,s+8);
            let va=rd_u32(&data,s+12);
            let rawsize=rd_u32(&data,s+16);
            let rawptr=rd_u32(&data,s+20);
            secs.push(Sec{name,va,vsize,rawptr,rawsize});
        }
        Ok(Pe{data,image_base,secs})
    }
    fn rva2off(&self,rva:u64)->Option<u64>{
        for s in &self.secs {
            let span = s.vsize.max(s.rawsize);
            if rva>=s.va && rva < s.va+span { return Some(s.rawptr + (rva - s.va)); }
        }
        None
    }
    fn off2rva(&self,off:u64)->Option<u64>{
        for s in &self.secs {
            if off>=s.rawptr && off < s.rawptr+s.rawsize { return Some(s.va + (off - s.rawptr)); }
        }
        None
    }
}

fn parse_pattern(s:&str)->Vec<Option<u8>>{
    let mut v=Vec::new();
    for tok in s.split_whitespace(){
        if tok=="?"||tok=="??"||tok=="**" { v.push(None); }
        else { 
            let t=tok.trim_start_matches("0x");
            if let Ok(b)=u8::from_str_radix(t,16){ v.push(Some(b)); } else { v.push(None); }
        }
    }
    v
}

fn main(){
    let a:Vec<String>=env::args().collect();
    let path=&a[1];
    let pe=match Pe::load(path){Ok(p)=>p,Err(e)=>{eprintln!("load: {e}");return;}};
    match a[2].as_str(){
        "info"=>{
            println!("image_base = 0x{:x}", pe.image_base);
            for s in &pe.secs { println!("  {:<8} VA 0x{:08x} vsize 0x{:x} raw 0x{:x}@0x{:x}", s.name, s.va, s.vsize, s.rawsize, s.rawptr); }
        },
        "dump"=>{
            let rva=u64::from_str_radix(a[3].trim_start_matches("0x"),16).unwrap();
            let len:usize=a.get(4).and_then(|s|s.parse().ok()).unwrap_or(64);
            match pe.rva2off(rva){
                Some(off)=>{ let off=off as usize; let end=(off+len).min(pe.data.len());
                    for i in (off..end).step_by(16){
                        let e=(i+16).min(end);
                        let mut hx=String::new(); let mut asc=String::new();
                        for &b in &pe.data[i..e]{ hx.push_str(&format!("{b:02x} ")); asc.push(if (32..127).contains(&b){b as char}else{'.'}); }
                        println!("rva {:08x} va {:011x}  {:<48} |{}|", rva+(i-off) as u64, pe.image_base+rva+(i-off) as u64, hx, asc);
                    }
                },
                None=>println!("rva 0x{:x} not in any section", rva),
            }
        },
        "find"=>{
            let pat=parse_pattern(&a[3]);
            let n=pat.len();
            let d=&pe.data;
            let mut hits=0;
            let mut i=0usize;
            while i+n<=d.len(){
                let mut ok=true;
                for j in 0..n{ if let Some(b)=pat[j]{ if d[i+j]!=b { ok=false; break; } } }
                if ok {
                    if let Some(rva)=pe.off2rva(i as u64){
                        println!("hit file 0x{:x}  rva 0x{:x}  va 0x{:x}", i, rva, pe.image_base+rva);
                        hits+=1;
                        if hits>=50 { println!("... (capped at 50)"); break; }
                    }
                }
                i+=1;
            }
            if hits==0 { println!("no match"); }
        },
        "siggen"=>{
            let rva=u64::from_str_radix(a[3].trim_start_matches("0x"),16).unwrap();
            let len:usize=a.get(4).and_then(|s|s.parse().ok()).unwrap_or(48);
            match pe.rva2off(rva){
                Some(off)=>{
                    let off=off as usize; let end=(off+len).min(pe.data.len());
                    let b=&pe.data[off..end];
                    let mut mask=vec![false;b.len()];
                    // rel32 after E8/E9
                    for i in 0..b.len(){ if b[i]==0xE8||b[i]==0xE9 { for j in 1..=4 { if i+j<b.len(){mask[i+j]=true;} } } }
                    // 0F 8x rel32
                    for i in 0..b.len().saturating_sub(5){ if b[i]==0x0F && (b[i+1]&0xF0)==0x80 { for j in 2..=5 { mask[i+j]=true; } } }
                    // any 4-byte LE that looks like an in-image VA
                    let lo=pe.image_base; let hi=pe.image_base + pe.data.len() as u64 + 0x1000;
                    for i in 0..b.len().saturating_sub(3){
                        let v=u64::from_le_bytes([b[i],b[i+1],b[i+2],0,0,0,0,0]);
                        if v>=lo && v<hi { for j in 0..4 { mask[i+j]=true; } }
                    }
                    let mut out=String::new();
                    for i in 0..b.len(){ if i>0 {out.push(' ');} if mask[i]{out.push_str("??");} else {out.push_str(&format!("{:02X}",b[i]));} }
                    println!("rva 0x{:x} len {}", rva, b.len());
                    println!("{}", out);
                },
                None=>println!("rva not mapped"),
            }
        },
        _=>eprintln!("usage: pefind <exe> info|dump <rva> [len]|find <hex pattern with ??>|siggen <rva> [len]")
    }
}
