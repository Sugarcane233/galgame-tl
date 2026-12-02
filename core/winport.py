"""把 Windows 版 Ren'Py 游戏改造成 Linux 原生运行 —— 不需要 Wine。

原理：Ren'Py 的目录分成两半。

    GameDir/
      renpy/          ← 纯 Python（几百个 .py），一行原生代码都没有，跨平台完全一样
      game/           ← 脚本和素材，跨平台完全一样
      lib/python3.12/ ← 标准库 .pyc，跨平台完全一样
      lib/py3-windows-x86_64/  ← 只有这里和平台有关：解释器 + librenpython.so + SDL 的 dll
      lib/py3-linux-x86_64/    ← 换成这一套就能在 Linux 上原生跑

所以 Windows 版只要补上 `lib/py3-linux-x86_64/` + 一个 `.sh` 启动器，
就能直接在 Linux 上跑，帧率和原生版一样（不是 Wine 的转译层）。

引擎从哪儿借？按这个顺序找最省事：
  1. 本机其它 Ren'Py 游戏自带的 Linux 引擎（同版本最好，8.x 之间基本通用）
  2. apt 装的 renpy
  3. 用户指定的目录
"""

from __future__ import annotations

import os
import re
import platform
import shutil
from dataclasses import dataclass, field
from pathlib import Path

# 找引擎时扫这些地方（只扫一层深，避免翻遍整块盘）
_SEARCH_ROOTS = (
    "~/下载",
    "~/Downloads",
    "~/游戏",
    "~/Games",
    "~/.local/share",
    "~/桌面",
    "~/Desktop",
)

_STD_SOURCES = (
    "/usr/lib/renpy",
    "/usr/share/games/renpy",
    "/usr/lib/games/renpy",
    "/opt/renpy",
)


def _arch() -> str:
    m = platform.machine().lower()
    return {"amd64": "x86_64", "arm64": "aarch64"}.get(m, m)


def linux_lib_name() -> str:
    return f"py3-linux-{_arch()}"


def engine_of_dirs(root: Path) -> Path | None:
    """这个包里现成的 Linux 引擎目录（没有就 None）。"""
    d = root / "lib" / linux_lib_name()
    return d if (d / "librenpython.so").is_file() else None


def is_windows_build(root: Path) -> bool:
    """判断是不是纯 Windows 包（没有 Linux 引擎、有 Windows 引擎或 .exe）。"""
    if engine_of_dirs(root):
        return False
    lib = root / "lib"
    has_win = lib.is_dir() and any(lib.glob("py3-windows-*"))
    has_exe = any(root.glob("*.exe"))
    return has_win or has_exe


def read_version(root: Path) -> str:
    """读游戏自带的 Ren'Py 版本号，读不到返回空串。

    两个文件都要看（审计 A5 P1-12 同族）：
      - `renpy/vc_version.py` —— 只有 `vc_version = 1439`，**没有** version 行；
      - `renpy/__init__.py`   —— 真版本在这里：`version_tuple = (7, 4, 4, vc_version)`。

    旧实现只读前者且要求行以 `version` 开头，7.x 发行包一律返回空串，
    后面的兼容性判断（要不要借 Linux 引擎）全部失效。
    """
    # 1) 先试 __init__.py 的 version_tuple（7.x / 8.x 都有）
    p = root / "renpy" / "__init__.py"
    try:
        txt = p.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"version_tuple\s*=\s*\(([^)]*)\)", txt)
        if m:
            parts = [x.strip() for x in m.group(1).split(",")]
            nums = []
            for x in parts:
                if x.isdigit():
                    nums.append(x)
                else:
                    # vc_version 这类变量名，跳过
                    break
            if nums:
                return ".".join(nums)
    except OSError:
        pass

    # 2) 再试 vc_version.py 里的 `version = '...'`（8.x SDK 有）
    p = root / "renpy" / "vc_version.py"
    try:
        txt = p.read_text(encoding="utf-8", errors="ignore")
    except (OSError, UnicodeDecodeError):
        txt = ""
    # 审计 A7 C9：原来是 `line.startswith("version")` + `split("=",1)[1]`。
    # ① `version_name = ...` 排在前面时会被当版本号返回；
    # ② 单独一行 `version`（没等号）时 `[1]` 抛 IndexError，而外层只捕
    #    OSError，port() 直接崩。改成精确正则。
    m = re.search(r"^\s*version\s*=\s*(['\"])(.*?)\1", txt, re.M)
    if m and m.group(2).strip():
        return m.group(2).strip()
    return ""


def _ver_key(v: str) -> tuple[int, ...] | None:
    """'8.5.2.26010301' → (8, 5, 2)。读不到版本返回 None（审计 A7 C10）。

    原来空串返回 `(0,)`，两边都读不到时 `k[0] == gk[0]` 成立（0==0），
    于是「版本未知」被当成「同大版本」，劣质候选拿满分排到最前。
    """
    v = (v or "").strip()
    if not v:
        return None
    out = []
    for part in v.split("."):
        try:
            out.append(int(part))
        except ValueError:
            break
    return tuple(out) or None


def _engine_ok(cand: Path) -> bool:
    return (cand / "librenpython.so").is_file() and (cand / "python").exists()


def _candidate_roots(extra: list[Path] | None = None):
    """列出所有可能带 Linux 引擎的游戏根目录。"""
    seen: set[Path] = set()
    roots: list[Path] = []
    for raw in _SEARCH_ROOTS:
        base = Path(os.path.expanduser(raw))
        if not base.is_dir():
            continue
        try:
            for sub in base.iterdir():
                if not sub.is_dir() or sub in seen:
                    continue
                seen.add(sub)
                roots.append(sub)
        except (PermissionError, OSError):
            continue
    for e in extra or []:
        e = Path(e).expanduser()
        if e.is_dir() and e not in seen:
            seen.add(e)
            roots.append(e)
    return roots


@dataclass
class PortResult:
    ok: bool
    root: Path
    engine_from: str = ""        # 引擎来源说明
    version_game: str = ""
    version_engine: str = ""
    launcher: Path | None = None
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        if not self.ok:
            return "移植失败：" + "；".join(self.notes)
        return (f"已改造成 Linux 原生（引擎来自 {self.engine_from}，"
                f"游戏 {self.version_game} / 引擎 {self.version_engine}）")


def find_linux_engine(root: Path, extra: list[Path] | None = None) -> tuple[Path | None, str]:
    """找一个可借的 `py3-linux-*` 目录。返回 (目录, 来源说明)。"""
    own = engine_of_dirs(root)
    if own:
        return own, "游戏自带"

    game_ver = read_version(root)
    gk = _ver_key(game_ver)

    # 1) 其它游戏自带的引擎，优先同大版本、版本最接近的
    scored: list[tuple[tuple[int, int], Path, str]] = []
    for cand_root in _candidate_roots(extra):
        try:
            eng = cand_root / "lib" / linux_lib_name()
            if not _engine_ok(eng):
                continue
        except OSError:
            continue
        ver = read_version(cand_root)
        k = _ver_key(ver)
        # 版本未知不能算「同大版本」（审计 A7 C10）：只在两边都读得到时比，
        # 同时把「未知」压到最低优先级（-1 < 0）。
        if k is None or gk is None:
            same_major = -1
            dist = 0
        else:
            same_major = 1 if k[0] == gk[0] else 0
            dist = abs((k[1] if len(k) > 1 else 0) - (gk[1] if len(gk) > 1 else 0))
        scored.append(((same_major, -dist), eng, f"{cand_root.name}（Ren'Py {ver or '?'}）"))
    if scored:
        scored.sort(key=lambda x: x[0], reverse=True)
        best = scored[0]
        why = best[2]
        if best[0][0] < 0:
            # 挑中的引擎或游戏版本读不到 —— 兼容性无从判断，让调用方知道
            why += "，版本未知（读不到游戏或引擎版本，无法判断兼容性）"
        elif best[0][0] == 0:
            # 没有同 major 的，仍然可以用，但提醒
            why += "，版本不同"
        return best[1], why

    # 2) 系统装的 renpy
    for s in _STD_SOURCES:
        base = Path(s)
        for eng in (base / "lib" / linux_lib_name(), base / linux_lib_name()):
            if _engine_ok(eng):
                return eng, f"系统 renpy（{base}）"

    return None, ""


def _write_launcher(root: Path, base: str) -> Path:
    """按 Ren'Py 官方模板生成 .sh 启动器。"""
    sh = root / f"{base}.sh"
    sh.write_text('''#!/bin/sh
# 由 galgame-tl winport 生成：把 Windows 版当 Linux 版跑
PYTHON="py3"
SCRIPT="$0"
while [ -L "$SCRIPT" ] ; do
    LINK=$(readlink "$SCRIPT")
    case "$LINK" in
        /*) SCRIPT="$LINK" ;;
        *)  SCRIPT="$(dirname "$SCRIPT")/$LINK" ;;
    esac
done
ROOT=$(dirname "$SCRIPT")
ROOT=$(cd "$ROOT"; pwd)
BASEFILE=$(basename "$SCRIPT" .sh)

if [ -z "$RENPY_PLATFORM" ] ; then
    RENPY_PLATFORM="$(uname -s)-$(uname -m)"
    case "$RENPY_PLATFORM" in
        Darwin-*|mac-*) RENPY_PLATFORM="mac-universal" ;;
        *-x86_64|amd64) RENPY_PLATFORM="linux-x86_64" ;;
        *-i*86)         RENPY_PLATFORM="linux-i686" ;;
        Linux-*)        RENPY_PLATFORM="linux-$(uname -m)" ;;
    esac
fi

LIB="$ROOT/lib/$PYTHON-$RENPY_PLATFORM"
if ! test -d "$LIB"; then
    echo "找不到 $LIB"
    echo "重新跑一次 galgame-tl 的「移植到 Linux」即可。"
    exit 1
fi

if [ -e "$LIB/$BASEFILE" ] ; then
    exec $RENPY_GDB "$LIB/$BASEFILE" "$@"
fi
if [ -e "$LIB/python" ] ; then
    exec $RENPY_GDB "$LIB/python" "$@"
fi
echo "$LIB 里没有可执行文件。"
exit 1
''', encoding="utf-8")
    sh.chmod(0o755)
    return sh


def port(root: Path, engine_src: Path | None = None,
         extra_search: list[Path] | None = None,
         dry_run: bool = False) -> PortResult:
    """把 Windows 版 Ren'Py 游戏改造成 Linux 原生可跑。

    - 只补 lib/py3-linux-* 和 .sh/.py，不动 game/ 和 renpy/
    - 幂等：已经有 Linux 引擎就直接返回成功
    """
    root = Path(root).resolve()
    res = PortResult(ok=False, root=root)
    res.version_game = read_version(root)

    if engine_of_dirs(root):
        res.ok = True
        res.engine_from = "游戏自带（已经是 Linux 版）"
        res.launcher = next((p for p in root.glob("*.sh")), None)
        return res

    if not (root / "renpy").is_dir() or not (root / "game").is_dir():
        res.notes.append("不是 Ren'Py 游戏目录（缺 renpy/ 或 game/）")
        return res

    src, why = (engine_src, "手动指定") if engine_src else find_linux_engine(root, extra_search)
    if not src or not _engine_ok(Path(src)):
        res.notes.append(
            "本机找不到可借的 Ren'Py Linux 引擎。"
            "装一个：sudo apt install renpy（8.3，可用），"
            "或把任意 Linux 版 Ren'Py 游戏的目录加进来。")
        return res

    src = Path(src).resolve()
    res.engine_from = why
    # 引擎版本：源目录往上两级如果能找到 renpy/vc_version.py 就读
    src_ver = ""
    for up in (src.parent.parent, src, src.parent):
        if (up / "renpy" / "vc_version.py").is_file():
            src_ver = read_version(up)
            break
    res.version_engine = src_ver or "?"

    g, e = _ver_key(res.version_game), _ver_key(src_ver)
    if g is None or e is None:
        # 读不到版本 ≠ 兼容（审计 A7 C10）：以前 `if res.version_game and src_ver`
        # 直接跳过检查，版本未知的引擎静默 ok=True，引擎标识写着 `Ren'Py ?`。
        res.notes.append(
            "读不到游戏或引擎的 Ren'Py 版本，无法判断兼容性"
            f"（游戏 {res.version_game or '未知'} / 引擎 {src_ver or '未知'}）；"
            "跑不起来就换一个同版本的 Linux 版 Ren'Py 再移植")
    elif g[0] != e[0]:
        res.notes.append(
            f"⚠ 引擎是 Ren'Py {src_ver}，游戏是 {res.version_game}，"
            "大版本不同可能跑不起来（先备份）")

    dst = root / "lib" / linux_lib_name()
    if dry_run:
        res.ok = True
        res.notes.append(f"要复制 {src} → {dst}")
        return res

    # 审计 A7 C11：原来 dst 存在就无条件 rmtree —— 用户手工放进去的引擎
    # 文件直接没了，没有任何备份或记录。现在先改名备份，失败可回滚。
    backup: Path | None = None
    if dst.exists():
        backup = dst.with_name(dst.name + ".bak-galgame-tl")
        n = 1
        while backup.exists():
            backup = dst.with_name(f"{dst.name}.bak-galgame-tl{n}")
            n += 1
        try:
            dst.rename(backup)
            res.notes.append(f"已有 {dst.name} 已备份为 {backup.name}")
        except OSError as ex:
            res.notes.append(f"备份已有引擎失败（{ex}），已中止，未做任何改动")
            return res

    changed: list[str] = []
    try:
        shutil.copytree(src, dst, symlinks=True)
        changed.append(str(dst))
        # 递归加执行位，并跳过符号链接（symlinks=True 下 chmod 会改到源文件）
        for f in dst.rglob("*"):
            try:
                if f.is_file() and not f.is_symlink():
                    mode = f.stat().st_mode
                    if not mode & 0o111:
                        f.chmod(mode | 0o111)
            except OSError:
                continue
    except OSError as ex:
        res.notes.append(f"复制引擎失败: {ex}")
        # 失败路径回滚：删掉半成品，把备份换回去
        try:
            if dst.exists():
                shutil.rmtree(dst, ignore_errors=True)
        except OSError:
            pass
        if backup is not None and backup.exists():
            try:
                backup.rename(dst)
                res.notes.append("已回滚：备份引擎已还原")
            except OSError:
                res.notes.append(f"回滚失败，备份仍在 {backup}")
        return res

    # 启动器：文件名跟 .exe 同名，方便用户认
    exe = next(iter(sorted(root.glob("*.exe"))), None)
    base = exe.stem if exe else root.name
    res.launcher = _write_launcher(root, base)
    changed.append(str(res.launcher))

    # .py 入口（Ren'Py 的 bootstrap，纯 Python，跨平台）
    py = root / f"{base}.py"
    if not py.exists():
        # 审计 A7 C11：donor 原来用**目标 exe 的 base** 去**源**游戏根找同名
        # .py —— 两个游戏名字不同就永远找不到，只能落到 _MIN_PY，而
        # _MIN_PY 的 path_to_saves / renpy.__main__ 签名是旧版，新版
        # bootstrap 可能不认。这里按「源自己的入口名」依次找。
        donor = None
        src_root = src.parent.parent
        for nm in (base, src_root.name, "renpy"):
            donor = next((p for p in src_root.glob("*.py")
                          if p.stem.lower() == nm.lower()), None)
            if donor:
                break
        if donor is None:
            donor = next((p for p in root.glob("*.py") if p.stem.lower() == "renpy"), None)
        if donor:
            shutil.copyfile(donor, py)
            changed.append(str(py))
        else:
            py.write_text(_MIN_PY, encoding="utf-8")
            changed.append(str(py))
            res.notes.append(
                "找不到源游戏的 .py 入口，用的是兜底 _MIN_PY（旧版签名，"
                "新版引擎可能不认）；跑不起来就把源游戏的 renpy.py 复制过来")

    res.ok = True
    return res


# 极端情况下的兜底入口（游戏连 .py 都没带）
_MIN_PY = '''import os, sys, warnings
def path_to_gamedir(basedir, name):
    for c in [name, "game"]:
        d = os.path.join(basedir, c)
        if os.path.isdir(d):
            return d
    return basedir
def path_to_common(renpy_base):
    p = renpy_base + "/renpy/common"
    return p if os.path.isdir(p) else None
def path_to_saves(gamedir, save_directory=None):
    import renpy
    if save_directory is None:
        save_directory = renpy.config.save_directory
    if not save_directory:
        return os.path.join(gamedir, "saves")
    return os.path.expanduser("~/.renpy/" + save_directory)
def path_to_renpy_base():
    return os.path.abspath(os.path.dirname(os.path.abspath(__file__)))
def path_to_logdir(basedir):
    return basedir
def predefined_searchpath(commondir):
    sp = []
    if commondir and os.path.isdir(commondir):
        sp.append(commondir)
    return sp
android = False
def main():
    base = path_to_renpy_base()
    sys.path.append(base)
    warnings.simplefilter("ignore", DeprecationWarning)
    import renpy.bootstrap
    renpy.__main__ = sys.modules[__name__]
    renpy.bootstrap.bootstrap(base)
if __name__ == "__main__":
    main()
'''


# ------------------------------------------------------------------ 其它引擎
def rpgmaker_advice(root: Path) -> list[str]:
    """RPG Maker MV/MZ 的 Windows 包怎么在 Linux 上跑（只给建议，不动手）。"""
    www = root / "www"
    if not www.is_dir():
        www = root
    has_js = (www / "js").is_dir() or (www / "data").is_dir()
    if not has_js:
        return ["没看到 www/js 或 www/data，不像 MV/MZ 的包"]
    mz = (www / "js" / "rmmz_core.js").exists()
    ver = "MZ" if mz else "MV"
    return [
        f"这是 RPG Maker {ver} 的包。汉化侧不受影响：www/data 里的 .json 直接翻译，"
        "工具已经支持。",
        f"游玩侧：{ver} 的游戏本体就是 www/ 里的 JS，跟平台无关。",
        "  最简单的办法：装一个 Linux 版 RPG Maker MV/MZ 试玩版（Steam 有），"
        "把 www/ 整个换进去。",
        "  或者用 nw.js 的 Linux 版：官网下 nwjs-normal-linux-x64，"
        "解包后 `./nw /path/to/GameDir/www` 就能跑。",
        "  MV 用的是 nw.js 0.29 附近，MZ 用 0.48+；版本差太多会白屏，"
        "那就换对应的 nw 版本。",
    ]


def unity_advice(root: Path) -> list[str]:
    """Unity 的 Windows 包：没有跨平台捷径。"""
    data = next((p for p in root.iterdir() if p.name.endswith("_Data") and p.is_dir()), None)
    if not data:
        return ["没看到 xxx_Data 目录，不像 Unity 的包"]
    exe = next((p for p in root.glob("*.exe")), None)
    return [
        "这是 Unity 的 Windows 包。汉化侧不受影响：Assembly-CSharp.dll 里的字符串"
        "可以直接抽出来翻（工具已支持）。",
        "游玩侧没有 Ren'Py 那样的捷径——UnityPlayer.dll 是平台二进制，"
        "Data/ 里的 .assets 也跟引擎版本绑定，换 Linux 引擎会读不了。所以只有两条路：",
        "  1) 用 Wine / Proton 跑 .exe（推荐，见 README「Windows 游戏」）；",
        "  2) 如果作者发过 Linux 版，直接用 Linux 版 + 复制翻译好的 .assets。",
        f"Wine 试运行：`wine {exe.name if exe else 'Game.exe'}`（工作目录必须是游戏根目录）",
    ]
