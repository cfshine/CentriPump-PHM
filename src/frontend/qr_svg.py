"""零依赖纯 Python ISO/IEC 18004 二维码 SVG 生成器（Byte 模式 / ECC Level L / Version 1–6）。"""

from __future__ import annotations

import html

# Version 1..6 (ECC Level L): (total_codewords, data_codewords, ec_per_block, align_positions)
_VERSION_SPEC: dict[int, tuple[int, int, int, tuple[int, ...]]] = {
    1: (26, 19, 7, ()),
    2: (44, 34, 10, (6, 18)),
    3: (70, 55, 15, (6, 22)),
    4: (100, 80, 20, (6, 26)),
    5: (134, 108, 26, (6, 30)),
    6: (172, 136, 18, (6, 34)),  # 2 blocks of (68 data + 18 ec)
}


def _build_gf_tables() -> tuple[list[int], list[int]]:
    exp = [0] * 512
    log = [0] * 256
    x = 1
    for i in range(255):
        exp[i] = x
        log[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log


_GF_EXP, _GF_LOG = _build_gf_tables()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        factor = [1, _GF_EXP[i]]
        nxt = [0] * (len(poly) + 1)
        for p_idx, p_val in enumerate(poly):
            for f_idx, f_val in enumerate(factor):
                nxt[p_idx + f_idx] ^= _gf_mul(p_val, f_val)
        poly = nxt
    return poly


def _rs_encode(data: list[int], ec_count: int) -> list[int]:
    gen = _rs_generator(ec_count)
    buf = list(data) + [0] * ec_count
    for i in range(len(data)):
        coef = buf[i]
        if coef != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], coef)
    return buf[len(data) :]


def _choose_version(byte_len: int) -> int:
    # Byte mode: 4 bits mode + 8 bits count + 8*byte_len + 4 bits terminator
    for ver in range(1, 7):
        _, data_cw, _, _ = _VERSION_SPEC[ver]
        capacity_bytes = data_cw - 2  # 4+8+4 bits = 2 bytes overhead (ver 1..9)
        if byte_len <= capacity_bytes:
            return ver
    raise ValueError(f"二维码负载过长（{byte_len} 字节，最大支持 134 字节）")


def _encode_codewords(payload: bytes, ver: int) -> list[int]:
    _, data_cw, ec_per_block, _ = _VERSION_SPEC[ver]
    bits: list[int] = []

    def push_bits(val: int, count: int) -> None:
        for shift in range(count - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push_bits(0b0100, 4)  # Byte mode
    push_bits(len(payload), 8)
    for b in payload:
        push_bits(b, 8)

    max_bits = data_cw * 8
    term = min(4, max_bits - len(bits))
    push_bits(0, term)
    while len(bits) % 8 != 0:
        bits.append(0)

    data_bytes = [
        sum(bits[i + j] << (7 - j) for j in range(8))
        for i in range(0, len(bits), 8)
    ]
    pad_cycle = (0xEC, 0x11)
    pad_idx = 0
    while len(data_bytes) < data_cw:
        data_bytes.append(pad_cycle[pad_idx % 2])
        pad_idx += 1

    if ver == 6:
        blocks = [data_bytes[:68], data_bytes[68:]]
    else:
        blocks = [data_bytes]

    ec_blocks = [_rs_encode(blk, ec_per_block) for blk in blocks]
    out: list[int] = []
    max_data = max(len(b) for b in blocks)
    for i in range(max_data):
        for blk in blocks:
            if i < len(blk):
                out.append(blk[i])
    for i in range(ec_per_block):
        for ec in ec_blocks:
            out.append(ec[i])
    return out


def _format_bits(mask_id: int) -> int:
    # ECC Level L = 0b01 -> data = (0b01 << 3) | mask_id
    data = (0b01 << 3) | mask_id
    rem = data << 10
    gen = 0b10100110111  # 0x537
    for bit in range(14, 9, -1):
        if (rem >> bit) & 1:
            rem ^= gen << (bit - 10)
    return ((data << 10) | rem) ^ 0b101010000010010  # 0x5412


def _build_matrix(ver: int, codewords: list[int]) -> list[list[int]]:
    size = ver * 4 + 17
    grid = [[-1] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    def set_mod(r: int, c: int, val: int, *, lock: bool = True) -> None:
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = val
            if lock:
                reserved[r][c] = True

    def place_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if dr in (-1, 7) or dc in (-1, 7):
                    set_mod(r, c, 0)
                elif dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4):
                    set_mod(r, c, 1)
                else:
                    set_mod(r, c, 0)

    def place_alignment(cr: int, cc: int) -> None:
        for dr in range(-2, 3):
            for dc in range(-2, 3):
                r, c = cr + dr, cc + dc
                val = 1 if (abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)) else 0
                set_mod(r, c, val)

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    for i in range(8, size - 8):
        bit = 1 if i % 2 == 0 else 0
        if not reserved[6][i]:
            set_mod(6, i, bit)
        if not reserved[i][6]:
            set_mod(i, 6, bit)

    _, _, _, align_pos = _VERSION_SPEC[ver]
    for r in align_pos:
        for c in align_pos:
            if not reserved[r][c]:
                place_alignment(r, c)

    set_mod(4 * ver + 9, 8, 1)

    # Reserve format info slots
    for i in range(9):
        if i != 6:
            reserved[8][i] = True
            reserved[i][8] = True
    for i in range(8):
        reserved[8][size - 1 - i] = True
        reserved[size - 1 - i][8] = True

    # Place data bits
    all_bits = [(cw >> shift) & 1 for cw in codewords for shift in range(7, -1, -1)]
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
                if not reserved[row][c]:
                    val = all_bits[bit_idx] if bit_idx < len(all_bits) else 0
                    grid[row][c] = val
                    bit_idx += 1
        col -= 2
        upward = not upward

    # Try all 8 masks and pick lowest penalty
    best_mask = 0
    best_score = 10**9
    best_grid: list[list[int]] = grid
    mask_fns = (
        lambda r, c: (r + c) % 2 == 0,
        lambda r, c: r % 2 == 0,
        lambda r, c: c % 3 == 0,
        lambda r, c: (r + c) % 3 == 0,
        lambda r, c: ((r // 2) + (c // 3)) % 2 == 0,
        lambda r, c: ((r * c) % 2 + (r * c) % 3) == 0,
        lambda r, c: (((r * c) % 2 + (r * c) % 3) % 2) == 0,
        lambda r, c: (((r + c) % 2 + (r * c) % 3) % 2) == 0,
    )

    for mid, mfn in enumerate(mask_fns):
        cand = [row[:] for row in grid]
        for r in range(size):
            for c in range(size):
                if not reserved[r][c] and mfn(r, c):
                    cand[r][c] ^= 1
        fmt = _format_bits(mid)
        _apply_format(cand, fmt)
        score = _penalty(cand)
        if score < best_score:
            best_score = score
            best_mask = mid
            best_grid = cand
    _ = best_mask
    return best_grid


def _apply_format(mat: list[list[int]], fmt: int) -> None:
    size = len(mat)
    bits = [(fmt >> i) & 1 for i in range(15)]  # bit 0..14 (LSB first)
    coords_a = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    coords_b = [
        (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
        (size - 5, 8), (size - 6, 8), (size - 7, 8),
        (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
        (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
    ]
    for idx, (r, c) in enumerate(coords_a):
        mat[r][c] = bits[14 - idx]
    for idx, (r, c) in enumerate(coords_b):
        mat[r][c] = bits[14 - idx]


def _penalty(mat: list[list[int]]) -> int:
    size = len(mat)
    score = 0
    for r in range(size):
        run_len = 1
        for c in range(1, size):
            if mat[r][c] == mat[r][c - 1]:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)
    for c in range(size):
        run_len = 1
        for r in range(1, size):
            if mat[r][c] == mat[r - 1][c]:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)
    for r in range(size - 1):
        for c in range(size - 1):
            v = mat[r][c]
            if v == mat[r][c + 1] == mat[r + 1][c] == mat[r + 1][c + 1]:
                score += 3
    dark = sum(cell for row in mat for cell in row)
    pct = (dark * 100) // (size * size)
    score += (abs(pct - 50) // 5) * 10
    return score


def render_qr_svg(text: str, *, border: int = 4, label: str = "QR Code") -> str:
    """将 UTF-8 字符串编码为内联矢量 SVG 二维码（固定白底黑码静区确保暗色模式下可扫）。"""
    payload = text.encode("utf-8")
    ver = _choose_version(len(payload))
    codewords = _encode_codewords(payload, ver)
    mat = _build_matrix(ver, codewords)
    n = len(mat)
    total = n + border * 2
    path_cmds = []
    for r in range(n):
        for c in range(n):
            if mat[r][c] == 1:
                path_cmds.append(f"M{c + border},{r + border}h1v1h-1z")
    escaped_label = html.escape(label, quote=True)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'role="img" aria-label="{escaped_label}" shape-rendering="crispEdges">'
        f'<rect width="{total}" height="{total}" fill="#ffffff"/>'
        f'<path fill="#111315" d="{"".join(path_cmds)}"/>'
        f"</svg>"
    )


__all__ = ["render_qr_svg"]
