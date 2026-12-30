"""Just enough EXIF for the detect step: orientation, focal length, the capture time and the device. No dependency.

Reads the TIFF structure of a JPEG's APP1 `Exif` segment or a PNG's `eXIf` chunk (IFD0 and its Exif sub-IFD). Anything it
cannot read is left out rather than guessed. Damage never raises: a bad entry (wrong type or count, an offset outside the
block, a truncated IFD, an IFD that points back at itself) is skipped and the rest is still read; anything else wrong gives
an empty result whose `error` says why (`cfcal detect` warns about it and goes on, with orientation 1).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

ORIENTATION = 0x0112
MAKE, MODEL = 0x010F, 0x0110
EXIF_IFD = 0x8769
DATETIME_ORIGINAL = 0x9003
OFFSET_TIME_ORIGINAL = 0x9011
FOCAL_LENGTH = 0x920A
FOCAL_LENGTH_35MM = 0xA405
PIXEL_X_DIMENSION, PIXEL_Y_DIMENSION = 0xA002, 0xA003
FOCAL_PLANE_X_RESOLUTION, FOCAL_PLANE_RESOLUTION_UNIT = 0xA20E, 0xA210
DIGITAL_ZOOM_RATIO = 0xA404
#: FocalPlaneResolutionUnit (EXIF 2.3): 2 inch, 3 cm, 4 mm, 5 µm, in mm.
FOCAL_PLANE_UNIT_MM = {2: 25.4, 3: 10.0, 4: 1.0, 5: 0.001}

#: The diagonal of a 36 × 24 mm frame: a 35 mm-equivalent focal length f35 gives fx ≈ f35 / 43.27 · (the image diagonal, px).
FULL_FRAME_DIAGONAL_MM = (36.0 ** 2 + 24.0 ** 2) ** 0.5


@dataclass
class Exif:
    orientation: int = 1
    focal_mm: float | None = None
    focal_35mm: float | None = None
    datetime_original: str | None = None  # "YYYY:MM:DD HH:MM:SS", as stored
    offset_time: str | None = None  # "+01:00"
    make: str | None = None
    model: str | None = None
    digital_zoom: float | None = None  # DigitalZoomRatio; 0 in EXIF means "not used" and is stored as 1
    sensor_width_mm: float | None = None  # along the stored image's x: PixelXDimension / FocalPlaneXResolution, when both are sane
    found: bool = False
    error: str | None = None  # why the EXIF block could not be read, if it could not
    tags: dict = field(default_factory=dict)

    def captured_at(self) -> str | None:
        """RFC 3339, only when EXIF also gives the UTC offset (otherwise the time zone would be a guess)."""
        if not self.datetime_original or not self.offset_time:
            return None
        d = self.datetime_original.strip()
        if len(d) < 19 or d[4] != ':' or d[7] != ':' or d[10] != ' ':
            return None
        stamp = f'{d[0:4]}-{d[5:7]}-{d[8:10]}T{d[11:19]}{self.offset_time.strip()}'
        return stamp if len(self.offset_time.strip()) == 6 else None

    def device(self) -> str | None:
        parts = [p for p in (self.make, self.model) if p]
        return ' '.join(parts)[:120] if parts else None

    def to_json(self) -> dict:
        out: dict = {'orientation': self.orientation}
        for key, value in (('focalLengthMm', self.focal_mm), ('focalLength35mm', self.focal_35mm),
                           ('dateTimeOriginal', self.datetime_original), ('offsetTimeOriginal', self.offset_time),
                           ('make', self.make), ('model', self.model), ('digitalZoomRatio', self.digital_zoom),
                           ('sensorWidthMm', self.sensor_width_mm)):
            if value is not None:
                out[key] = value
        return out


def read(path: Path | str) -> Exif:
    """The EXIF of a JPEG or PNG file; an empty Exif (orientation 1) when there is none. Never raises for a file's content."""
    try:
        data = Path(path).read_bytes()
    except OSError as error:
        return Exif(error=f'cannot read the file: {error}')
    try:
        block = _jpeg_exif(data) if data[:2] == b'\xff\xd8' else _png_exif(data) if data[:8] == b'\x89PNG\r\n\x1a\n' else None
        if block is None:
            return Exif()
        return parse_tiff(block)
    except Exception as error:  # noqa: BLE001: one photo's metadata must never stop a run
        return Exif(error=f'damaged EXIF ({type(error).__name__}: {error})'[:300])


def _jpeg_exif(data: bytes) -> bytes | None:
    i = 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker in (0xD9, 0xDA):  # end of image, start of scan: no more metadata
            return None
        length = struct.unpack('>H', data[i + 2:i + 4])[0]
        segment = data[i + 4:i + 2 + length]
        if marker == 0xE1 and segment[:6] == b'Exif\x00\x00':
            return segment[6:]
        i += 2 + length
    return None


def _png_exif(data: bytes) -> bytes | None:
    i = 8
    while i + 8 <= len(data):
        length, kind = struct.unpack('>I4s', data[i:i + 8])
        if kind == b'eXIf':
            return data[i + 8:i + 8 + length]
        if kind == b'IDAT' or kind == b'IEND':
            return None
        i += 12 + length
    return None


_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 9: 4, 10: 8, 13: 4}


def parse_tiff(block: bytes) -> Exif:
    """Parse a TIFF/EXIF block (from "II*\\0" or "MM\\0*")."""
    order = {b'II': '<', b'MM': '>'}.get(block[:2])
    if order is None or struct.unpack(order + 'H', block[2:4])[0] != 42:
        raise ValueError('not a TIFF header')
    tags: dict = {}
    visited: set[int] = set()

    def ifd(offset: int, depth: int = 0) -> None:
        # At most IFD0 and the Exif IFD below it; each offset once (an IFD that points at itself or a parent ends here).
        if depth > 1 or offset in visited or offset < 8 or offset + 2 > len(block):
            return
        visited.add(offset)
        count = struct.unpack(order + 'H', block[offset:offset + 2])[0]
        for n in range(min(count, 512)):
            entry = offset + 2 + 12 * n
            if entry + 12 > len(block):
                break  # a truncated IFD: keep what was read
            tag, kind, num = struct.unpack(order + 'HHI', block[entry:entry + 8])
            size = _TYPE_SIZES.get(kind)
            if size is None or num == 0 or size * num > len(block):
                continue
            total = size * num
            where = entry + 8 if total <= 4 else struct.unpack(order + 'I', block[entry + 8:entry + 12])[0]
            raw = block[where:where + total]
            if len(raw) < total:
                continue  # the value lies outside the block
            try:
                value = _value(order, kind, num, raw)
            except (struct.error, ValueError, ZeroDivisionError, OverflowError):
                continue
            if tag == EXIF_IFD:
                if isinstance(value, int) and kind in (4, 13):  # a pointer is one LONG (or IFD); anything else is damage
                    ifd(value, depth + 1)
                continue
            tags.setdefault(tag, value)  # IFD0 first; a repeated tag does not overwrite it

    ifd(struct.unpack(order + 'I', block[4:8])[0])
    exif = Exif(found=True, tags=tags)
    orientation = tags.get(ORIENTATION)
    if isinstance(orientation, int) and 1 <= orientation <= 8:
        exif.orientation = orientation
    focal = tags.get(FOCAL_LENGTH)
    if isinstance(focal, float) and 0 < focal < 10000:
        exif.focal_mm = round(focal, 4)
    focal35 = tags.get(FOCAL_LENGTH_35MM)
    if isinstance(focal35, int) and 0 < focal35 < 10000:
        exif.focal_35mm = float(focal35)
    zoom = tags.get(DIGITAL_ZOOM_RATIO)
    if isinstance(zoom, float) and 0 <= zoom < 1000:
        exif.digital_zoom = round(zoom, 4) if zoom > 0 else 1.0
    exif.sensor_width_mm = _sensor_width(tags)
    for attr, tag in (('datetime_original', DATETIME_ORIGINAL), ('offset_time', OFFSET_TIME_ORIGINAL), ('make', MAKE), ('model', MODEL)):
        value = tags.get(tag)
        if isinstance(value, str) and value.strip():
            setattr(exif, attr, value.strip()[:120])
    return exif


def _sensor_width(tags: dict) -> float | None:
    """The sensor's width (mm) along the stored x axis, from the focal plane resolution, or None. Phones often leave these
    tags out or fill them wrongly, so only a width of 1–60 mm (a phone sensor up to a full frame and more) is believed."""
    resolution, unit, pixels = tags.get(FOCAL_PLANE_X_RESOLUTION), tags.get(FOCAL_PLANE_RESOLUTION_UNIT, 2), tags.get(PIXEL_X_DIMENSION)
    if not isinstance(resolution, float) or resolution <= 0 or not isinstance(pixels, int) or pixels <= 0:
        return None
    if not isinstance(unit, int) or unit not in FOCAL_PLANE_UNIT_MM:
        return None
    width = pixels / resolution * FOCAL_PLANE_UNIT_MM[unit]
    return round(width, 4) if 1.0 <= width <= 60.0 else None


def _value(order: str, kind: int, num: int, raw: bytes):
    if kind == 2:
        return raw.split(b'\x00', 1)[0].decode('utf-8', 'replace')
    if kind in (1, 7):
        return raw[0] if num == 1 else raw
    if kind == 3:
        values = struct.unpack(order + 'H' * num, raw)
    elif kind in (4, 9, 13):
        values = struct.unpack(order + ('i' if kind == 9 else 'I') * num, raw)
    else:  # 5, 10: rationals
        pairs = struct.unpack(order + ('II' if kind == 5 else 'ii') * num, raw)
        values = tuple(pairs[i] / pairs[i + 1] if pairs[i + 1] else 0.0 for i in range(0, len(pairs), 2))
        return float(values[0]) if num == 1 else values
    return int(values[0]) if num == 1 else values


def build_tiff(entries: dict[int, object], exif_entries: dict[int, object] | None = None) -> bytes:
    """A little-endian TIFF/EXIF block holding `entries` in IFD0 (and `exif_entries` in its Exif IFD): for tests and fixtures.

    Values: int → SHORT (LONG if ≥ 65536), float → RATIONAL (1/1000), str → ASCII."""
    def encode(tag_entries: dict, base: int, sub: int | None) -> bytes:
        items = sorted(tag_entries.items()) + ([(EXIF_IFD, ('long', sub))] if sub is not None else [])
        items.sort(key=lambda kv: kv[0])
        head = struct.pack('<H', len(items))
        data = b''
        data_start = base + 2 + 12 * len(items) + 4
        for tag, value in items:
            if isinstance(value, tuple) and value[0] == 'long':
                head += struct.pack('<HHII', tag, 4, 1, value[1])
            elif isinstance(value, int):
                head += struct.pack('<HHIHH', tag, 3, 1, value, 0) if value < 65536 else struct.pack('<HHII', tag, 4, 1, value)
            elif isinstance(value, float):
                head += struct.pack('<HHII', tag, 5, 1, data_start + len(data))
                data += struct.pack('<II', int(round(value * 1000)), 1000)
            else:
                text = str(value).encode() + b'\x00'
                if len(text) <= 4:
                    head += struct.pack('<HHI', tag, 2, len(text)) + text.ljust(4, b'\x00')
                else:
                    head += struct.pack('<HHII', tag, 2, len(text), data_start + len(data))
                    data += text + (b'\x00' if len(text) % 2 else b'')
        return head + struct.pack('<I', 0) + data

    ifd0_size = len(encode(entries, 8, 0 if exif_entries is not None else None))
    sub_offset = 8 + ifd0_size if exif_entries is not None else None
    ifd0 = encode(entries, 8, sub_offset)
    out = b'II*\x00' + struct.pack('<I', 8) + ifd0
    if exif_entries is not None:
        out += encode(exif_entries, sub_offset, None)
    return out


def with_png_exif(png: bytes, tiff: bytes) -> bytes:
    """`png` with an eXIf chunk holding `tiff`, right after IHDR."""
    import zlib
    ihdr_end = 8 + 12 + struct.unpack('>I', png[8:12])[0]
    chunk = struct.pack('>I', len(tiff)) + b'eXIf' + tiff + struct.pack('>I', zlib.crc32(b'eXIf' + tiff) & 0xFFFFFFFF)
    return png[:ihdr_end] + chunk + png[ihdr_end:]


def with_jpeg_exif(jpeg: bytes, tiff: bytes) -> bytes:
    """`jpeg` with an APP1 Exif segment holding `tiff`, right after SOI."""
    body = b'Exif\x00\x00' + tiff
    return jpeg[:2] + b'\xff\xe1' + struct.pack('>H', len(body) + 2) + body + jpeg[2:]
