"""Windows 版游戏在 Linux 上的启动方式 —— 走兼容层，不折腾引擎。

为什么要有这个模块
------------------
工具原来那条「Windows 版改造成 Linux 原生跑」（`core/winport.py`）只对
Ren'Py 有意义，而且对**大多数真实游戏都不成立**：

  * Ren'Py 8.x 的引擎目录叫 `lib/py3-linux-x86_64/`，但那套 `py3-linux-*`
    是 Ren'Py SDK 里编译出来的，普通发行包里根本没有 —— 本机找不到可借的
    引擎是常态（实测 Betweensalvationandabyss 这类 7.x 包的目录叫
    `lib/linux-x86_64/`，连名字都对不上）。
  * RPG Maker MV/MZ 的 Windows 包是 **nw.js**（`Game.exe` + `nw.dll` +
    `www`/`index.html`）。要原生跑得另外装 Linux 版 nw.js 并保证版本对得上，
    版本差一点就白屏。这条路对普通用户等于不可用。
  * Unity 的 Windows 包更没有捷径：`UnityPlayer.dll` 是平台二进制。

结论：勾上这个开关之后，**别去改造引擎**，直接生成一个走兼容层
（Proton / Wine）的启动器。它对本机任何 Windows 包都成立，也不需要
用户去凑 Ren'Py SDK。

兼容层怎么挑（优先级从高到低）
------------------------------
1. 环境变量 `GALGAME_TL_COMPAT` 显式指定（`proton` / `wine` / 某个绝对路径）
2. Steam 里装的 Proton（`~/.steam/steam/steamapps/common/Proton */proton`）
   —— Proton 自带一整套 DXVK / vkd3d，游戏兼容性最好
3. 系统装的 `wine` / `wine64`
4. flatpak 的 `com.valvesoftware.Steam`（`flatpak run --command=proton`）

Proton 的用法和 wine 不一样：它不是直接跑 exe，而是

    PROTON_PATH=<proton 目录> \
    STEAM_COMPAT_DATA_PATH=<prefix 目录> \
    STEAM_COMPAT_CLIENT_INSTALL_PATH=<假的 steam 根> \
    <proton>/proton run <game.exe>

Wine 就是普通的 `wine <game.exe>`，工作目录设成游戏根目录（很多游戏
用相对路径读资源，工作目录错了就黑屏）。
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# 检测顺序：想让 Proton 优先（兼容性最好），其次 wine。
COMPAT_KINDS = ("proton", "wine")


@dataclass
class Compat:
    """一个可用的兼容层。"""

    kind: str                 # "proton" | "wine" | "flatpak"
    path: str                 # 可执行文件（proton 是 <dir>/proton，wine 是 wine）
    label: str = ""           # 给人看的名字
    version: str = ""
    steam_root: str = ""      # proton 专用：STEAM_COMPAT_CLIENT_INSTALL_PATH
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        name = self.label or Path(self.path).name
        return f"{name}" + (f"（{self.version}）" if self.version else "")


# --------------------------------------------------------------- 探测

def _proton_dirs() -> list[Path]:
    """所有可能的 Steam 库根目录下装的 Proton。"""
    roots: list[Path] = []
    for raw in (
        "~/.steam/steam",
        "~/.local/share/Steam",
        "~/.var/app/com.valvesoftware.Steam/data/Steam",
        "/usr/share/steam",
        "/usr/local/share/steam",
    ):
        p = Path(os.path.expanduser(raw))
        if p.is_dir():
            roots.append(p)
    out: list[tuple[Path, Path]] = []
    seen: set[str] = set()
    for r in roots:
        # 除了 common/，还要看 libraryfolders 里登记的其他库
        bases = [r / "steamapps" / "common"]
        lf = r / "steamapps" / "libraryfolders.vdf"
        if lf.is_file():
            try:
                txt = lf.read_text(errors="ignore")
                for line in txt.splitlines():
                    line = line.strip()
                    if line.startswith('"path"'):
                        parts = line.split('"')
                        if len(parts) >= 4:
                            bases.append(Path(parts[3]) / "steamapps" / "common")
            except OSError:
                pass
        for b in bases:
            if not b.is_dir():
                continue
            for d in sorted(b.glob("Proton*")):
                if not d.is_dir():
                    continue
                exe = d / "proton"
                if exe.is_file() and os.access(exe, os.X_OK):
                    key = str(exe.resolve())
                    if key not in seen:
                        seen.add(key)
                        out.append((d, r))
    return out


def _steam_root_of(proton_exe: str | Path) -> str:
    """从 `<steam>/steamapps/common/Proton X/proton` 反推 `<steam>`。

    少一级会怎样（审计 A7 B5）：旧代码写的是 `.parent.parent.parent`，
    得到的是 `<steam>/steamapps` 而不是 `<steam>`。`STEAM_COMPAT_CLIENT_INSTALL_PATH`
    指错，Proton 找不到 steam 的 runtime，直接报
    `steamruntime not found` 退出 —— 用户看到的是「双击没反应」。
    层级是 proton → Proton X → common → steamapps → <steam>，**四层**。
    """
    p = Path(proton_exe).resolve()
    # 保险：真数一下目录名，不靠固定层数硬猜
    for anc in p.parents:
        if anc.name == "steamapps":
            return str(anc.parent)
    # 结构不像标准 Steam 库（比如手动解压的 Proton）：退回四层
    cur = p.parent
    for _ in range(4):
        cur = cur.parent
    return str(cur)


def _proton_version(d: Path) -> str:
    for f in ("version", "proton"):
        p = d / f
        try:
            if p.is_file() and p.stat().st_size < 4096:
                t = p.read_text(errors="ignore").strip()
                if t:
                    return t.splitlines()[0][:40]
        except OSError:
            pass
    return ""


def _flatpak_compat(log=None) -> Optional[Compat]:
    """flatpak 版 Steam 里的 Proton（优先级 4）。

    审计 A7 C5：文档承诺的第 4 级原来压根没实现，只写了个 flatpak 的
    数据目录去 glob。用户只有 flatpak Steam 时一律 `return None`。
    """
    fp = shutil.which("flatpak")
    if not fp:
        return None
    # 只有装了 Steam 这个 app 才谈得上用它跑 proton
    try:
        import subprocess
        cp = subprocess.run([fp, "list", "--app", "--columns=application"],
                            capture_output=True, text=True, timeout=10)
        if "com.valvesoftware.Steam" not in (cp.stdout or ""):
            return None
    except Exception:
        return None
    sroot = Path(os.path.expanduser(
        "~/.var/app/com.valvesoftware.Steam/data/Steam"))
    return Compat("flatpak", fp, "Flatpak Steam（Proton）", "",
                  steam_root=str(sroot) if sroot.is_dir() else "")


def find_compat(prefer: str = "", log=None) -> Optional[Compat]:
    """按优先级找一个能用的兼容层。prefer 可指定 "proton" / "wine"。

    审计 A7 C5：显式指定（`prefer` / `GALGAME_TL_COMPAT`）失败后不能直接
    放弃 —— 那会让「明明有 wine 却报找不到兼容层」的用户无从下手。现在显式
    项只是**首选**，失败留一句日志后继续按自动顺序挑。
    """
    log = log or (lambda *a: None)
    explicit = (prefer or os.environ.get("GALGAME_TL_COMPAT", "")).strip()

    def _try_explicit(spec: str) -> Optional[Compat]:
        p = Path(os.path.expanduser(spec))
        if (p / "proton").is_file():
            return Compat("proton", str(p / "proton"), f"Proton（{p.name}）",
                          _proton_version(p),
                          steam_root=_steam_root_of(p / "proton"))
        if p.is_file():
            kind = "proton" if "proton" in p.name.lower() else "wine"
            return Compat(kind, str(p), str(p))
        return None

    if explicit:
        got = _try_explicit(explicit)
        if got is not None:
            return got
        # 也可能是 "proton" / "wine" 这种名字，交给下面的循环先试它
        if explicit not in COMPAT_KINDS:
            log(f"  指定的兼容层 `{explicit}` 不可用，改为自动挑选")

    order = [explicit] if explicit in COMPAT_KINDS else []
    order += [k for k in COMPAT_KINDS if k not in order]

    for kind in order:
        if kind == "proton":
            dirs = _proton_dirs()
            # 优先稳定的带版本号的，Experimental 排后面
            dirs.sort(key=lambda t: (("Experimental" in t[0].name), t[0].name))
            if dirs:
                d, sroot = dirs[0]
                return Compat("proton", str(d / "proton"),
                              f"Proton（{d.name}）", _proton_version(d),
                              steam_root=str(sroot))
            log("  没找到 Steam 里的 Proton，继续找 wine")
            continue
        if kind == "wine":
            for name in ("wine", "wine64"):
                exe = shutil.which(name)
                if exe:
                    return Compat("wine", exe, "Wine", _wine_version(exe))
            continue

    fp = _flatpak_compat(log)
    if fp is not None:
        log("  用 flatpak 版 Steam 的 Proton")
        return fp
    log("  没有可用的兼容层（Proton / Wine / flatpak 都没有）")
    return None


def _wine_version(exe: str) -> str:
    import subprocess
    try:
        cp = subprocess.run([exe, "--version"], capture_output=True,
                            text=True, timeout=10)
        return (cp.stdout or cp.stderr).strip().splitlines()[0][:40]
    except Exception:
        return ""


def describe() -> list[str]:
    """本机兼容层现状，给日志/出错提示用。"""
    out: list[str] = []
    dirs = _proton_dirs()
    if dirs:
        out.append(f"Proton：{len(dirs)} 个（{dirs[0][0].name}）")
    else:
        out.append("Proton：没找到（Steam 里装一个 Proton 兼容性工具即可）")
    w = shutil.which("wine") or shutil.which("wine64")
    out.append(f"Wine：{w}" if w else "Wine：没找到（sudo apt install wine）")
    return out


# --------------------------------------------------------------- 生成启动器

@dataclass
class CompatResult:
    """兼容层启动脚本的生成结果（pipeline 用，字段对齐 PortResult 的用法）。"""

    ok: bool
    root: Path
    exe: Optional[Path] = None
    compat: Optional[Compat] = None
    launcher: Optional[Path] = None
    notes: list[str] = field(default_factory=list)
    version_game: str = ""
    version_engine: str = ""
    engine_from: str = ""

    def summary(self) -> str:
        if not self.ok:
            return "兼容层启动脚本：" + ("；".join(self.notes) or "失败")
        return (f"已生成 {self.launcher.name if self.launcher else '启动脚本'}"
                f"（{self.compat.summary() if self.compat else '?'}）")


def _exe_of(root: Path) -> Optional[Path]:
    """挑出游戏本体的 .exe。

    一个包里常有好几个 exe（unitycrashhandler、notification_helper、
    unins000 之类），都不是本体。按名字排除，再按大小取最大的那个。
    """
    bad = ("unitycrashhandler", "crashhandler", "unins", "uninst",
           "notification_helper", "vc_redist", "dxsetup", "setup")
    cands = []
    for p in root.glob("*.exe"):
        n = p.name.lower()
        if any(b in n for b in bad):
            continue
        # 32 位与 64 位两个 exe 并存时优先不带 -32 的
        score = 0 if n.endswith("32.exe") else 1
        try:
            size = p.stat().st_size
        except OSError:
            size = 0
        cands.append((score, size, p))
    if not cands:
        return None
    cands.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return cands[0][2]


def _win_hint(root: Path, hint: str) -> Optional[Path]:
    """把 detect() 给的 Windows 路径线索变成 POSIX 路径（审计 A7 C6）。

    `det.launch` 可能是 `Game\\nw.exe`、`data\\Game.exe` 或
    `C:\\Games\\x\\Game.exe`。POSIX 上 `\\` 不是分隔符，`root / p` 拼出的
    路径永远不存在，于是白跑回退逻辑、启动器生成不出来。
    """
    h = str(hint).strip().strip('"')
    if not h:
        return None
    h = h.replace("\\", "/")
    # 剥盘符：C:/Games/x/Game.exe
    h = re.sub(r"^[A-Za-z]:", "", h).lstrip("/")
    if not h:
        return None
    cand = root / h
    if cand.is_file():
        return cand
    # 线索可能带发行包里的多余前缀（`GameDir/Game.exe` 而 root 已是 GameDir），
    # 逐段退：从最右的 .exe 名开始匹配。
    name = h.rsplit("/", 1)[-1]
    for p in root.rglob(name):
        if p.is_file():
            return p
    return None


def pick_exe(root: Path, det=None) -> Optional[Path]:
    """优先 detect 给的线索（Ren'Py 的 <name>.exe / MZ 的 Game.exe 之类）。

    还要处理「外层包目录」：发行包常常是
        Nano-control Plus v23 hotfixes/
            Nano-control Plus v23/     ← 真正的游戏根，.exe 在这一层
                Game.exe  data/  js/
    而 detect() 把 root 定在外层（它靠 glob 找到内层的 System.json）。
    直接在外层找 .exe 会一个都找不到 —— 这就是「勾了开关、快捷方式跑不起来」
    的直接原因之一。所以外层找不到时，往子目录里看（两层）。
    """
    root = Path(root)
    hint = getattr(det, "launch", None) if det is not None else None
    if hint:
        p = _win_hint(root, hint)
        if p is not None and p.suffix.lower() == ".exe":
            return p
    got = _exe_of(root)
    if got is not None:
        return got
    # 外层包目录：钻两层，优先挑「像游戏根」的子目录
    best: Optional[tuple[int, int, Path]] = None
    subs: list[Path] = []
    try:
        subs = [s for s in sorted(root.iterdir())
                if s.is_dir() and not s.name.startswith((".", "_"))]
        # 第二层（发行包套两层目录很常见）
        subs += [s for first in subs
                 for s in sorted(first.iterdir())
                 if s.is_dir() and not s.name.startswith((".", "_"))]
    except OSError:
        subs = []
    for sub in subs:
        try:
            exe = _exe_of(sub)
        except OSError:
            continue
        if exe is None:
            continue
        # 有 data/ 或 www/ 或 <name>_Data/ 的更像游戏根
        score = 0
        try:
            if (sub / "data").is_dir() or (sub / "www").is_dir():
                score += 2
            if any(x.name.endswith("_Data") for x in sub.iterdir() if x.is_dir()):
                score += 2
            if (sub / "renpy").is_dir():
                score += 2
            size = exe.stat().st_size
        except OSError:
            size = 0
        cand = (score, size, exe)
        if best is None or cand[:2] > best[:2]:
            best = cand
    return best[2] if best else None


def _safe_label(compat: "Compat") -> str:
    """脚本注释里能安全放的一行标签（审计 A7 C2）。

    `compat.summary()` 里的版本号来自 Proton 目录下的 `version` / `proton`
    文件首行，内容不受控：可能含换行、`$()`、反引号。它被直接 format 进
    `# 兼容层：{label}`，一旦含换行，第二行起就成了可执行的 shell 代码
    （label 没走 `_sq`，只有 ROOT/EXE/PREFIX 走了）。
    """
    raw = compat.summary()
    line = raw.splitlines()[0] if raw.splitlines() else ""
    # 控制字符 + shell 元字符一律剔除，注释行只留可读内容
    line = "".join(ch for ch in line if ch.isprintable())
    for ch in ("$", "`", "\\", '"', "'", "#", ";", "&", "|", ">", "<", "(", ")"):
        line = line.replace(ch, "")
    return line.strip()[:80] or compat.kind


def launcher_script(root: Path, exe: Path, compat: Compat,
                    prefix_dir: Optional[Path] = None) -> str:
    """生成启动脚本内容（sh）。返回文本，路径在生成时已写死。"""
    root = Path(root).resolve()
    exe = Path(exe).resolve()
    prefix = Path(prefix_dir or (root / "_galgame_tl" / "wineprefix")).resolve()
    q = _sq

    head = """#!/bin/sh
# 由 galgame-tl 生成：在 Linux 上通过兼容层运行 Windows 版游戏
# 兼容层：{label}
# 想换兼容层，设环境变量 GALGAME_TL_COMPAT=proton 或 wine 后重新生成。
set -e
ROOT={root}
EXE={exe}
PREFIX_DIR={prefix}
""".format(label=_safe_label(compat), root=q(str(root)),
           exe=q(str(exe)), prefix=q(str(prefix)))

    if compat.kind == "flatpak":
        body = """
FLATPAK={flatpak}
if ! command -v "$FLATPAK" >/dev/null 2>&1; then
    echo "找不到 flatpak —— 装 flatpak 或在 Steam 里装 Proton 后重新生成。" >&2
    exit 1
fi
STEAM_ROOT={steam_root}
mkdir -p "$PREFIX_DIR"
export STEAM_COMPAT_DATA_PATH="$PREFIX_DIR"
export STEAM_COMPAT_CLIENT_INSTALL_PATH="$STEAM_ROOT"
export STEAM_COMPAT_MOUNTS="$STEAM_ROOT"
cd "$ROOT"
exec "$FLATPAK" run --command=proton {appid} run "$EXE" "$@"
""".format(flatpak=q(compat.path), steam_root=q(compat.steam_root or ""),
           appid="com.valvesoftware.Steam")
    elif compat.kind == "proton":
        body = """
PROTON={proton}
STEAM_ROOT={steam_root}
if [ ! -x "$PROTON" ]; then
    echo "找不到 $PROTON —— Proton 可能被删了，重新生成快捷方式即可。" >&2
    exit 1
fi
mkdir -p "$PREFIX_DIR"
export STEAM_COMPAT_DATA_PATH="$PREFIX_DIR"
export STEAM_COMPAT_CLIENT_INSTALL_PATH="$STEAM_ROOT"
# Proton 9+ 需要这两个，否则会报 "steamruntime not found"
export STEAM_COMPAT_MOUNTS="$STEAM_ROOT"
cd "$ROOT"
exec "$PROTON" run "$EXE" "$@"
""".format(proton=q(compat.path),
           steam_root=q(compat.steam_root or _steam_root_of(compat.path)))
    else:
        body = """
WINE={wine}
if ! command -v "$WINE" >/dev/null 2>&1 && [ ! -x "$WINE" ]; then
    echo "找不到 $WINE —— sudo apt install wine 之后再试。" >&2
    exit 1
fi
mkdir -p "$PREFIX_DIR"
export WINEPREFIX="$PREFIX_DIR"
export WINEDEBUG=-all
# 有些游戏在 wine 下需要禁掉 CSMT，否则开场音画不同步。留个开关。
# 注意必须写成 if —— set -e 下 `[ -n "$X" ] && export ...` 在变量为空时
# 返回非零，脚本会直接退出，游戏根本没启动（踩过）。
if [ -n "$GALGAME_TL_NOCSMT" ]; then
    export WINEDLLOVERRIDES="winemenubuilder.exe=d"
fi
cd "$ROOT"
exec "$WINE" "$EXE" "$@"
""".format(wine=q(compat.path))

    return head + body


def _sq(s: str) -> str:
    """单引号包裹，内部单引号转义。"""
    return "'" + str(s).replace("'", "'\\''") + "'"


def write_launcher(root: Path, exe: Path, compat: Compat,
                   prefix_dir: Optional[Path] = None,
                   log=None) -> Path:
    """把启动脚本写到游戏根目录，返回路径。"""
    log = log or (lambda *a: None)
    # 「游戏根」必须是 .exe 所在那一层，不是调用方传进来的外层包目录：
    # 启动脚本要 cd 到这一层，游戏才能按相对路径找到 data/ 和 www/。
    root = Path(exe).parent
    # 文件名固定，重跑时直接覆盖（幂等）
    p = root / f"run-with-{compat.kind}.sh"
    p.write_text(launcher_script(root, exe, compat, prefix_dir), encoding="utf-8")
    p.chmod(0o755)
    log(f"  启动脚本 {p.name}（{compat.summary()}）")
    return p
