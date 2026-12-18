"""Render the bottle display text ("signature") like the waterH app.

Port of ``TextSignatureManager.textToSignatureBytes*``: the text is drawn
black on white with the Inter font, rotated 90° counter-clockwise, and packed
into a 1-bit bitmap (MSB first, 1 = ink) whose rows are stored bottom-up.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_PATH = Path(__file__).parent / "fonts" / "inter_regular.ttf"

DISPLAY_WIDTH = 40  # pixels across the bottle display
MULTILINE_HEIGHT = 72  # fixed text length used by firmware >= 1.1.6
THRESHOLD = 180
NEW_METHOD_FIRMWARE = (1, 1, 6)
MAX_TEXT_LENGTH = 32


@dataclass(frozen=True)
class SignatureImage:
    """Packed bitmap ready to send."""

    width: int
    height: int
    data: bytes

    @property
    def checksum(self) -> int:
        return sum(self.data) & 0xFFFFFFFF


@lru_cache(maxsize=8)
def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_PATH), size)


def uses_multiline(firmware: str | None) -> bool:
    """The app switches to the wrapped layout from firmware 1.1.6 on."""
    if not firmware:
        return False
    try:
        version = tuple(int(part) for part in firmware.split("."))
    except ValueError:
        return False
    return version >= NEW_METHOD_FIRMWARE


def _single_line(text: str) -> Image.Image:
    """``textToSignatureBytesNowrap``: one line, 20 px, height 40."""
    font = _font(20)
    width = max(1, round(font.getlength(text)))
    image = Image.new("L", (width, DISPLAY_WIDTH), 255)
    ImageDraw.Draw(image).text(
        (0, DISPLAY_WIDTH / 2), text, font=font, fill=0, anchor="lm"
    )
    return image


def _wrap(text: str, font: ImageFont.FreeTypeFont, width: int) -> list[str]:
    lines: list[str] = []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split(" "):
            candidate = f"{line} {word}".strip()
            if font.getlength(candidate) <= width or not line:
                line = candidate
            else:
                lines.append(line)
                line = word
        lines.append(line)
    return lines


def _multi_line(text: str) -> Image.Image:
    """``textToSignatureBytes``: centred, wrapped to 72 px, auto-shrinking."""
    size = 18
    max_height = MULTILINE_HEIGHT - 8
    while True:
        font = _font(size)
        lines = _wrap(text, font, MULTILINE_HEIGHT)
        ascent, descent = font.getmetrics()
        line_height = ascent + descent
        if line_height * len(lines) <= max_height or size <= 9:
            break
        size -= 1
    image = Image.new("L", (MULTILINE_HEIGHT, DISPLAY_WIDTH), 255)
    draw = ImageDraw.Draw(image)
    top = max(0.0, (DISPLAY_WIDTH - line_height * len(lines)) / 2)
    for index, line in enumerate(lines):
        draw.text(
            (MULTILINE_HEIGHT / 2, top + index * line_height),
            line,
            font=font,
            fill=0,
            anchor="ma",
        )
    return image


def render_signature(text: str, firmware: str | None) -> SignatureImage:
    """Render ``text`` the way the app would for this firmware."""
    text = text.strip()[:MAX_TEXT_LENGTH]
    source = _multi_line(text) if uses_multiline(firmware) else _single_line(text)
    # Android postRotate(-90) == counter-clockwise == PIL rotate(90).
    rotated = source.rotate(90, expand=True, fillcolor=255)
    width, height = rotated.size  # width == 40
    pixels = rotated.load()
    bytes_per_row = (width + 7) // 8
    data = bytearray(height * bytes_per_row)
    for row in range(height):
        src_y = height - 1 - row
        for byte_index in range(bytes_per_row):
            value = 0
            for bit in range(8):
                x = byte_index * 8 + bit
                if x >= width:
                    break
                if pixels[x, src_y] < THRESHOLD:
                    value |= 1 << (7 - bit)
            data[row * bytes_per_row + byte_index] = value
    return SignatureImage(width=width, height=height, data=bytes(data))


def preview(image: SignatureImage) -> str:
    """ASCII preview for logs/tests (as the text reads on the display)."""
    bytes_per_row = (image.width + 7) // 8
    rows = []
    for row in range(image.height):
        bits = ""
        for x in range(image.width):
            byte = image.data[row * bytes_per_row + x // 8]
            bits += "#" if byte & (1 << (7 - x % 8)) else "."
        rows.append(bits)
    return "\n".join(rows)
