import struct, sys, os

p = sys.argv[1]
size = os.path.getsize(p)
CHUNK = 8 << 20
pat = b'\x00\x00\x00\x00'  # high half of a unix qword in 2023-2026 range

with open(p, 'rb') as f:
    pos = 0
    hits = []
    while pos < size and len(hits) < 12:
        f.seek(pos)
        blob = f.read(CHUNK)
        i = 0
        while True:
            j = blob.find(b'\x65\x00\x00\x00\x00\x00\x00\x00', i)
            if j < 0:
                j = blob.find(b'\x66\x00\x00\x00\x00\x00\x00\x00', i)
            if j < 0:
                break
            hits.append((pos + j, blob[max(0, j-16):j+80]))
            i = j + 1
        pos += CHUNK - 128
    for off, ctx in hits:
        print(f'== hit @ {off} (0x{off:x})')
        for k in range(0, len(ctx), 16):
            c = ctx[k:k+16]
            base = off - 16 + k
            print(f'  {base:08x}  {c.hex(" "):<47}  ' + ''.join(chr(b) if 32 <= b < 127 else '.' for b in c))
