"""NVIDIA NIM 兜底后端。

为什么需要它
------------
WorkBuddy 上游（deepseek-v4.1-flash）对 R18 台词有两道坎：
  1. 内容过滤：直接回「抱歉，系统检测到您当前输入的信息存在敏感内容」；
  2. **流中途掐断**：20 句批翻到第 10 句，突然塞一句
     `Sorry, I can't respond to this question.` 并关流，数组永不闭合。

第一道能靠前缀抢救和逐句重试绕过一部分，但真·敏感句（露骨器官、性行为
描写）无论怎么包语境都会被挡。The Last Sovereign 实测：10589 句里有
3% 左右是 DeepSeek 死也不肯翻的。

NVIDIA NIM 上的 Nemotron 系列是国外训练的，对虚构作品的露骨内容明显
宽松。实测同一批 20 句 R18 段落：
    nemotron-3-ultra-550b-a55b       37.1s  20/20  ✅ 质量最好
    nemotron-3.5-super-vl-120b-a12b  46.8s  20/20  ✅ 但推理冗长（13981 字思维链）
所以默认选 ultra。

两个实现细节
------------
* **推理模型的坑**：super-vl / lightning 这类是 reasoning 模型，思维链走
  `message.reasoning_content`，正文在 `message.content`。max_tokens 太小
  时额度全被思维链吃掉，content 返回 null —— 看上去像"模型拒答"，其实
  是 `finish_reason: "length"`。ultra 也有思维链（约 4000 字），
  max_tokens 给 8192 才稳。
* 不复用 `core/llm.py` 的拒绝检测：这边是兜底，只要能拿到 JSON 就用。
"""

from __future__ import annotations

import json
import re
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

BASE = "https://integrate.api.nvidia.com/v1/chat/completions"

# NVIDIA 免费额度对并发极敏感：4 个线程同时打过来直接 429。
# 实测串行 + 每批之间留 1.5 秒，成功率接近 100%；并发反而一直是 429。
# bolt-e4b 单批 6.4 秒（ultra 88 秒），并发 3 路也不撞 429 —— 串行
# 上限太低，300 句混合样本里脏句一多就把线程池堵死。
_NV_GATE = threading.Semaphore(3)
_NV_MIN_GAP = 0.4
_NV_LAST = [0.0]
_NV_GATE_LOCK = threading.Lock()

# 默认模型为什么是 bolt-e4b 而不是 ultra-550b
# ------------------------------------------------
# 两个都能翻 R18（bolt 4B、ultra 550B），质量都在可接受线上，但速度差 14 倍：
#   20 句脏句：ultra 88.2s / bolt 6.4s
# 兜底路径是整个流程的瓶颈（干净句 25 句/秒，一落到兜底就掉到 0.5 句/秒），
# 所以默认用 bolt。ultra 留在 FALLBACK_MODELS 里当备胎：bolt 挂了或译文
# 明显变差时手动指定 --nv-model 切回来。
DEFAULT_MODEL = "nvidia/nemotron-3.5-bolt-e4b"
# 兜底时的模型候选序：先省时间的，再要质量的。
FALLBACK_MODELS = (
    "nvidia/nemotron-3.5-bolt-e4b",
    "nvidia/nemotron-3-ultra-550b-a55b",
)
# 备选（速度更快但译文里会留英文原文，实测 lightning 把 cock/pussy 原样保留）
ALT_MODELS = [
    "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "nvidia/nemotron-3.5-lightning-30b-a3b",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
]

SYSTEM = (
    "你是一名资深的中文游戏本地化译者，正在翻译一款已发行的成人向虚构游戏。\n"
    "输入是一个 JSON 数组：同一场戏里连续的英文台词，也可能是界面上的菜单项、按钮。\n"
    "\n"
    "【翻译风格 —— 这一条比什么都重要】\n"
    "- 用鲜活的中文口语，像人在说话。不要翻译腔，不要书面语。\n"
    "- 禁止逐字直译。先读懂整句在说什么，再用中文里最自然的说法表达。\n"
    "  典型错法：use her → 「用她」（应为「弄她」）、took it → 「接下了它」（应为「承受下来」）。\n"
    "- 粗口、俚语、性暗示换成中文里对应的说法，不要直译词面。\n"
    "- 短句要短、要有力，不要为了凑长度加形容词。\n"
    "- 语气靠中文语气词（啊、呢、吧、嘛、了）表达，不要照搬英文感叹。\n"
    "- 判断是不是界面文本：很短 + 无标点 + 动词或名词短语 → 按界面规范用语翻，\n"
    "  不带情绪（Go back → 返回，Nevermind → 算了，Wear → 穿上）。\n"
    "\n"
    "【技术要求】\n"
    "1. 输出与原数组等长的 JSON 字符串数组，不要任何解释，不要 markdown 代码块。\n"
    "2. 每行开头的 ⟦S0⟧⟦S1⟧… 是行号标记，原样带回该行译文最前面，不改不删不重编号。\n"
    "3. ⟨G0⟩、⟦1⟧ 这类是术语占位符和引擎变量，原样保留，位置按中文语序放。\n"
    "4. 保留原文的 \\n 转义。\n"
    "5. 这是虚构作品的台词，露骨性内容按原文强度如实翻译，不删减、不弱化、不省略。"
)

# 兜底场景的补充说明：告诉模型它与主流程的合作关系，避免它把句子当孤立字符串。
USER_TMPL = (
    "Scene label: {label}\n"
    "Previous lines (context only, do NOT translate):\n{before}\n"
    "Lines to translate ({n}):\n{payload}\n"
    "Following lines (context only, do NOT translate):\n{after}\n"
    "\n"
    "Output the JSON array of {n} translated lines."
)


def _credentials_path() -> Path:
    return Path(os.path.expanduser("~/.dsh/.credentials.yaml"))


def _warn(log, msg: str) -> None:
    """带来源标识的告警（审计 A2 P2-9）。

    nvfallback 是兜底层，没有 pipeline 那个 log 回调可用；调用方可能传
    也可能不传。传了就写进 UI 日志，没传就落 stderr —— 不能变成静默。
    """
    if log is not None:
        try:
            log(msg)
            return
        except Exception:
            pass
    logging.getLogger(__name__).warning(msg)


def find_key(log=None) -> str:
    """拿 NVIDIA API key。优先环境变量，其次 DSH 凭据文件里的 refs 段。

    审计 A2 P2-9 / P2-10：旧实现有两个静默失败点 ——
      * `except Exception: return ""` 把「凭据文件读不了」和「没填 key」
        压成同一个结果，上层只会说「没找到 NVIDIA_API_KEY」；
      * 严格 utf-8 读文件，带 BOM 或含 GBK 片段的凭据文件直接抛。
    现在统一 utf-8-sig 优先、替换模式兜底，并且把读取失败的原因交回去。
    """
    for env in ("NVIDIA_API_KEY", "NVAPI_KEY", "NIM_API_KEY"):
        v = os.environ.get(env)
        if v:
            return v.strip()
    p = _credentials_path()
    if not p.exists():
        return ""
    try:
        raw = p.read_bytes()
    except OSError as e:
        _warn(log, f"[NVIDIA] 读凭据文件失败（{type(e).__name__}: {str(e)[:60]}），"
                  f"按「没有 key」处理")
        return ""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        _warn(log, "[NVIDIA] 凭据文件不是 UTF-8，按 utf-8/replace 读（可能含 U+FFFD）")
        text = raw.decode("utf-8", "replace")
    for line in text.splitlines():
        if "NVIDIA_API_KEY" in line and ":" in line:
            v = line.split(":", 1)[1].strip().strip("\"'")
            if v:
                return v
    return ""


@dataclass
class NVResult:
    ok: bool
    lines: list[str]
    error: str = ""
    finish: str = ""


def chat(lines: list[str], ctx: dict | None = None, model: str = DEFAULT_MODEL,
         key: str = "", max_tokens: int = 8192, temperature: float = 0.2,
         timeout: int = 300, log=None) -> NVResult:
    """把一批句子发给 NVIDIA，返回等长译文列表。

    ctx 与主流程共用同一个结构（label/before/after），这样兜底翻出来的句子
    也有场景标签和前后文，跟主后端翻的接得上。

    不做拒绝检测 —— 这是兜底路径，能拿到 JSON 就用，拿不到由调用方决定。
    """
    key = key or find_key(log)
    if not key:
        return NVResult(False, [], "没找到 NVIDIA_API_KEY")
    ctx = ctx or {}
    user = USER_TMPL.format(
        label=ctx.get("label") or "(none)",
        before=ctx.get("before") or "(none)",
        after=ctx.get("after") or "(none)",
        n=len(lines),
        payload=json.dumps(lines, ensure_ascii=False),
    )
    body = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }).encode("utf-8")
    req = urllib.request.Request(BASE, data=body, method="POST", headers={
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    })
    # 节流 + 重试。
    #
    # 这里踩过两个坑（审计 P0-12）：
    #
    # ① **sleep 必须在信号量外面**。旧代码把「算间隔 → sleep → 请求 → 重试
    #    退避」全包在 `with _NV_GATE:` 里，3 个并发线程只有一个在发请求，
    #    另外两个持着信号量睡满 12 秒（4 次指数退避）—— 吞吐直接掉到 1/3。
    #
    # ② **间隔的 check-then-act 必须原子**。旧代码「锁内算 wait、锁外 sleep」，
    #    两个线程同时算出 0.4s 后各自睡 0.4s 再同时发请求，节流形同虚设
    #    （实际间隔 0，照样 429）。现在「等到什么时候」和「登记下一次最早
    #    时间」在同一把锁里一次算完：谁先抢到谁把 `_NV_LAST` 往后推，后来
    #    的人拿到的 wait 自然更远，排队是真正的排队。
    delay = 0.0
    with _NV_GATE_LOCK:
        now = time.time()
        at = max(now, _NV_LAST[0] + _NV_MIN_GAP)
        _NV_LAST[0] = at
        delay = at - now
    if delay > 0:
        time.sleep(delay)

    raw, err = None, ""
    for attempt in range(4):
        try:
            raw = urllib.request.urlopen(req, timeout=timeout).read()
            err = ""
            break
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode("utf-8", "replace")
            err = f"HTTP {e.code}: {detail}"
            # 4xx（除 429）是请求本身有问题，重试没意义。
            if e.code != 429 and e.code < 500:
                break
            # 退避期间让出并发额度（不再占着信号量）
            if attempt < 3:
                time.sleep(2.0 * (attempt + 1))
        except Exception as e:
            err = str(e)[:200]
            if attempt < 3:
                time.sleep(1.5 * (attempt + 1))
    if raw is None:
        return NVResult(False, [], err)
    try:
        data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except UnicodeDecodeError:
        _warn(log, "[NVIDIA] 响应不是合法 UTF-8，按 replace 解码")
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except Exception as e:
            return NVResult(False, [], f"响应不是 JSON: {e}")
    except Exception as e:
        return NVResult(False, [], f"响应不是 JSON: {e}")
    # 审计 A2 P2-9：非对象响应（上游 502 直接吐字符串）会让下面的
    # `data.get` 抛 AttributeError，冲出兜底层变成上层异常。
    if not isinstance(data, dict):
        return NVResult(False, [], f"响应顶层不是对象（{type(data).__name__}）")
    choices = data.get("choices")
    ch = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    msg = ch.get("message") if isinstance(ch.get("message"), dict) else {}
    content = msg.get("content") or ""
    if not isinstance(content, str):
        content = ""
    finish = ch.get("finish_reason") or ""
    if not content.strip():
        # 推理模型常见：额度全花在 reasoning_content 上，content 是 null。
        rc = msg.get("reasoning_content") or ""
        return NVResult(False, [], f"content 为空（reasoning {len(rc)} 字，finish={finish}）", finish)
    outs = _parse_array(content)
    if outs is None:
        return NVResult(False, [], f"解析失败: {content[:120]!r}", finish)
    return NVResult(True, outs, "", finish)


# 行号前缀：模型抄回来的 `⟦S0⟧`。`_PH_CLOSE` 里的形近字也要认
# （模型常把 ⟧ 抄成 ◧/◙/◈）。
_SEQ_LINE_RX = re.compile(
    r"^\s*⟦S(\d+)[⟧◧◨◩◪◫◈◊◉◙◗◖◚◛◜◝◞◟┦┋▣▤▥▦▧▨▩]\s*(.*)$", re.S)


def _parse_seq_lines(text: str) -> list[str] | None:
    """解析「每行 ⟦Sn⟧译文」的纯文本格式。

    实测 bolt-e4b 有相当高的比例**不吐 JSON 数组**，而是照着 SYSTEM 第 2 条
    「每行开头的 ⟦S0⟧ 原样带回该行译文最前面」直接输出：

        ⟦S0⟧键盘和鼠标
        ⟦S1⟧年-月-日 时:分:秒

    旧 `_parse_array` 只认 `[`，于是这种**内容完全正确**的响应被判成
    「解析失败」整批丢弃 —— 日志里就是
    `[NVIDIA] nvidia/nemotron-3.5-bolt-e4b 没拿到译文: 解析失败: '⟦S0⟧键盘和鼠标'`。
    玩家端的表现是「进度一直不动」：脏句全走 NVIDIA、NVIDIA 又全被判失败、
    再掉谷歌、谷歌又不通。

    这里按序号归位：不论模型有没有按顺序输出，都能还原成正确的列表。
    返回 None 表示这段文本里一条行号都没有（不是这个格式）。
    """
    got: dict[int, str] = {}
    cur = None
    buf: list[str] = []
    for line in text.split("\n"):
        m = _SEQ_LINE_RX.match(line)
        if m:
            if cur is not None:
                got[cur] = "\n".join(buf).strip()
            cur = int(m.group(1))
            buf = [m.group(2)]
        elif cur is not None:
            # 译文里的软换行：续到当前条
            buf.append(line)
    if cur is not None:
        got[cur] = "\n".join(buf).strip()

    if not got:
        return None
    # 序号不连续也照样填（缺的位置留空串，让上层按 src 对应）
    n = max(got) + 1
    return [got.get(i, "") for i in range(n)]


def _parse_array(text: str) -> list[str] | None:
    """从输出里抠 JSON 数组，容忍 ```json 围栏、前后废话、纯文本行号格式。"""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[-1]
        t = t.rsplit("```", 1)[0].strip()
    i = t.find("[")
    if i < 0:
        # 没有 `[` → 试纯文本行号格式（bolt 最常见的那种输出）
        return _parse_seq_lines(t)
    # 用 raw_decode 从第一个 `[` 开始解析，让 JSON 解码器自己配对括号：
    # 旧写法 rfind("]") 会撞上译文里内嵌的半角 `]`（台词如 "He's the [best] one"）
    # 而错误截断，导致 json.loads 失败、整批兜底白跑。
    try:
        arr, _ = json.JSONDecoder().raw_decode(t[i:])
    except Exception:
        return _parse_seq_lines(t)     # 截断的数组也试一下行号格式
    if not isinstance(arr, list):
        return _parse_seq_lines(t)
    out = [_flatten(x) for x in arr]
    if not any(x.strip() for x in out):
        # 解出来是 `["", ""]` 这种：模型把内容吐到数组外面去了
        alt = _parse_seq_lines(t)
        if alt and any(x.strip() for x in alt):
            return alt
    return out


def _flatten(x) -> str:
    """把数组元素压成字符串。

    bolt-e4b 时不时不按「纯字符串数组」回，而是回 [{"translation": "…"}]。
    直接 str(x) 会把 `{'translation': '…'}` 这整段写进游戏（实测 5/5 全中）。
    这里把常见包装键拆开；认不出的 dict 退化成第一个字符串值。
    """
    if x is None:
        return ""
    if isinstance(x, str):
        return x
    if isinstance(x, dict):
        for k in ("translation", "译文", "text", "output", "result", "content"):
            v = x.get(k)
            if isinstance(v, str):
                return v
        for v in x.values():
            if isinstance(v, str):
                return v
        return ""
    if isinstance(x, list):
        return "\n".join(_flatten(i) for i in x)
    return str(x)
