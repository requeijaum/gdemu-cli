#!/usr/bin/env python3
"""Add BOX/ICON entries (PVR twiddled RGB565) to openMenu menu_data DATs.

`gdemu_card.py art --import` only updates serials that are already in the DATs; this
tool appends NEW entries (a 256x256 PNG per serial) to BOX.DAT (256 px) and ICON.DAT
(128 px) inside the bundle's menu_data folder, then re-run `gdemu_card.py update <card>`
so the menu image is rebuilt from the patched DATs.

Usage: add_boxart.py <menu_data_dir> <serial>:<256px_png> [<serial>:<png> ...]
Backup of the original DAT files goes to $GDEMU_DAT_BACKUP or ./dat_backup/<timestamp>/.
Needs numpy + Pillow (not stdlib).
"""
import os, struct, sys, shutil, time
import numpy as np
from PIL import Image

def decode_blob(blob, W):
    px = np.frombuffer(blob[32:32 + W*W*2], dtype='<u2')
    n = W*W; i = np.arange(n)
    xx = np.zeros(n, dtype=np.int64); yy = np.zeros(n, dtype=np.int64)
    for k in range(8):
        xx |= ((i >> (2*k)) & 1) << k
        yy |= ((i >> (2*k+1)) & 1) << k
    m = np.zeros((W, W), dtype='<u2'); m[yy, xx] = px
    m = m.T
    r = ((m >> 11) & 31) * 255 // 31; g = ((m >> 5) & 63) * 255 // 63; b = (m & 31) * 255 // 31
    return np.stack([r, g, b], -1).astype(np.uint8)

def encode_pixels(img_rgb, W):
    im = np.asarray(Image.fromarray(img_rgb).resize((W, W), Image.LANCZOS)).astype(np.uint16)
    r = (im[..., 0] * 31 + 127) // 255
    g = (im[..., 1] * 63 + 127) // 255
    b = (im[..., 2] * 31 + 127) // 255
    v = ((r << 11) | (g << 5) | b).astype('<u2')
    m = v.T
    n = W*W; i = np.arange(n)
    xx = np.zeros(n, dtype=np.int64); yy = np.zeros(n, dtype=np.int64)
    for k in range(8):
        xx |= ((i >> (2*k)) & 1) << k
        yy |= ((i >> (2*k+1)) & 1) << k
    return m[yy, xx]

def add_entries(path, items):
    """items: list of (serial, W, uint16 twiddled pixels)"""
    raw = open(path, 'rb').read()
    magic, es, fc, res = struct.unpack('<4sIII', raw[:16])
    assert magic == b'DAT\x01'
    assert len(raw) == es * (fc + 1), (len(raw), es, fc)   # slot 0 = header+index (padded to es), then fc blobs
    idx = raw[16:16 + fc*16]
    data = raw[es:]
    assert len(data) == es * fc, (len(data), es, fc)
    # template 32-byte header from first blob
    hdr = data[:32]
    assert hdr[16:20] == b'PVRT'
    new_idx = bytearray(); new_blobs = bytearray()
    existing = set()
    for i in range(fc):
        existing.add(idx[i*16:i*16+10].split(b'\0')[0].decode('ascii', 'replace'))
    fn = fc + 1
    for serial, W, px in items:
        s = serial.encode('ascii')
        assert len(s) <= 10 and serial not in existing, serial
        existing.add(serial)
        new_idx += s + b'\0' * (10 - len(s)) + b'\0\0' + struct.pack('<I', fn)
        h = bytearray(hdr)
        # patch PVRT size + width/height for this dimension
        struct.pack_into('<I', h, 20, 8 + W*W*2)
        struct.pack_into('<H', h, 28, W); struct.pack_into('<H', h, 30, W)
        new_blobs += bytes(h) + px.astype('<u2').tobytes()
        fn += 1
    newhdr = struct.pack('<4sIII', magic, es, fc + len(items), res)
    pad = es - 16 - len(idx) - len(new_idx)
    assert pad >= 0, pad
    tmp = path + '.tmp'
    with open(tmp, 'wb') as f:
        f.write(newhdr); f.write(idx); f.write(new_idx); f.write(b'\0' * pad)
        f.write(data); f.write(new_blobs)
    os.replace(tmp, path)
    print(f"{os.path.basename(path)}: fc {fc} -> {fc + len(items)}, size {os.path.getsize(path)}")
    return fc

def main():
    datadir = sys.argv[1]
    arts = []
    for spec in sys.argv[2:]:
        serial, png = spec.split(':', 1)
        im = Image.open(png).convert('RGB')
        assert im.size[0] == im.size[1] == 256, (png, im.size)
        arts.append((serial, np.asarray(im)))
    ts = time.strftime('%Y%m%d_%H%M%S')
    broot = os.environ.get('GDEMU_DAT_BACKUP', os.path.join(os.getcwd(), 'dat_backup'))
    bdir = os.path.join(broot, ts)
    os.makedirs(bdir, exist_ok=True)
    for f in ('BOX.DAT', 'ICON.DAT'):
        shutil.copy2(os.path.join(datadir, f), bdir)
    print('backup ->', bdir)
    box_items = [(s, 256, encode_pixels(im, 256)) for s, im in arts]
    icon_items = [(s, 128, encode_pixels(im, 128)) for s, im in arts]
    add_entries(os.path.join(datadir, 'BOX.DAT'), box_items)
    add_entries(os.path.join(datadir, 'ICON.DAT'), icon_items)
    # self-check: decode back and compare error
    for fn, W in (('BOX.DAT', 256), ('ICON.DAT', 128)):
        raw = open(os.path.join(datadir, fn), 'rb').read(16)
        magic, es, fc, res = struct.unpack('<4sIII', raw)
        idxraw = open(os.path.join(datadir, fn), 'rb').read(16 + fc*16)
        idx = {}
        for i in range(fc):
            off = 16 + i*16
            idx[idxraw[off:off+10].split(b'\0')[0].decode()] = struct.unpack('<I', idxraw[off+12:off+16])[0]
        for s, im in arts:
            with open(os.path.join(datadir, fn), 'rb') as f:
                f.seek(es*idx[s]); blob = f.read(es)
            dec = decode_blob(blob, W).astype(int)
            ref = np.asarray(Image.fromarray(im).resize((W, W), Image.LANCZOS)).astype(int)
            err = np.abs(dec - ref).mean()
            print(f"  {s} {fn}: decode diff {err:.1f}")

if __name__ == '__main__':
    main()
