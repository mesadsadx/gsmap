#!/usr/bin/env python3
"""gsmap-server — read-only Genshin entity position bridge.

Serves player/marker world coordinates as JSON over HTTP so the web map
frontend can poll them without file:// fetch restrictions.

Verified 7.2.0 layout (from Assembly-CSharp dump + disassembly):
  entity position (UnityEngine.Vector3) : +0x354  (x@0x354, y@0x358, z@0x35C)
  entity rotation (UnityEngine.Quaternion): +0x36C
  transform pointer A                    : +0x100
  transform pointer B                    : +0x240
The entity class is GCGEJOPPGAE (MoleMole BaseEntity). No writes, no injection:
only pread() on /proc/<pid>/mem.

Subcommands:
  info                       detect pid + module base, print
  read   --ptr ADDR          read one entity and print pos/rot
  serve  --ptr ADDR [...]    HTTP JSON bridge (default 127.0.0.1:8765)
  scan   [--cap-mb N]        experimental fingerprint scan for entity pointers
"""
import argparse, json, os, re, struct, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

IMAGE_BASE_FALLBACK = 0x140000000
POS = 0x354
QUAT = 0x36C
TF_A = 0x100
TF_B = 0x240


def find_pid(explicit=None):
    if explicit:
        return int(explicit)
    cands = []
    for d in os.listdir('/proc'):
        if not d.isdigit():
            continue
        try:
            cl = open(f'/proc/{d}/cmdline', 'rb').read().replace(b'\0', b' ')
        except OSError:
            continue
        if b'GenshinImpact.exe' in cl:
            cands.append(int(d))
    # prefer the process whose own exe maps contain GenshinImpact.exe
    for pid in cands:
        try:
            maps = open(f'/proc/{pid}/maps').read()
        except OSError:
            continue
        if 'GenshinImpact.exe' in maps:
            return pid
    if cands:
        return cands[0]
    raise SystemExit('GenshinImpact.exe not running')


def module_base(pid):
    """Start address of the GenshinImpact.exe image mapping (file offset 0)."""
    try:
        for line in open(f'/proc/{pid}/maps'):
            if 'GenshinImpact.exe' in line:
                parts = line.split()
                if len(parts) >= 3 and parts[2] == '00000000':
                    return int(parts[0].split('-')[0], 16)
    except OSError:
        pass
    return IMAGE_BASE_FALLBACK


class Reader:
    def __init__(self, pid):
        self.pid = pid
        self.base = module_base(pid)
        self.fd = os.open(f'/proc/{pid}/mem', os.O_RDONLY)

    def read(self, addr, n):
        try:
            return os.pread(self.fd, n, addr)
        except OSError:
            return None

    def vec3(self, addr):
        b = self.read(addr, 12)
        if not b or len(b) != 12:
            return None
        x, y, z = struct.unpack('<3f', b)
        return (x, y, z)

    def quat(self, addr):
        b = self.read(addr, 16)
        if not b or len(b) != 16:
            return None
        return struct.unpack('<4f', b)

    def entity(self, ptr):
        pos = self.vec3(ptr + POS)
        rot = self.quat(ptr + QUAT)
        tf_a = self.read(ptr + TF_A, 8)
        tf_b = self.read(ptr + TF_B, 8)
        valid = pos is not None and all(abs(v) < 1e6 for v in pos)
        return {
            'ptr': ptr,
            'valid': valid,
            'pos': {'x': pos[0], 'y': pos[1], 'z': pos[2]} if pos else None,
            'rot': {'x': rot[0], 'y': rot[1], 'z': rot[2], 'w': rot[3]} if rot else None,
            'tf_a': struct.unpack('<Q', tf_a)[0] if tf_a and len(tf_a) == 8 else None,
            'tf_b': struct.unpack('<Q', tf_b)[0] if tf_b and len(tf_b) == 8 else None,
            'ts': time.time(),
        }


def scan(pid, cap_mb):
    """Experimental: find candidate GCGEJOPPGAE pointers by structural fingerprint.

    Requires numpy. Filters: 16-byte aligned base, normalized quaternion at
    +0x36C, world-like position at +0x354, plausible transform pointers at
    +0x100/+0x240/+0x2F0 that land in readable mappings.
    """
    try:
        import numpy as np
    except ImportError:
        raise SystemExit('scan needs numpy: pacman -S python-numpy')
    import bisect
    readable, regions = [], []
    for line in open(f'/proc/{pid}/maps'):
        p = line.split()
        if len(p) < 2:
            continue
        a, b = (int(x, 16) for x in p[0].split('-'))
        perms = p[1]
        path = p[5] if len(p) > 5 else ''
        if 'r' in perms:
            readable.append((a, b))
        if 'r' in perms and (path == '[heap]' or path == ''):
            regions.append((a, b))
    readable.sort()
    starts = [r[0] for r in readable]

    def in_read(addr):
        i = bisect.bisect_right(starts, addr) - 1
        return i >= 0 and readable[i][0] <= addr < readable[i][1]

    regions.sort(key=lambda r: -(r[1] - r[0]))
    cap = cap_mb * 1024 * 1024
    chunk = 64 * 1024 * 1024
    fd = os.open(f'/proc/{pid}/mem', os.O_RDONLY)
    out, scanned = [], 0
    for a, b in regions:
        if scanned >= cap:
            break
        size = min(b - a, cap - scanned)
        off = 0
        while off < size:
            n = min(chunk, size - off)
            try:
                buf = os.pread(fd, n, a + off)
            except OSError:
                off += n
                continue
            if len(buf) < 0x380 * 2:
                off += n
                continue
            f = np.frombuffer(buf, dtype=np.float32)
            u = np.frombuffer(buf, dtype=np.uint64)
            M = min(len(u) - 95, (len(f) - 223) // 2)
            if M > 8:
                K = np.arange(0, M, dtype=np.int64)
                K = K[((a + off + 8 * K) % 16) == 0]
                if len(K):
                    q = [f[2 * K + 219 + i] for i in range(4)]
                    norm = q[0]*q[0] + q[1]*q[1] + q[2]*q[2] + q[3]*q[3]
                    px, py, pz = f[2*K+213], f[2*K+214], f[2*K+215]
                    finite = np.isfinite(px) & np.isfinite(py) & np.isfinite(pz)
                    horiz = np.sqrt(px*px + pz*pz)
                    world = finite & (horiz > 50) & (horiz < 30000) & (py > -2000) & (py < 12000)
                    p1, p2, p3 = u[K+32], u[K+72], u[K+94]
                    def plaus(p):
                        return (p >= 0x10000) & (p < 0x7fffffffffff) & ((p & 7) == 0)
                    pp = plaus(p1) & plaus(p2) & plaus(p3)
                    sel = (norm > 0.9) & (norm < 1.1) & world & pp
                    for k in K[sel].tolist():
                        addr = a + off + 8 * k
                        if in_read(int(u[k+32])) and in_read(int(u[k+72])):
                            out.append((addr, float(f[2*k+213]), float(f[2*k+214]), float(f[2*k+215])))
            off += n
        scanned += size
    os.close(fd)
    seen, uniq = set(), []
    for t in out:
        key = (round(t[1], 1), round(t[2], 1), round(t[3], 1))
        if key in seen:
            continue
        seen.add(key)
        uniq.append(t)
    uniq.sort(key=lambda t: -(t[1]**2 + t[3]**2))
    return uniq


class State:
    def __init__(self):
        self.player = None
        self.markers = []
        self.lock = threading.Lock()


def poll(reader, ptr, state, stop, period=0.5):
    while not stop.is_set():
        e = reader.entity(ptr)
        with state.lock:
            state.player = e
        stop.wait(period)


def make_handler(state, web_dir):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype='application/json'):
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split('?', 1)[0]
            if path == '/health':
                return self._send(200, b'{"ok":true}')
            if path == '/player.json':
                with state.lock:
                    data = state.player or {'valid': False}
                return self._send(200, json.dumps(data).encode())
            if path == '/markers.json':
                with state.lock:
                    data = state.markers
                return self._send(200, json.dumps(data).encode())
            if web_dir:
                rel = path.lstrip('/') or 'index.html'
                fp = os.path.normpath(os.path.join(web_dir, rel))
                root = os.path.realpath(web_dir)
                fp = os.path.realpath(fp)
                if os.path.commonpath((root, fp)) == root and os.path.isfile(fp):
                    ctype = 'text/html' if fp.endswith('.html') else 'application/octet-stream'
                    return self._send(200, open(fp, 'rb').read(), ctype)
            return self._send(404, b'{"error":"not found"}')
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['info', 'read', 'serve', 'scan'])
    ap.add_argument('--pid', type=int)
    ap.add_argument('--ptr', type=lambda s: int(s, 0))
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--web', default=None)
    ap.add_argument('--cap-mb', type=int, default=2048)
    a = ap.parse_args()

    if a.cmd == 'scan':
        pid = find_pid(a.pid)
        for addr, x, y, z in scan(pid, a.cap_mb):
            print(f'{addr:#012x}  pos({x:9.1f},{y:8.1f},{z:9.1f})')
        return

    pid = find_pid(a.pid)
    r = Reader(pid)
    if a.cmd == 'info':
        mz = r.read(r.base, 2)
        print(f'pid={pid} base={r.base:#x} MZ={mz!r}')
        return
    if a.cmd == 'read':
        if a.ptr is None:
            raise SystemExit('--ptr required')
        print(json.dumps(r.entity(a.ptr), indent=2))
        return
    # serve
    if a.ptr is None:
        raise SystemExit('serve needs --ptr (entity pointer)')
    state, stop = State(), threading.Event()
    threading.Thread(target=poll, args=(r, a.ptr, state, stop), daemon=True).start()
    httpd = ThreadingHTTPServer(('127.0.0.1', a.port), make_handler(state, a.web))
    print(f'gsmap-server: http://127.0.0.1:{a.port}/  (pid={pid}, base={r.base:#x}, ptr={a.ptr:#x})')
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()


if __name__ == '__main__':
    main()
