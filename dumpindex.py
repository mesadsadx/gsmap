#!/usr/bin/env python3
"""dumpindex.py - offline indexer for an Il2CppDumper dump.cs-style .txt.

Builds a SQLite database of every type, field (with offset), property and
method (with RVA) so structures can be cracked statically without touching
the running game.

Usage:
  python3 dumpindex.py build [dump.txt] [out.sqlite]
  python3 dumpindex.py find  <kw1,kw2,...> [--props] [--fields] [--methods]
  python3 dumpindex.py type  <TypeName>
  python3 dumpindex.py base  <BaseName>
"""
import os
import re
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_TXT = os.path.join(HERE, "Dump", "Assembly-CSharp.txt")
DEFAULT_DB = os.path.join(HERE, "dump_index.sqlite")

DECL = re.compile(
    r"^(?P<mods>[^\t/]*?)\b(?P<kind>class|struct|interface|enum)\s+"
    r"(?P<name>[^\s:/]+)(?:\s*:\s*(?P<base>[^\s/]+))?.*?flags\s*(?P<flags>0x[0-9A-Fa-f]+)?")
NS = re.compile(r"^// Namespace:\s*(.*)$")
RVA = re.compile(r"^\s*// RVA:\s*(0x[0-9A-Fa-f]+)")
FIELD = re.compile(r"^\t(?P<sig>.+?);\s*//\s*(?P<off>0x[0-9A-Fa-f]+)\s*$")
PROP = re.compile(r"^\t(?P<sig>.+?)\s*\{\s*(?P<acc>[^}]*)\}\s*$")
METH = re.compile(r"^\t(?P<sig>.+?)\((?P<args>[^()]*)\)\s*\{\s*\}\s*$")
MODIFIERS = {"public", "private", "protected", "internal", "static", "readonly",
             "const", "volatile", "extern", "unsafe", "new", "override",
             "virtual", "abstract", "sealed", "partial", "fixed"}


def split_sig(sig):
    """Return (type, name, is_static). Handles modifiers and generics."""
    toks = sig.split()
    is_static = "static" in toks
    toks = [t for t in toks if t not in MODIFIERS]
    if len(toks) < 2:
        return (sig, "", is_static)
    name = toks[-1]
    typ = " ".join(toks[:-1])
    return (typ, name, is_static)


def build(txt, db):
    if os.path.exists(db):
        os.remove(db)
    con = sqlite3.connect(db)
    con.execute("PRAGMA journal_mode=OFF")
    con.execute("PRAGMA synchronous=OFF")
    con.executescript("""
        CREATE TABLE types(id INTEGER PRIMARY KEY, name TEXT, ns TEXT, base TEXT,
                           kind TEXT, flags TEXT, line INT);
        CREATE TABLE members(type_id INT, kind TEXT, mtype TEXT, name TEXT,
                             offset TEXT, static INT, rva TEXT, args TEXT, line INT);
        CREATE INDEX it_name ON types(name);
        CREATE INDEX it_base ON types(base);
        CREATE INDEX im_name ON members(name);
        CREATE INDEX im_kind ON members(kind);
        CREATE INDEX im_type ON members(type_id);
    """)
    tid = 0
    cur = None
    cur_ns = ""
    last_rva = None
    ntypes = nfields = nprops = nmeth = 0
    fbuf, pbuf, mbuf = [], [], []

    def flush():
        if fbuf:
            con.executemany("INSERT INTO members VALUES(?,?,?,?,?,?,?,?,?)", fbuf)
            fbuf.clear()
        if pbuf:
            con.executemany("INSERT INTO members VALUES(?,?,?,?,?,?,?,?,?)", pbuf)
            pbuf.clear()
        if mbuf:
            con.executemany("INSERT INTO members VALUES(?,?,?,?,?,?,?,?,?)", mbuf)
            mbuf.clear()

    with open(txt, "r", encoding="utf-8", errors="replace") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.rstrip("\n")
            if not line or line.startswith("// Assembly"):
                continue
            m = NS.match(line)
            if m:
                cur_ns = m.group(1).strip()
                continue
            if not line.startswith("\t"):
                if line == "}" and cur is not None:
                    flush()
                    cur = None
                    continue
                d = DECL.search(line)
                if d and line[:1] not in ("\t", " ", "/"):
                    flush()
                    tid += 1
                    cur = tid
                    ntypes += 1
                    kind = d.group("kind")
                    con.execute("INSERT INTO types VALUES(?,?,?,?,?,?,?)",
                                (tid, d.group("name"), cur_ns, d.group("base") or "",
                                 kind, d.group("flags") or "", lineno))
                    continue
                continue
            r = RVA.match(line)
            if r:
                last_rva = r.group(1)
                continue
            if cur is None:
                continue
            if RVA.match(line.lstrip()):
                continue
            if "; // 0x" in line:
                f = FIELD.match(line)
                if f:
                    typ, name, st = split_sig(f.group("sig"))
                    fbuf.append((cur, "field", typ, name, f.group("off"), int(st),
                                 None, None, lineno))
                    nfields += 1
                continue
            if line.rstrip().endswith("{ }"):
                mt = METH.match(line)
                if mt:
                    typ, name, st = split_sig(mt.group("sig"))
                    mbuf.append((cur, "method", typ, name, None, int(st),
                                 last_rva, mt.group("args").strip(), lineno))
                    nmeth += 1
                    last_rva = None
                    continue
            if "{" in line and "}" in line:
                p = PROP.match(line)
                if p and "(" not in p.group("sig"):
                    typ, name, _ = split_sig(p.group("sig"))
                    if name and name != "this":
                        pbuf.append((cur, "prop", typ, name, None, 0, None,
                                     p.group("acc").strip(), lineno))
                        nprops += 1
                continue
    flush()
    con.commit()
    con.close()
    print(f"types={ntypes} fields={nfields} props={nprops} methods={nmeth} -> {db}")


def open_db(db):
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    return con


def cmd_find(db, kws, want):
    con = open_db(db)
    pat = "|".join(re.escape(k) for k in kws)
    kinds = [k for k, on in (("field", "fields" in want),
                             ("prop", "props" in want),
                             ("method", "methods" in want)) if on]
    if not kinds:
        kinds = ["field", "prop", "method"]
    q = ("SELECT t.name tname, t.ns tns, t.base tbase, t.line tline, m.kind mk, "
         "m.mtype mt, m.name mn, m.offset moff, m.static mst, m.rva mrva, m.line mline "
         "FROM members m JOIN types t ON t.id=m.type_id "
         "WHERE m.kind IN (%s) AND m.name REGEXP ?") % ",".join("?" * len(kinds))
    con.create_function("REGEXP", 2, lambda p, s: 1 if re.search(p, s or "") else 0)
    rows = con.execute(q, kinds + [pat]).fetchall()
    for r in rows:
        off = f" @{r['moff']}" if r["moff"] else ""
        rv = f" RVA {r['mrva']}" if r["mrva"] else ""
        print(f"{r['tname']} ({r['tns']}) : {r['tbase']}  line {r['tline']}\n"
              f"    [{r['mk']}] {r['mt']} {r['mn']}{off}{rv}   (line {r['mline']})")
    print(f"-- {len(rows)} hits --")
    con.close()


def cmd_type(db, name):
    con = open_db(db)
    t = con.execute("SELECT * FROM types WHERE name=?", (name,)).fetchone()
    if not t:
        print("no such type")
        return
    print(f"type {t['name']}  ns={t['ns']}  base={t['base']}  kind={t['kind']} "
          f"flags={t['flags']}  line={t['line']}")
    for r in con.execute("SELECT * FROM members WHERE type_id=? ORDER BY line", (t["id"],)):
        off = f" @{r['offset']}" if r["offset"] else ""
        rv = f" RVA {r['rva']}" if r["rva"] else ""
        extra = f" ({r['args']})" if r["args"] else ""
        print(f"  [{r['kind']:6}] {r['mtype']} {r['name']}{extra}{off}{rv}")
    con.close()


def cmd_base(db, base):
    con = open_db(db)
    for r in con.execute("SELECT name, ns, base, line FROM types WHERE base=?", (base,)):
        print(f"{r['name']} ({r['ns']}) : {r['base']}  line {r['line']}")
    con.close()


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    cmd = sys.argv[1]
    if cmd == "build":
        txt = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_TXT
        db = sys.argv[3] if len(sys.argv) > 3 else DEFAULT_DB
        build(txt, db)
    elif cmd == "find":
        kws = sys.argv[2].split(",")
        want = set(sys.argv[3:])
        cmd_find(DEFAULT_DB, kws, want)
    elif cmd == "type":
        cmd_type(DEFAULT_DB, sys.argv[2])
    elif cmd == "base":
        cmd_base(DEFAULT_DB, sys.argv[2])
    else:
        print("unknown command")


if __name__ == "__main__":
    main()
