"""scanpdf 本地网页服务（标准库，无第三方框架）。"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import fitz

from .core import Options, advise, compress, find_jbig2, probe

WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
UPLOAD_DIR = os.path.join(tempfile.gettempdir(), "scanpdf_uploads")
OUT_DIR = os.path.join(tempfile.gettempdir(), "scanpdf_out")
TASKS: dict[str, dict] = {}
LOCK = threading.Lock()
_MAX_CONCURRENT = 1      # 同时只跑一个任务：多个任务会互相抢核，反而更慢


def _mk_dirs():
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    os.makedirs(OUT_DIR, exist_ok=True)


def _user_downloads() -> str:
    """上传的文件没有原始路径，退而求其次放到用户的下载文件夹。"""
    home = os.path.expanduser("~")
    for p in (os.path.join(home, "Downloads"),
              os.path.join(home, "OneDrive", "Downloads"),
              os.path.join(home, "Desktop")):
        if os.path.isdir(p):
            return p
    return OUT_DIR


def _del_upload_later(src: str, delay: float = 300.0) -> None:
    """任务跑完后延迟删掉上传副本；只删落在上传目录里的文件。"""
    if not src:
        return
    if os.path.abspath(os.path.dirname(os.path.abspath(src))) != os.path.abspath(UPLOAD_DIR):
        return

    def _rm():
        try:
            os.remove(src)
        except OSError:
            pass

    threading.Timer(delay, _rm).start()


def _sweep(max_age: float = 86400.0) -> int:
    """清掉超过 max_age 秒的临时文件，返回删除数量。"""
    now = time.time()
    n = 0
    for d in (UPLOAD_DIR, OUT_DIR):
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for f in names:
            p = os.path.join(d, f)
            try:
                if now - os.path.getmtime(p) > max_age:
                    os.remove(p)
                    n += 1
            except OSError:
                pass
    return n


class Handler(BaseHTTPRequestHandler):
    server_version = "scanpdf/0.1"

    # ---------------------------------------------------------- utils
    def log_message(self, fmt, *args):  # 静音
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8",
              extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode())

    def _body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    # ---------------------------------------------------------- GET
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path

        if path in ("/", "/index.html"):
            return self._file(os.path.join(WEB_DIR, "index.html"), "text/html; charset=utf-8")
        if path == "/app.js":
            return self._file(os.path.join(WEB_DIR, "app.js"), "application/javascript; charset=utf-8")
        if path == "/style.css":
            return self._file(os.path.join(WEB_DIR, "style.css"), "text/css; charset=utf-8")

        if path == "/api/task":
            tid = (q.get("id") or [""])[0]
            with LOCK:
                t = TASKS.get(tid)
            if not t:
                return self._json({"ok": False, "error": "unknown task"}, 404)
            return self._json({"ok": True, **{k: t[k] for k in ("status", "stage", "frac", "msg", "result")}})

        if path == "/api/preview":
            src = (q.get("src") or [""])[0]
            page = int((q.get("page") or ["1"])[0])
            dpi = int((q.get("dpi") or ["110"])[0])
            try:
                doc = fitz.open(src)
                page = max(1, min(page, doc.page_count))
                pix = doc[page - 1].get_pixmap(dpi=dpi)
                return self._send(200, pix.tobytes("png"), "image/png")
            except Exception as e:  # noqa: BLE001
                return self._json({"ok": False, "error": str(e)}, 500)

        if path == "/api/reveal":
            tid = (q.get("id") or [""])[0]
            with LOCK:
                t = TASKS.get(tid)
            if not t or not os.path.isfile(t.get("out", "")):
                return self._json({"ok": False, "error": "not ready"}, 404)
            try:
                if os.name == "nt":
                    os.startfile(os.path.dirname(t["out"]))  # noqa: S606
                else:
                    import subprocess
                    subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open",
                                      os.path.dirname(t["out"])])
                return self._json({"ok": True, "dir": os.path.dirname(t["out"])})
            except Exception as e:  # noqa: BLE001
                return self._json({"ok": False, "error": str(e)}, 500)

        if path == "/api/download":
            tid = (q.get("id") or [""])[0]
            with LOCK:
                t = TASKS.get(tid)
            if not t or not t.get("result", {}).get("dst"):
                return self._json({"ok": False, "error": "not ready"}, 404)
            dst = t["result"]["dst"]
            name = os.path.basename(dst)
            data = open(dst, "rb").read()
            return self._send(200, data, "application/pdf",
                              {"Content-Disposition": f'attachment; filename="{urllib.parse.quote(name)}"'})

        return self._json({"ok": False, "error": "not found"}, 404)

    def _file(self, path: str, ctype: str):
        try:
            data = open(path, "rb").read()
        except OSError:
            return self._json({"ok": False, "error": "missing " + os.path.basename(path)}, 404)
        self._send(200, data, ctype)

    # ---------------------------------------------------------- POST
    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path

        if path == "/api/upload":
            name = re.sub(r"[^\w.\-\u4e00-\u9fff]+", "_", (q.get("name") or ["in.pdf"])[0])[:80]
            data = self._body()
            if not data[:5] == b"%PDF-":
                return self._json({"ok": False, "error": "不是 PDF 文件"}, 400)
            _mk_dirs()
            dst = os.path.join(UPLOAD_DIR, f"{uuid.uuid4().hex[:8]}_{name}")
            open(dst, "wb").write(data)
            return self._json({"ok": True, "path": dst, "size": len(data)})

        if path == "/api/probe":
            req = json.loads(self._body() or b"{}")
            src = req.get("path", "")
            if not os.path.isfile(src):
                return self._json({"ok": False, "error": "文件不存在"}, 400)
            try:
                info = probe(src)
                adv = advise(info)
                from .core import DEFAULT_JOBS_CAP
                cpu = os.cpu_count() or 4
                return self._json({"ok": True, "info": info, "advise": adv,
                                   "cpu": cpu,
                                   "default_jobs": min(cpu, DEFAULT_JOBS_CAP)})
            except Exception as e:  # noqa: BLE001
                return self._json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)

        if path == "/api/cleanup":
            req = json.loads(self._body() or b"{}")
            tid = req.get("id", "")
            scope = req.get("scope", "task")
            removed = 0
            if scope == "uploads":
                for f in os.listdir(UPLOAD_DIR):
                    try:
                        os.remove(os.path.join(UPLOAD_DIR, f)); removed += 1
                    except OSError:
                        pass
            else:
                with LOCK:
                    t = TASKS.get(tid)
                t = t or {}
                # 只删两样东西：本次的输出，以及**位于上传目录内**的副本。
                # 用户直接给路径的源文件绝不能删。
                up = os.path.abspath(UPLOAD_DIR)
                tmp_out = os.path.abspath(OUT_DIR)
                victims = []
                # 只有落在临时输出目录里的结果才算"可清理"；
                # 已经写进用户目录的成品不归这个按钮管。
                if t.get("out") and os.path.abspath(os.path.dirname(os.path.abspath(t["out"]))) == tmp_out:
                    victims.append(t["out"])
                src = t.get("src")
                if src and os.path.abspath(os.path.dirname(os.path.abspath(src))) == up:
                    victims.append(src)
                for p in victims:
                    if p and os.path.isfile(p):
                        try:
                            os.remove(p); removed += 1
                        except OSError:
                            pass
            return self._json({"ok": True, "removed": removed})

        if path == "/api/compress":
            req = json.loads(self._body() or b"{}")
            src = req.get("path", "")
            if not os.path.isfile(src):
                return self._json({"ok": False, "error": "文件不存在"}, 400)
            o = req.get("options", {})
            opt = Options(
                threshold=("auto" if str(o.get("threshold", "150")) == "auto" else int(o.get("threshold", 150))),
                dpi=int(o.get("dpi", 0)),
                jbig2_t=float(o.get("t", 0.85)),
                symbol=bool(o.get("symbol", True)),
                refine=bool(o.get("refine", False)),
                duplicate=bool(o.get("duplicate", False)),
                cover=o.get("cover", "bw"),
                crop=bool(o.get("crop", False)),
                crop_margin=int(o.get("crop_margin", 30)),
                text_pages=o.get("text_pages", "raster"),
                chunk=int(o.get("chunk", 0)),
                jobs=int(o.get("jobs", 0)),
                pages=str(o.get("pages", "")),
                jbig2=o.get("jbig2") or None,
            )
            with LOCK:
                running = sum(1 for t in TASKS.values() if t.get("status") == "running")
            if running >= _MAX_CONCURRENT:
                return self._json({"ok": False,
                                   "error": f"已有 {running} 个任务在跑，等它们结束再提交"}, 409)

            tid = uuid.uuid4().hex[:12]
            want = (o.get("outdir") or "").strip().strip('"')
            is_upload = os.path.abspath(os.path.dirname(os.path.abspath(src))) == os.path.abspath(UPLOAD_DIR)

            # 上传副本的格式是 "<8位hex>_原名.pdf"，输出时把前缀摘掉还原成原名
            stem = os.path.basename(src)
            if is_upload:
                stem = re.sub(r"^[0-9a-f]{8}_", "", stem)
            base = os.path.splitext(stem)[0][:120]
            if want:
                outdir = os.path.expanduser(want)
            elif not is_upload:
                outdir = os.path.dirname(os.path.abspath(src))
            else:
                outdir = _user_downloads()
            try:
                os.makedirs(outdir, exist_ok=True)
            except OSError as e:
                return self._json({"ok": False, "error": f"输出目录不可用: {outdir} ({e})"}, 400)

            out = os.path.join(outdir, f"{base}.scanpdf.pdf")
            if os.path.abspath(out) == os.path.abspath(src):
                return self._json({"ok": False, "error": "输出路径和源文件相同，拒绝覆盖"}, 400)
            with LOCK:
                TASKS[tid] = {"status": "running", "stage": "probe", "frac": 0.0,
                              "msg": "准备中", "result": None, "src": src, "out": out}

            def prog(stage: str, frac: float, msg: str):
                with LOCK:
                    t = TASKS.get(tid)
                    if t:
                        t.update(stage=stage, frac=frac, msg=msg)

            def run():
                res = compress(src, out, opt, progress=prog)
                with LOCK:
                    t = TASKS.get(tid)
                    if t:
                        t["status"] = "done" if res.ok else "error"
                        t["result"] = res.to_dict()
                        t["frac"] = 1.0
                        t["msg"] = res.error or "完成"
                if res.ok:
                    # 成品已经写到用户目录，副本没用了；留 5 分钟给页面做前后对比预览
                    _del_upload_later(src, 300)

            threading.Thread(target=run, daemon=True).start()
            return self._json({"ok": True, "id": tid})

        return self._json({"ok": False, "error": "not found"}, 404)


def serve(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> int:
    _mk_dirs()
    swept = _sweep()
    try:
        find_jbig2()
    except FileNotFoundError as e:
        print(f"[警告] {e}")

    httpd = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}/"
    print(f"\nscanpdf 网页界面: {url}")
    print("按 Ctrl+C 停止\n")
    no_browser = os.environ.get("SCANPDF_NO_BROWSER", "").lower() in ("1", "true", "yes")
    if open_browser and not no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        httpd.server_close()
    return 0
