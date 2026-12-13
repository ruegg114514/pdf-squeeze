"""scanpdf.core —— 扫描版 PDF 的 JBIG2 极限压缩引擎。

流程：探测 → 取原始像素 → 二值化 → jbig2enc 符号字典编码 → 组装 PDF。
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field, asdict
from typing import Callable, Iterable

import fitz  # PyMuPDF
from PIL import Image

Progress = Callable[[str, float, str], None]

DEFAULT_JOBS_CAP = 8        # 自动并行度的上限（前端会显示这个真实值）

# ---------------------------------------------------------------- jbig2enc

_JBIG2_NAMES = ("jbig2", "jbig2.exe")


def find_jbig2(explicit: str | None = None) -> str:
    """定位 jbig2enc 可执行文件。"""
    if explicit:
        if os.path.isfile(explicit):
            return explicit
        raise FileNotFoundError(f"找不到 jbig2enc: {explicit}")

    for name in _JBIG2_NAMES:
        p = shutil.which(name)
        if p:
            return p

    candidates = [
        r"C:\texlive\2025\bin\windows\jbig2.exe",
        r"C:\texlive\2024\bin\windows\jbig2.exe",
        "/usr/bin/jbig2",
        "/usr/local/bin/jbig2",
        os.path.expanduser("~/bin/jbig2"),
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    raise FileNotFoundError(
        "找不到 jbig2enc。安装方式：\n"
        "  - Windows: 装 TeX Live（自带 jbig2.exe），或用 vcpkg 安装 jbig2enc\n"
        "  - macOS:   brew install jbig2enc\n"
        "  - Linux:   apt install jbig2enc  /  从 github.com/agl/jbig2enc 编译\n"
        "也可以用 --jbig2 指定可执行文件路径。"
    )


# ---------------------------------------------------------------- 探测

IMG_RE = {
    "filter": re.compile(r"/Filter\s*(\[[^\]]*\]|/[A-Za-z0-9]+)"),
    "bpc": re.compile(r"/BitsPerComponent\s*(\d+)"),
    "cs": re.compile(r"/ColorSpace\s*(/\w+|\d+ \d+ R)"),
    "len": re.compile(r"/Length\s*(\d+)"),
}


@dataclass
class PageInfo:
    index: int
    kind: str              # "image" | "text"（无图）
    width: int = 0         # 位图像素
    height: int = 0
    pw: float = 0.0        # 页面尺寸 pt
    ph: float = 0.0
    filter: str = ""
    bpc: int = 0
    colorspace: str = ""
    nbytes: int = 0
    text_chars: int = 0
    xref: int = 0
    cover: float = 0.0          # 首张图占页面面积的比例


def probe(path: str) -> dict:
    """读取 PDF 结构，不做任何修改。"""
    doc = fitz.open(path)
    pages: list[PageInfo] = []
    for i, page in enumerate(doc):
        r = page.mediabox
        pi = PageInfo(index=i, kind="text", pw=round(r.width, 3), ph=round(r.height, 3),
                      text_chars=len(page.get_text().strip()))
        imgs = page.get_images(full=True)
        if imgs:
            try:
                bb = page.get_image_bbox(imgs[0])
                cover = (abs(bb.width) * abs(bb.height)) / max(
                    1e-6, r.width * r.height)
            except Exception:
                cover = 1.0
            pi.cover = round(cover, 3)
            xref = imgs[0][0]
            body = doc.xref_object(xref, compressed=True)
            def g(k):
                m = IMG_RE[k].search(body)
                return m.group(1) if m else ""
            pi.kind = "image"
            pi.xref = xref
            pi.width, pi.height = imgs[0][2], imgs[0][3]
            pi.filter = g("filter")
            bpc = g("bpc")
            pi.bpc = int(bpc) if bpc.isdigit() else 0
            pi.colorspace = g("cs")
            L = g("len")
            pi.nbytes = int(L) if L.isdigit() else 0
        pages.append(pi)

    # 建议阈值：只对 8bit 页抽样算 Otsu（二值件不需要）。
    # 抽样点取 1/6、1/2、5/6 三处 —— 不能取前 3 页，那是封面/扉页/版权页，
    # 常有大面积底色或黑边，算出来的阈值对正文是错的。
    suggest = None
    # 只在「整页扫描图」上抽样：文字版 PDF 的图是小插图，算出来的阈值毫无意义
    eight = [p for p in pages if p.kind == "image" and p.bpc == 8 and p.cover >= 0.7]
    if eight:
        n = len(eight)
        picks = [eight[max(0, min(n - 1, int(n * f)))] for f in (1 / 6, 1 / 2, 5 / 6)]
        vals = []
        for p in picks:
            try:
                info = doc.extract_image(p.xref)
                im = Image.open(io.BytesIO(info["image"]))
                # draft 让 libjpeg 直接按 1/4 DCT 尺度解码，省掉整张解码再缩小
                im.draft("L", (im.size[0] // 4, im.size[1] // 4))
                vals.append(otsu_threshold(im.convert("L")))
            except Exception:
                pass
        if len(vals) >= 3:                     # 去掉一个明显离群的值（封面/插页）
            vals.sort()
            med = vals[len(vals) // 2]
            kept = [v for v in vals if abs(v - med) <= 45]
            vals = kept or vals
        if vals:
            vals.sort()
            suggest = vals[len(vals) // 2]

    full_page = sum(1 for p in pages if p.kind == "image" and p.cover >= 0.7)
    partial = sum(1 for p in pages if p.kind == "image" and p.cover < 0.7)
    total_bytes = sum(p.nbytes for p in pages)
    return {
        "path": os.path.abspath(path),
        "size": os.path.getsize(path),
        "pages": len(pages),
        "image_pages": sum(1 for p in pages if p.kind == "image"),
        "text_pages": sum(1 for p in pages if p.kind == "text"),
        "full_scan_pages": full_page,
        "partial_image_pages": partial,
        "image_bytes": total_bytes,
        "avg_page_bytes": total_bytes / max(1, sum(1 for p in pages if p.kind == "image")),
        "filters": _count(p.filter for p in pages if p.kind == "image"),
        "colorspaces": _count(p.colorspace for p in pages if p.kind == "image"),
        "bit_depths": _count(str(p.bpc) for p in pages if p.kind == "image"),
        "sizes": _count(f"{p.width}x{p.height}" for p in pages if p.kind == "image"),
        "detail": [asdict(p) for p in pages],
        "suggest_threshold": suggest,
    }


def _count(it: Iterable[str]) -> dict:
    out: dict[str, int] = {}
    for x in it:
        out[x] = out.get(x, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def advise(info: dict) -> dict:
    """给出是否值得压、预计收益。"""
    bpc = info["bit_depths"]
    filters = info["filters"]
    total = info["size"]
    img = max(1, info["image_pages"])
    n8 = bpc.get("8", 0)
    n1 = bpc.get("1", 0)
    r8 = n8 / img
    verdict, reasons = "good", []

    bpc = info["bit_depths"]
    filters = info["filters"]
    total = info["size"]
    img = max(1, info["image_pages"])
    n8 = bpc.get("8", 0)
    n1 = bpc.get("1", 0)
    r8 = n8 / img
    verdict, reasons = "good", []

    if n1 / img > 0.8:
        verdict = "already-optimized"
        reasons.append(f"已有 {n1}/{img} 页是 1-bit 二值 + JBIG2/CCITT 编码，二值化没有空间")
        reasons.append("只能靠跨页符号字典再抠 40%-50%，或用 --t 调低聚类阈值继续压")
        expect = "40%-50%"
        est = total * 0.52
    elif r8 > 0.5:
        reasons.append(f"{n8}/{img} 页是 8 bit 灰度/彩色：二值化收益最大，通常可省 85%-93%")
        expect = "85%-93%"
        est = total * 0.10
    else:
        reasons.append(f"混合编码（8 bit {n8} 页 / 1 bit {n1} 页）")
        expect = "30%-60%"
        est = total * 0.5

    if any("DCTDecode" in f for f in filters):
        reasons.append("含 JPEG 流：整页二值化会丢灰阶，彩色封面建议 --cover keep")
    if info["text_pages"]:
        reasons.append(f"有 {info['text_pages']} 个无图页，默认按 256dpi 光栅化后一起压")

    return {"verdict": verdict, "reasons": reasons,
            "estimate": int(est), "expect": expect}


# ---------------------------------------------------------------- 二值化

def otsu_threshold(gray: Image.Image) -> int:
    import numpy as np
    hist = np.asarray(gray.histogram(), dtype=np.float64)   # PIL 的 C 单遍直方图
    total = hist.sum()
    if total == 0:
        return 150
    omega = np.cumsum(hist)
    mu = np.cumsum(hist * np.arange(256))
    mu_t = mu[-1]
    denom = omega * (total - omega)
    denom[denom == 0] = 1
    sigma_b = (mu_t * omega - total * mu) ** 2 / denom
    return int(np.argmax(sigma_b[1:]) + 1)


def _sauvola_map(a, window: int, k: float, r: float):
    """在一张 float32 灰度图上算 Sauvola 阈值图（每像素一个阈值）。"""
    import numpy as np

    h, w = a.shape
    def integral(x):
        c = np.cumsum(np.cumsum(x, axis=0), axis=1)
        return np.pad(c, ((1, 0), (1, 0)), mode="constant")

    c1 = integral(a)
    c2 = integral(a * a)

    r2 = max(1, window // 2)
    ys, xs = np.arange(h), np.arange(w)
    y0 = np.clip(ys - r2, 0, h)
    y1 = np.clip(ys + r2 + 1, 0, h)
    x0 = np.clip(xs - r2, 0, w)
    x1 = np.clip(xs + r2 + 1, 0, w)

    def win_sum(c):
        rows = c[y1] - c[y0]
        return rows[:, x1] - rows[:, x0]

    area = ((y1 - y0)[:, None] * (x1 - x0)[None, :]).astype(np.float32)
    mean = win_sum(c1) / area
    var = np.maximum(win_sum(c2) / area - mean * mean, 0.0)
    std = np.sqrt(var)
    return mean * (1.0 + k * (std / r - 1.0))


def adaptive_threshold(gray: Image.Image, window: int = 25, k: float = 0.2,
                       r: float = 128.0, downscale: int = 1) -> Image.Image:
    """Sauvola 局部自适应二值化。

    全局阈值对低质量扫描无解：纸面阴影、JPEG 块、污渍让"白"不再是同一个灰度，
    阈值低则断笔、高则整块背景一起变黑。

    局部阈值把每个像素和它邻域的均值/标准差比较：
        T = mean * (1 + k * (std / R - 1))
    邻域里有字 → mean 低 → 阈值低 → 笔画保住；
    邻域是纸面 → mean 高、std 小 → 阈值高 → 灰块判白。

    阈值图本身是低频信号，按 downscale 倍降采样计算再放大回去，
    精度几乎不变、开销降到 1/downscale²。
    """
    import numpy as np

    a = np.asarray(gray, dtype=np.float32)
    h, w = a.shape
    ds = max(1, int(downscale))

    if ds > 1:
        small = a[::ds, ::ds]
        T_small = _sauvola_map(small, max(3, window // ds), k, r)
        T = np.repeat(np.repeat(T_small, ds, axis=0), ds, axis=1)[:h, :w]
    else:
        T = _sauvola_map(a, window, k, r)

    lut = [0 if i < 128 else 255 for i in range(256)]
    out = Image.fromarray(np.where(a > T, 255, 0).astype(np.uint8), mode="L")
    return out.point(lut, mode="1")


def save_pbm(bw: Image.Image, path: str) -> None:
    """写 PBM (P4)。PBM 里 bit=1 表示黑，PIL 的 "1" 模式里 bit=1 表示白，所以要取反。

    jbig2enc 读 PBM 比读 PNG 快一个数量级（省掉 zlib 解码），
    而临时文件本来就是用完就删，不必压缩。
    """
    import numpy as np
    data = np.frombuffer(bw.tobytes(), dtype=np.uint8) ^ 0xFF
    w, h = bw.size
    with open(path, "wb") as f:
        f.write(b"P4" + bytes([10]))
        f.write(("%d %d" % (w, h)).encode() + bytes([10]))
        f.write(data.tobytes())


def binarize(gray: Image.Image, threshold: int) -> Image.Image:
    """直接产出 1-bit 图。

    注意：不要写成 point(...).convert("1") —— PIL 的 convert("1") 默认跑一遍
    Floyd-Steinberg 误差扩散，对已经二值化的图属于纯浪费（约 40 ms/页）。
    """
    lut = [0 if i <= threshold else 255 for i in range(256)]
    return gray.point(lut, mode="1")


# ---------------------------------------------------------------- 编码

@dataclass
class Options:
    threshold: int | str = 150        # 固定阈值；也可填 "adaptive"
    dpi: int = 0                      # 0 = 保持原始像素
    keep_toc: bool = True             # 保留书签/目录
    keep_meta: bool = True            # 保留 Title/Author 等文档信息
    adaptive_window: int = 25         # "adaptive" 阈值时的邻域边长
    adaptive_k: float = 0.2           # Sauvola 的 k，越大越激进地保留暗部
    jbig2_t: float = 0.85
    symbol: bool = True               # False → generic region（无损但更大）
    refine: bool = False              # -r，配合 symbol 做无损细化
    duplicate: bool = False           # -d 去重复行
    cover: str = "bw"                 # bw | keep（彩色封面保留原 JPEG）
    crop: bool = False                # 裁掉四周空白并放大回原页面
    crop_margin: int = 30
    text_pages: str = "raster"        # raster | skip
    chunk: int = 0                    # >0 时每 N 页共享一个字典
    pages: str = ""                   # 页范围，如 "1-50" 或 "1,3,5-9"，空=全部
    jbig2: str | None = None
    keep_temp: bool = False
    jobs: int = 0                    # 0 = 按 CPU 自动并行


@dataclass
class Result:
    ok: bool
    src: str
    dst: str
    src_size: int = 0
    dst_size: int = 0
    pages: int = 0
    encoded_pages: int = 0
    symbols: int = 0
    dict_bytes: int = 0
    seconds: float = 0.0
    groups: list = field(default_factory=list)
    log: list = field(default_factory=list)
    error: str = ""

    @property
    def ratio(self) -> float:
        return (1 - self.dst_size / self.src_size) * 100 if self.src_size else 0.0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ratio"] = round(self.ratio, 2)
        return d


def _parse_pages(spec: str, total: int) -> set[int] | None:
    """把 "1-50,60" 解析成 0 基页号集合；空串返回 None（全部）。"""
    if not spec or not spec.strip():
        return None
    out: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            lo, hi = int(a), int(b)
            out.update(range(lo, hi + 1))
        else:
            out.add(int(part))
    return {i - 1 for i in out if 1 <= i <= total}


def _fmt_eta(sec: float) -> str:
    sec = max(0, int(sec))
    m, s2 = divmod(sec, 60)
    return f"{m}:{s2:02d}" if m else f"{s2}s"


def _emit(progress: Progress | None, stage: str, frac: float, msg: str) -> None:
    if progress:
        progress(stage, max(0.0, min(1.0, frac)), msg)


def compress(src: str, dst: str, opt: Options | None = None,
             progress: Progress | None = None) -> Result:
    """压缩主流程。"""
    opt = opt or Options()
    t0 = time.time()
    res = Result(ok=False, src=src, dst=dst)
    tmp = tempfile.mkdtemp(prefix="scanpdf_")
    try:
        jbig2 = find_jbig2(opt.jbig2)
        res.log.append(f"jbig2enc: {jbig2}")

        doc = fitz.open(src)
        # 书签/目录与文档信息必须保留：我们是重建 PDF，不会自动带上
        src_toc = doc.get_toc(simple=True) if opt.keep_toc else []
        src_meta = dict(doc.metadata or {}) if opt.keep_meta else {}
        res.src_size = os.path.getsize(src)
        sel = _parse_pages(opt.pages, doc.page_count)
        res.pages = (len(sel) if sel is not None else doc.page_count)
        _emit(progress, "probe", 0.02, f"{res.pages} 页")

        # 1) 取原始像素 + 二值化
        pages: list[dict] = []
        for i in range(doc.page_count):
            if sel is not None and i not in sel:
                continue
            imgs = doc[i].get_images(full=True)
            rec = {"index": i, "kind": "image", "w": 0, "h": 0, "orig_bytes": 0, "src_1bit": False,
                   "pw": round(doc[i].mediabox.width, 3), "ph": round(doc[i].mediabox.height, 3),
                   "file": None, "orig_jpeg": None, "orig_cs": None}
            if not imgs:
                if opt.text_pages == "skip":
                    continue
                rec["kind"] = "text"
            else:
                xref = imgs[0][0]
                body = doc.xref_object(xref, compressed=True)
                is_jpeg = "/DCTDecode" in body
                rec["src_1bit"] = "/BitsPerComponent 1" in body
                _m = re.search(r"/Length\s=(\d+)", body) or re.search(r"/Length\s+(\d+)", body)
                rec["orig_bytes"] = int(_m.group(1)) if _m else 0
                cs = "/DeviceRGB" if "/DeviceRGB" in body else "/DeviceGray"
                if is_jpeg and opt.cover == "keep" and cs == "/DeviceRGB" and i < 4:
                    raw = doc.xref_stream_raw(xref)
                    rec["orig_jpeg"] = raw
                    rec["orig_cs"] = cs
                    rec["kind"] = "jpeg"
                    rec["w"], rec["h"] = imgs[0][2], imgs[0][3]
                    pages.append(rec)
                    _emit(progress, "extract", 0.05 + 0.45 * (i + 1) / doc.page_count, f"第 {i+1} 页（封面保留）")
                    continue
                # 判断这张图是不是"整页扫描图"。文字版 PDF 里嵌的插图也是一张图，
                # 若把它当整页处理，就会把插图放大铺满页面（而且丢掉全部文字）。
                try:
                    bb = doc[i].get_image_bbox(imgs[0])
                    cover = (abs(bb.width) * abs(bb.height)) / max(
                        1e-6, doc[i].rect.width * doc[i].rect.height)
                except Exception:
                    cover = 1.0
                # 图像合计占页面的比例：小插图页和"整页被切成几十块"的页
                # 都会走整页渲染，但两者需要的 dpi 完全不同
                total_cover = cover
                if len(imgs) > 1:
                    acc = 0.0
                    for _im in imgs[:40]:
                        try:
                            _bb = doc[i].get_image_bbox(_im)
                            acc += abs(_bb.width) * abs(_bb.height) / max(
                                1e-6, doc[i].rect.width * doc[i].rect.height)
                        except Exception:
                            pass
                    total_cover = min(1.0, acc)
                rec["img_cover"] = round(cover, 3)
                rec["total_cover"] = round(total_cover, 3)
                not_full_page = len(imgs) > 1 or cover < 0.7

                if not_full_page:
                    # 多图页或"文字+插图"页：整页渲染，保留文字和所有图形
                    pg = doc[i]
                    # 按页面本身的尺寸渲染。缩放基准不能取插图尺寸，
                    # 但也不能死用 200 dpi —— 有些页是被切成几十个图块拼起来的
                    # （实测单个图块可达 645 dpi），200 dpi 会把字压糊。
                    tgt = opt.dpi
                    if not tgt:
                        if len(imgs) > 10 or total_cover >= 0.5:
                            # 整页被切成多块（条带存储）：跟随图块分辨率，不然会糊
                            best = 0.0
                            for _im in imgs[:24]:
                                try:
                                    _bb = pg.get_image_bbox(_im)
                                    if _bb.width > 1:
                                        best = max(best, _im[2] / (_bb.width / 72.0))
                                except Exception:
                                    pass
                            tgt = int(max(200, min(300, best or 200)))
                        else:
                            # 只是带一两张小插图：按页面级 dpi，和纯文字页保持一致
                            tgt = 200
                    zoom = tgt / 72.0
                    pix = pg.get_pixmap(matrix=fitz.Matrix(zoom, zoom),
                                        colorspace=fitz.csGRAY)
                    im = Image.frombytes("L", (pix.width, pix.height), pix.samples)
                else:
                    info = doc.extract_image(xref)
                    try:
                        im = Image.open(io.BytesIO(info["image"])).convert("L")
                    except Exception:
                        pix = doc[i].get_pixmap(colorspace=fitz.csGRAY)
                        im = Image.frombytes("L", (pix.width, pix.height), pix.samples)
                rec["w"], rec["h"] = im.size

            # 无图页：按主组尺寸光栅化
            if rec["kind"] == "text":
                scale = (opt.dpi or 200) / 72.0
                pix = doc[i].get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY)
                im = Image.frombytes("L", (pix.width, pix.height), pix.samples)
                rec["w"], rec["h"] = im.size

            # 重采样
            if opt.dpi and rec["w"]:
                src_dpi = rec["w"] / (rec["pw"] / 72.0)
                if abs(src_dpi - opt.dpi) > 1:
                    s = opt.dpi / src_dpi
                    im = im.resize((max(1, int(rec["w"] * s)), max(1, int(rec["h"] * s))),
                                   Image.LANCZOS)
                    rec["w"], rec["h"] = im.size

            # 裁白边
            rec["crop_box"] = None
            rec["orig_w"], rec["orig_h"] = im.size
            if opt.crop:
                import numpy as np
                a = np.asarray(im, dtype=np.uint8)
                mask = a < 170
                if mask.any():
                    rows = np.where(mask.any(1))[0]
                    cols = np.where(mask.any(0))[0]
                    mg = opt.crop_margin
                    x0, y0 = max(int(cols[0]) - mg, 0), max(int(rows[0]) - mg, 0)
                    x1, y1 = min(int(cols[-1]) + mg, im.width), min(int(rows[-1]) + mg, im.height)
                    if (x1 - x0) * (y1 - y0) < im.width * im.height:
                        rec["crop_box"] = (x0, y0, x1, y1)
                        im = im.crop((x0, y0, x1, y1))
                        rec["w"], rec["h"] = im.size      # XObject 声明必须用裁剪后的尺寸

            thr = opt.threshold
            if thr == "adaptive":
                bw = adaptive_threshold(im, window=opt.adaptive_window, k=opt.adaptive_k)
            else:
                if thr == "auto":          # 兼容旧的 auto 调用，仍按 Otsu 处理
                    thr = otsu_threshold(im)
                bw = binarize(im, int(thr))
            name = f"p{i+1:04d}.pbm"
            save_pbm(bw, os.path.join(tmp, name))
            rec["file"] = name
            pages.append(rec)
            _emit(progress, "extract", 0.05 + 0.45 * len(pages) / max(1, res.pages),
                  f"第 {i+1}/{doc.page_count} 页 二值化（阈值 {thr}）")

        if sel is not None:
            _sum = sum(r.get("orig_bytes", 0) for r in pages)
            if _sum:
                res.src_size = _sum

        # 2) 按位图尺寸分组（符号模式要求同尺寸）
        groups: dict[tuple[int, int], list[dict]] = {}
        for rec in pages:
            if rec["kind"] == "jpeg":
                continue
            groups.setdefault((rec["w"], rec["h"]), []).append(rec)

        # 3) 编码（按尺寸分组；组内可再分块；多块之间并行）
        total_img = sum(len(v) for v in groups.values())
        tasks: list[dict] = []
        for gi, ((w, h), recs) in enumerate(sorted(groups.items(), key=lambda kv: -len(kv[1]))):
            chunks = [recs]
            if opt.chunk and len(recs) > opt.chunk:
                chunks = [recs[i:i + opt.chunk] for i in range(0, len(recs), opt.chunk)]
            for ci, chunk in enumerate(chunks):
                tag = f"g{gi}" if len(chunks) == 1 else f"g{gi}_{ci}"
                tasks.append({"tag": tag, "w": w, "h": h, "chunk": chunk,
                              "base": os.path.join(tmp, tag)})

        lock = threading.Lock()
        counter = {"done": 0}
        t_global = time.time()

        def run_one(t: dict) -> dict:
            base, chunk, w, h = t["base"], t["chunk"], t["w"], t["h"]
            cmd = [jbig2]
            if opt.symbol:
                cmd += ["-s", "-p"]
                if opt.refine:
                    cmd += ["-r"]
                cmd += ["-t", str(opt.jbig2_t)]
            if opt.duplicate and not opt.symbol:   # 上游仅 generic 分支接 TPGD
                cmd += ["-d"]
            # 用相对文件名 + cwd=tmp：391 页的绝对路径拼起来约 22 KB，
            # 页数再多就会撞 Windows 32767 字符的命令行上限（WinError 206）。
            cmd += ["-b", t["tag"]] + [r["file"] for r in chunk]
            cmd = [cmd[0], "-v"] + cmd[1:]        # 逐页打印，便于统计进度

            t1 = time.time()
            proc = subprocess.Popen(cmd, cwd=tmp, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE, text=True,
                                    errors="ignore", bufsize=1)
            tail: list[str] = []
            cd = 0
            nsym = 0
            # 用后台线程收集 stderr + 主线程轮询进程状态。
            # （之前用 queue.get(timeout) 读，进程异常死亡时管道可能永不 EOF，
            #   主线程会一直等下去，表现为进度条卡死但进程已经没了。）
            expected = [f"{t['tag']}.{k:04d}" for k in range(len(chunk))]
            lines: list[str] = []
            closed = threading.Event()

            def _reader(pipe=proc.stderr):
                try:
                    for ln in pipe:
                        lines.append(ln)
                except Exception:
                    pass
                finally:
                    closed.set()

            threading.Thread(target=_reader, daemon=True).start()

            last_n, last_files = 0, -1
            stall = 0
            while proc.poll() is None:
                time.sleep(1.0)
                # 进度看"已写出的页文件数"，不要看 stderr —— 管道可能被缓冲，
                # 长时间收不到输出并不代表进程没在干活。
                nfiles = 0
                for e in expected:
                    if os.path.exists(os.path.join(tmp, e)):
                        nfiles += 1
                if nfiles != last_files:
                    if nfiles > last_files and last_files >= 0:
                        with lock:
                            counter["done"] += nfiles - last_files
                            d = counter["done"]
                        el = time.time() - t_global
                        eta = el / max(1, d) * (total_img - d)
                        _emit(progress, "encode", 0.5 + 0.45 * d / max(1, total_img),
                              f"编码 {w}x{h} · {d}/{total_img} 页 · 剩余约 {_fmt_eta(eta)}")
                    last_files = nfiles
                    stall = 0
                else:
                    stall += 1
                    if stall >= 300:      # 5 分钟没有任何新页产出
                        ready = os.path.exists(base + ".sym") and nfiles == len(expected)
                        proc.kill()
                        if ready:
                            break
                        raise RuntimeError(f"jbig2enc 长时间无产出（{t['tag']}），已终止")
                # 顺便抓 symbols 统计
                for raw in lines[last_n:]:
                    msym = re.search(r"symbols:(\d+)", raw)
                    if msym:
                        nsym = int(msym.group(1))
                last_n = len(lines)

            closed.wait(timeout=5)
            tail = [x.rstrip() for x in lines[-25:]]
            rc = proc.wait()
            err = "\n".join(tail[-25:])
            complete = os.path.exists(base + ".sym") and all(
                os.path.exists(os.path.join(tmp, e)) for e in expected)
            if not complete:
                raise RuntimeError(f"jbig2enc 失败（{t['tag']}）: " + err[:400])

            streams = []
            for k in range(len(chunk)):
                sp = f"{base}.{k:04d}"
                if not os.path.exists(sp):
                    raise RuntimeError(f"缺少编码输出 {sp}")
                streams.append(sp)
            return {"tag": t["tag"], "w": w, "h": h, "pages": len(chunk),
                    "dict": os.path.getsize(base + ".sym"), "sym": base + ".sym",
                    "symbols": nsym,
                    "secs": round(time.time() - t1, 1),
                    "_chunk": chunk, "_streams": streams}

        ncpu = os.cpu_count() or 4
        jobs = opt.jobs if opt.jobs > 0 else min(ncpu, DEFAULT_JOBS_CAP, len(tasks))
        _emit(progress, "encode", 0.5,
              f"编码 {total_img} 页 / {len(tasks)} 块，并行 {max(1, jobs)} 路")
        if jobs > 1 and len(tasks) > 1:
            from concurrent.futures import ThreadPoolExecutor, as_completed
            results = []
            with ThreadPoolExecutor(max_workers=jobs) as ex:
                futs = {ex.submit(run_one, t): t for t in tasks}
                done_map: dict[str, dict] = {}
                try:
                    for f in as_completed(futs):
                        r = f.result()
                        done_map[r["tag"]] = r
                except Exception:
                    # 任一块失败：取消排队中的，别让剩下的几百页白跑
                    for f in futs:
                        f.cancel()
                    raise
                results = [done_map[t["tag"]] for t in tasks] if len(done_map) == len(tasks) else []
                if not results:
                    raise RuntimeError("部分编码块未能完成")
        else:
            results = [run_one(t) for t in tasks]

        gmeta: list[dict] = []
        for r in results:
            for rec, sp in zip(r.pop("_chunk"), r.pop("_streams")):
                rec["stream"] = sp
                rec["group"] = r["tag"]
            gmeta.append(r)
            res.symbols += r["symbols"]
            res.dict_bytes += r["dict"]

        # 4) 组装 PDF
        _emit(progress, "assemble", 0.96, "组装 PDF")
        res.dst_size = _assemble(dst, pages, gmeta, tmp)
        res.encoded_pages = sum(g["pages"] for g in gmeta)
        res.groups = [{k: v for k, v in g.items() if k != "sym"} for g in gmeta]
        res.pages = len(pages)
        # 只压部分页时，把书签页码重映射到子集里的新位置
        if src_toc and sel is not None:
            order = sorted(sel)
            remap = {old + 1: new + 1 for new, old in enumerate(order)}
            src_toc = [[lv, title, remap[p]] for lv, title, p in src_toc if p in remap]
        if src_toc or src_meta:
            try:
                _restore_outline(dst, src_toc, src_meta)
                if src_toc:
                    res.log.append(f"书签 {len(src_toc)} 条已保留")
            except Exception as e:  # noqa: BLE001
                res.log.append(f"书签写入失败（不影响成品）: {e}")
        res.ok = True
        res.seconds = round(time.time() - t0, 1)
        _emit(progress, "done", 1.0, f"完成 {res.src_size/1048576:.2f} MB → {res.dst_size/1048576:.2f} MB")
        return res

    except Exception as e:  # noqa: BLE001
        res.error = f"{type(e).__name__}: {e}"
        res.seconds = round(time.time() - t0, 1)
        res.log.append(res.error)
        return res
    finally:
        if not opt.keep_temp:
            shutil.rmtree(tmp, ignore_errors=True)


def _clean_text(s: str) -> str:
    """去掉孤立代理字符（有些扫描书的书签标题就是坏的，原样写回会抛 UnicodeEncodeError）。"""
    if not isinstance(s, str):
        return str(s)
    out = "".join(ch for ch in s if not (0xD800 <= ord(ch) <= 0xDFFF))
    return out.strip()


def _restore_outline(dst: str, toc: list, meta: dict) -> None:
    """把手写出来的 PDF 重新打开，补上原文档的书签与元数据。

    我们是从零拼 PDF 的，/Outlines 不会自动继承；这里用 PyMuPDF 做增量写入，
    不会重排已有对象，JBIG2 流原样保留。
    """
    d = fitz.open(dst)
    try:
        if toc:
            cleaned = []
            for lv, title, page in toc:
                t2 = _clean_text(title)
                cleaned.append([lv, t2 or f"第 {page} 页", page])
            d.set_toc(cleaned)
        if meta:
            keep = {k: v for k, v in meta.items()
                    if k in ("title", "author", "subject", "keywords") and v}
            if keep:
                d.set_metadata({**d.metadata, **keep})
        d.saveIncr()
    finally:
        d.close()


def _assemble(dst: str, pages: list[dict], gmeta: list[dict], tmp: str) -> int:
    """手写 PDF：每组图表一个 /JBIG2Globals，每页一个 Image XObject。"""
    out = bytearray()
    offsets: dict[int, int] = {}

    def add(num: int, body: bytes):
        offsets[num] = len(out)
        out.extend(f"{num} 0 obj\n".encode())
        out.extend(body)
        out.extend(b"\nendobj\n")

    out.extend(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")

    N = len(pages)
    GOFF = 3
    START = GOFF + len(gmeta)
    kids = [START + i * 3 for i in range(N)]

    add(1, b"<< /Type /Catalog /Pages 2 0 R >>")

    gobj: dict[str, int] = {}
    for i, g in enumerate(gmeta):
        num = GOFF + i
        data = open(g["sym"], "rb").read()
        add(num, b"<< /Length " + str(len(data)).encode() + b" >>\nstream\n" + data + b"\nendstream")
        gobj[g["tag"]] = num

    for i, pg in enumerate(pages):
        pnum = START + i * 3
        cnum, inum = pnum + 1, pnum + 2
        pw, ph = pg["pw"], pg["ph"]
        w, h = pg["w"], pg["h"]

        cb = pg.get("crop_box")
        if cb:
            ow, oh = pg["orig_w"], pg["orig_h"]
            x0, y0, x1, y1 = cb
            dx, dy = x0 / ow * pw, (oh - y1) / oh * ph
            dw, dh = (x1 - x0) / ow * pw, (y1 - y0) / oh * ph
        else:
            dx, dy, dw, dh = 0.0, 0.0, pw, ph

        add(pnum, f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {pw} {ph}] "
                  f"/Resources << /ProcSet [/PDF /ImageB /ImageC] /XObject << /Im0 {inum} 0 R >> >> "
                  f"/Contents {cnum} 0 R >>".encode())
        content = f"q {dw:.3f} 0 0 {dh:.3f} {dx:.3f} {dy:.3f} cm /Im0 Do Q\n".encode()
        add(cnum, b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"endstream")

        if pg["kind"] == "jpeg" and pg.get("orig_jpeg"):
            data = pg["orig_jpeg"]
            cs = pg["orig_cs"] or "/DeviceGray"
            add(inum, f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} "
                      f"/ColorSpace {cs} /BitsPerComponent 8 /Filter /DCTDecode "
                      f"/Length {len(data)} >>\nstream\n".encode() + data + b"\nendstream")
        else:
            data = open(pg["stream"], "rb").read()
            gnum = gobj[pg["group"]]
            add(inum, f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} "
                      f"/ColorSpace /DeviceGray /BitsPerComponent 1 /Filter /JBIG2Decode "
                      f"/DecodeParms << /JBIG2Globals {gnum} 0 R >> /Length {len(data)} >>\nstream\n".encode()
                + data + b"\nendstream")

    add(2, f"<< /Type /Pages /Count {N} /Kids [{' '.join(f'{k} 0 R' for k in kids)}] >>".encode())

    xref_pos = len(out)
    maxnum = max(offsets) + 1
    out.extend(f"xref\n0 {maxnum}\n".encode())
    out.extend(b"0000000000 65535 f \n")
    for num in range(1, maxnum):
        off = offsets.get(num)
        out.extend((f"{off:010d} 00000 n \n" if off is not None
                    else "0000000000 65535 f \n").encode())
    out.extend(f"trailer\n<< /Size {maxnum} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode())

    with open(dst, "wb") as f:
        f.write(out)
    return len(out)
