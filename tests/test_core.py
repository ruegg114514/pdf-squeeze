"""最小 smoke test：造一个扫描页 PDF，跑通压缩，检查输出可读。"""

import os
import sys

import fitz
import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scanpdf.core import Options, compress, find_jbig2, probe, advise  # noqa: E402


@pytest.fixture(scope="module")
def src_pdf(tmp_path_factory):
    d = tmp_path_factory.mktemp("src")
    path = str(d / "scan.pdf")
    doc = fitz.open()
    for n in range(3):
        img = Image.new("L", (1240, 1754), 255)   # A4 @150dpi 的灰度页
        dr = ImageDraw.Draw(img)
        for i in range(24):
            dr.text((80, 80 + i * 60), f"Line {i} — 测试文本 sample {n}", fill=20)
        png = str(d / f"p{n}.png")
        img.save(png)
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, filename=png)
    doc.save(path)
    doc.close()
    return path


def test_probe(src_pdf):
    info = probe(src_pdf)
    assert info["pages"] == 3
    assert info["image_pages"] == 3
    adv = advise(info)
    assert adv["verdict"] in ("good", "already-optimized", "text")
    assert adv["estimate"] > 0


def test_compress(src_pdf, tmp_path):
    find_jbig2()          # 没有 jbig2enc 就跳过
    out = str(tmp_path / "out.pdf")
    res = compress(src_pdf, out, Options(threshold=150))
    assert res.ok, res.error
    assert os.path.getsize(out) > 0
    doc = fitz.open(out)
    assert doc.page_count == 3
    pix = doc[0].get_pixmap(dpi=40)
    assert pix.width > 0


def test_page_range(src_pdf, tmp_path):
    find_jbig2()
    out = str(tmp_path / "part.pdf")
    res = compress(src_pdf, out, Options(pages="2-3"))
    assert res.ok, res.error
    assert fitz.open(out).page_count == 2
