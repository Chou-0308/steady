"""MP4/MOV에서 해상도·길이·프레임레이트만 읽는 작은 파서 (외부 프로그램 불필요)."""
import struct

CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts"}


def _boxes(f, start, end):
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        hdr = f.read(8)
        if len(hdr) < 8:
            return
        size, typ = struct.unpack(">I4s", hdr)
        hlen = 8
        if size == 1:
            size = struct.unpack(">Q", f.read(8))[0]
            hlen = 16
        elif size == 0:
            size = end - pos
        if size < hlen:
            return
        yield typ, pos + hlen, pos + size
        pos += size


def read_info(path):
    """{'width','height','duration_s','fps'} 를 돌려줌. 읽지 못하면 None 값."""
    info = {"width": None, "height": None, "duration_s": None, "fps": None}
    with open(path, "rb") as f:
        f.seek(0, 2)
        file_end = f.tell()
        moov = next(((s, e) for t, s, e in _boxes(f, 0, file_end) if t == b"moov"), None)
        if not moov:
            return info
        for t, s, e in _boxes(f, *moov):
            if t != b"trak":
                continue
            trak = {"handler": None}
            _walk_trak(f, s, e, trak)
            if trak.get("handler") == b"vide":
                info["width"], info["height"] = trak.get("w"), trak.get("h")
                ts, dur, n = trak.get("timescale"), trak.get("duration"), trak.get("samples")
                if ts and dur:
                    info["duration_s"] = dur / ts
                    if n:
                        info["fps"] = n / (dur / ts)
                break
    return info


def _walk_trak(f, start, end, out):
    for t, s, e in _boxes(f, start, end):
        if t == b"tkhd":
            f.seek(s)
            ver = f.read(1)[0]
            f.seek(e - 8)
            w, h = struct.unpack(">II", f.read(8))
            out["w"], out["h"] = w >> 16, h >> 16
        elif t == b"mdhd":
            f.seek(s)
            ver = f.read(1)[0]
            f.read(3)
            if ver == 1:
                f.read(16)
                out["timescale"], out["duration"] = struct.unpack(">IQ", f.read(12))
            else:
                f.read(8)
                out["timescale"], out["duration"] = struct.unpack(">II", f.read(8))
        elif t == b"hdlr":
            f.seek(s + 8)
            out["handler"] = f.read(4)
        elif t == b"stsz":
            f.seek(s + 8)
            out["samples"] = struct.unpack(">I", f.read(4))[0]
        elif t in CONTAINERS:
            _walk_trak(f, s, e, out)
