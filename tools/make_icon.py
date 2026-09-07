"""Generate the application icons.

    uv run python tools/make_icon.py

Writes `assets/pushtotalk.ico` (idle), `assets/pushtotalk-rec.ico` (recording) and
`assets/pushtotalk-update.ico` (idle plus an update badge) with
every size Windows asks for. Done in code rather than shipping a binary asset so the
colours and the glyph stay editable, and so there is nothing in the repo nobody can open.

The glyph is a microphone, drawn from distance fields at 4x and box-filtered down, which
is what gives it clean edges at 16x16 without any image library. The only writing here is
the ICO container itself: a directory of 32-bit BGRA DIBs, bottom-up, each followed by the
1-bit AND mask the format still requires even when the alpha channel carries the shape.
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

import numpy as np

SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
SUPERSAMPLE = 4

# Solid, mid-tone colours: both read against a light and a dark taskbar.
IDLE = (0x3B, 0x82, 0xF6)  # blue
REC = (0xE5, 0x3A, 0x3A)  # red
# The update badge. Green rather than another blue: at 16x16 the badge is about six
# pixels across, and hue is the only thing left to tell it apart from the glyph it sits
# on -- a second blue would read as part of the microphone.
BADGE = (0x22, 0xC5, 0x5E)

# Where the badge goes, in the same 0..1 coordinates as the glyph: the upper-right
# corner, which is the one part of the icon the microphone does not reach (the head is
# centred, the base is at the bottom). `BADGE_GAP` is knocked out of the glyph around it
# so the two never touch -- without it, at 16x16, the badge merges into the cradle and
# reads as a bulge rather than as a separate mark.
BADGE_CENTER = (0.775, 0.225)
BADGE_RADIUS = 0.205
BADGE_GAP = 0.055


def _coverage(size: int, color: tuple[int, int, int],
              badge: tuple[int, int, int] | None = None) -> np.ndarray:
    """Render the microphone at `size`, returning an RGBA uint8 array.

    With `badge`, a filled disc of that colour is composited over the upper-right corner
    and a ring around it is knocked out of the glyph first (see `BADGE_GAP`). The
    compositing is straight-alpha source-over done by hand, because the ICO payload this
    ends up in is straight BGRA, not premultiplied -- premultiplying here and forgetting
    to undo it is exactly the bug that would show as a dark halo at 16x16.
    """
    n = size * SUPERSAMPLE
    # Normalised coordinates, 0..1 across the icon, y downwards.
    y, x = np.mgrid[0:n, 0:n] / n + 0.5 / n

    def rounded_rect(cx, cy, half_w, half_h, radius):
        dx = np.abs(x - cx) - (half_w - radius)
        dy = np.abs(y - cy) - (half_h - radius)
        dx = np.maximum(dx, 0.0)
        dy = np.maximum(dy, 0.0)
        return np.hypot(dx, dy) <= radius

    def ring(cx, cy, r_outer, r_inner, keep_below):
        d = np.hypot(x - cx, y - cy)
        band = (d <= r_outer) & (d >= r_inner)
        return band & (y >= keep_below)

    # Capsule: the microphone head.
    head = rounded_rect(0.5, 0.335, 0.135, 0.225, 0.135)
    # Cradle: the U around its lower half. Kept deliberately thick -- at 16x16 a
    # hairline arc disappears into the taskbar, and 16x16 is the size that matters.
    cradle = ring(0.5, 0.50, 0.270, 0.185, 0.50)
    # Stem and base.
    stem = rounded_rect(0.5, 0.775, 0.045, 0.085, 0.040)
    base = rounded_rect(0.5, 0.858, 0.180, 0.038, 0.038)

    mask = (head | cradle | stem | base).astype(np.float32)

    def box_filter(supersampled: np.ndarray) -> np.ndarray:
        """The same downsample the glyph has always used, now needed twice."""
        return supersampled.reshape(size, SUPERSAMPLE, size, SUPERSAMPLE).mean(axis=(1, 3))

    badge_alpha = None
    if badge is not None:
        cx, cy = BADGE_CENTER
        distance = np.hypot(x - cx, y - cy)
        # Clear the glyph under the badge *and* under the separating gap, before either
        # is downsampled -- doing it at 4x is what keeps the gap a clean curve rather
        # than a staircase.
        mask = mask * (distance > BADGE_RADIUS + BADGE_GAP)
        badge_alpha = box_filter((distance <= BADGE_RADIUS).astype(np.float32))

    alpha = box_filter(mask)

    rgba = np.zeros((size, size, 4), dtype=np.uint8)
    if badge_alpha is None:
        rgba[..., 0] = color[0]
        rgba[..., 1] = color[1]
        rgba[..., 2] = color[2]
        rgba[..., 3] = np.clip(alpha * 255.0 + 0.5, 0, 255).astype(np.uint8)
        return rgba

    # Source-over on straight alpha: out_a = a_src + a_dst*(1-a_src), and the colour is
    # the alpha-weighted mean divided back out by out_a. The divide is guarded because
    # most of the icon is fully transparent, where the colour is arbitrary anyway.
    out_a = badge_alpha + alpha * (1.0 - badge_alpha)
    weight_badge = badge_alpha[..., None]
    weight_glyph = (alpha * (1.0 - badge_alpha))[..., None]
    src = np.array(badge, dtype=np.float32)
    dst = np.array(color, dtype=np.float32)
    numerator = src * weight_badge + dst * weight_glyph
    denominator = np.where(out_a[..., None] > 0.0, out_a[..., None], 1.0)
    rgba[..., :3] = np.clip(numerator / denominator + 0.5, 0, 255).astype(np.uint8)
    rgba[..., 3] = np.clip(out_a * 255.0 + 0.5, 0, 255).astype(np.uint8)
    return rgba


def _dib(rgba: np.ndarray) -> bytes:
    """One ICO image: BITMAPINFOHEADER + bottom-up BGRA + a zeroed AND mask."""
    height, width = rgba.shape[:2]
    bgra = rgba[::-1, :, [2, 1, 0, 3]]  # flip vertically, RGBA -> BGRA
    pixels = np.ascontiguousarray(bgra).tobytes()
    # 1 bit per pixel, rows padded to 4 bytes. All zero: the alpha channel is the shape,
    # but the mask must still be there and the right size or the icon renders as garbage.
    mask_stride = ((width + 31) // 32) * 4
    mask = b"\x00" * (mask_stride * height)
    header = struct.pack(
        "<IiiHHIIiiII",
        40,                      # biSize
        width,
        height * 2,              # biHeight covers the colour data and the mask
        1,                       # biPlanes
        32,                      # biBitCount
        0,                       # biCompression = BI_RGB
        len(pixels) + len(mask),  # biSizeImage
        0, 0, 0, 0,
    )
    return header + pixels + mask


def write_ico(path: Path, color: tuple[int, int, int],
              badge: tuple[int, int, int] | None = None) -> None:
    images = [_dib(_coverage(size, color, badge)) for size in SIZES]
    count = len(images)
    offset = 6 + 16 * count
    directory = b""
    for size, data in zip(SIZES, images, strict=True):
        directory += struct.pack(
            "<BBBBHHII",
            size if size < 256 else 0,  # 0 means 256 in this field
            size if size < 256 else 0,
            0,      # colours in palette
            0,      # reserved
            1,      # planes
            32,     # bits per pixel
            len(data),
            offset,
        )
        offset += len(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join([struct.pack("<HHH", 0, 1, count), directory, *images]))
    print(f"{path}  {path.stat().st_size:,} bytes, {count} sizes")


def main() -> int:
    assets = Path(__file__).resolve().parent.parent / "assets"
    write_ico(assets / "pushtotalk.ico", IDLE)
    write_ico(assets / "pushtotalk-rec.ico", REC)
    # The idle microphone with a badge, shown while a newer release is waiting. Third
    # variant rather than a drawn-at-runtime overlay: the tray takes an .ico path and
    # nothing in this project composites icons at runtime, so this is the cheap way in.
    write_ico(assets / "pushtotalk-update.ico", IDLE, BADGE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
