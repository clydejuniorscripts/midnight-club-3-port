"""tools_randusers.py: which recompiled functions advance the C runtime's rand() state (0x47C390).

Prints each function that stores to MEM32(0x47C390), with how many stores it has, sorted by
address. rand() is inlined in this title, so its callers are these functions themselves.
Run in WSL: python3 /mnt/c/Games/mc3-web-port/tools_randusers.py [lo hi]  (hex addresses)
"""
import glob, os, re, sys

lo, hi = (int(sys.argv[1], 16), int(sys.argv[2], 16)) if len(sys.argv) > 2 else (0, 1 << 32)
fn_rx = re.compile(r'^void (sub_([0-9A-F]{8}))(_gen)?\(void\)')
counts = {}
for path in sorted(glob.glob(os.path.expanduser('~/mc3-web/work-dub/gen/recomp_*.c'))):
    fn = None
    with open(path, errors='replace') as f:
        for line in f:
            m = fn_rx.match(line)
            if m:
                fn = m.group(1) + (m.group(3) or '')
                continue
            if fn and 'MEM32(0x47C390) =' in line:
                counts[fn] = counts.get(fn, 0) + 1
for fn in sorted(counts, key=lambda s: int(s[4:12], 16)):
    a = int(fn[4:12], 16)
    if lo <= a < hi:
        print(fn, counts[fn])
