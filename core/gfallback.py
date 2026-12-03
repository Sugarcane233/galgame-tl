"""第三道兜底：谷歌翻译（Google 免费端点）。

用于 WorkBuddy 和 NVIDIA Nemotron 都翻不出来的句子 —— 实测 The Last Sovereign
剩余 60 条极度露骨的性描写，两边都拒，只有谷歌照翻（它不过滤文学性描写）。

实测要点（2026-11-21，本机 FlClash 代理 127.0.0.1:7890）：
- `translate.googleapis.com/translate_a/single`（client=gtx）**429 限流**，
  重试也没用。
- `clients5.google.com/translate_a/t`（client=dict-chrome-ex）**可用**，
  支持多 `q` 参数批量（4 句 1.88s），返回 `["译文1","译文2",...]`。
- 占位符 `⟨G0⟩`/`⟨G1⟩` 原样保留，人名可以继续走术语表对照。
- 必须走代理：本机直连谷歌全超时。代理从环境变量取，取不到就探 7890。

它是机器翻译，质量低于大模型，所以只在最后一道用，而且**只用它自己翻**，
不覆盖前两道已有的结果。
"""
from __future__ import annotations

import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

# 端点优先级：实测 clients5 稳，gtx 会 429
ENDPOINTS = [
    ("https://clients5.google.com/translate_a/t", "dict-chrome-ex"),
    ("https://translate.googleapis.com/translate_a/single", "gtx"),
]

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# 单次请求的字符上限（GET URL 长度考虑，保守一点）
MAX_CHARS_PER_REQUEST = 3000
MAX_LINES_PER_REQUEST = 20

_PROXY_CACHE: str | None | bool = False   # False = 没探过
# 探不到代理时的缓存过期时间（审计 A2 P1-7）。
#
# 旧实现把「没探到」也永久缓存（`_PROXY_CACHE = None`），之后
# `if _PROXY_CACHE is not False: return ""` 每次都直接返回空。于是：
# 进程启动时 FlClash 还没起来 → 探测失败 → **整个进程生命周期**里谷歌兜底
# 都走直连 → 本机直连谷歌全超时 → 每轮 25s × 3 重试 × 2 端点全打水漂，
# 用户看到的只是「谷歌兜底很慢而且总是失败」。
_SOCKS_WARNED = [False]
_PROXY_RETRY_AFTER = 60.0

# 熔断（2026-12-03 实测：代理没开时每批要空等 2 端点 × 3 轮 × 25s = 150s）
#
# 场景：主人关着 FlClash 跑汉化，所有谷歌请求必然 `URLError: timed out`。
# 脏句一批接一批地走谷歌，每批白等 150 秒 —— 日志里刷几十行 timeout，
# 界面上进度条一动不动。旧实现完全没有熔断，只有「这一批失败就 next」。
#
# 策略：连续 N 次「全端点全轮次都失败且都是网络错」→ 打开熔断，之后
# 直接返回空（上层把它们记 deferred，不再发请求）；过 TTL 自动半开重试一次。
_GF_BREAKER = {
    "fails": 0,          # 连续失败批数
    "open_until": 0.0,   # 熔断到期时间
    "ttl": 0.0,          # 本次熔断时长（每次重开翻倍）
    "proxy": "",         # 上次熔断时的代理状态（用于「代理没变就别再试」）
}
# 有代理时连 3 次全失败才熔断（代理在但网络抖动一下，不必立刻放弃）。
# 无代理时 1 次就熔断 —— 见 translate() 里的 need 计算。
_GF_BREAKER_THRESHOLD = 3
_GF_BREAKER_TTL = 180.0        # 熔断 3 分钟后有机会半开
_PROBE_TIMEOUT = 6             # 无代理时的探测超时（秒）
_GF_BREAKER_TTL_MAX = 1800.0   # 熔断退避上限 30 分钟
_PROXY_FAILED_AT: float = 0.0


def detect_proxy() -> str:
    """找可用的 HTTP 代理。优先环境变量，其次探本机常见端口。"""
    global _PROXY_CACHE, _PROXY_FAILED_AT
    if _PROXY_CACHE is not False and _PROXY_CACHE:
        return _PROXY_CACHE
    if _PROXY_CACHE is False or (time.time() - _PROXY_FAILED_AT) > _PROXY_RETRY_AFTER:
        pass                      # 没探过 / 失败已过 TTL → 往下重探
    else:
        return ""                 # 刚失败过，别每次都撞 0.35s 超时

    for var in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        v = os.environ.get(var, "").strip()
        if v:
            if v.startswith("socks"):
                # urllib 的 ProxyHandler 只认 http(s) 代理，socks5:// 传进去
                # 会直接抛。但要留个痕，否则用户看着 all_proxy 设了却查不出
                # 为什么走直连（审计 A2 P1-7 附带）。
                if _SOCKS_WARNED[0] is False:
                    import sys as _sys
                    print(f"[谷歌兜底] 忽略了 {var}={v}（urllib 不支持 socks 代理），"
                          f"需要 http 代理端口", file=_sys.stderr)
                    _SOCKS_WARNED[0] = True
                continue
            _PROXY_CACHE = v
            return v

    # 环境里没有就探本机代理端口（FlClash 默认 7890）
    for port in (7890, 7891, 1080, 10808, 10809, 8080, 8118, 8888):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.35):
                _PROXY_CACHE = f"http://127.0.0.1:{port}"
                return _PROXY_CACHE
        except OSError:
            continue
    _PROXY_CACHE = None
    _PROXY_FAILED_AT = time.time()
    return ""


def _opener(proxy: str) -> urllib.request.OpenerDirector:
    if proxy:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    else:
        handler = urllib.request.ProxyHandler({})
    return urllib.request.build_opener(handler)


def _parse(raw: str, n: int, log=None) -> list[str]:
    """把谷歌五花八门的返回摊平成 n 条译文。"""
    try:
        d = json.loads(raw)
    except Exception as e:
        # 审计 A2 P2-9：这里原来完全静默，谷歌返回验证码页 / 空体时，
        # 上层只看到「没拿到译文」，分不清是限流还是格式变化。
        if log:
            log(f"  [谷歌] 响应不是 JSON（{type(e).__name__}），前 120 字：{raw[:120]!r}")
        return []

    # clients5 / dict-chrome-ex: ["译1", "译2", ...]
    if isinstance(d, list) and all(isinstance(x, str) for x in d):
        # 全空数组不能算成功（审计 A2 P1-5）：谷歌遇到纯占位符/纯符号的句子
        # 会回 `["", ""]`，旧逻辑 `if got: break` 认为拿到了，把空串当译文
        # 落地，玩家看到空白对话框。
        if not any(x.strip() for x in d):
            return []
        return d

    # translate_a/single: [ [["译1","原1",...], ["译2",...]], ... ]
    # 外层每个 group 对应一个 q 参数，group 内是这句被拆成的若干 segment。
    # 必须**按 group 各自 join**成一句：把全部 segment 摊平再 join 会把
    # N 句译文粘连成一句，句子边界丢失（clients5 429 回退 gtx 时就会这样）。
    if isinstance(d, list) and d and isinstance(d[0], list):
        out = []
        for group in d:
            if not isinstance(group, list):
                continue
            parts = []
            for seg in group:
                if isinstance(seg, list) and seg and isinstance(seg[0], str):
                    parts.append(seg[0])
                elif isinstance(seg, str):
                    parts.append(seg)
            if parts:
                out.append("".join(parts))
        return out

    # 单句对象形式 {"sentences": [{"trans": "..."}]}
    if isinstance(d, dict):
        # 按句返回（审计 A2 P1-5）。旧实现 `return ["".join(out)]` 把 N 句
        # 压成一条，调用方只填第 1 句、其余永久留空。
        out = []
        for s in d.get("sentences") or []:
            if isinstance(s, dict) and isinstance(s.get("trans"), str):
                out.append(s["trans"])
        return out
    return []


def translate(lines: list[str], src_lang: str = "en", dst_lang: str = "zh-CN",
              timeout: int = 25, retries: int = 3, log=None) -> list[str]:
    """批量翻译。返回与 lines 等长的列表，失败的位留空串。"""
    if not lines:
        return []

    # 熔断：代理没开 / 谷歌整段不可达时，不要每批都白等 150 秒。
    now = time.time()
    proxy_now = detect_proxy()
    if now < _GF_BREAKER["open_until"]:
        left = int(_GF_BREAKER["open_until"] - now)
        if log:
            log(f"  [谷歌] 熔断中（{left}s 后自动重试）—— 连续 "
                f"{_GF_BREAKER['fails']} 批全失败，通常是代理没开")
        return [""] * len(lines)
    # 代理状态没变就不要再探：一次探测实测 73 秒（2 个端点各 ~36s，
    # DNS 解析不受 socket timeout 约束），按指数退避每小时还会撞好几次。
    if (_GF_BREAKER["fails"] > 0
            and _GF_BREAKER["proxy"] == proxy_now
            and proxy_now == ""):
        if log:
            log("  [谷歌] 代理仍不可用，跳过（不再重复探测）")
        return [""] * len(lines)

    proxy = proxy_now
    # 没代理不等于一定不通 —— 有些网络直连谷歌是通的。所以不能直接跳过，
    # 但也不能按 25s × 3 轮 × 2 端点 = 150s 硬等：本机实测关掉代理时
    # 每批白等 150 秒，脏句一批接一批，界面上进度条一动不动。
    # 折中：无代理时按「探测」规格跑（短超时 + 单轮），3 次探测失败就熔断。
    no_proxy_probe = not proxy
    if no_proxy_probe:
        timeout = min(timeout, _PROBE_TIMEOUT)
        retries = 1
    opener = _opener(proxy)
    out: list[str] = [""] * len(lines)
    # 本次调用里是否有「服务端有响应」（429/5xx/正常返回都算）。
    # 全是网络层失败才计入熔断计数 —— 单句被拒不该把整条路判死。
    saw_any_response = False

    # 按字符数和条数切片，避免 URL 过长
    chunks: list[tuple[int, int]] = []
    start = 0
    while start < len(lines):
        end, used = start, 0
        while end < len(lines) and end - start < MAX_LINES_PER_REQUEST:
            ln = len(lines[end]) + 1
            if end > start and used + ln > MAX_CHARS_PER_REQUEST:
                break
            used += ln
            end += 1
        chunks.append((start, end))
        start = end

    for ci, (a, b) in enumerate(chunks):
        seg = lines[a:b]
        got: list[str] = []
        for attempt in range(retries):
            for base, client in ENDPOINTS:
                params = [("client", client), ("sl", src_lang), ("tl", dst_lang)]
                if client == "gtx":
                    params.append(("dt", "t"))
                params += [("q", s) for s in seg]
                url = base + "?" + urllib.parse.urlencode(params)
                req = urllib.request.Request(url, headers={
                    "User-Agent": UA,
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                })
                try:
                    with opener.open(req, timeout=timeout) as r:
                        blob = r.read()
                    # 编码口径（审计 A2 P2-10）：上游响应先严格 utf-8，
                    # 失败才降级 replace 并留一条告警 —— 直接 replace 会把
                    # 坏字节变成 U+FFFD 静默写进译文，玩家看到「�」。
                    try:
                        raw = blob.decode("utf-8")
                    except UnicodeDecodeError:
                        if log:
                            log(f"  [谷歌] 响应不是合法 UTF-8（{len(blob)} 字节），按 replace 解码")
                        raw = blob.decode("utf-8", "replace")
                    saw_any_response = True
                    got = _parse(raw, len(seg), log)
                    if got:
                        break
                except urllib.error.HTTPError as e:
                    saw_any_response = True
                    if e.code == 429:
                        # 审计 A2 P2-9：旧实现连限流都不留痕，最后只看到
                        # 「没拿到译文」。每次尝试都记一行，能一眼看出是哪
                        # 个端点在哪一轮被限流。
                        if log:
                            log(f"  [谷歌] {client} HTTP 429（第 {attempt+1}/{retries} 轮），换端点")
                        continue          # 这个端点限流，换下一个
                    if log:
                        log(f"  [谷歌] {client} HTTP {e.code}"
                            f"（第 {attempt+1}/{retries} 轮）")
                    continue
                except Exception as e:
                    if log:
                        log(f"  [谷歌] {client} {type(e).__name__}: {str(e)[:80]}"
                            f"（第 {attempt+1}/{retries} 轮）")
                    continue
            if got:
                break
            time.sleep(1.2 * (attempt + 1))

        if not got:
            if log:
                log(f"  [谷歌] 第 {ci+1}/{len(chunks)} 片（{len(seg)} 句）没拿到译文")
            continue

        # 条数与内容都要核（审计 A2 P1-5）：
        #   - 条数不足：只补前面缺的那部分会**错位**（第 3 句的译文落到第 2 句），
        #     必须整片当失败重发，不能静默少写；
        #   - 原样返回（`txt == seg[i]`）：谷歌对含占位符或纯符号的句子会把
        #     原文吐回来，strip 后相等说明没翻，写进去等于把英文当成品；
        #   - 空串：同上。
        # 三种都算失败，留给下一片 / 上层重试。
        if len(got) != len(seg):
            if log:
                log(f"  [谷歌] 第 {ci+1}/{len(chunks)} 片回 {len(got)}/{len(seg)} 条，"
                    f"条数不符按失败处理（错位风险）")
            continue

        n_bad = 0
        for i, txt in enumerate(got):
            t = (txt or "").strip()
            if not t or t == seg[i].strip():
                n_bad += 1
                continue
            out[a + i] = t
        if n_bad and log:
            log(f"  [谷歌] 第 {ci+1}/{len(chunks)} 片有 {n_bad} 句原样返回/空，留空重试")

    # 熔断计数（按整次调用算，不是按片）：
    #   - 一条译文都没拿到 **且** 上游一次响应都没有 → 网络层不可达，计 1 次；
    #   - 拿到过任何响应 → 路是通的，清零。
    if any(x for x in out):
        _GF_BREAKER["fails"] = 0
        _GF_BREAKER["open_until"] = 0.0
        _GF_BREAKER["ttl"] = 0.0
        _GF_BREAKER["proxy"] = ""
    elif not saw_any_response:
        _GF_BREAKER["fails"] += 1
        # 无代理时一次就熔断：这一趟实测要 73 秒（DNS 解析不受 socket
        # timeout 约束，2 个端点各 ~36s），等到第 3 次就是 220 秒白等。
        need = 1 if no_proxy_probe else _GF_BREAKER_THRESHOLD
        if _GF_BREAKER["fails"] >= need:
            # 指数退避：180s → 360 → 720 → 上限 1800。旧实现固定 180s，
            # 一小时的活里会重探 20 次、白等 20+ 分钟。
            ttl = _GF_BREAKER["ttl"] * 2 if _GF_BREAKER["ttl"] else _GF_BREAKER_TTL
            _GF_BREAKER["ttl"] = min(ttl, _GF_BREAKER_TTL_MAX)
            _GF_BREAKER["open_until"] = time.time() + _GF_BREAKER["ttl"]
            _GF_BREAKER["proxy"] = proxy_now
            if log:
                log(f"  [谷歌] 连续 {_GF_BREAKER['fails']} 次网络不可达，"
                    f"熔断 {int(_GF_BREAKER_TTL)}s。"
                    f"这批句子先保留原文；检查代理（127.0.0.1:7890）后会自动恢复")
    else:
        _GF_BREAKER["fails"] = 0

    return out
