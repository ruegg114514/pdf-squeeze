"""scanpdf 命令行入口。"""

from __future__ import annotations

import argparse
import json
import os
import sys

from .core import Options, advise, compress, find_jbig2, probe


def _mb(n: int) -> str:
    return f"{n / 1048576:.2f} MB"


_LAST = [0.0]


def _bar(stage: str, frac: float, msg: str) -> None:
    import time
    now = time.time()
    if not sys.stdout.isatty():          # 后台/重定向：每秒一行，便于看日志
        if now - _LAST[0] < 1.5 and frac < 1.0:
            return
        _LAST[0] = now
        print(f"  [{frac*100:5.1f}%] {msg}", flush=True)
        return
    width = 28
    filled = int(width * frac)
    sys.stdout.write(f"\r  [{'█' * filled}{'·' * (width - filled)}] {frac*100:5.1f}%  {msg[:56]:<56}")
    sys.stdout.flush()
    if frac >= 1.0:
        sys.stdout.write("\n")


def cmd_info(args) -> int:
    info = probe(args.pdf)
    adv = advise(info)
    print(f"\n文件   {info['path']}")
    print(f"大小   {_mb(info['size'])}    页数 {info['pages']}（图像页 {info['image_pages']}，无图页 {info['text_pages']}）")
    print(f"编码   {info['filters']}")
    print(f"位深   {info['bit_depths']}")
    print(f"色彩   {info['colorspaces']}")
    print(f"尺寸   {info['sizes']}")
    print(f"每页   {info['avg_page_bytes']/1024:.1f} KB（图像流均值）")
    print(f"\n判断   {adv['verdict']}")
    sug = info.get("suggest_threshold") if adv["verdict"] != "text" else None
    if sug:
        print(f"建议   二值化阈值 {sug}（Otsu 抽样），默认就用它")
    if info["image_pages"] > 150:
        print(f"提速   {info['image_pages']} 页，加 --chunk 100 --jobs 0 "
              f"可快约 4 倍（体积 +10%~15%）")
    for r in adv["reasons"]:
        print(f"  · {r}")
    print(f"预估   压缩后约 {_mb(adv['estimate'])}\n")
    if args.json:
        print(json.dumps({"info": info, "advise": adv}, ensure_ascii=False, indent=2))
    return 0


def cmd_compress(args) -> int:
    if not os.path.isfile(args.pdf):
        print(f"找不到文件: {args.pdf}", file=sys.stderr)
        return 2
    if args.output:
        dst = args.output
    elif args.outdir:
        os.makedirs(args.outdir, exist_ok=True)
        dst = os.path.join(args.outdir,
                           os.path.splitext(os.path.basename(args.pdf))[0] + ".scanpdf.pdf")
    else:
        dst = os.path.splitext(args.pdf)[0] + ".scanpdf.pdf"

    opt = Options(
        threshold=(args.threshold if args.threshold in ("auto", "adaptive") else int(args.threshold)),
        adaptive_window=int(args.adaptive_window),
        adaptive_k=float(args.adaptive_k),
        dpi=int(args.dpi),
        jbig2_t=float(args.t),
        symbol=not args.nosymbol,
        refine=args.refine,
        duplicate=args.duplicate,
        cover=args.cover,
        crop=args.crop,
        crop_margin=int(args.crop_margin),
        text_pages=args.text_pages,
        chunk=int(args.chunk),
        jobs=int(args.jobs),
        pages=args.pages,
        jbig2=args.jbig2,
        keep_temp=args.keep_temp,
    )

    if not args.quiet:
        print(f"\n源文件  {args.pdf}")
        print(f"输出    {dst}")
        print(f"参数    阈值={opt.threshold} dpi={opt.dpi or 'native'} t={opt.jbig2_t} "
              f"symbol={opt.symbol} cover={opt.cover} crop={opt.crop} chunk={opt.chunk or 'all'}")

    res = compress(args.pdf, dst, opt, progress=(None if args.quiet else _bar))

    if not res.ok:
        print(f"\n失败: {res.error}", file=sys.stderr)
        return 1
    print(f"\n完成    {_mb(res.src_size)} → {_mb(res.dst_size)}   省 {res.ratio:.1f}%   "
          f"{res.seconds:.1f}s   {res.dst_size/1024/max(1,res.pages):.1f} KB/页")
    print(f"编码    {res.encoded_pages} 页 / {len(res.groups)} 组字典，共 {res.symbols} 个符号，字典 {res.dict_bytes/1024:.0f} KB")
    if args.json:
        print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
    return 0


def cmd_doctor(args) -> int:
    ok = True
    try:
        j = find_jbig2(args.jbig2)
        print(f"✓ jbig2enc   {j}")
    except FileNotFoundError as e:
        ok = False
        print(f"✗ jbig2enc   未找到\n  {e}")
    try:
        import fitz
        print(f"✓ PyMuPDF    {fitz.__version__ if hasattr(fitz, '__version__') else 'ok'}")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"✗ PyMuPDF    {e}")
    try:
        from PIL import Image  # noqa: F401
        print("✓ Pillow     ok")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"✗ Pillow     {e}")
    try:
        import numpy  # noqa: F401
        print("✓ numpy      ok")
    except Exception:
        print("· numpy      未安装（--crop / 自动阈值 不可用）")
    print("\n环境就绪" if ok else "\n环境不完整")
    return 0 if ok else 1


def cmd_serve(args) -> int:
    from .server import serve
    return serve(host=args.host, port=args.port, open_browser=not args.no_browser)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="scanpdf",
        description="扫描版 PDF 极限压缩：二值化 + JBIG2 符号字典（跨页共享），输出可直接阅读的 PDF。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例:
  scanpdf info book.pdf
  scanpdf compress book.pdf -o small.pdf
  scanpdf compress book.pdf --threshold auto --crop --cover keep
  scanpdf compress book.pdf --dpi 200 --t 0.9 --chunk 50
  scanpdf serve""",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    i = sub.add_parser("info", help="探测 PDF 结构并给出压缩建议")
    i.add_argument("pdf")
    i.add_argument("--json", action="store_true")
    i.set_defaults(func=cmd_info)

    c = sub.add_parser("compress", help="压缩")
    c.add_argument("pdf")
    c.add_argument("-o", "--output")
    c.add_argument("--outdir", help="输出目录（批量时用；默认放在源文件旁边）")
    c.add_argument("--threshold", default="150",
                   help="二值化阈值 0-255（默认 150）；或 adaptive 用局部自适应")
    c.add_argument("--adaptive-window", type=int, default=25,
                   help="adaptive 的邻域边长（默认 25，字号越大可调大）")
    c.add_argument("--adaptive-k", type=float, default=0.2,
                   help="adaptive 的 k 值（默认 0.2；越高越保留细笔画，也越容易带噪）")
    c.add_argument("--dpi", type=int, default=0,
                   help="重采样到指定 dpi（0 = 保持原始像素，默认）")
    c.add_argument("--t", type=float, default=0.85,
                   help="jbig2enc 符号聚类阈值 0-1，越低越小越糊（默认 0.85）")
    c.add_argument("--nosymbol", action="store_true",
                   help="关闭符号字典，退回 generic region（无损但更大）")
    c.add_argument("--refine", action="store_true", help="符号模式加 refinement（收益不到 5 个百分点；上游记录会导致 Acrobat 崩溃）")
    c.add_argument("--duplicate", action="store_true", help="去掉重复行（TPGD），仅 --nosymbol 时有效")
    c.add_argument("--cover", choices=["bw", "keep"], default="bw",
                   help="封面策略：bw=一起二值化，keep=保留彩色 JPEG（默认 bw）")
    c.add_argument("--crop", action="store_true", help="裁掉四周空白后放大回原页面")
    c.add_argument("--crop-margin", type=int, default=30, help="裁边留白像素（默认 30）")
    c.add_argument("--text-pages", choices=["raster", "skip"], default="raster",
                   help="无图页处理：raster=光栅化后一起压，skip=丢弃（默认 raster）")
    c.add_argument("--chunk", type=int, default=0,
                   help="每 N 页共享一个字典（0=全书一个，压缩率最好；>0 可并行、更快）")
    c.add_argument("--jobs", type=int, default=0,
                   help="并行编码的进程数（0=按 CPU 自动）。配合 --chunk 才有意义")
    c.add_argument("--jbig2", help="jbig2enc 可执行文件路径")
    c.add_argument("--pages", default="", help="只处理指定页，如 1-50 或 1,3,5-9（默认全部）")
    c.add_argument("--keep-temp", action="store_true", help="保留中间文件便于排查")
    c.add_argument("--quiet", action="store_true")
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_compress)

    d = sub.add_parser("doctor", help="检查依赖")
    d.add_argument("--jbig2")
    d.set_defaults(func=cmd_doctor)

    s = sub.add_parser("serve", help="启动本地网页界面")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(func=cmd_serve)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("\n中断", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
