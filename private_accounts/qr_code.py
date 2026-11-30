"""주소를 화면의 QR 무늬로 그린다. 표준 라이브러리만 쓴다.

다른 기기의 카메라로 Mac 화면을 읽어 긴 주소를 옮길 때 쓴다. 바이트 방식, 오류 정정 L, 1~9판(최대 230바이트)만 다룬다.
"""

# 판: (블록당 오류 정정 부호어 수, 블록별 자료 부호어 수, 정렬 무늬 중심)
SPEC = {
    1: (7, (19,), ()), 2: (10, (34,), (6, 18)), 3: (15, (55,), (6, 22)), 4: (20, (80,), (6, 26)),
    5: (26, (108,), (6, 30)), 6: (18, (68, 68), (6, 34)), 7: (20, (78, 78), (6, 22, 38)),
    8: (24, (97, 97), (6, 24, 42)), 9: (30, (116, 116), (6, 26, 46)),
}
LIMIT = sum(SPEC[9][1]) - 2

EXP = [1] * 255
for _i in range(1, 255):
    EXP[_i] = EXP[_i - 1] << 1 ^ (0x11D if EXP[_i - 1] & 0x80 else 0)
LOG = {value: power for power, value in enumerate(EXP)}

MASKS = (
    lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0, lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0, lambda r, c: r * c % 2 + r * c % 3 == 0,
    lambda r, c: (r * c % 2 + r * c % 3) % 2 == 0, lambda r, c: ((r + c) % 2 + r * c % 3) % 2 == 0,
)


def _times(a, b):
    return 0 if a == 0 or b == 0 else EXP[(LOG[a] + LOG[b]) % 255]


def _check_words(block, count):
    generator = [1]
    for power in range(count):
        generator = [(_times(generator[i], EXP[power]) if i < len(generator) else 0) ^ (generator[i - 1] if i else 0)
                     for i in range(len(generator) + 1)]
    generator = generator[::-1][1:]  # 최고차 계수 1을 뺀 나머지, 높은 차수부터
    rest = [0] * count
    for word in block:
        factor = word ^ rest[0]
        rest = [rest[i + 1] ^ _times(generator[i], factor) if i + 1 < count else _times(generator[i], factor)
                for i in range(count)]
    return rest


def _codewords(data, version):
    check, sizes, _ = SPEC[version]
    capacity = sum(sizes)
    bits = "0100" + format(len(data), "08b") + "".join(format(byte, "08b") for byte in data)
    bits += "0" * min(4, capacity * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    words = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    words += [(0xEC, 0x11)[i % 2] for i in range(capacity - len(words))]
    blocks, start = [], 0
    for size in sizes:
        blocks.append(words[start:start + size])
        start += size
    checks = [_check_words(block, check) for block in blocks]
    mixed = [block[i] for i in range(max(sizes)) for block in blocks if i < len(block)]
    return mixed + [words_[i] for i in range(check) for words_ in checks]


def _frame(version):
    size = 17 + 4 * version
    dark = [[False] * size for _ in range(size)]
    fixed = [[False] * size for _ in range(size)]

    def put(row, col, value):
        if 0 <= row < size and 0 <= col < size:
            dark[row][col], fixed[row][col] = value, True

    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):
        for r in range(-1, 8):
            for c in range(-1, 8):
                ring = max(abs(r - 3), abs(c - 3))
                put(top + r, left + c, ring != 2 and ring != 4)
    centres = SPEC[version][2]
    for r in centres:
        for c in centres:
            if (r, c) in ((6, 6), (6, centres[-1]), (centres[-1], 6)):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    put(r + dr, c + dc, max(abs(dr), abs(dc)) != 1)
    for i in range(8, size - 8):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for i in range(9):  # 형식 정보 자리. 값은 가림 무늬를 고른 뒤에 채운다.
        put(8, i, dark[8][i])
        put(i, 8, dark[i][8])
    for i in range(8):
        put(8, size - 1 - i, False)
        put(size - 1 - i, 8, False)
    put(size - 8, 8, True)
    if version >= 7:
        rest = version
        for _ in range(12):
            rest = rest << 1 ^ (rest >> 11) * 0x1F25
        info = version << 12 | rest
        for i in range(18):
            bit = bool(info >> i & 1)
            put(i // 3, size - 11 + i % 3, bit)
            put(size - 11 + i % 3, i // 3, bit)
    return dark, fixed


def _format(dark, mask):
    size = len(dark)
    value = 0b01 << 3 | mask  # 오류 정정 L
    rest = value
    for _ in range(10):
        rest = rest << 1 ^ (rest >> 9) * 0x537
    info = (value << 10 | rest) ^ 0x5412
    bit = lambda i: bool(info >> i & 1)
    for i in range(6):
        dark[i][8] = bit(i)
    dark[7][8], dark[8][8], dark[8][7] = bit(6), bit(7), bit(8)
    for i in range(9, 15):
        dark[8][14 - i] = bit(i)
    for i in range(8):
        dark[8][size - 1 - i] = bit(i)
    for i in range(8, 15):
        dark[size - 15 + i][8] = bit(i)


def _penalty(dark):
    size = len(dark)
    score = 0
    lines = dark + [list(col) for col in zip(*dark)]
    for line in lines:
        run = 1
        for i in range(1, size + 1):
            if i < size and line[i] == line[i - 1]:
                run += 1
            else:
                score += run - 2 if run >= 5 else 0
                run = 1
        text = "".join("1" if cell else "0" for cell in line)
        for pattern in ("10111010000", "00001011101"):
            start = text.find(pattern)
            while start != -1:
                score += 40
                start = text.find(pattern, start + 1)
    for r in range(size - 1):
        for c in range(size - 1):
            if dark[r][c] == dark[r][c + 1] == dark[r + 1][c] == dark[r + 1][c + 1]:
                score += 3
    total = size * size
    count = sum(map(sum, dark))
    return score + (abs(count * 20 - total * 10) + total - 1) // total * 10 - 10


def matrix(text):
    """글자를 QR 무늬로 바꾼다. True가 어두운 칸이다. 230바이트를 넘으면 ValueError."""
    data = text.encode("utf-8")
    version = next((v for v in SPEC if len(data) <= sum(SPEC[v][1]) - 2), None)
    if version is None:
        raise ValueError(f"QR로 그리기에는 주소가 깁니다 ({len(data)}바이트, 한도 {LIMIT}바이트).")
    base, fixed = _frame(version)
    size = len(base)
    stream = "".join(format(word, "08b") for word in _codewords(data, version))
    index, upward, col = 0, True, size - 1
    while col > 0:
        if col == 6:
            col -= 1
        for row in (range(size - 1, -1, -1) if upward else range(size)):
            for c in (col, col - 1):
                if not fixed[row][c]:
                    base[row][c] = index < len(stream) and stream[index] == "1"
                    index += 1
        upward = not upward
        col -= 2
    best = None
    for mask, rule in enumerate(MASKS):
        trial = [[cell != (not fixed[r][c] and rule(r, c)) for c, cell in enumerate(row)] for r, row in enumerate(base)]
        _format(trial, mask)
        score = _penalty(trial)
        if best is None or score < best[0]:
            best = (score, trial)
    return best[1]


def terminal(rows, quiet=4):
    """터미널에 그릴 글자. 한 줄이 무늬 두 줄이다. 어두운 배경에서도 읽히게 흰 바탕과 검은 칸을 지정한다."""
    size = len(rows) + 2 * quiet
    cell = lambda r, c: quiet <= r < size - quiet and quiet <= c < size - quiet and rows[r - quiet][c - quiet]
    glyph = {(False, False): " ", (True, False): "▀", (False, True): "▄", (True, True): "█"}
    return "\n".join("\033[48;5;231m\033[38;5;16m" + "".join(glyph[cell(r, c), cell(r + 1, c)] for c in range(size))
                     + "\033[0m" for r in range(0, size, 2))
