"""Writes the synthetic scan used by the preview end-to-end test (run from backend/ with uv).

cd backend && uv run python ../e2e/fixtures/make_scans.py

Two pages as scanners and scan apps produce them: a black-and-white page compressed with
CCITT fax group 4 and a colour page compressed with JPEG 2000, each with an invisible text
layer (as from on-device OCR). With a text layer DIGARTA runs no OCR, so the preview shows
the original images; PDF.js needs its fallback decoders for both formats (0.8.0).
"""

import io
from pathlib import Path

from PIL import Image, ImageDraw

W, H = 850, 1100  # pixels; drawn on a US letter page
LINES = [f"SYNTHETISCHER SCAN ZEILE {i} - Rechnung Nr. 4711" for i in range(12)]


def _picture(mode: str) -> Image.Image:
    ink = 0 if mode == "1" else "black"
    image = Image.new(mode, (W, H), 1 if mode == "1" else "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((40, 40, W - 40, H - 40), outline=ink, width=6)
    for index, line in enumerate(LINES):
        draw.text((80, 90 + index * 70), line, fill=ink)
    return image


def _g4() -> tuple[bytes, str]:
    buffer = io.BytesIO()
    _picture("1").save(buffer, "TIFF", compression="group4", tiffinfo={278: H})
    tiff = Image.open(io.BytesIO(buffer.getvalue()))
    (offset,), (count,) = tiff.tag_v2[273], tiff.tag_v2[279]
    data = buffer.getvalue()[offset : offset + count]
    return data, (
        f"/Filter /CCITTFaxDecode /DecodeParms << /K -1 /Columns {W} /Rows {H} "
        "/BlackIs1 false >> /ColorSpace /DeviceGray /BitsPerComponent 1"
    )


def _jpx() -> tuple[bytes, str]:
    buffer = io.BytesIO()
    _picture("RGB").save(buffer, "JPEG2000")
    return buffer.getvalue(), "/Filter /JPXDecode"


def build() -> bytes:
    objects: list[bytes] = [b"", b"", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    pages: list[int] = []
    for data, filters in (_g4(), _jpx()):
        image = f"<< /Type /XObject /Subtype /Image /Width {W} /Height {H} {filters} "
        objects.append(image.encode() + b"/Length %d >>\nstream\n" % len(data) + data + b"\nendstream")
        image_id = len(objects)
        text = "".join(f"1 0 0 1 60 {720 - i * 50} Tm ({line}) Tj " for i, line in enumerate(LINES))
        content = f"q 612 0 0 792 0 0 cm /Im0 Do Q BT 3 Tr /F1 12 Tf {text}ET".encode()
        objects.append(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
        content_id = len(objects)
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content_id} 0 R "
            f"/Resources << /XObject << /Im0 {image_id} 0 R >> /Font << /F1 3 0 R >> >> >>".encode()
        )
        pages.append(len(objects))
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    kids = " ".join(f"{page} 0 R" for page in pages)
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode()
    out = io.BytesIO()
    out.write(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    start = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    out.write(b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets))
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    return out.getvalue()


if __name__ == "__main__":
    target = Path(__file__).with_name("scan-g4-jpx.pdf")
    target.write_bytes(build())
    print(target, target.stat().st_size, "bytes")
