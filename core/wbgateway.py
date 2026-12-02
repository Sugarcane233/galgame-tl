"""自动发现 workbuddy 本地网关（dsh-connect-workbuddy 的 shim）。

为什么需要这个
--------------
插件用 `server.listen(0)` 拿到内核随机分配的端口，每次启动都变，没有固定
base_url 可以写死。但网关有三条固定特征：
  * 只监听回环
  * `GET /healthz` 返回 {"ok": true}
  * 任何其他路由缺 Bearer 时返回
    {"error":{"message":"missing or invalid Authorization bearer", ...}}

于是扫描「本进程可见的回环端口 + 拒绝体特征」就能定位它。
Bearer 是进程内随机生成的（randomBytes(32)），拿不到；但 DSH 自己知道，
所以这里只负责找到端口 + 提示用户去插件设置里取 token，或者退一步用
任意 OpenAI 兼容端点（DeepSeek / ollama 等）。

实测本机：33861 / 41935 两个端口都符合特征（插件为国内区域各起一个）。
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import urllib.error
import urllib.request

log = logging.getLogger(__name__)

# 审计 A2 P2-5：旧实现是精确子串匹配，插件一改文案（大小写、多了前缀、
# 换成中英混排）探测就永久失效。改成正则模糊匹配 error.message 里的关键词。
WB_HINT_RE = re.compile(r"missing\s+or\s+invalid\s+authorization\s+bearer", re.I)
# 兼容旧的精确串（外部若有引用）
WB_HINT = "missing or invalid Authorization bearer"

_PROC_TCP = ("/proc/net/tcp", "/proc/net/tcp6")


def _ports_from_proc() -> list[int]:
    """从 /proc/net/{tcp,tcp6} 里取回环监听端口（十六进制解析）。

    审计 A2 P2-5：`ss -ltn` 的列数随版本变（有不有 State 列决定了
    `parts[3]` 是 Local Address 还是 Peer Address），旧代码按固定下标取
    就会取错列、一个端口都发现不了，而且 `except: pass` 让原因完全不可见。
    /proc/net/tcp 的格式是内核 ABI，字段位置稳定：
        1=local_address(hex ip:hex port)  3=state(0A=LISTEN)
    """
    ports: set[int] = set()
    for path in _PROC_TCP:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[1:]
        except OSError as e:
            log.debug("[网关] 读 %s 失败：%s", path, e)
            continue
        for line in lines:
            parts = line.split()
            if len(parts) < 4:
                continue
            if parts[3] != "0A":           # 只要 LISTEN
                continue
            addr = parts[1]
            if ":" not in addr:
                continue
            ip_hex, port_hex = addr.rsplit(":", 1)
            try:
                port = int(port_hex, 16)
            except ValueError:
                continue
            # 只看回环：IPv4 127.0.0.0/8，IPv6 ::1
            if path.endswith("tcp6"):
                if ip_hex.lower() not in ("00000000000000000000000001000000",):
                    continue
            else:
                if not ip_hex.upper().startswith("0100007F"):
                    continue
            ports.add(port)
    return sorted(ports)


def _ports_from_ss() -> list[int]:
    """兜底：解析 `ss -ltnH`，用正则抓 `:端口` 而不是固定列号。"""
    ports: set[int] = set()
    out = subprocess.run(["ss", "-ltnH"], capture_output=True, text=True, timeout=5).stdout
    for line in out.splitlines():
        # Local Address 段可能是 127.0.0.1:8080 / [::1]:8080 / 0.0.0.0:8080 / *:8080
        m = re.search(r"(?:127\.0\.0\.1|\[::1\]|localhost|\*|0\.0\.0\.0|\[::\]):(\d+)", line)
        if m:
            ports.add(int(m.group(1)))
    return sorted(ports)


def _listen_ports() -> list[int]:
    """读回环监听端口：优先 /proc（字段稳定），ss 只做兜底。

    审计 A2 P2-5：失败时必须留下日志，旧实现的 `except: pass` + 一个
    `for p in range(...): pass` 空循环让 `discover()` 静默返回 []。
    """
    ports = _ports_from_proc()
    if ports:
        return ports
    try:
        ports = _ports_from_ss()
        if ports:
            log.debug("[网关] /proc 没读到，改用 ss（%d 个端口）", len(ports))
            return ports
    except Exception as e:
        log.warning("[网关] 端口发现失败：/proc 无结果，ss 也不可用（%s: %s）",
                    type(e).__name__, e)
        return []
    log.warning("[网关] 没有发现任何回环监听端口（/proc 与 ss 都为空）")
    return []


def _fetch_models(base: str, token: str = "", timeout: float = 1.5) -> list[str] | None:
    """拉 /v1/models。成功返回 id 列表，失败返回 None。"""
    req = urllib.request.Request(base + "/v1/models")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
    except Exception as e:
        log.debug("[网关] %s/v1/models 拉取失败：%s: %s", base, type(e).__name__, e)
        return None
    try:
        doc = json.loads(body.decode("utf-8", "replace"))
    except Exception:
        return None
    if not isinstance(doc, dict):
        return None
    data = doc.get("data")
    if not isinstance(data, list):
        return None
    out = []
    for m in data:
        if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]:
            out.append(m["id"])
    return out


def probe(port: int, timeout: float = 0.6, token: str = "",
          with_models: bool = False) -> dict | None:
    """判断该端口是不是 workbuddy 网关；是则返回 {"port":..., "models":[...], "open":...}

    审计 A2 P2-6：旧实现只要响应前 200 字节里同时出现 `"object"` 和 `"data"`
    就判定「未鉴权的 workbuddy 网关」——本机任何一个 OpenAI 兼容服务
    （ollama / 自建代理）都会命中，上层拿错端口发请求。
    现在要求响应真能被 `json.loads` 成 `{"object": "list", "data": [...]}`
    结构（这是 OpenAI 的 /v1/models 契约），并且 data 里至少有一个带 id 的条目。
    """
    base = f"http://127.0.0.1:{port}"
    try:
        req = urllib.request.Request(base + "/v1/models")
        if token:
            req.add_header("Authorization", "Bearer " + token)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            models = _parse_models_body(body)
            if models is None:
                # 200 但不是标准的 models 结构 → 不是我们要找的网关
                return None
            return {"port": port, "models": models if with_models else [], "open": True}
    except urllib.error.HTTPError as e:
        body = e.read(400).decode("utf-8", "replace")
        if WB_HINT_RE.search(body):
            models = []
            if with_models and token:
                got = _fetch_models(base, token, timeout=max(timeout, 1.5))
                models = got or []
            return {"port": port, "models": models, "open": False}
    except Exception as e:
        log.debug("[网关] 探测 :%d 失败：%s: %s", port, type(e).__name__, e)
        return None
    return None


def _parse_models_body(body: bytes) -> list[str] | None:
    """严格校验 OpenAI `/v1/models` 结构；不是就返回 None。"""
    try:
        doc = json.loads(body.decode("utf-8", "replace"))
    except Exception:
        return None
    if not isinstance(doc, dict):
        return None
    if doc.get("object") != "list":
        return None
    data = doc.get("data")
    if not isinstance(data, list) or not data:
        return None
    out = []
    for m in data:
        if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]:
            out.append(m["id"])
    return out or None


def discover(with_models: bool = False, token: str = "") -> list[dict]:
    """扫回环端口找网关。

    审计 A2 P2-6：`with_models` 以前是个没人读的形参（返回的 "models" 恒为
    []）。现在 `with_models=True` 会真的带 token 去拉 `/v1/models` 填进去；
    `token` 为空时也能拉（未鉴权网关），拿不到就留空列表。
    """
    found = []
    ports = _listen_ports()
    for port in ports:
        if port in (3080, 18787, 8078, 8188, 631, 53, 9222):
            continue
        hit = probe(port, token=token, with_models=with_models)
        if hit:
            found.append(hit)
    if not found:
        log.info("[网关] 未发现 workbuddy 网关（扫了 %d 个回环端口）", len(ports))
    return found


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    hits = discover(with_models=True)
    if not hits:
        print("没找到 workbuddy 网关。可能 dsh-connect-workbuddy 没启用，或它正在重启。")
    for h in hits:
        print(f"找到: http://127.0.0.1:{h['port']}/v1"
              + ("  (未鉴权，可直接用)" if h.get("open") else "  (需要 Bearer token)"))
        if h.get("models"):
            print("  模型: " + ", ".join(h["models"][:10]))
