"""Minimal ISO/IEC 18004 QR Code (EC Level M, byte mode, versions 1-12) SVG renderer."""

from __future__ import annotations

__all__ = ["qr_matrix", "render_qr_svg"]

_QR_MIN_SIZE = 192
_QUIET_ZONE = 4

# version: (total_cw, ec_cw_per_block, g1_blocks, g1_data, g2_blocks, g2_data)
# Error Correction Level M (15% recovery), Versions 1..12 (up to 287 bytes).
_VERSION_TABLE: dict[int, tuple[int, int, int, int, int, int]] = {
    1: (26, 10, 1, 16, 0, 0),
    2: (44, 16, 1, 28, 0, 0),
    3: (70, 26, 1, 44, 0, 0),
    4: (100, 18, 2, 32, 0, 0),
    5: (134, 24, 2, 43, 0, 0),
    6: (172, 16, 4, 27, 0, 0),
    7: (196, 18, 4, 31, 0, 0),
    8: (242, 22, 2, 38, 2, 39),
    9: (292, 22, 3, 36, 2, 37),
    10: (346, 26, 4, 43, 1, 44),
    11: (404, 30, 1, 50, 4, 51),
    12: (466, 22, 6, 36, 2, 37),
}

_ALIGNMENT_CENTERS: dict[int, tuple[int, ...]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
    11: (6, 30, 54),
    12: (6, 32, 58),
}

# Precomputed GF(256) log/exp tables with primitive polynomial 0x11d.
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        next_poly = [0] * (len(poly) + 1)
        factor = _GF_EXP[i]
        for j, coef in enumerate(poly):
            next_poly[j] ^= coef
            next_poly[j + 1] ^= _gf_mul(coef, factor)
        poly = next_poly
    return poly


def _rs_remainder(data: list[int], ec_len: int) -> list[int]:
    gen = _rs_generator(ec_len)
    rem = list(data) + [0] * ec_len
    for i in range(len(data)):
        coef = rem[i]
        if coef != 0:
            for j in range(1, len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], coef)
    return rem[len(data) :]


def _select_version(byte_len: int) -> int:
    for version in range(1, 13):
        _, _, g1_b, g1_d, g2_b, g2_d = _VERSION_TABLE[version]
        capacity_bytes = g1_b * g1_d + g2_b * g2_d
        count_bits = 8 if version <= 9 else 16
        needed_bits = 4 + count_bits + byte_len * 8
        if needed_bits <= capacity_bytes * 8:
            return version
    raise ValueError(f"QR payload too long ({byte_len} bytes); maximum supported is 287 bytes.")


def _encode_data_codewords(payload: bytes, version: int) -> list[int]:
    _, _, g1_b, g1_d, g2_b, g2_d = _VERSION_TABLE[version]
    total_data = g1_b * g1_d + g2_b * g2_d
    bits: list[int] = []

    def _append_bits(value: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((value >> shift) & 1)

    _append_bits(0b0100, 4)  # Byte mode indicator
    _append_bits(len(payload), 8 if version <= 9 else 16)
    for byte in payload:
        _append_bits(byte, 8)

    max_bits = total_data * 8
    terminator = min(4, max_bits - len(bits))
    _append_bits(0, terminator)
    while len(bits) % 8 != 0:
        bits.append(0)

    codewords = [
        sum(bits[i + bit] << (7 - bit) for bit in range(8)) for i in range(0, len(bits), 8)
    ]
    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(codewords) < total_data:
        codewords.append(pad_bytes[pad_idx])
        pad_idx ^= 1
    return codewords


def _interleave_blocks(data_cw: list[int], version: int) -> list[int]:
    _, ec_len, g1_b, g1_d, g2_b, g2_d = _VERSION_TABLE[version]
    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    pos = 0
    for count, size in ((g1_b, g1_d), (g2_b, g2_d)):
        for _ in range(count):
            block = data_cw[pos : pos + size]
            pos += size
            data_blocks.append(block)
            ec_blocks.append(_rs_remainder(block, ec_len))

    result: list[int] = []
    max_data = max(len(b) for b in data_blocks)
    for i in range(max_data):
        for b in data_blocks:
            if i < len(b):
                result.append(b[i])
    for i in range(ec_len):
        for b in ec_blocks:
            result.append(b[i])
    return result


def _place_finder(grid: list[list[int]], func: list[list[bool]], r0: int, c0: int) -> None:
    size = len(grid)
    for dr in range(-1, 8):
        for dc in range(-1, 8):
            r, c = r0 + dr, c0 + dc
            if 0 <= r < size and 0 <= c < size:
                func[r][c] = True
                if 0 <= dr <= 6 and 0 <= dc <= 6:
                    dark = dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                    grid[r][c] = 1 if dark else 0
                else:
                    grid[r][c] = 0


def _place_alignment(grid: list[list[int]], func: list[list[bool]], cr: int, cc: int) -> None:
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            r, c = cr + dr, cc + dc
            func[r][c] = True
            dark = max(abs(dr), abs(dc)) in (0, 2)
            grid[r][c] = 1 if dark else 0


def _format_bits(mask: int) -> int:
    # EC Level M = 0b00
    data = (0b00 << 3) | mask
    rem = data << 10
    for shift in range(4, -1, -1):
        if rem & (1 << (shift + 10)):
            rem ^= 0x537 << shift
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(version: int) -> int:
    rem = version << 12
    for shift in range(5, -1, -1):
        if rem & (1 << (shift + 12)):
            rem ^= 0x1F25 << shift
    return (version << 12) | rem


def _write_format_and_version(grid: list[list[int]], version: int, mask: int) -> None:
    size = len(grid)
    fmt = _format_bits(mask)
    # ISO/IEC 18004: MSB (bit 14) at (8, 0) & (size-1, 8), LSB (bit 0) at (0, 8) & (8, size-1).
    for i in range(6):
        bit = (fmt >> (14 - i)) & 1
        grid[8][i] = bit
        grid[size - 1 - i][8] = bit
    grid[8][7] = (fmt >> 8) & 1
    grid[size - 7][8] = (fmt >> 8) & 1
    grid[8][8] = (fmt >> 7) & 1
    grid[8][size - 8] = (fmt >> 7) & 1
    grid[7][8] = (fmt >> 6) & 1
    grid[8][size - 7] = (fmt >> 6) & 1
    for i in range(9, 15):
        bit = (fmt >> (14 - i)) & 1
        grid[14 - i][8] = bit
        grid[8][size - 15 + i] = bit
    grid[size - 8][8] = 1  # dark module

    if version >= 7:
        ver = _version_bits(version)
        for i in range(18):
            bit = (ver >> i) & 1
            r = i // 3
            c = size - 11 + (i % 3)
            grid[r][c] = bit
            grid[c][r] = bit


def _mask_bit(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask == 5:
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2 + (r * c) % 3) % 2) == 0
    return (((r + c) % 2 + (r * c) % 3) % 2) == 0


def _penalty(grid: list[list[int]]) -> int:
    size = len(grid)
    score = 0
    # Rule 1: runs of 5+ same-color modules in rows and columns.
    for r in range(size):
        run_r = 1
        run_c = 1
        for i in range(1, size):
            if grid[r][i] == grid[r][i - 1]:
                run_r += 1
            else:
                if run_r >= 5:
                    score += run_r - 2
                run_r = 1
            if grid[i][r] == grid[i - 1][r]:
                run_c += 1
            else:
                if run_c >= 5:
                    score += run_c - 2
                run_c = 1
        if run_r >= 5:
            score += run_r - 2
        if run_c >= 5:
            score += run_c - 2
    # Rule 2: 2x2 blocks of same color.
    for r in range(size - 1):
        for c in range(size - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3
    # Rule 4: dark module balance.
    dark = sum(sum(row) for row in grid)
    total = size * size
    k = abs(dark * 20 - total * 10) // total
    score += k * 10
    return score


def qr_matrix(text: str) -> list[list[bool]]:
    """Return the QR code module matrix (including 4-module quiet zone) for ``text``."""
    payload = text.encode("utf-8")
    version = _select_version(len(payload))
    size = version * 4 + 17
    grid = [[0] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    _place_finder(grid, func, 0, 0)
    _place_finder(grid, func, 0, size - 7)
    _place_finder(grid, func, size - 7, 0)

    centers = _ALIGNMENT_CENTERS[version]
    for cr in centers:
        for cc in centers:
            if not func[cr][cc]:
                _place_alignment(grid, func, cr, cc)

    for i in range(8, size - 8):
        if not func[6][i]:
            func[6][i] = True
            grid[6][i] = 1 if i % 2 == 0 else 0
        if not func[i][6]:
            func[i][6] = True
            grid[i][6] = 1 if i % 2 == 0 else 0

    # Reserve format & version areas.
    for i in range(9):
        func[8][i] = True
        func[i][8] = True
    for i in range(size - 8, size):
        func[8][i] = True
        func[i][8] = True
    func[size - 8][8] = True
    if version >= 7:
        for r in range(6):
            for c in range(size - 11, size - 8):
                func[r][c] = True
                func[c][r] = True

    data_cw = _encode_data_codewords(payload, version)
    final_cw = _interleave_blocks(data_cw, version)
    bit_stream = [(cw >> shift) & 1 for cw in final_cw for shift in range(7, -1, -1)]

    # Place data bits in upward/downward two-column zigzag.
    bit_idx = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for dc in (0, -1):
                c = col + dc
                if not func[row][c]:
                    grid[row][c] = bit_stream[bit_idx] if bit_idx < len(bit_stream) else 0
                    bit_idx += 1
        col -= 2
        upward = not upward

    best_grid: list[list[int]] | None = None
    best_score = 1 << 30
    for mask in range(8):
        cand = [row[:] for row in grid]
        for r in range(size):
            for c in range(size):
                if not func[r][c] and _mask_bit(mask, r, c):
                    cand[r][c] ^= 1
        _write_format_and_version(cand, version, mask)
        score = _penalty(cand)
        if score < best_score:
            best_score = score
            best_grid = cand

    padded_size = size + 2 * _QUIET_ZONE
    out = [[False] * padded_size for _ in range(padded_size)]
    if best_grid is not None:
        for r in range(size):
            for c in range(size):
                out[r + _QUIET_ZONE][c + _QUIET_ZONE] = bool(best_grid[r][c])
    return out


def render_qr_svg(text: str) -> str:
    """Render ``text`` as an inline SVG QR code with a minimum size of 192x192."""
    bitmap = qr_matrix(text)
    size = len(bitmap)
    dim = max(_QR_MIN_SIZE, size * 4)
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
        f'width="{dim}" height="{dim}" shape-rendering="crispEdges">'
        '<rect width="100%" height="100%" fill="#ffffff"/>'
        '<path fill="#000000" d="'
    ]
    for y, row in enumerate(bitmap):
        x = 0
        width = len(row)
        while x < width:
            if not row[x]:
                x += 1
                continue
            run = 1
            while x + run < width and row[x + run]:
                run += 1
            parts.append(f"M{x} {y}h{run}v1h-{run}z")
            x += run
    parts.append('"/></svg>')
    return "".join(parts)
