"""简体化清洗：把模型偶尔输出的繁体、港台字形/词汇统一成大陆简体。

为什么需要：deepseek-v4.1-flash 在中文长句里偶尔会滑到繁体（「開始」「發出」
「輕柔」），实测 The Last Sovereign 8483 条译文里 **1047 条（12.3%）** 混了
繁体字。不改不影响阅读，但同一段对话里简繁交错很难看。

做法：用 `zhconv` 的 `zh-cn` 档（不只转字形，也转词汇：软体→软件、网路→网络）。
本机没有 opencc，`pip` 也被裁掉了 venv 里的副本，装包走 `uv pip install`。

安全边界：
- 只处理汉字，ASCII（`\\V[1]`、`%1`、`\\n`、`[name]`、`{i}`）原样保留。
- 已 unmask 的译文里不该再有 `⟨G0⟩` 占位符；万一有也照样保留（非汉字）。
- 空串、纯 ASCII 直接跳过，不做无谓处理。
"""
from __future__ import annotations

import re

# 覆盖面必须够宽（A1 P2-11）：只收基本区时，扩展 B（𠀀-𪛿，罕用字/异体字）
# 和兼容补充区的繁体串会被 `has_cjk` 判成「没有汉字」直接跳过转换，
# 整句保持繁简混排。范围只用于「要不要送 zhconv」的判断，放宽没有副作用。
_CJK = re.compile(
    "[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
    "\U00020000-\U0002a6df\U0002a700-\U0002ebef"
    "\U0002f800-\U0002fa1f]")

_conv = None
_conv_err = ""


def _get():
    """惰性加载 zhconv。装不上就返回 None，调用方降级。"""
    global _conv, _conv_err
    if _conv is not None:
        return _conv
    # 失败**不能永久缓存**（A1 P2-11）：旧实现 `_conv_err` 一旦设置就再也
    # 不重试 import，运行时补装 zhconv 后本轮余下所有译文照样不洗。
    # 这里每次调用重试 import（import 失败有 sys.modules 负缓存，开销很小）。
    try:
        import importlib
        import zhconv as _z
        _conv = _z
        _conv_err = ""
    except Exception as e:
        _conv_err = str(e)[:120]
        _conv = None
    return _conv


def reset() -> None:
    """清掉加载失败标记，强制下次重新 import（A1 P2-11）。"""
    global _conv, _conv_err
    _conv = None
    _conv_err = ""


def available() -> tuple[bool, str]:
    """(能用吗, 说明)。GUI/CLI 用它在启动时提示。"""
    z = _get()
    if z is None:
        return False, f"缺 zhconv（{_conv_err}）；装法：uv pip install zhconv"
    return True, "zhconv " + getattr(z, "__version__", "")


def has_cjk(s: str) -> bool:
    return bool(s) and bool(_CJK.search(s))


def to_simplified(s: str) -> str:
    """单条繁→简。没有汉字或没装库时原样返回。"""
    if not s or not has_cjk(s):
        return s
    z = _get()
    if z is None:
        return s
    try:
        return z.convert(s, "zh-cn")
    except Exception as e:
        # 单条转换失败要有**可查记录**（A1 P2-11）：旧实现静默 return s，
        # 一批译文繁简混排而日志上一个字都没有，只能靠肉眼发现。
        global _conv_err
        _conv_err = f"convert 失败（{type(e).__name__}: {str(e)[:80]}）"
        return s


def _split_ctrl(text: str) -> list[tuple[bool, str]]:
    """把字符串切成 [(是不是控制码, 片段)]。

    为什么要切（审计 A1 P1-9）
    -------------------------
    RPG Maker 的控制码里**可以带文字参数**，例如把文字颜色设成某个中文名，
    或者用花括号做变量插值。这些都是**游戏引擎的 key**，必须逐字节保持原样。
    旧实现把整串丢给 zhconv，繁体参数会被改成简体，游戏查不到这个 key，
    显示成空白或直接报错。

    所以按控制码切成片段，只对「非控制码」的片段做简繁转换。
    """
    # 覆盖 RPG Maker / Ren'Py 常见的几种反斜杠命令、花括号、尖括号标记。
    # 不把普通方括号算进来 —— 太宽，会把台词里的 [笑] 也当控制码。
    tokens = re.split(r"(\\[A-Za-z]+\[[^\]]*\]|\\[A-Za-z]+<[^>]*>|\{[^{}]*\})", text)
    out: list[tuple[bool, str]] = []
    for i, tok in enumerate(tokens):
        if not tok:
            continue
        # split 带捕获组时，奇数位就是匹配到的分隔符
        out.append((i % 2 == 1, tok))
    return out


def _simplify_outside_ctrl(text: str) -> str:
    """只转控制码之外的部分。"""
    parts = []
    for is_ctrl, seg in _split_ctrl(text):
        parts.append(seg if is_ctrl else to_simplified(seg))
    return "".join(parts)


def clean_mapping(mapping: dict[str, str], log=None) -> tuple[dict[str, str], int]:
    """批量清洗 {原文: 译文}，返回 (新字典, 改了几条)。

    只改**译文**，原文永远不动 —— 原文是回填时的 key，动了就对不上游戏数据。
    译文里的控制码参数同样不动（见 `_split_ctrl`）。
    """
    out: dict[str, str] = {}
    changed = 0
    failed = 0
    for k, v in mapping.items():
        if not isinstance(v, str):
            out[k] = v
            continue
        nv = _simplify_outside_ctrl(v)
        if nv != v:
            changed += 1
        elif has_cjk(v) and _get() is None:
            failed += 1
        out[k] = nv
    if log and changed:
        log(f"  简体化清洗：{changed}/{len(mapping)} 条含繁体，已转换")
    if log and failed:
        log(f"  简体化清洗：{failed} 条含汉字但未转换（{_conv_err}）")
    return out, changed
