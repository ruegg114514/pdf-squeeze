# pdf-squeeze

把**扫描版 PDF** 压到极限，同时保持可读：二值化 → JBIG2 符号字典（跨页共享字形表）→ 重新封装成标准 PDF。

命令行工具名是 `scanpdf`（`python -m scanpdf`），本地网页界面用 `scanpdf serve` 启动。

实测（都是真实中文教材/题集，非合成样本）：

| 书 | 页数 | 原始 | 压缩后 | 降幅 |
|---|---|---|---|---|
| 热力学与统计物理学热点问题 | 361 | 39.70 MB | 2.59 MB | **−93.5%** |
| 图解密码技术 | 391 | 68.79 MB | 5.94 MB | **−91.4%** |
| 物理竞赛专题精编 | 638 | 75.03 MB | 7.60 MB | **−89.9%** |
| 舒幼生《物理学难题集萃》 | 377 | 51.92 MB | 5.54 MB | **−89.3%** |
| 物理学大题典2 电磁学 | 514 | 65.78 MB | 9.30 MB | **−85.9%** |
| 物理光学学习指导 | 252 | 6.43 MB | 3.50 MB | **−45.6%** |
| 固体物理导论（1-bit 原件） | 475 | 38.26 MB | 22.54 MB | **−41.3%** |

最后一本降幅小，是因为原件本来就是 JBIG2 二值图，已经压过了——这类书只剩符号字典能抠。


## 为什么它有效

扫描页里绝大部分体积不是"文字"，而是纸面灰阶、JPEG 块效应和每个字形的重复存储。三步把它挤干：

1. **二值化**：每像素从 8 bit 灰度变成 1 bit 黑白，纸面的灰阶信息整体丢弃。
2. **符号字典**：把全书出现的字形切成小块聚类（一本 30 万字的中文书约 9–18 万个符号），只存一份字典，每页只写"第 N 号符号放在 (x,y)"。
3. **JBIG2**：剩余的像素模式用上下文算术编码，文字页的熵极低，轻松再压 20 倍。

PDF 里通过 `/JBIG2Globals` 让所有页引用同一份字典，所以文件是标准 PDF，任何阅读器都能打开。

## 安装

```bash
pip install pymupdf pillow numpy      # 核心依赖
```

还需要 **jbig2enc**（编码器本体）：

| 平台 | 安装 |
|---|---|
| Windows | 装 [TeX Live](https://tug.org/texlive/)，自带 `jbig2.exe`；或 `vcpkg install jbig2enc` |
| macOS | `brew install jbig2enc` |
| Linux | `apt install jbig2enc` 或从 [agl/jbig2enc](https://github.com/agl/jbig2enc) 编译 |

验证：

```bash
python -m scanpdf doctor
```

## 命令行

```bash
python -m scanpdf info  book.pdf                 # 探测：编码、位深、是否值得压、预估
python -m scanpdf compress book.pdf              # 压缩，输出 book.scanpdf.pdf
python -m scanpdf compress book.pdf -o small.pdf
python -m scanpdf serve                          # 打开网页界面
```

### compress 的全部参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `-o, --output` | `<原名>.scanpdf.pdf` | 输出路径 |
| `--threshold` | `150` | 二值化阈值 0–255，或 `auto`（Otsu 自适应）。灰度扫描建议 150–185 |
| `--dpi` | `0` | 重采样到指定 dpi，`0` = 保持原始像素。降 dpi 体积近似按平方下降 |
| `--t` | `0.85` | 符号聚类阈值。越低体积越小、笔画越瘦。0.85 安全，0.70 以下明显变糊 |
| `--nosymbol` | 关 | 关闭符号字典，退回 generic region（无损但大约 1.6 倍） |
| `--refine` | 关 | 符号模式加 refinement。收益 <5%；上游 README 明确记录它会让 Acrobat 崩溃，**不建议用** |
| `--duplicate` | 关 | 去除重复行（TPGD）。**只在 `--nosymbol` 时有效**，符号模式忽略它 |
| `--cover` | `bw` | 封面策略：`bw` 一起二值化 / `keep` 保留彩色 JPEG |
| `--crop` | 关 | 裁掉四周空白后放大回原页面 |
| `--crop-margin` | `30` | 裁边保留的余量（像素） |
| `--text-pages` | `raster` | 无图页处理：`raster` 光栅化后一起压 / `skip` 丢弃 |
| `--chunk` | `0` | 每 N 页共享一个字典。`0` = 全书一个（压缩率最好）；`>0` 便于增量处理 |
| `--pages` | 全部 | 只处理指定页：`1-50`、`1,3,5-9` |
| `--jbig2` | 自动探测 | jbig2enc 可执行文件路径 |
| `--keep-temp` | 关 | 保留中间文件便于排查 |
| `--quiet` / `--json` | — | 静默 / 输出机器可读结果 |

### 常用组合

```bash
# 灰度扫描书（读秀那种 240-300dpi JPEG），一次性榨干
python -m scanpdf compress book.pdf --threshold auto --cover keep

# 已经是二值 JBIG2 的书，只能靠符号字典再抠 40%
python -m scanpdf compress book.pdf

# 想再小一点、能接受笔画变瘦
python -m scanpdf compress book.pdf --t 0.75

# 先看前 20 页效果
python -m scanpdf compress book.pdf --pages 1-20 -o preview.pdf
```

## 启动器（Windows）

双击项目根目录的 **`启动 scanpdf.cmd`** 即可：

- 自动检查 Python 与依赖，缺 `pymupdf/pillow/numpy` 会静默装上
- 跑一遍 `doctor`，缺 jbig2enc 会明确提示但服务照常起
- 8765 被占用时自动往后找空闲端口（8765–8799）
- 启动后自动打开浏览器，关窗口或 Ctrl+C 停止

不想要浏览器自动弹出，启动前设环境变量 `SCANPDF_NO_BROWSER=1`。

## 网页界面

```bash
python -m scanpdf serve --port 8765
```

打开 `http://127.0.0.1:8765/`：拖入 PDF → 看探测结论 → 调参数 → 实时进度 → 体积对比 + 前几页并排预览 + 下载。所有命令行参数在界面上都有对应控件。

## 文件去哪了

这是本地工具，所有路径都透明：

| 阶段 | 位置 | 是否保留 |
|---|---|---|
| 上传副本（网页拖拽） | `%TEMP%\scanpdf_uploads\` | 保留到手动清理或 24 小时后自动清扫 |
| 中间产物（二值化 PNG、`.jb2` 流、字典） | `%TEMP%\scanpdf_<随机>\` | **任务结束即删除**（`--keep-temp` 可保留） |
| 输出 PDF（命令行） | 源文件旁边 `<原名>.scanpdf.pdf`，或 `-o` / `--outdir` 指定 | 永久 |
| 输出 PDF（网页） | `%TEMP%\scanpdf_out\`，浏览器下载另存 | 同上，24 小时清扫 |

网页里点 **「在资源管理器中显示」** 可直接定位输出；点 **「清理临时文件」** 只会删掉**本次的输出**和**上传目录里的副本**。

> 安全边界：`/api/cleanup` 对"直接给路径"的源文件永不删除——只在该文件位于
> `%TEMP%\scanpdf_uploads\` 内时才视为副本。命令行版本从不删除输入文件。

不想复制上传的话，网页里直接粘贴本地路径即可——服务端按路径原地读取，不产生副本。命令行本来就零拷贝。

## 参数怎么选

- **阈值**：默认 150，完全手动。灰度扫描 165–185 通常更接近原稿；调高会让笔画变粗、体积变小。纯二值原件填什么都一样。
- **`--t`**：0.85 是安全点。实测同一批 20 页：0.85 → 17.2 KB/页，0.75 → 11.9，0.60 → 8.7，0.45 → 7.3。0.60 以下笔画明显发虚。
- **`--dpi`**：不要为了体积降 dpi，先动 `--t`。降 dpi 会先毁掉公式上下标。
- **`--chunk`**：只有需要"边压边看"或分卷时才用，每次分段都会丢掉跨段共享的红利。

## 同场对比过的方案：

| 方案 | 每页 | 结论 |
|---|---|---|
| JBIG2 符号字典（本项目） | 13.75 KB | 最优 |
| DjVu `cjb2` 无损 | 20.35 KB | 无跨页字典，输 |
| DjVu `cjb2 -losslevel 200` | 17.69 KB | 最激进的有损仍然更大 |
| DjVu `cpaldjvu`（MRC 简化） | 19.60 KB | 纯白底无收益 |

**MRC（前景/背景分层）对纯白底扫描页没有收益**：实测把文字涂掉后背景就是纯白，信息量为 0，加一层背景反而多 1.5–5 KB/页。它只在有底纹、水印、泛黄纸张的场景才划算。

## 注意事项

- **符号模式是有损的**。聚类会把形状相近的字形合并，笔画边缘变细。实测 0.11% 的像素差异，未见错字，但这个风险理论上存在（经典案例是 `6`/`8`、`O`/`0` 混淆）。介意就用 `--t 0.95` 或 `--nosymbol`。
- 输出是纯图像 PDF，**没有文字层**。需要可搜索请另外叠 OCR（与原图不冲突）。
- 不同尺寸的页面会自动分组，各自维护字典；封面这类彩色页可以用 `--cover keep` 保留原 JPEG。
- 转换不可逆：二值化丢掉的灰阶无法恢复，请保留原件。

## 项目结构

```
scanpdf/
  core.py     探测 / 二值化 / jbig2enc 调用 / PDF 组装
  cli.py      命令行
  server.py   本地网页服务（标准库 http.server）
web/          前端页面（原生 HTML/CSS/JS，无构建）
```
