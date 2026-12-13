"""scanpdf —— 扫描版 PDF 的 JBIG2 极限压缩。"""

__version__ = "0.1.0"

from .core import Options, Result, compress, advise, probe, find_jbig2  # noqa: F401

__all__ = ["Options", "Result", "compress", "advise", "probe", "find_jbig2", "__version__"]
