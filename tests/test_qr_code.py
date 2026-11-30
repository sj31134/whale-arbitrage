import hashlib

import pytest

from private_accounts import qr_code


def cells(rows):
    return "".join("1" if cell else "0" for row in rows for cell in row)


def test_fixed_address_gives_the_pattern_checked_against_outside_decoders():
    # 이 무늬는 개발할 때 qrcode 패키지의 출력과 칸 단위로 같았고 zxing-cpp로 읽어 원문이 나왔다.
    rows = qr_code.matrix("https://mac.example-tailnet.ts.net/" + "ab" * 32 + "/desk/manager")
    assert len(rows) == 41 and all(len(row) == 41 for row in rows)
    assert hashlib.sha256(cells(rows).encode()).hexdigest() == "083f890d8b6ed6f1712a4e5983706361f9d67588143524b9c53849de26786518"


@pytest.mark.parametrize("size,version", [(1, 1), (17, 1), (18, 2), (106, 5), (107, 6), (134, 6), (135, 7), (154, 7), (155, 8), (230, 9)])
def test_smallest_version_that_fits_and_fixed_marks(size, version):
    rows = qr_code.matrix("a" * size)
    n = 17 + 4 * version
    assert len(rows) == n
    finder = ["1111111", "1000001", "1011101", "1011101", "1011101", "1000001", "1111111"]
    for top, left in ((0, 0), (0, n - 7), (n - 7, 0)):
        assert ["".join("1" if rows[top + r][left + c] else "0" for c in range(7)) for r in range(7)] == finder
    assert all(rows[6][i] == (i % 2 == 0) and rows[i][6] == (i % 2 == 0) for i in range(8, n - 8))
    assert rows[n - 8][8]
    # 형식 정보 두 벌이 같고, 오류 정정 L과 가림 무늬 번호로 풀린다.
    first = [rows[i][8] for i in (0, 1, 2, 3, 4, 5, 7, 8)] + [rows[8][i] for i in (7, 5, 4, 3, 2, 1, 0)]
    second = [rows[8][n - 1 - i] for i in range(8)] + [rows[n - 15 + i][8] for i in range(8, 15)]
    assert first == second
    info = sum(bit << i for i, bit in enumerate(first)) ^ 0x5412
    assert info >> 13 == 0b01
    rest = info >> 10
    for _ in range(10):
        rest = rest << 1 ^ (rest >> 9) * 0x537
    assert rest == info & 0x3FF


def test_too_long_text_is_refused_and_terminal_drawing_keeps_a_quiet_border():
    with pytest.raises(ValueError, match="230"):
        qr_code.matrix("a" * 231)
    rows = qr_code.matrix("https://example.org/")
    lines = qr_code.terminal(rows).split("\n")
    assert len(lines) == (len(rows) + 8 + 1) // 2
    blank = "\033[48;5;231m\033[38;5;16m" + " " * (len(rows) + 8) + "\033[0m"
    assert lines[0] == lines[1] == blank and all(line.startswith("\033[48;5;231m") for line in lines)
