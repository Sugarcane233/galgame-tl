"""WorkBuddy 直连后端。

为什么不用插件那个回环网关：网关的 Bearer 是插件进程内
`randomBytes(32).toString("base64url")` 生成的，不落盘、不写配置，
进程一重启就换一把新的，外部工具根本拿不到（想拿只能在进程内存里捞，
而 /proc/PID/mem 被 ptrace_scope=1 挡住）。

但凭据本身是落盘的：`~/.dsh/workbuddy-vault/<region>/<accountId>.json`
里就有 accessToken / refreshToken / domain。拿着它直接打上游
`https://www.codebuddy.cn/v2/chat/completions` 就行——这正是插件内部
做的事，只是绕过了那层自签的 token。

上游三个必须知道的规矩（都是实测出来的）：
1. **只支持流式**：`stream:false` 会被 400 拒掉，`code:11101
   Non-stream chat request is currently not supported`。
2. 请求头身份要对得上，否则 401/403：X-User-Id、X-Domain、X-Product、
   X-IDE-Name/Type/Version、X-Conversation-* 三件套，以及 UA
   `CLI/<ver> CodeBuddy/<ver>`。
3. 答案在 SSE 的 `delta.content` 里；思考过程在 `delta.reasoning_content`，
   两者必须分开取，否则会把思维链当成译文写进游戏。

accessToken 会过期（响应里的 `expiresAt`）。过期就用 refreshToken 打
`/v2/plugin/auth/token/refresh` 换，换到的新 token 只在本进程里用，
不写回 vault（避免和插件抢着写同一个文件）。
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

log = logging.getLogger(__name__)

CN_BASE = "https://www.codebuddy.cn"
# 审计 A2 P2-3：原来这里写的是两个 base，但 `Account.base` 只取 `[0]`，
# 第二个（https://www.codebuddy.ai）从来没被请求过一次 —— 主域名故障时
# global 账号就是全挂，而且没有任何回退。与其留一个永远走不到的死代码，
# 不如显式只留一个（删除 www.codebuddy.ai：实测该域名的 cert/路由
# 与 workbuddy.ai 不是同一套，请求会落到 401/404，等于没有回退价值）。
GLOBAL_BASES = ("https://www.workbuddy.ai",)
UA = "CLI/2.63.2 CodeBuddy/2.63.2"
CLIENT_NAME = "WorkBuddy"
CLIENT_VERSION = "2.63.2"


def vault_dir() -> Path:
    return Path(os.environ.get("WORKBUDDY_VAULT_DIR") or (Path.home() / ".dsh" / "workbuddy-vault"))


@dataclass
class Account:
    account_id: str
    nickname: str
    uid: str
    domain: str
    access_token: str
    refresh_token: str
    expires_at: int = 0
    path: Optional[Path] = None

    @property
    def region(self) -> str:
        d = (self.domain or "").lower()
        return "cn" if d.endswith("codebuddy.cn") else "global"

    @property
    def base(self) -> str:
        return CN_BASE if self.region == "cn" else GLOBAL_BASES[0]

    @property
    def host(self) -> str:
        """请求头里用的主机名（审计 A2 P2-3）。

        旧实现 `Origin` / `Referer` 拼的是 vault 里的 `domain`，而上游请求
        打的是 `base` —— 两者不是同一台主机时身份头对不上，直接 401/403。
        现在统一从 `base` 取 netloc，`Origin` / `Referer` / `X-Domain`
        三处必然一致；`domain` 只用来判 region。
        """
        return urllib.parse.urlparse(self.base).netloc or self.domain

    def expired(self, skew: int = 120) -> bool:
        return bool(self.expires_at) and time.time() > self.expires_at - skew

    def label(self) -> str:
        return f"{self.nickname or self.account_id}（{self.region}）"


def _load_one(p: Path) -> tuple[Optional[Account], str]:
    """读一个 vault 文件。返回 (账号, 失败原因)；成功时原因为空串。

    审计 A2 P2-8 / P2-9：旧实现在 `tok` 为空时直接 `return None`，
    `discover_accounts` 静默跳过 —— 用户看到的是「没有可用账号」，
    分不清是没登录过还是文件坏了。现在把具体缺哪个字段交回上层汇总。
    """
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig", errors="replace"))
    except Exception as e:
        return None, f"{p.parent.name}/{p.name}: 不是合法 JSON（{type(e).__name__}）"
    if not isinstance(d, dict):
        return None, f"{p.parent.name}/{p.name}: 顶层不是对象（{type(d).__name__}）"
    auth = d.get("auth") if isinstance(d.get("auth"), dict) else {}
    acc = d.get("account") if isinstance(d.get("account"), dict) else {}
    tok = auth.get("accessToken") or ""
    if not isinstance(tok, str) or not tok.strip():
        return None, f"{p.parent.name}/{p.name}: 缺 auth.accessToken"
    if not acc:
        return None, f"{p.parent.name}/{p.name}: 缺 account 段"
    uid = str(acc.get("uid") or "").strip()
    if not uid:
        # 空的 X-User-Id 一定会被上游 401，与其发一个注定失败的请求，
        # 不如在这里说清楚缺什么。
        return None, f"{p.parent.name}/{p.name}: 缺 account.uid"
    domain = str(auth.get("domain") or "").strip()
    if not domain:
        domain = "www.codebuddy.cn"
        log.warning("[wb] %s/%s 缺 auth.domain，按 %s 处理", p.parent.name, p.name, domain)
    rtok = str(auth.get("refreshToken") or "").strip()
    if not rtok:
        # 没有 refreshToken 不代表不能用（token 没过期就能直接打），只提示。
        log.warning("[wb] %s/%s 缺 auth.refreshToken：accessToken 过期后无法自动续期",
                    p.parent.name, p.name)
    return Account(
        account_id=str(d.get("accountId") or p.stem),
        nickname=str(acc.get("nickname") or ""),
        uid=uid,
        domain=domain,
        access_token=tok,
        refresh_token=rtok,
        expires_at=int(auth.get("expiresAt") or 0),
        path=p,
    ), ""


def discover_accounts() -> list[Account]:
    """扫 vault，按刷新时间从新到旧列出可用账号。"""
    root = vault_dir()
    out: list[Account] = []
    if not root.is_dir():
        log.warning("[wb] vault 目录不存在：%s（没登录过 WorkBuddy？）", root)
        return out
    skipped: list[str] = []
    try:
        files = sorted(root.glob("*/*.json"), key=lambda x: x.stat().st_mtime, reverse=True)
    except OSError as e:
        log.warning("[wb] 扫 vault 失败：%s: %s", type(e).__name__, e)
        return out
    for p in files:
        a, why = _load_one(p)
        if a is not None:
            out.append(a)
        elif why:
            skipped.append(why)
    if skipped:
        # 一次汇总，不逐条刷屏（审计 A2 P2-8 / P2-9）。
        log.warning("[wb] 跳过 %d 个 vault 账号：%s", len(skipped), "；".join(skipped[:6]))
    return out


def _headers(acc: Account, stream: bool) -> dict:
    def u() -> str:
        return str(uuid.uuid4())

    host = acc.host
    h = {
        "Accept": "text/event-stream" if stream else "application/json",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": f"https://{host}",
        "Referer": f"https://{host}/",
        "User-Agent": UA,
        "Content-Type": "application/json",
        "X-User-Id": acc.uid,
        "X-No-Enterprise-Id": "1",
        "X-Domain": host,
        "X-Product": CLIENT_NAME,
        "X-Agent-Purpose": "conversation",
        "X-IDE-Name": CLIENT_NAME,
        "X-IDE-Type": CLIENT_NAME,
        "X-IDE-Version": CLIENT_VERSION,
        "X-CodeBuddy-Request": "1",
        "Accept-Language": "zh-CN",
        "X-Conversation-ID": u(),
        "X-Conversation-Request-ID": u(),
        "X-Conversation-Message-ID": u(),
        "Authorization": "Bearer " + acc.access_token,
    }
    return h


def _decode_json(raw: bytes, where: str) -> object:
    """上游响应统一解码口径（审计 A2 P2-4 / P2-10）。

    旧实现 `r.read().decode("utf-8")` 是严格模式：响应里夹一个坏字节
    （代理注入、被截断的多字节序列）就抛 UnicodeDecodeError，整个刷新 /
    模型目录直接失败。这里先严格 utf-8，失败再 utf-8/replace 并告警，
    保证「能读到 JSON 就用」，而不是「一个坏字节全丢」。
    """
    try:
        return json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError:
        log.warning("[wb] %s 响应不是合法 UTF-8（%d 字节），按 replace 解码", where, len(raw))
        return json.loads(raw.decode("utf-8", "replace"))


def refresh(acc: Account, timeout: int = 30) -> Account:
    """换新 accessToken（只在本进程内，不写回磁盘）。"""
    if not acc.refresh_token:
        raise RuntimeError("这个账号没有 refreshToken，去 WorkBuddy 重新登录")
    req = urllib.request.Request(
        f"{acc.base}/v2/plugin/auth/token/refresh",
        data=b"",
        method="POST",
        headers={
            "Authorization": "Bearer " + acc.access_token,
            "X-Refresh-Token": acc.refresh_token,
            "Content-Type": "application/json",
            "User-Agent": UA,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        # 审计 A2 P2-4：旧实现不读 HTTPError 的 detail，401/403 和网络故障
        # 在上层看起来一模一样。
        detail = e.read()[:400].decode("utf-8", "replace")
        log.warning("[wb] refresh HTTP %s：%s", e.code, detail)
        raise RuntimeError(f"refresh HTTP {e.code}: {detail}") from None
    try:
        env = _decode_json(raw, "refresh")
    except Exception as e:
        raise RuntimeError(f"refresh 响应无法解析（{type(e).__name__}）: {raw[:200]!r}") from None
    if not isinstance(env, dict):
        raise RuntimeError(f"refresh 响应不是对象（{type(env).__name__}）")
    if env.get("code") not in (0, None):
        raise RuntimeError(f"刷新失败: {env.get('msg') or env}")
    data = env.get("data")
    if not isinstance(data, dict):
        data = {}
    tok = data.get("accessToken") or ""
    if not isinstance(tok, str) or not tok:
        raise RuntimeError("刷新成功但没返回 accessToken，去 WorkBuddy 重新登录")
    out = Account(**{**acc.__dict__})
    out.access_token = tok
    if isinstance(data.get("refreshToken"), str) and data["refreshToken"]:
        out.refresh_token = data["refreshToken"]
    if isinstance(data.get("expiresIn"), int) and data["expiresIn"] > 0:
        out.expires_at = int(time.time()) + data["expiresIn"]
    return out


def chat_stream(acc: Account, model: str, messages: list[dict],
                max_tokens: int = 4096, temperature: float = 0.3,
                timeout: int = 180) -> Iterator[tuple[str, str]]:
    """发一次流式请求，逐条 yield (kind, text)，kind 是 content / reasoning / usage。"""
    body = json.dumps({
        "model": model,
        "messages": messages,
        "stream": True,          # 上游只认流式
        "max_tokens": max_tokens,
        "temperature": temperature,
    }).encode("utf-8")
    # 流是否正常收尾（见到 [DONE]）。上游掐断时应视为失败而不是「半句译文」。
    saw_done = False
    req = urllib.request.Request(f"{acc.base}/v2/chat/completions", data=body,
                                 method="POST", headers=_headers(acc, True))
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        detail = e.read()[:600].decode("utf-8", "replace")
        raise RuntimeError(f"上游 HTTP {e.code}: {detail}") from None
    bad_lines = 0
    for raw in resp:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            saw_done = True
            break
        try:
            obj = json.loads(data)
        except Exception:
            bad_lines += 1
            continue
        # 审计 A2 P2-4：SSE 的 data 行可能是合法 JSON 却不是对象（上游出错时
        # 会直接吐一个字符串/数组），旧实现的 `obj.get("usage")` 会抛
        # AttributeError 冲出 chat_stream，把整个流打成异常。
        if not isinstance(obj, dict):
            bad_lines += 1
            continue
        usage = obj.get("usage")
        if isinstance(usage, dict) and usage:
            yield "usage", json.dumps(usage, ensure_ascii=False)
        choices = obj.get("choices")
        if not isinstance(choices, list):
            continue
        for ch in choices:
            if not isinstance(ch, dict):
                continue
            delta = ch.get("delta")
            if not isinstance(delta, dict):
                continue
            rc = delta.get("reasoning_content")
            if isinstance(rc, str) and rc:
                yield "reasoning", rc
            ct = delta.get("content")
            if isinstance(ct, str) and ct:
                yield "content", ct
    if bad_lines:
        log.warning("[wb] 本次流里有 %d 个 data 行无法解析为 JSON 对象（已跳过）", bad_lines)
    # 把「有没有见到 [DONE]」作为最后一条事件交出去 —— 生成器没法返回值，
    # 上层 `chat()` 要能区分「正常收尾」和「被掐断」。
    yield "done", "1" if saw_done else "0"


def chat(acc: Account, model: str, messages: list[dict],
         max_tokens: int = 4096, temperature: float = 0.3, timeout: int = 180) -> str:
    """收完整个流，只返回 content（不含思维链）。"""
    parts: list[str] = []
    usage: dict = {}
    saw_done = False
    for kind, text in chat_stream(acc, model, messages, max_tokens, temperature, timeout):
        if kind == "content":
            parts.append(text)
        elif kind == "usage":
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    usage = parsed
            except Exception:
                # 审计 A2 P2-9：usage 只是统计信息，解析失败不影响译文，
                # 但也不能完全无声 —— 留一条 debug 便于排查计费异常。
                log.debug("[wb] usage 行解析失败（已忽略）：%r", text[:120])
        elif kind == "done":
            saw_done = text == "1"
    out = "".join(parts).strip()
    # 流没收尾就断了（实测上游掐断、代理超时、进程被杀都会这样）：
    # 这时候 `out` 是半句台词，直接当译文交给上层就是「半截话进游戏」。
    # 抛异常让上层按失败处理，交给下一轮/下一道兜底重来。
    if not saw_done:
        raise RuntimeError(
            f"SSE 流未收到 [DONE] 就结束（已收 {len(out)} 字，疑上游掐断）")
    return out


# 模型目录的两条路：`/v3/config` 是 app 渠道的文档（带促销标记，
# 但模型 id 是 app 侧的 auto/hy3/glm-* 那套）；`/v2/enterprises/personal/models`
# 是 CLI 渠道的 roster，id 才是 chat 接口真正认的那些（hy4free/hy4std/…）。
# 取并集，CLI 那份排前面。
MODEL_PATHS = ("/v2/enterprises/personal/models", "/v3/config")


def _mult_from_doc(doc: object) -> dict[str, float]:
    """从模型目录里抽「积分倍率」：{模型 id: 倍率}。

    上游在 models[].credits 里写 `x0.11 credits` / `x0.17` 这样的字符串。
    这是**计费倍率**，直接决定同样的活儿烧多少钱：
        glm-5.3-flash        x0.08
        deepseek-v4.1-flash  x0.11   ← 当前主模型
        deepseek-v4-flash    x0.17   ← 贵 55%
        deepseek-v4-pro      x0.51
        kimi-k3-1            x1.62   ← 贵 14.7 倍

    拿去排序降级链比自己拍脑袋强：原来「同代优先」把 v4-flash 排在
    glm-5.3-flash 前面，主模型一耗尽就掉进又贵又慢那个。

    结构不认识 / 没这个字段时返回空 dict，调用方不能假设它有值。
    """
    if not isinstance(doc, dict):
        return {}
    models = doc.get("models")
    if not isinstance(models, list):
        return {}
    out: dict[str, float] = {}
    for m in models:
        if not isinstance(m, dict):
            continue
        mid = m.get("id")
        if not isinstance(mid, str) or not mid:
            continue
        raw = m.get("credits")
        if raw is None:
            continue
        hit = re.search(r"(\d+(?:\.\d+)?)", str(raw))
        if hit:
            try:
                out[mid] = float(hit.group(1))
            except ValueError:
                continue
    return out


def list_model_info(acc: Account, timeout: int = 30) -> dict[str, float]:
    """读模型倍率表。失败返回空 dict（倍率只用于排序和日志，拿不到照跑）。"""
    for path in MODEL_PATHS:
        try:
            req = urllib.request.Request(acc.base + path, headers={
                "Authorization": "Bearer " + acc.access_token,
                "User-Agent": "WorkBuddy/" + CLIENT_VERSION,
                "Accept": "application/json",
                "X-Domain": acc.host,
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = _decode_json(r.read(), f"模型倍率 {path}")
        except Exception as e:
            log.debug("[wb] 读倍率失败 %s: %s", path, str(e)[:80])
            continue
        inner = data.get("data") if isinstance(data, dict) else None
        doc = inner if isinstance(inner, dict) else data
        got = _mult_from_doc(doc)
        if got:
            return got
    return {}


def _models_from_doc(doc: object) -> list[str]:
    """从一个目录文档里抽 id；结构不认识就返回空列表。"""
    if not isinstance(doc, dict):
        return []
    models = doc.get("models")
    if not isinstance(models, list):
        return []
    out = []
    for m in models:
        if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]:
            out.append(m["id"])
    return out


def list_models(acc: Account, timeout: int = 30) -> list[str]:
    """读上游模型目录（和插件同一个来源）。

    审计 A2 P2-4：旧实现 `except Exception: continue` 把所有失败（HTTP 401 /
    超时 / 结构变化 / 编码错误）压成一句静默 `return []`，`data` 是 list 时
    还会在 `doc.get` 上抛 AttributeError 一起被吞。调用方（app.py / llm.py）
    指望它不抛，所以这里仍然返回列表，但每个 path 的失败原因都记一条。
    """
    seen: list[str] = []
    fails: list[str] = []
    for path in MODEL_PATHS:
        url = acc.base + path
        try:
            req = urllib.request.Request(url, headers={
                "Authorization": "Bearer " + acc.access_token,
                "User-Agent": "WorkBuddy/" + CLIENT_VERSION,
                "Accept": "application/json",
                "X-Domain": acc.host,
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = _decode_json(r.read(), f"模型目录 {path}")
        except urllib.error.HTTPError as e:
            fails.append(f"{path}: HTTP {e.code}")
            continue
        except Exception as e:
            fails.append(f"{path}: {type(e).__name__}: {str(e)[:60]}")
            continue
        if not isinstance(data, dict):
            # `data` 是 list 时旧代码会 `doc.get("models")` → AttributeError，
            # 然后被外层 except 一起吞掉，看起来像「这个渠道没有模型」。
            fails.append(f"{path}: 顶层是 {type(data).__name__} 不是对象")
            continue
        inner = data.get("data")
        doc = inner if isinstance(inner, dict) else data
        ids = _models_from_doc(doc)
        if not ids:
            fails.append(f"{path}: 文档里没有 models 列表")
        for i in ids:
            if i not in seen:
                seen.append(i)
    if fails:
        log.warning("[wb] 模型目录 %d/%d 条路径失败：%s",
                    len(fails), len(MODEL_PATHS), "；".join(fails))
    return seen
