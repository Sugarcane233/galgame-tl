"""本机 Ollama 后端。

为什么不复用 OpenAI 兼容那条：ollama 的 `/v1/chat/completions` 也能用，但
拿不到 token 统计和「关思考」开关，而这两样对本机小模型是决定性的 ——

实测（gemma4-e2b-abl，5 句短批）：

    think=True    17.3s   727 tok
    think=False    1.6s    57 tok   ← 快 11 倍，译文质量相同

gemma4 / qwen3 这类是 thinking 模型，默认会先吐一大段推理。翻译任务不需要
推理，那 700 个 token 全是白烧的（42 tok/s 下就是 17 秒）。`/api/chat` 支持
`think: false` 直接关掉，OpenAI 兼容层没有这个字段。

另一个好处：`/api/chat` 的响应带 `eval_count` / `eval_duration`，能算出真实
吞吐写进日志，用户一眼知道本机跑得动还是跑不动。
"""

import json
import urllib.error
import urllib.request

DEFAULT_HOST = "http://127.0.0.1:11434"


def host_of(base_url: str) -> str:
    """从 `ollama:` / `ollama:http://...` / 裸地址里取出要连的 host。

    `ollama:` 走默认 host；`ollama:http://192.168.1.5:11434` 指定远端；
    也接受直接写完整地址（GUI 里填的 base_url 可能是这几种形态）。
    """
    b = (base_url or "").strip()
    if not b:
        return DEFAULT_HOST
    if b.startswith("ollama:"):
        rest = b[len("ollama:"):].strip().rstrip("/")
        if not rest:
            return DEFAULT_HOST
        if rest.startswith("http://") or rest.startswith("https://"):
            return rest
        return "http://" + rest
    b = b.rstrip("/")
    for suffix in ("/v1/chat/completions", "/v1", "/api/chat", "/api"):
        if b.endswith(suffix):
            b = b[: -len(suffix)]
    return b or DEFAULT_HOST


def is_local_base(base_url: str) -> bool:
    """`ollama:` 前缀就是本机后端；localhost:11434 也认。"""
    b = (base_url or "").strip().lower()
    if b.startswith("ollama:"):
        return True
    return "11434" in b and ("127.0.0.1" in b or "localhost" in b)


def list_models(base_url: str = "", timeout: int = 10) -> list[str]:
    """列出本机已导入的模型。连不上返回空列表，由调用方决定怎么提示。"""
    host = host_of(base_url)
    try:
        with urllib.request.urlopen(host + "/api/tags", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:
        return []
    out = []
    for m in data.get("models") or []:
        name = m.get("name") or m.get("model") or ""
        if name:
            out.append(name)
    return out


def available(base_url: str = "") -> bool:
    return bool(list_models(base_url, timeout=3))


def chat(base_url: str, model: str, system: str, user: str,
         temperature: float = 0.3, num_predict: int = 2048,
         timeout: int = 600, think: bool = False, log=None) -> str:
    """发一次对话，返回 content 文本。

    `think=False` 是默认值，理由见模块头。某些模型（如纯 instruct 的）不认
    这个字段，ollama 会忽略，不会报错。
    """
    host = host_of(base_url)
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "stream": False,
        "think": bool(think),
        "options": {"temperature": temperature, "num_predict": num_predict},
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(host + "/api/chat", data=body, method="POST",
                                headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode("utf-8", "replace")
        raise RuntimeError(f"ollama HTTP {e.code}: {detail}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(
            f"连不上本机 ollama（{host}）：{e.reason}。"
            f"先确认 `systemctl --user status ollama` 是 active") from e
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise RuntimeError(f"ollama 响应不是 JSON: {e}") from e
    if not isinstance(data, dict):
        raise RuntimeError(f"ollama 响应顶层不是对象（{type(data).__name__}）")
    if data.get("error"):
        raise RuntimeError(f"ollama: {str(data['error'])[:300]}")
    msg = data.get("message")
    content = ""
    if isinstance(msg, dict):
        content = msg.get("content") or ""
    if log:
        n_out = data.get("eval_count") or 0
        dur = data.get("eval_duration") or 0
        n_in = data.get("prompt_eval_count") or 0
        if n_out and dur:
            log(f"  [本机] {model} 出 {n_out} tok "
                f"({n_out / (dur / 1e9):.0f} tok/s) | 入 {n_in} tok")
    if not content.strip():
        # thinking 模型在 num_predict 太小的时候会把额度全花在 reasoning 上
        rc = msg.get("thinking") if isinstance(msg, dict) else ""
        raise RuntimeError(
            f"ollama 返回空 content（reasoning {len(rc or '')} 字）。"
            f"多半是 num_predict 太小被思考过程吃光了")
    return content
