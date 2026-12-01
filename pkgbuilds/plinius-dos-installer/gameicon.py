"""A DOS game's own picture for its launcher, taken from the game's files.

- A GOG installer brings the game's icon along (goggame-<id>.ico, older ones gfw_high.ico).
- The Doom engine's games (Doom, Doom II, Final Doom, Heretic, Hexen, Strife) have their title
  picture in their main data file, the WAD (TITLEPIC, TITLE): its middle square becomes the
  icon, in the colours of the WAD's own palette (PLAYPAL). Without one the main menu's logo
  (M_DOOM, M_HTIC) is taken as it is.

- Wolfenstein 3D and Spear of Destiny: BJ's face from the status bar (the first of the longest
  row of 24 x 32 pictures in VGAGRAPH), else the title picture's middle square. Their pictures
  are Huffman packed (VGADICT, VGAHEAD) and stored in the VGA's four planes; the palette lies
  in the program (WOLF3D.EXE, SPEAR.EXE), which LZEXE packed in most versions: it is unpacked
  here and the palette found by the 16 EGA colours it starts with.

The files lie in the game's folder, which the game may write while it runs (sandbox.py), and
this runs outside the sandbox. So they are read as untrusted: only regular files inside the
game's folder (no links), every size and offset checked, and what leaves here is always a PNG
encoded here from decoded pixels, never one of the game's files as it is.
"""

import os
import stat
import struct
import zlib

# The largest side of an icon; a smaller picture is enlarged by whole pixels, so pixel art stays
# sharp. Pictures larger than this are kept as they are (the title pictures, 320 wide).
SIZE = 256
FILE_MAX = 1 << 20          # an icon file, a WAD lump
WAD_LUMPS_MAX = 65536
PNG_SIG = b"\x89PNG\r\n\x1a\n"
GOG_ICONS = ("GOGGAME-", "GFW_HIGH.ICO")
# The Doom engine's main data files (presets.IDTECH1), the pictures in the order they are tried
WADS = ("DOOM.WAD", "DOOM1.WAD", "DOOM2.WAD", "PLUTONIA.WAD", "TNT.WAD", "HERETIC.WAD",
        "HERETIC1.WAD", "HEXEN.WAD", "STRIFE1.WAD")
WAD_PICTURES = (b"TITLEPIC", b"TITLE", b"M_DOOM", b"M_HTIC")
WAD_TITLES = (b"TITLEPIC", b"TITLE")
RAW_TITLE = (320, 200)

# Wolfenstein 3D: data file extension -> program
WOLF3D = {"WL6": "WOLF3D.EXE", "WL1": "WOLF3D.EXE", "SOD": "SPEAR.EXE", "SDM": "SPEAR.EXE"}
WOLF3D_FACE = (24, 32)
EXE_MAX = 1 << 20           # a program, also unpacked
# The 16 EGA colours in the VGA's 6 bits, the start of the games' palette
EGA = bytes((0, 0, 0, 0, 0, 42, 0, 42, 0, 0, 42, 42, 42, 0, 0, 42, 0, 42, 42, 21, 0, 42, 42, 42,
             21, 21, 21, 21, 21, 63, 21, 63, 21, 21, 63, 63, 63, 21, 21, 63, 21, 63, 63, 63, 21,
             63, 63, 63))

_ERRORS = (OSError, ValueError, struct.error, zlib.error, IndexError)


# ----- finding the files -----

def find(root, dos_dir="", within=None):
    """The game's own icon as PNG bytes, or None: below root (the game's drive C:), its start
    folder dos_dir first; within is the game's folder, which root must lie in."""
    top = os.path.realpath(root)
    if within is not None and not _inside(os.path.realpath(within), top):
        return None
    for path, reader in _candidates(top, dos_dir.upper().replace("\\", os.sep) or "."):
        try:
            picture = reader(path, top)
        except _ERRORS:
            picture = None
        if picture:
            return encode(*square(*picture))
    return None


def _inside(top, path):
    return path == top or path.startswith(top + os.sep)


def _candidates(top, start):
    """(path, reader) of the files that may hold the icon: GOG's icons, then the WADs, those in
    the start folder (relative, upper case) before the others; two folder levels deep."""
    icons, wads = [], []
    for dirpath, dirs, files in os.walk(top):
        rel = os.path.relpath(dirpath, top)
        if rel.count(os.sep) >= 1:
            dirs[:] = []
        elsewhere = rel.upper() != start
        for name in files:
            upper = name.upper()
            path = os.path.join(dirpath, name)
            if upper.endswith(".ICO") and upper.startswith(GOG_ICONS):
                icons.append(((elsewhere, not upper.startswith("GOGGAME-"), path), read_ico))
            elif upper in WADS:
                wads.append(((elsewhere, WADS.index(upper), path), read_wad))
            elif upper.startswith("VGAGRAPH.") and upper[9:] in WOLF3D:
                wads.append(((elsewhere, len(WADS), path), read_wolf3d))
    return [(key[-1], r) for key, r in sorted(icons) + sorted(wads)]


def _open(path, top):
    """The file for reading, when it is a regular file inside top and no link; else None."""
    if not _inside(top, os.path.realpath(path)):
        return None
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        return None
    return os.fdopen(fd, "rb")


# ----- the picture: (width, height, RGBA bytes) -----

def square(width, height, rgba):
    """The picture in the middle of a transparent square, enlarged by whole pixels up to SIZE."""
    side = max(width, height)
    k = max(1, SIZE // side)
    full = side * k
    out = bytearray(full * full * 4)
    left, top = (side - width) // 2 * k, (side - height) // 2 * k
    for y in range(height):
        row = b"".join(rgba[i:i + 4] * k for i in range(y * width * 4, (y + 1) * width * 4, 4))
        for dy in range(k):
            at = ((top + y * k + dy) * full + left) * 4
            out[at:at + len(row)] = row
    return full, full, bytes(out)


def encode(width, height, rgba):
    """An RGBA PNG."""
    rows = b"".join(b"\0" + rgba[y * width * 4:(y + 1) * width * 4] for y in range(height))

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))
    return (PNG_SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


# ----- Windows icons -----

def read_ico(path, top):
    f = _open(path, top)
    if f is None:
        return None
    with f:
        data = f.read(FILE_MAX + 1)
    return None if len(data) > FILE_MAX else ico(data)


def ico(data):
    """The largest picture of a .ico that can be read, or None."""
    if len(data) < 6:
        return None
    reserved, kind, count = struct.unpack_from("<HHH", data)
    if reserved or kind != 1:
        return None
    entries = []
    for i in range(min(count, 64)):
        at = 6 + 16 * i
        if at + 16 > len(data):
            break
        w, h, _colors, _res, _planes, bpp, size, offset = struct.unpack_from("<BBBBHHII", data, at)
        entries.append(((w or 256) * (h or 256), bpp, offset, size))
    for _area, _bpp, offset, size in sorted(entries, reverse=True):
        body = data[offset:offset + size]
        if len(body) != size:
            continue
        try:
            picture = png(body) if body.startswith(PNG_SIG) else dib(body)
        except _ERRORS:
            picture = None
        if picture:
            return picture
    return None


def dib(data):
    """A Windows bitmap as icons hold it (no file header, twice the height: the colours, then
    a 1-bit transparency mask), 1, 4, 8, 24 or 32 bits per pixel, uncompressed."""
    header, width, height2, _planes, bpp, compression = struct.unpack_from("<IiiHHI", data)
    height = height2 // 2
    if header < 40 or compression or bpp not in (1, 4, 8, 24, 32) \
            or not (0 < width <= SIZE and 0 < height <= SIZE):
        return None
    at = header
    palette = []
    if bpp <= 8:
        used = struct.unpack_from("<I", data, 32)[0] or 1 << bpp
        if used > 1 << bpp or at + 4 * used > len(data):
            return None
        palette = [bytes((data[i + 2], data[i + 1], data[i])) for i in range(at, at + 4 * used, 4)]
        at += 4 * used
    stride = (width * bpp + 31) // 32 * 4
    mask_stride = (width + 31) // 32 * 4
    colours = data[at:at + stride * height]
    if len(colours) != stride * height:
        return None
    mask = data[at + stride * height:at + (stride + mask_stride) * height]
    if len(mask) != mask_stride * height:
        mask = None
    alpha = bpp == 32 and any(colours[i] for i in range(3, len(colours), 4))
    out = bytearray(width * height * 4)
    for y in range(height):
        row = colours[(height - 1 - y) * stride:(height - y) * stride]
        bits = mask[(height - 1 - y) * mask_stride:] if mask else None
        for x in range(width):
            a = 255
            if bpp == 32:
                b, g, r, a = row[4 * x:4 * x + 4]
                a = a if alpha else 255
            elif bpp == 24:
                b, g, r = row[3 * x:3 * x + 3]
            else:
                bit = x * bpp
                index = row[bit // 8] >> (8 - bpp - bit % 8) & (1 << bpp) - 1
                r, g, b = palette[index] if index < len(palette) else b"\0\0\0"
            if not alpha and bits and bits[x // 8] >> (7 - x % 8) & 1:
                a = 0
            out[4 * (y * width + x):4 * (y * width + x) + 4] = bytes((r, g, b, a))
    return width, height, bytes(out)


def png(data):
    """A PNG with 8 bits per channel, not interlaced (as icons have them), or None."""
    at, header, palette, trns, parts = 8, None, b"", b"", []
    while at + 8 <= len(data):
        length, kind = struct.unpack_from(">I4s", data, at)
        body = data[at + 8:at + 8 + length]
        if len(body) != length:
            return None
        at += 12 + length
        if kind == b"IHDR" and length == 13:
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            palette = body
        elif kind == b"tRNS":
            trns = body
        elif kind == b"IDAT":
            parts.append(body)
        elif kind == b"IEND":
            break
    if not header:
        return None
    width, height, depth, kind, compression, filtering, interlace = header
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(kind)
    if depth != 8 or compression or filtering or interlace or not channels \
            or not (0 < width <= SIZE and 0 < height <= SIZE):
        return None
    stride = width * channels
    raw = zlib.decompressobj().decompress(b"".join(parts), (stride + 1) * height)
    if len(raw) != (stride + 1) * height:
        return None
    out = bytearray(width * height * 4)
    prev = bytearray(stride)
    for y in range(height):
        line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if not _unfilter(raw[y * (stride + 1)], line, prev, channels):
            return None
        for x in range(width):
            px = line[x * channels:(x + 1) * channels]
            if kind == 6:
                rgba = px
            elif kind == 2:
                rgba = px + b"\xff"
            elif kind == 4:
                rgba = bytes((px[0], px[0], px[0], px[1]))
            elif kind == 0:
                rgba = bytes((px[0], px[0], px[0], 255))
            else:
                i = px[0]
                if 3 * i + 3 > len(palette):
                    return None
                rgba = palette[3 * i:3 * i + 3] + bytes((trns[i] if i < len(trns) else 255,))
            out[4 * (y * width + x):4 * (y * width + x) + 4] = rgba
        prev = line
    return width, height, bytes(out)


def _unfilter(kind, line, prev, bpp):
    if kind > 4:
        return False
    for x in range(len(line)):
        a = line[x - bpp] if x >= bpp else 0
        b = prev[x]
        c = prev[x - bpp] if x >= bpp else 0
        if kind == 1:
            line[x] = (line[x] + a) & 255
        elif kind == 2:
            line[x] = (line[x] + b) & 255
        elif kind == 3:
            line[x] = (line[x] + (a + b) // 2) & 255
        elif kind == 4:
            p = a + b - c
            pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
            line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
    return True


# ----- the Doom engine -----

def read_wad(path, top):
    """The first picture of WAD_PICTURES in the WAD, in its own palette; None without one."""
    f = _open(path, top)
    if f is None:
        return None
    with f:
        ident, count, directory = struct.unpack("<4sII", f.read(12))
        if ident not in (b"IWAD", b"PWAD") or count > WAD_LUMPS_MAX:
            return None
        f.seek(directory)
        entries = f.read(16 * count)
        if len(entries) != 16 * count:
            return None
        lumps = {}
        for i in range(count):
            offset, size, name = struct.unpack_from("<II8s", entries, 16 * i)
            lumps[name.split(b"\0", 1)[0].upper()] = (offset, size)   # the last one counts

        def lump(name):
            offset, size = lumps.get(name, (0, FILE_MAX + 1))
            if size > FILE_MAX:
                return None
            f.seek(offset)
            data = f.read(size)
            return data if len(data) == size else None
        palette = lump(b"PLAYPAL")
        if not palette or len(palette) < 768:
            return None
        for name in WAD_PICTURES:
            data = lump(name)
            if not data:
                continue
            try:
                picture = raw_picture(data, palette) \
                    if len(data) == RAW_TITLE[0] * RAW_TITLE[1] else patch(data, palette)
            except (struct.error, IndexError):
                picture = None
            if picture:
                return middle(*picture) if name in WAD_TITLES else picture
    return None


def middle(width, height, rgba):
    """The middle square of a picture wider than high."""
    if width <= height:
        return width, height, rgba
    left = (width - height) // 2
    return height, height, b"".join(rgba[(y * width + left) * 4:(y * width + left + height) * 4]
                                    for y in range(height))


def raw_picture(data, palette):
    """A full screen of palette indices (Heretic's and Hexen's TITLE)."""
    return (*RAW_TITLE, b"".join(palette[3 * i:3 * i + 3] + b"\xff" for i in data))


def patch(data, palette):
    """A picture in the Doom engine's column format: columns of runs, transparent between."""
    width, height = struct.unpack_from("<HH", data)
    if not (0 < width <= 1024 and 0 < height <= 1024) or len(data) < 8 + 4 * width:
        return None
    out = bytearray(width * height * 4)
    drawn = False
    for x in range(width):
        at = struct.unpack_from("<I", data, 8 + 4 * x)[0]
        for _run in range(height + 1):
            if at >= len(data):
                return None
            top = data[at]
            if top == 0xFF:
                break
            length = data[at + 1]
            pixels = data[at + 3:at + 3 + length]
            if len(pixels) != length:
                return None
            for i, index in enumerate(pixels):
                y = top + i
                if y < height:
                    out[4 * (y * width + x):4 * (y * width + x) + 4] = \
                        palette[3 * index:3 * index + 3] + b"\xff"
                    drawn = True
            at += 4 + length
    return (width, height, bytes(out)) if drawn else None


# ----- Wolfenstein 3D -----

def _read(path, top, limit=FILE_MAX):
    f = _open(path, top)
    if f is None:
        return None
    with f:
        data = f.read(limit + 1)
    return None if len(data) > limit else data


def read_wolf3d(path, top):
    """BJ's face, else the title picture, from VGAGRAPH.<ext> and the files beside it."""
    folder, name = os.path.split(path)
    ext = name.upper()[9:]
    files = {f.upper(): os.path.join(folder, f) for f in os.listdir(folder)}
    parts = [files.get(n) for n in (f"VGAHEAD.{ext}", f"VGADICT.{ext}", WOLF3D[ext])]
    if None in parts:
        return None
    head, dictionary = _read(parts[0], top), _read(parts[1], top)
    program, graphics = _read(parts[2], top, EXE_MAX), _read(path, top, 4 * FILE_MAX)
    if None in (head, dictionary, program, graphics) or len(dictionary) < 1020:
        return None
    palette = game_palette(program)
    if not palette:
        return None
    pics = Vgagraph(head, dictionary, graphics)
    for number, middle_square in ((pics.face(), False), (pics.title(), True)):
        if number is None:
            continue
        indices = pics.picture(number)
        if indices:
            w, h = pics.sizes[number]
            picture = (w, h, b"".join(palette[i] for i in indices))
            return middle(*picture) if middle_square else picture
    return None


def game_palette(program):
    """The palette in the program, LZEXE packed or not, as 256 RGBA colours; None without it."""
    if program[0x1C:0x20] in (b"LZ91", b"LZ09"):
        program = unlzexe(program)
    at = program.find(EGA)
    raw = program[at:at + 768] if at >= 0 else b""
    if len(raw) != 768 or max(raw) > 63:
        return None
    return [bytes((r * 255 // 63, g * 255 // 63, b * 255 // 63, 255))
            for r, g, b in zip(raw[0::3], raw[1::3], raw[2::3])]


def unlzexe(exe):
    """The program image of an LZEXE (0.90, 0.91) packed program: the packed data lie in front
    of the unpacker's segment, which names their length in paragraphs. Literal bytes and
    copies from up to 8 KiB back, chosen by bits read 16 at a time between the bytes."""
    header, cs = struct.unpack_from("<H", exe, 8)[0], struct.unpack_from("<H", exe, 0x16)[0]
    paragraphs = struct.unpack_from("<H", exe, (header + cs) * 16 + 8)[0]
    pos = (header + cs - paragraphs) * 16
    if pos < header * 16:
        raise ValueError("packed data in front of the program")
    out = bytearray()
    bits, count = struct.unpack_from("<H", exe, pos)[0], 16
    pos += 2

    def bit():
        nonlocal bits, count, pos
        b = bits & 1
        count -= 1
        if count:
            bits >>= 1
        else:
            bits, count = struct.unpack_from("<H", exe, pos)[0], 16
            pos += 2
        return b
    while True:
        if bit():
            out.append(exe[pos])
            pos += 1
        else:
            if not bit():
                length = (bit() << 1 | bit()) + 2
                span = exe[pos] - 256
                pos += 1
            else:
                low, high = exe[pos], exe[pos + 1]
                pos += 2
                span = (low | (high & 0xF8) << 5 | 0xE000) - 0x10000
                length = (high & 7) + 2
                if length == 2:
                    length = exe[pos]
                    pos += 1
                    if length == 0:
                        return bytes(out)
                    if length == 1:         # the next segment
                        continue
                    length += 1
            if len(out) + span < 0 or len(out) + length > EXE_MAX:
                raise ValueError("broken LZEXE data")
            for _ in range(length):
                out.append(out[span])
        if len(out) > EXE_MAX:
            raise ValueError("program too large")


class Vgagraph:
    """The pictures of VGAGRAPH: chunk 0 their sizes, the pictures from chunk 3 on (after two
    fonts; checked by the unpacked lengths each chunk names)."""

    def __init__(self, head, dictionary, graphics):
        self.offsets = [int.from_bytes(head[i:i + 3], "little")
                        for i in range(0, len(head) - 2, 3)]
        self.nodes = struct.unpack_from("<510H", dictionary)
        self.graphics = graphics
        table = self.chunk(0) or b""
        self.sizes = [struct.unpack_from("<hh", table, i) for i in range(0, len(table) - 3, 4)]
        self.start = next((s for s in (3, 1, 2, 4, 5) if self._fits(s)), None)

    def _bounds(self, n):
        if n + 1 >= len(self.offsets) or self.offsets[n] == 0xFFFFFF:
            return None
        end = next((o for o in self.offsets[n + 1:] if o != 0xFFFFFF), None)
        if end is None or not self.offsets[n] + 4 <= end <= len(self.graphics):
            return None
        return self.offsets[n], end

    def _length(self, n):
        bounds = self._bounds(n)
        return struct.unpack_from("<i", self.graphics, bounds[0])[0] if bounds else None

    def _fits(self, start):
        checks = sorted({0, len(self.sizes) - 1}) if self.sizes else []
        return bool(checks) and all(
            self._length(start + i) == self.sizes[i][0] * self.sizes[i][1] for i in checks)

    def chunk(self, n):
        """Chunk n unpacked (CAL_HuffExpand): bits from the lowest, each a step from the
        dictionary's last node, until a node's value is a byte."""
        bounds = self._bounds(n)
        if not bounds:
            return None
        start, end = bounds
        length = struct.unpack_from("<i", self.graphics, start)[0]
        if not 0 < length <= FILE_MAX:
            return None
        out, node = bytearray(), 254
        for byte in self.graphics[start + 4:end]:
            for b in range(8):
                value = self.nodes[2 * node + (byte >> b & 1)]
                if value < 256:
                    out.append(value)
                    if len(out) == length:
                        return bytes(out)
                    node = 254
                elif value - 256 < 255:
                    node = value - 256
                else:
                    return None
        return None

    def face(self):
        """The first of the longest row of pictures in the status bar's face size."""
        best, run = None, (0, 0)
        for i, size in enumerate(self.sizes):
            if size == WOLF3D_FACE:
                run = (run[0] + 1, run[1]) if run[0] else (1, i)
                best = run if not best or run[0] > best[0] else best
            else:
                run = (0, 0)
        return best[1] if best else None

    def title(self):
        return next((i for i, size in enumerate(self.sizes) if size == RAW_TITLE), None)

    def picture(self, number):
        """The picture's palette indices row by row; the chunk holds them plane by plane (the
        pixels x = 0, 4, 8 ... first)."""
        width, height = self.sizes[number]
        if self.start is None or width % 4 or not (0 < width <= 1024 and 0 < height <= 1024):
            return None
        data = self.chunk(self.start + number)
        if not data or len(data) != width * height:
            return None
        quarter = width // 4
        plane = quarter * height
        return bytes(data[(x & 3) * plane + y * quarter + (x >> 2)]
                     for y in range(height) for x in range(width))
