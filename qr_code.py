"""
QR code encoder (ISO/IEC 18004, model 2) without dependencies.

    import qr_code
    bitmap = qr_code.encode("https://example.com")     # 2D list of bools, True = dark module
    bitmap = qr_code.encode(b"\\x00\\x01 raw bytes", ecc="H", border=2)

    code = qr_code.QrCode.encode("HELLO")                # more details: version, ecc, mask, ...
    print(code.version, code.ecc, code.mask)

Strings are encoded in the most compact single mode: numeric (only digits), alphanumeric
(0-9, A-Z, space and $%*+-./:) or bytes (UTF-8). Byte strings always use the byte mode.

    qr_code.print_bitmap(bitmap)                         # show it in the console
    svg = qr_code.bitmap_to_svg(bitmap)                  # SVG string of <rect> elements

    python qr_code.py "some text"                  prints the QR code to the console
    python qr_code.py "some text" --light          for consoles with a white background
    python qr_code.py "some text" --svg qr.svg     also saves it as SVG
"""
from typing import List, Union

ECC_LEVELS = ("L", "M", "Q", "H")  # about 7%, 15%, 25%, 30% of the code can be damaged
_ECC_FORMAT_BITS = {"L": 1, "M": 0, "Q": 3, "H": 2}

# error correction codewords per block, index [ecc level][version]
_ECC_CODEWORDS_PER_BLOCK = {
    "L": (-1, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28, 30, 28, 28, 28, 28, 30, 30, 26, 28,
          30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),
    "M": (-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26, 26, 28, 28, 28, 28, 28,
          28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28),
    "Q": (-1, 13, 22, 18, 26, 18, 24, 18, 22, 20, 24, 28, 26, 24, 20, 30, 24, 28, 28, 26, 30, 28, 30, 30, 30, 30, 28,
          30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),
    "H": (-1, 17, 28, 22, 16, 22, 28, 26, 26, 24, 28, 24, 28, 22, 24, 24, 30, 28, 28, 26, 28, 30, 24, 30, 30, 30, 30,
          30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),
}
# number of error correction blocks, index [ecc level][version]
_NUM_BLOCKS = {
    "L": (-1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8, 8, 9, 9, 10, 12, 12, 12, 13, 14, 15, 16, 17,
          18, 19, 19, 20, 21, 22, 24, 25),
    "M": (-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16, 17, 17, 18, 20, 21, 23, 25, 26, 28, 29,
          31, 33, 35, 37, 38, 40, 43, 45, 47, 49),
    "Q": (-1, 1, 1, 2, 2, 4, 4, 6, 6, 8, 8, 8, 10, 12, 16, 12, 17, 16, 18, 21, 20, 23, 23, 25, 27, 29, 34, 34, 35, 38,
          40, 43, 45, 48, 51, 53, 56, 59, 62, 65, 68),
    "H": (-1, 1, 1, 2, 4, 4, 4, 5, 6, 8, 8, 11, 11, 16, 16, 18, 16, 19, 21, 25, 25, 25, 34, 30, 32, 35, 37, 40, 42, 45,
          48, 51, 54, 57, 60, 63, 66, 70, 74, 77, 81),
}

_ALPHANUMERIC = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"

# mode: (mode indicator, character count bits for versions 1-9, 10-26, 27-40)
_MODES = {
    "numeric": (0x1, (10, 12, 14)),
    "alphanumeric": (0x2, (9, 11, 13)),
    "byte": (0x4, (8, 16, 16)),
}


class QrCodeError(ValueError):
    pass


# --------------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------------

def _bit(x, i):
    return (x >> i) & 1 != 0


def _count_bits(mode, version):
    return _MODES[mode][1][0 if version <= 9 else 1 if version <= 26 else 2]


def _num_raw_data_modules(version):
    """number of modules that can hold data and ecc codewords (everything except function patterns)"""
    result = (16 * version + 128) * version + 64
    if version >= 2:
        num_align = version // 7 + 2
        result -= (25 * num_align - 10) * num_align - 55
        if version >= 7:
            result -= 36
    return result


def _num_data_codewords(version, ecc):
    return _num_raw_data_modules(version) // 8 - _ECC_CODEWORDS_PER_BLOCK[ecc][version] * _NUM_BLOCKS[ecc][version]


def _alignment_positions(version):
    if version == 1:
        return []
    num_align = version // 7 + 2
    size = version * 4 + 17
    step = (version * 8 + num_align * 3 + 5) // (num_align * 4 - 4) * 2
    return [6] + [size - 7 - i * step for i in reversed(range(num_align - 1))]


# --------------------------------------------------------------------------------------------
# Reed-Solomon error correction over GF(2^8) with the polynomial x^8 + x^4 + x^3 + x^2 + 1
# --------------------------------------------------------------------------------------------

def _gf_multiply(x, y):
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree):
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_multiply(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_multiply(root, 0x02)
    return result


def _rs_remainder(data, divisor):
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_multiply(coef, factor)
    return result


# --------------------------------------------------------------------------------------------
# data encoding
# --------------------------------------------------------------------------------------------

class _BitBuffer(list):

    def append_bits(self, value, length):
        if value >> length:
            raise QrCodeError("value does not fit in %d bits" % length)
        self.extend((value >> i) & 1 for i in reversed(range(length)))


def _choose_mode(data):
    if isinstance(data, (bytes, bytearray)):
        return "byte", bytes(data)
    if not isinstance(data, str):
        raise TypeError("data must be str or bytes")
    if data and all("0" <= c <= "9" for c in data):
        return "numeric", data
    if data and all(c in _ALPHANUMERIC for c in data):
        return "alphanumeric", data
    return "byte", data.encode("utf-8")


def _segment_bits(mode, data):
    """the data bits of a segment (without mode indicator and length)"""
    bits = _BitBuffer()
    if mode == "numeric":
        for i in range(0, len(data), 3):
            chunk = data[i:i + 3]
            bits.append_bits(int(chunk), len(chunk) * 3 + 1)
    elif mode == "alphanumeric":
        for i in range(0, len(data) - 1, 2):
            bits.append_bits(_ALPHANUMERIC.index(data[i]) * 45 + _ALPHANUMERIC.index(data[i + 1]), 11)
        if len(data) % 2:
            bits.append_bits(_ALPHANUMERIC.index(data[-1]), 6)
    else:
        for b in data:
            bits.append_bits(b, 8)
    return bits


# --------------------------------------------------------------------------------------------
# the QR code
# --------------------------------------------------------------------------------------------

class QrCode(object):
    """
    A QR code symbol. ``modules[y][x]`` is True for dark modules.
    Use QrCode.encode(...) to create one.
    """

    @staticmethod
    def encode(data: Union[str, bytes], ecc="M", min_version=1, max_version=40, mask=None, boost_ecc=True):
        """
        :param data: text or bytes to encode
        :param ecc: error correction level "L", "M", "Q" or "H"
        :param min_version: smallest allowed version (size = version * 4 + 17 modules)
        :param max_version: biggest allowed version
        :param mask: mask pattern 0-7, None: choose the best one
        :param boost_ecc: use a higher error correction level if the data still fits in the same version
        """
        ecc = ecc.upper()
        if ecc not in ECC_LEVELS:
            raise QrCodeError("ecc must be one of L, M, Q, H")
        if not 1 <= min_version <= max_version <= 40:
            raise QrCodeError("invalid version range")
        if mask is not None and not 0 <= mask <= 7:
            raise QrCodeError("mask must be 0-7")
        mode, payload = _choose_mode(data)
        seg_bits = _segment_bits(mode, payload)

        # smallest version that fits
        for version in range(min_version, max_version + 1):
            used_bits = 4 + _count_bits(mode, version) + len(seg_bits)
            if len(payload) < (1 << _count_bits(mode, version)) and used_bits <= _num_data_codewords(version, ecc) * 8:
                break
        else:
            raise QrCodeError("data too long for a QR code with ecc level %s (max version %d)" % (ecc, max_version))
        if boost_ecc:
            for better in ECC_LEVELS[ECC_LEVELS.index(ecc) + 1:]:
                if used_bits <= _num_data_codewords(version, better) * 8:
                    ecc = better

        bits = _BitBuffer()
        bits.append_bits(_MODES[mode][0], 4)
        bits.append_bits(len(payload), _count_bits(mode, version))
        bits.extend(seg_bits)
        capacity = _num_data_codewords(version, ecc) * 8
        bits.append_bits(0, min(4, capacity - len(bits)))  # terminator
        bits.append_bits(0, -len(bits) % 8)
        pad = 0xEC
        while len(bits) < capacity:
            bits.append_bits(pad, 8)
            pad ^= 0xEC ^ 0x11
        codewords = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
        return QrCode(version, ecc, codewords, mask, mode)

    def __init__(self, version, ecc, data_codewords, mask=None, mode=None):
        self.version = version
        self.ecc = ecc
        self.mode = mode
        self.size = version * 4 + 17
        self.modules = [[False] * self.size for _ in range(self.size)]
        self._is_function = [[False] * self.size for _ in range(self.size)]

        self._draw_function_patterns()
        self._draw_codewords(self._add_ecc_and_interleave(data_codewords))

        if mask is None:
            best = None
            for m in range(8):
                self._apply_mask(m)
                self._draw_format_bits(m)
                penalty = self._penalty_score()
                if best is None or penalty < best[0]:
                    best = (penalty, m)
                self._apply_mask(m)  # xor again = undo
            mask = best[1]
        self.mask = mask
        self._apply_mask(mask)
        self._draw_format_bits(mask)
        del self._is_function

    def to_bitmap(self, border=4) -> List[List[bool]]:
        """the modules as 2D list [y][x] with a light quiet zone of ``border`` modules around it"""
        size = self.size + border * 2
        return [[0 <= y - border < self.size and 0 <= x - border < self.size and self.modules[y - border][x - border]
                 for x in range(size)] for y in range(size)]

    def to_text(self, border=4, dark_console=True, compact=True) -> str:
        """the code as text for the console, see bitmap_to_text"""
        return bitmap_to_text(self.to_bitmap(border), dark_console, compact)

    def to_svg(self, border=4, module_size=10, dark="#000000", light="#ffffff") -> str:
        """the code as SVG string made of <rect> elements, see bitmap_to_svg"""
        return bitmap_to_svg(self.to_bitmap(border), module_size, dark, light)

    # ---------------- function patterns

    def _set_function(self, x, y, dark):
        self.modules[y][x] = dark
        self._is_function[y][x] = True

    def _draw_function_patterns(self):
        size = self.size
        for i in range(size):  # timing patterns
            self._set_function(6, i, i % 2 == 0)
            self._set_function(i, 6, i % 2 == 0)
        for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):  # finder patterns with separators
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    x, y = cx + dx, cy + dy
                    if 0 <= x < size and 0 <= y < size:
                        self._set_function(x, y, max(abs(dx), abs(dy)) not in (2, 4))
        positions = _alignment_positions(self.version)
        last = len(positions) - 1
        for i, ay in enumerate(positions):
            for j, ax in enumerate(positions):
                if (i, j) in ((0, 0), (0, last), (last, 0)):
                    continue  # these overlap the finder patterns
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self._set_function(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)
        self._draw_format_bits(0)  # reserve the area, the real bits are drawn after masking
        self._draw_version()

    def _draw_format_bits(self, mask):
        data = _ECC_FORMAT_BITS[self.ecc] << 3 | mask
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (data << 10 | rem) ^ 0x5412
        size = self.size
        for i in range(0, 6):
            self._set_function(8, i, _bit(bits, i))
        self._set_function(8, 7, _bit(bits, 6))
        self._set_function(8, 8, _bit(bits, 7))
        self._set_function(7, 8, _bit(bits, 8))
        for i in range(9, 15):
            self._set_function(14 - i, 8, _bit(bits, i))
        for i in range(0, 8):
            self._set_function(size - 1 - i, 8, _bit(bits, i))
        for i in range(8, 15):
            self._set_function(8, size - 15 + i, _bit(bits, i))
        self._set_function(8, size - 8, True)  # always dark

    def _draw_version(self):
        if self.version < 7:
            return
        rem = self.version
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = self.version << 12 | rem
        for i in range(18):
            dark = _bit(bits, i)
            a, b = self.size - 11 + i % 3, i // 3
            self._set_function(a, b, dark)
            self._set_function(b, a, dark)

    # ---------------- data

    def _add_ecc_and_interleave(self, data):
        version, ecc = self.version, self.ecc
        num_blocks = _NUM_BLOCKS[ecc][version]
        block_ecc_len = _ECC_CODEWORDS_PER_BLOCK[ecc][version]
        raw_codewords = _num_raw_data_modules(version) // 8
        num_short_blocks = num_blocks - raw_codewords % num_blocks
        short_block_len = raw_codewords // num_blocks
        divisor = _rs_divisor(block_ecc_len)
        blocks = []
        k = 0
        for i in range(num_blocks):
            n = short_block_len - block_ecc_len + (0 if i < num_short_blocks else 1)
            dat = data[k:k + n]
            k += n
            ecc_words = _rs_remainder(dat, divisor)
            if i < num_short_blocks:
                dat = dat + [0]  # placeholder, skipped when interleaving
            blocks.append(dat + ecc_words)
        result = []
        for i in range(len(blocks[0])):
            for j, block in enumerate(blocks):
                if i != short_block_len - block_ecc_len or j >= num_short_blocks:
                    result.append(block[i])
        return result

    def _draw_codewords(self, codewords):
        size = self.size
        i = 0
        total = len(codewords) * 8
        right = size - 1
        while right >= 1:
            if right == 6:
                right = 5  # skip the vertical timing pattern
            upward = ((right + 1) & 2) == 0
            for vert in range(size):
                y = size - 1 - vert if upward else vert
                for x in (right, right - 1):
                    if not self._is_function[y][x] and i < total:
                        self.modules[y][x] = _bit(codewords[i >> 3], 7 - (i & 7))
                        i += 1
            right -= 2

    # ---------------- masking

    _MASKS = (
        lambda x, y: (x + y) % 2 == 0,
        lambda x, y: y % 2 == 0,
        lambda x, y: x % 3 == 0,
        lambda x, y: (x + y) % 3 == 0,
        lambda x, y: (x // 3 + y // 2) % 2 == 0,
        lambda x, y: x * y % 2 + x * y % 3 == 0,
        lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
        lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
    )

    def _apply_mask(self, mask):
        f = self._MASKS[mask]
        for y in range(self.size):
            row, func = self.modules[y], self._is_function[y]
            for x in range(self.size):
                if not func[x] and f(x, y):
                    row[x] = not row[x]

    def _penalty_score(self):
        size, m = self.size, self.modules
        result = 0
        lines = [m[y] for y in range(size)] + [[m[y][x] for y in range(size)] for x in range(size)]
        finder_a = [True, False, True, True, True, False, True, False, False, False, False]
        finder_b = finder_a[::-1]
        for line in lines:
            # rule 1: five or more same coloured modules in a row
            run = 1
            for i in range(1, size):
                if line[i] == line[i - 1]:
                    run += 1
                else:
                    if run >= 5:
                        result += 3 + run - 5
                    run = 1
            if run >= 5:
                result += 3 + run - 5
            # rule 3: finder like patterns (the quiet zone outside counts as light)
            padded = [False] * 4 + list(line) + [False] * 4
            for i in range(len(padded) - 10):
                window = padded[i:i + 11]
                if window == finder_a or window == finder_b:
                    result += 40
        # rule 2: 2x2 blocks of the same colour
        for y in range(size - 1):
            for x in range(size - 1):
                c = m[y][x]
                if c == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                    result += 3
        # rule 4: balance of dark and light modules
        dark = sum(sum(row) for row in m)
        total = size * size
        k = (abs(dark * 20 - total * 10) + total - 1) // total - 1
        result += k * 10
        return result


def encode(data: Union[str, bytes], ecc="M", border=4, **kwargs) -> List[List[bool]]:
    """
    Encodes a string or byte string as QR code.

    :param data: str (numeric / alphanumeric / UTF-8 is chosen automatically) or bytes
    :param ecc: error correction level "L", "M", "Q" or "H"
    :param border: width of the light quiet zone around the code in modules (the standard asks for 4)
    :param kwargs: min_version, max_version, mask, boost_ecc (see QrCode.encode)
    :return: 2D list [y][x] of bools, True = dark module
    """
    return QrCode.encode(data, ecc, **kwargs).to_bitmap(border)


def bitmap_to_text(bitmap, dark_console=True, compact=True) -> str:
    """
    Turns a QR bitmap (or any 2D bool list) into text made of block characters.

    :param bitmap: rows of modules, bitmap[y][x], True = dark
    :param dark_console: True for consoles with dark background: the light modules are drawn as blocks,
                         so the code appears dark on light like on paper. False for light consoles.
    :param compact: True: two rows of modules per line with half blocks (square and small),
                    False: two characters per module and one line per row (for fonts without half blocks)
    """
    lines = [[bool(v) != dark_console for v in row] for row in bitmap]  # True = draw a block
    if not compact:
        return "\n".join("".join("██" if v else "  " for v in row) for row in lines)
    if len(lines) % 2:
        lines.append([False] * (len(lines[0]) if lines else 0))
    chars = {(False, False): " ", (True, False): "▀", (False, True): "▄", (True, True): "█"}
    return "\n".join("".join(chars[top, bottom] for top, bottom in zip(lines[y], lines[y + 1]))
                     for y in range(0, len(lines), 2))


def print_bitmap(bitmap, dark_console=True, compact=True, border=4):
    """
    Prints a QR code to the console so it can be scanned from the screen.

    :param bitmap: 2D bool list from encode(), or a QrCode
    :param dark_console: True for consoles with dark background (most terminals, PyCharm's Darcula),
                         False for consoles with white background
    :param compact: True: half block characters, square and half as high; False: two characters per module
    :param border: quiet zone in modules, only used when a QrCode is given (encode() adds it already)
    """
    if isinstance(bitmap, QrCode):
        bitmap = bitmap.to_bitmap(border)
    print(bitmap_to_text(bitmap, dark_console, compact))


def bitmap_to_rects(bitmap):
    """
    Covers the dark modules with as few rectangles as possible (rows first, equal rows are merged downwards).
    :return: list of (x, y, width, height) in modules
    """
    rects = []
    open_runs = {}  # (x, width) -> rect of the previous row that can grow downwards
    for y, row in enumerate(bitmap):
        runs = []
        x = 0
        while x < len(row):
            if row[x]:
                start = x
                while x < len(row) and row[x]:
                    x += 1
                runs.append((start, x - start))
            else:
                x += 1
        new_open = {}
        for run in runs:
            rect = open_runs.get(run)
            if rect is not None:
                rect[3] += 1
            else:
                rect = [run[0], y, run[1], 1]
                rects.append(rect)
            new_open[run] = rect
        open_runs = new_open
    return [tuple(r) for r in rects]


def bitmap_to_svg(bitmap, module_size=10, dark="#000000", light="#ffffff") -> str:
    """
    Renders a QR bitmap as SVG made only of <rect> elements.

    :param bitmap: rows of modules, bitmap[y][x], True = dark (e.g. from encode(), which adds the quiet zone)
    :param module_size: width and height of one module in pixels (the SVG scales freely anyway)
    :param dark: colour of the dark modules
    :param light: background colour, None for a transparent background
    :return: the SVG document as string
    """
    if isinstance(bitmap, QrCode):
        bitmap = bitmap.to_bitmap()
    height = len(bitmap)
    width = max((len(r) for r in bitmap), default=0)
    # the view box is in modules, so all coordinates are whole numbers;
    # crispEdges keeps touching rectangles from showing thin seams
    svg = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%s" height="%s" '
           'shape-rendering="crispEdges">' % (width, height, _num(width * module_size), _num(height * module_size))]
    if light is not None:
        svg.append('<rect width="%d" height="%d" fill="%s"/>' % (width, height, light))
    svg.append('<g fill="%s">' % dark)
    for x, y, w, h in bitmap_to_rects(bitmap):
        svg.append('<rect x="%d" y="%d" width="%d" height="%d"/>' % (x, y, w, h))
    svg.append('</g>')
    svg.append('</svg>')
    return "\n".join(svg) + "\n"


def _num(v):
    return ("%.4f" % v).rstrip("0").rstrip(".")


if __name__ == "__main__":
    import sys
    args = sys.argv[1:]
    svg_file = None
    if "--svg" in args:
        i = args.index("--svg")
        svg_file = args[i + 1]
        del args[i:i + 2]
    light_console = "--light" in args
    args = [a for a in args if a != "--light"]
    text = " ".join(args) or "https://github.com"
    code = QrCode.encode(text)
    print_bitmap(code, dark_console=not light_console)
    print("version %d, ecc %s, mask %d, mode %s" % (code.version, code.ecc, code.mask, code.mode))
    if svg_file:
        with open(svg_file, "w") as f:
            f.write(code.to_svg())
        print("saved", svg_file)
