#!/usr/bin/env python3
"""Downscale a PNG by exactly 1/2 (2x2 box average), stdlib only.

Used to turn ESRGAN 4x/16x output into 2x/8x: the upscaler model only
does powers of 4, so 2x = 4x then half, 8x = 16x then half.
Supports 8-bit RGB/RGBA/gray/gray+alpha non-interlaced PNGs (what
sd-cli writes). Streams scanlines so huge images do not need to fit
in memory twice.
Usage: png_half.py <input.png> <output.png>
"""
import struct
import sys
import zlib


def chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + \
        struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def unfilter(ftype, line, prev, bpp):
    if ftype == 0:
        return line
    out = bytearray(line)
    if ftype == 1:
        for i in range(bpp, len(out)):
            out[i] = (out[i] + out[i - bpp]) & 0xFF
    elif ftype == 2:
        for i in range(len(out)):
            out[i] = (out[i] + prev[i]) & 0xFF
    elif ftype == 3:
        for i in range(len(out)):
            left = out[i - bpp] if i >= bpp else 0
            out[i] = (out[i] + ((left + prev[i]) >> 1)) & 0xFF
    elif ftype == 4:
        for i in range(len(out)):
            a = out[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            p = a + b - c
            pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
            pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
            out[i] = (out[i] + pred) & 0xFF
    else:
        raise ValueError("bad PNG filter %d" % ftype)
    return bytes(out)


def main():
    src, dst = sys.argv[1], sys.argv[2]
    with open(src, "rb") as f:
        data = f.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise SystemExit("not a PNG: " + src)
    pos = 8
    ihdr = None
    idat = []
    while pos < len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        if tag == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif tag == b"IDAT":
            idat.append(body)
        elif tag == b"IEND":
            break
        pos += 12 + length
    w, h, depth, color, _comp, _filt, interlace = ihdr
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(color)
    if depth != 8 or channels is None or interlace:
        raise SystemExit("unsupported PNG: depth=%d color=%d interlace=%d"
                         % (depth, color, interlace))
    bpp = channels
    stride = w * bpp
    ow, oh = w // 2, h // 2
    decomp = zlib.decompressobj()
    buf = b""
    prev = bytes(stride)
    pending = None
    rows_out = []
    fed = 0
    chunks = idat + [b""]
    for piece in chunks:
        buf += decomp.decompress(piece) if piece else decomp.flush()
        while len(buf) >= stride + 1 and fed < h:
            ftype = buf[0]
            line = unfilter(ftype, buf[1:stride + 1], prev, bpp)
            buf = buf[stride + 1:]
            prev = line
            fed += 1
            if pending is None:
                pending = line
            else:
                top, bottom = pending, line
                pending = None
                row = bytearray(ow * bpp)
                for x in range(ow):
                    base = x * 2 * bpp
                    for c in range(bpp):
                        row[x * bpp + c] = (
                            top[base + c] + top[base + bpp + c] +
                            bottom[base + c] + bottom[base + bpp + c] + 2) >> 2
                rows_out.append(b"\x00" + bytes(row))
    if fed != h or len(rows_out) != oh:
        raise SystemExit("truncated PNG: rows %d/%d" % (fed, h))
    raw = b"".join(rows_out)
    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", ow, oh, 8, color, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 6))
    png += chunk(b"IEND", b"")
    with open(dst, "wb") as f:
        f.write(png)
    print("half: %dx%d -> %dx%d %s" % (w, h, ow, oh, dst))


if __name__ == "__main__":
    main()
