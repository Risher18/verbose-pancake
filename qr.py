# -*- coding: utf-8 -*-
"""二维码生成（纯标准库，零第三方依赖）。

为什么要自己写：
    「评委扫码体验」需要一个能当场生成的二维码，而项目原则是**只用标准库**。
    引个 qrcode/segno 会破坏「零依赖、拷走就能跑」，所以这里只实现需要的那一档：
    byte 模式（UTF-8 字节）、纠错等级 M（默认，屏幕上够清楚）、版本 1–10 自动选，
    掩码 0–7 按标准罚分挑最好的。

能生成的东西：
    matrix(text)            → [[True/False, ...], ...] 布尔矩阵（含 4 格静区）
    svg(text, scale)        → SVG 字符串（矢量，打印/投屏都不糊）
    png(text, scale)        → PNG 字节（zlib+struct 手写，浏览器/微信都能认）

正确性怎么保证：
    tests/test_qr.py 里断言结构（定位图形 / 时序图形 / 尺寸 / 格式信息自洽），
    打包时还用独立解码器（jsQR）真解一遍，见 tools/e2e/二维码自检.md。
"""
from __future__ import annotations

import struct
import zlib

# ---------------------------------------------------------------- 基础表

# 每个版本 / 纠错等级：纠错码字数、以及 [(数据块数, 每块数据码字数), ...]
EC_LEVELS = ("L", "M", "Q", "H")

RS_BLOCKS = {
    1: {"L": (7, [(1, 19)]), "M": (10, [(1, 16)]), "Q": (13, [(1, 13)]), "H": (17, [(1, 9)])},
    2: {"L": (10, [(1, 34)]), "M": (16, [(1, 28)]), "Q": (22, [(1, 22)]), "H": (28, [(1, 16)])},
    3: {"L": (15, [(1, 55)]), "M": (26, [(1, 44)]), "Q": (18, [(2, 17)]), "H": (22, [(2, 13)])},
    4: {"L": (20, [(1, 80)]), "M": (18, [(2, 32)]), "Q": (26, [(2, 24)]), "H": (16, [(4, 9)])},
    5: {"L": (26, [(1, 108)]), "M": (24, [(2, 43)]), "Q": (18, [(2, 15), (2, 16)]),
        "H": (22, [(2, 11), (2, 12)])},
    6: {"L": (18, [(2, 68)]), "M": (16, [(4, 27)]), "Q": (24, [(4, 19)]), "H": (28, [(4, 15)])},
    7: {"L": (20, [(2, 78)]), "M": (18, [(4, 31)]), "Q": (18, [(2, 14), (4, 15)]),
        "H": (26, [(4, 13), (1, 14)])},
    8: {"L": (24, [(2, 97)]), "M": (22, [(2, 38), (2, 39)]), "Q": (22, [(4, 18), (2, 19)]),
        "H": (26, [(4, 14), (2, 15)])},
    9: {"L": (30, [(2, 116)]), "M": (22, [(3, 36), (2, 37)]), "Q": (20, [(4, 16), (4, 17)]),
        "H": (24, [(4, 12), (4, 13)])},
    10: {"L": (18, [(2, 68), (2, 69)]), "M": (26, [(4, 43), (1, 44)]), "Q": (24, [(6, 19), (2, 20)]),
         "H": (28, [(6, 15), (2, 16)])},
}

ALIGNMENT = {
    1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30],
    6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50],
}

VERSION_INFO = {7: 0x07C94, 8: 0x085BC, 9: 0x09A99, 10: 0x0A4D3}

MAX_VERSION = 10


# ---------------------------------------------------------------- 伽罗华域
_EXP = [0] * 512
_LOG = [0] * 256


def _init_gf():
    x = 1
    for i in range(255):
        _EXP[i] = x
        _LOG[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D          # x^8 + x^4 + x^3 + x^2 + 1
    for i in range(255, 512):
        _EXP[i] = _EXP[i - 255]


_init_gf()


def _gf_mul(a, b):
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def _rs_generator(degree):
    poly = [1]
    for i in range(degree):
        # 乘 (x - a^i)
        next_poly = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            next_poly[j] ^= coef
            next_poly[j + 1] ^= _gf_mul(coef, _EXP[i])
        poly = next_poly
    return poly


def _rs_ecc(data, degree):
    gen = _rs_generator(degree)
    remainder = [0] * degree
    for byte in data:
        factor = byte ^ remainder[0]
        remainder = remainder[1:] + [0]
        for i in range(degree):
            remainder[i] ^= _gf_mul(gen[i + 1], factor)
    return remainder


# ---------------------------------------------------------------- 编码
def _bits_to_bytes(bits):
    out = bytearray()
    for i in range(0, len(bits), 8):
        chunk = bits[i:i + 8]
        value = 0
        for bit in chunk:
            value = (value << 1) | bit
        value <<= (8 - len(chunk))
        out.append(value)
    return bytes(out)


def _byte_stream(text, version):
    data = str(text).encode("utf-8")
    bits = [0, 1, 0, 0]                       # 0100 = byte 模式
    count_bits = 8 if version <= 9 else 16
    for i in range(count_bits - 1, -1, -1):
        bits.append((len(data) >> i) & 1)
    for byte in data:
        for i in range(7, -1, -1):
            bits.append((byte >> i) & 1)
    return bits


def _capacity_bytes(version, ec):
    ec_len, groups = RS_BLOCKS[version][ec]
    data_cw = sum(count * size for count, size in groups)
    count_bits = 8 if version <= 9 else 16
    return (data_cw * 8 - 4 - count_bits) // 8


def pick_version(text, ec="M"):
    """最小的能装下的版本（1–10）。装不下就报错，别默默截断。"""
    length = len(str(text).encode("utf-8"))
    for version in range(1, MAX_VERSION + 1):
        if length <= _capacity_bytes(version, ec):
            return version
    raise ValueError("内容太长：版本只做到 %d，%d 字节装不下" % (MAX_VERSION, length))


def _codewords(text, version, ec):
    ec_len, groups = RS_BLOCKS[version][ec]
    total_data = sum(count * size for count, size in groups)
    bits = _byte_stream(text, version)
    bits += [0] * min(4, total_data * 8 - len(bits))       # 终止符
    while len(bits) % 8:
        bits.append(0)
    payload = bytearray(_bits_to_bytes(bits))
    pad = (0xEC, 0x11)
    index = 0
    while len(payload) < total_data:
        payload.append(pad[index % 2])
        index += 1

    blocks, offset = [], 0
    for count, size in groups:
        for _ in range(count):
            chunk = list(payload[offset:offset + size])
            offset += size
            blocks.append((chunk, _rs_ecc(chunk, ec_len)))

    # 交错：先按列取每块的数据码字，再取纠错码字
    result = []
    max_data = max(len(b[0]) for b in blocks)
    for i in range(max_data):
        for data, _ in blocks:
            if i < len(data):
                result.append(data[i])
    for i in range(ec_len):
        for _, ecc in blocks:
            result.append(ecc[i])
    return result


# ---------------------------------------------------------------- 矩阵
class _Grid:
    def __init__(self, version):
        self.version = version
        self.size = version * 4 + 17
        self.modules = [[False] * self.size for _ in range(self.size)]
        self.fixed = [[False] * self.size for _ in range(self.size)]   # True = 功能图形，不参与掩码

    def set(self, x, y, dark, fixed=True):
        self.modules[y][x] = bool(dark)
        if fixed:
            self.fixed[y][x] = True


def _draw_function_patterns(grid):
    size = grid.size
    # 三个定位图形 + 分隔线
    for ox, oy in ((0, 0), (size - 7, 0), (0, size - 7)):
        for dy in range(-1, 8):
            for dx in range(-1, 8):
                x, y = ox + dx, oy + dy
                if not (0 <= x < size and 0 <= y < size):
                    continue
                dark = (0 <= dx <= 6 and 0 <= dy <= 6 and
                        (dx in (0, 6) or dy in (0, 6) or (2 <= dx <= 4 and 2 <= dy <= 4)))
                grid.set(x, y, dark)
    # 时序图形
    for i in range(8, size - 8):
        grid.set(i, 6, i % 2 == 0)
        grid.set(6, i, i % 2 == 0)
    # 校正图形
    for cx in ALIGNMENT[grid.version]:
        for cy in ALIGNMENT[grid.version]:
            if (cx, cy) in ((6, 6), (6, size - 7), (size - 7, 6)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    dark = max(abs(dx), abs(dy)) != 1
                    grid.set(cx + dx, cy + dy, dark)
    # 预留格式信息区 + 版本信息区
    for i in range(9):
        if i != 6:
            grid.set(i, 8, False)
            grid.set(8, i, False)
    for i in range(8):
        grid.set(size - 1 - i, 8, False)
        grid.set(8, size - 1 - i, False)
    grid.set(8, size - 8, True)                       # 固定的暗模块
    if grid.version >= 7:
        for i in range(6):
            for j in range(3):
                grid.set(size - 11 + j, i, False)
                grid.set(i, size - 11 + j, False)


def _place_data(grid, codewords):
    size = grid.size
    bits = []
    for byte in codewords:
        for i in range(7, -1, -1):
            bits.append((byte >> i) & 1)
    index = 0
    right = size - 1
    while right > 0:
        if right == 6:
            right -= 1
        for vert in range(size):
            for j in range(2):
                x = right - j
                upward = ((right + 1) & 2) == 0
                y = size - 1 - vert if upward else vert
                if grid.fixed[y][x]:
                    continue
                bit = bits[index] if index < len(bits) else 0
                grid.modules[y][x] = bool(bit)
                index += 1
        right -= 2


def _mask_bit(mask, x, y):
    return (
        (x + y) % 2 == 0,
        y % 2 == 0,
        x % 3 == 0,
        (x + y) % 3 == 0,
        (y // 2 + x // 3) % 2 == 0,
        (x * y) % 2 + (x * y) % 3 == 0,
        ((x * y) % 2 + (x * y) % 3) % 2 == 0,
        ((x + y) % 2 + (x * y) % 3) % 2 == 0,
    )[mask]


def _apply_mask(grid, mask):
    for y in range(grid.size):
        for x in range(grid.size):
            if grid.fixed[y][x]:
                continue
            if _mask_bit(mask, x, y):
                grid.modules[y][x] = not grid.modules[y][x]


def _format_bits(ec, mask):
    value = {"L": 1, "M": 0, "Q": 3, "H": 2}[ec]
    data = (value << 3) | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def _draw_format(grid, ec, mask):
    """15 位格式信息写两份（左上 + 右上/左下），外加固定的暗模块。

    位序按规范：bit0 在 (8,0) 那一列往下数，bit14 落在 (0,8)。
    """
    bits = _format_bits(ec, mask)
    size = grid.size

    def bit(i):
        return (bits >> i) & 1

    for i in range(6):                 # (8,0)…(8,5)
        grid.set(8, i, bit(i))
    grid.set(8, 7, bit(6))
    grid.set(8, 8, bit(7))
    grid.set(7, 8, bit(8))
    for i in range(9, 15):             # (5,8)…(0,8)
        grid.set(14 - i, 8, bit(i))

    for i in range(8):                 # 右侧一列：x=size-1…size-8, y=8
        grid.set(size - 1 - i, 8, bit(i))
    for i in range(8, 15):             # 下方一行：x=8, y=size-7…size-1
        grid.set(8, size - 15 + i, bit(i))

    grid.set(8, size - 8, True)        # 固定暗模块


def _draw_version(grid):
    if grid.version < 7:
        return
    bits = VERSION_INFO[grid.version]
    size = grid.size
    for i in range(18):
        bit = (bits >> i) & 1
        x = size - 11 + i % 3
        y = i // 3
        grid.set(x, y, bit)
        grid.set(y, x, bit)


def _penalty(grid):
    size = grid.size
    m = grid.modules
    score = 0
    # N1 连续同色 5+
    for line in list(m) + [list(col) for col in zip(*m)]:
        run = 1
        for i in range(1, size):
            if line[i] == line[i - 1]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
    # N2 2x2 同色
    for y in range(size - 1):
        for x in range(size - 1):
            if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                score += 3
    # N3 1:1:3:1:1 且一侧 4 空白
    pattern = [True, False, True, True, True, False, True]
    for line in list(m) + [list(col) for col in zip(*m)]:
        for i in range(size - 6):
            if list(line[i:i + 7]) == pattern:
                before = line[max(0, i - 4):i]
                after = line[i + 7:i + 11]
                if (len(before) == 4 and not any(before)) or (len(after) == 4 and not any(after)):
                    score += 40
    # N4 黑白比例
    dark = sum(row.count(True) for row in m)
    ratio = dark * 100 // (size * size)
    score += 10 * (abs(ratio - 50) // 5)
    return score


def matrix(text, ec="M", quiet=4):
    """生成二维码矩阵（含 4 格静区），返回 [[bool, ...], ...]。"""
    version = pick_version(text, ec)
    codewords = _codewords(text, version, ec)

    best, best_score = None, None
    for candidate_mask in range(8):
        grid = _Grid(version)
        _draw_function_patterns(grid)
        _place_data(grid, codewords)
        _apply_mask(grid, candidate_mask)
        _draw_format(grid, ec, candidate_mask)
        _draw_version(grid)
        score = _penalty(grid)
        if best_score is None or score < best_score:
            best, best_score = grid, score
    size = best.size + quiet * 2
    out = [[False] * size for _ in range(size)]
    for y in range(best.size):
        for x in range(best.size):
            out[y + quiet][x + quiet] = best.modules[y][x]
    return out


# ---------------------------------------------------------------- 输出
def svg(text, ec="M", scale=6, border=0, dark="#0b0b0e", light="#ffffff"):
    """SVG 字符串：一个 path 画完所有黑格，体积小、缩放不糊。"""
    grid = matrix(text, ec)
    size = len(grid)
    span = size + border * 2
    parts = []
    for y, row in enumerate(grid):
        x = 0
        while x < len(row):
            if not row[x]:
                x += 1
                continue
            start = x
            while x < len(row) and row[x]:
                x += 1
            parts.append("M%d %dh%dv1h-%dz" % (start + border, y + border, x - start, x - start))
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
        'shape-rendering="crispEdges" role="img" aria-label="二维码">'
        '<rect width="%d" height="%d" fill="%s"/>'
        '<path fill="%s" d="%s"/></svg>'
    ) % (span * scale, span * scale, span, span, span, span, light, dark, "".join(parts))


def png(text, ec="M", scale=8, border=0):
    """PNG 字节（1 位灰度），手写 IHDR/IDAT/IEND，不走第三方。"""
    grid = matrix(text, ec)
    size = len(grid)
    span = size + border * 2
    width = height = span * scale
    rows = []
    for y in range(height):
        gy = y // scale - border
        row = bytearray([0])                      # filter type 0
        for x in range(width):
            gx = x // scale - border
            dark = 0 <= gy < size and 0 <= gx < size and grid[gy][gx]
            row.append(0 if dark else 255)
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag, payload):
        body = tag + payload
        return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)   # 8bit 灰度
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def ascii_art(text, ec="M"):
    """终端里直接显示（服务端启动时打印，评委扫屏幕也认）。"""
    grid = matrix(text, ec)
    lines = []
    for row in grid:
        lines.append("".join("██" if cell else "  " for cell in row))
    return "\n".join(lines)
