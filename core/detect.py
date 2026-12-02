"""引擎探测：把一个游戏目录/启动文件判定成 renpy / rpgmaker / unity / unknown

判定优先级按「特征强度」排，不按目录里文件多少：
  1. Ren'Py      —— renpy/ 目录、*.rpa、game/ 下有 .rpyc、lib/py3-linux-x86_64
  2. RPG Maker   —— data/System.json + js/rmmz_core.js(MZ) 或 www/js/rpg_core.js(MV)
  3. Unity       —— *_Data/Managed/Assembly-CSharp.dll、UnityPlayer.so、globalgamemanagers
  4. 其他引擎    —— 只做提示，返回 unknown 但带上线索

输入可以是：
  * 游戏根目录（含 game/ 或 www/ 的）
  * 启动脚本（.sh / .AppImage / 无后缀可执行）
  * .exe（wine 跑的 Windows 版，同样按目录判断）
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


@dataclass
class Detection:
    engine: str                      # renpy | rpgmaker | unity | unknown
    root: Path                       # 真正要操作的根目录
    launch: Optional[Path] = None     # 启动入口（探测到才填）
    variant: str = ""                # MZ / MV / Mono / IL2CPP …
    # 审计 P2-14：data_dir 的语义只有一个 —— RPG Maker（MV/MZ/VX Ace）的
    # 数据目录（`data/`、`www/data/`、VX Ace 的 `Data/`）。Ren'Py / Unity
    # 以及「只看到 Game.ini」的分支**不填**这个字段，避免它变成「随便什么
    # 引擎根」的袋子，进而让缓存键层级跟着布局漂移（P0-2 / P2-13）。
    data_dir: Optional[Path] = None
    # 引擎真正所在的那一层，所有引擎都填（探测阶段就算好）。pipeline 用它
    # 做缓存键 / 输出目录，不再靠 `data_dir.parent` 反推。
    engine_root: Optional[Path] = None
    evidence: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.engine != "unknown"

    def summary(self) -> str:
        s = f"{self.engine}"
        if self.variant:
            s += f" ({self.variant})"
        return s


# ------------------------------------------------------------------ 入口归一
# 拖文件进来时，只有这些后缀才可能是「游戏根目录里的启动器/归档」。
# 审计 P2-4 残留：旧实现无条件取父目录，于是拖一个桌面上的 README.txt
# 就把 ~/Desktop 当成游戏根，探测落空后只列一堆目录内容，用户看不出
# 是路径选错了。
_LAUNCH_SUFFIXES = frozenset({
    ".sh", ".exe", ".appimage", ".bat", ".rpa", ".rpy", ".rpyc",
    ".x86_64", ".x86", ".bin", ".command", ".desktop", "",
})


def normalize_input(p: str | os.PathLike) -> Path:
    """把用户拖进来的东西归一成「目录」：目录直接用，文件取父目录（智能上跳）"""
    path = Path(p).expanduser()
    if path.is_dir():
        return _smart_root(path)
    if path.is_file():
        # AppImage / 可执行脚本 / .exe 都在游戏根目录里。
        # 只接受「像启动器」的文件；其它文件（.txt/.png/.zip…）取父目录
        # 得到的「游戏根」几乎必然是错的，直接抛错让上层报路径问题。
        suffix = path.suffix.lower()
        if suffix not in _LAUNCH_SUFFIXES:
            raise ValueError(
                f"这是文件不是游戏目录：{path.name}（请拖游戏目录，或拖 .sh/.exe/.AppImage 启动器）"
            )
        return _smart_root(path.parent)
    raise FileNotFoundError(f"路径不存在: {p}")


# 认「这一层像不像游戏根」的标记（下探时用）
_ROOT_MARKERS = (
    "game",            # Ren'Py
    "www",             # MV
    "data",            # MZ / VX Ace
    "renpy",
    "Game.ini",
    "Game.exe",
    "nw.dll",
    "lib",
)


def _looks_like_root(p: Path) -> bool:
    """这一层自己就带引擎标记？（用于下探）"""
    try:
        entries = {e.name for e in p.iterdir()}
    except OSError:
        # 审计 P2-7：读不了就不算「像游戏根」，交给上层报路径问题。
        return False
    if any(m in entries for m in _ROOT_MARKERS):
        return True
    return any(e.endswith("_Data") for e in entries)


def _smart_root(d: Path) -> Path:
    """从拖进来的目录往上/往下找真正的游戏根。

    向上：用户拖的是 `GameDir/game` 或 `GameDir/www`，要回到 GameDir。

    向下（审计 P2-4）：发行包常多套一层 ——
        MyGame-1.0/            ← 用户拖这层
            MyGame/            ← 引擎真正在这层
                game/  lib/
    旧实现只往上跳，于是 `MyGame-1.0` 这一层既没有 `game/` 也没有
    `renpy/`，探测直接判 unknown。而 `engine_root()` 又指望
    `det.data_dir` / 引擎标记来归一，两层互相等对方先做，结果谁都
    没做 —— 同一份游戏拖外层和拖内层落到两个不同缓存，白烧几万条
    额度（审计 P0-13）。

    这里先往上退（无歧义），再看能不能往下探一层（有歧义所以加约束：
    唯一子目录 + 该子目录自带标记 + 当前层自己不带标记）。
    """
    d = d.resolve()
    # 如果是 game/ 或 www/ 或 xxx_Data 的子目录，往上退
    for _ in range(3):
        name = d.name.lower()
        if name in ("game", "www", "data", "tl"):
            d = d.parent
            continue
        if name.endswith("_data"):
            d = d.parent
            continue
        break

    # 向下探一层：只在「自己不像游戏根」且「恰好一个子目录、那个子目录像」
    # 时采纳。多子目录不猜（可能是 `MyGame/` + `_CommonRedist/`，也可能
    # 是用户把整个下载目录拖进来了）。
    if not _looks_like_root(d):
        try:
            subs = [c for c in d.iterdir() if c.is_dir() and not _is_noise_dir(c.name)]
        except OSError:
            subs = []
        if len(subs) == 1 and _looks_like_root(subs[0]):
            return subs[0]
    return d


# 发行包里常见但不含游戏的伴随目录（macOS 的资源分叉、Windows 的可再发行组件、
# 各家启动器的安装包）。下探找引擎根时必须忽略，否则「恰好一个子目录」永远
# 不成立 —— 实测 Nano-control 的包里有 `Nano-control Plus v23/` 和
# `__MACOSX/`，于是下探逻辑失效，两条拖法又落回两个不同目录。
_NOISE_DIRS = frozenset({
    "__macosx", ".git", ".svn", "__pycache__", "node_modules",
    "_commonredist", "commonredist", "redist", "_redist",
    "directx", "dotnet", "vcredist", "dxwebsetup",
    "steam_api", "steamapi", "support", "_support",
    "__installer", "installer",
})


def _is_noise_dir(name: str) -> bool:
    n = name.lower().strip()
    return n.startswith(".") or n in _NOISE_DIRS


# ------------------------------------------------------------------ 单项探测
def _has(d: Path, *rels: str) -> Optional[Path]:
    for r in rels:
        p = d / r
        if p.exists():
            return p
    return None


def _glob_any(d: Path, pattern: str, limit: int = 1) -> list[Path]:
    out = []
    try:
        for p in d.rglob(pattern):
            out.append(p)
            if len(out) >= limit:
                break
    except (PermissionError, OSError):
        # 审计 P2-7：权限不足的子目录直接跳过即可 —— 探测只需要「找到一份
        # 证据」，某个不可读的子目录不影响其它分支。但这不是无声的：把已经
        # 拿到的部分返回，调用方据此照常判定。
        pass
    return out


def _renpy_tl_ok(game: Path) -> bool:
    """`game/tl/` 是不是真的翻译目录，而不是一个空壳。

    审计 P2-1：旧判据只要求 `game/tl` 是个目录，于是任意项目手动建一个
    空 `tl/`（或残留的 `tl/`）就被判成 renpy，pipeline 拿 Ren'Py 适配器
    去处理空壳，最后报「没有提取到任何文本」—— 根因被完全掩盖。
    现在要求 tl/ 下真有翻译脚本或语言子目录。
    """
    tl = game / "tl"
    if not tl.is_dir():
        return False
    if any(tl.glob("*.rpy")) or any(tl.glob("*.rpyc")):
        return True
    try:
        return any(c.is_dir() for c in tl.iterdir())
    except OSError:
        # 审计 P2-7：tl/ 读不了等于「无法确认」，按非翻译目录处理，
        # 不因此把项目判成 renpy（宁可漏判也不误判）。
        return False


def _renpy_lib_hits(root: Path) -> list[str]:
    """Ren'Py 自带的引擎库目录。

    审计 P2-2：`lib/py3-linux-*`（Ren'Py 8）与 `lib/linux-*`（Ren'Py 7）
    都是引擎本体，残缺包常常只剩它们而 `renpy/` 缺失。旧实现把它们放在
    hits 里、strong 里却没有 → `hits and strong` 恒假 → 明明有引擎库
    也判 unknown。
    """
    lib = root / "lib"
    if not lib.is_dir():
        return []
    hits = []
    for pat in ("py3-linux-x86_64*", "py3-linux-i686", "py3-linux-aarch64",
                "linux-x86_64", "linux-i686", "linux-aarch64"):
        if any(lib.glob(pat)):
            hits.append(f"lib/{pat}")
    return hits


def _detect_renpy(root: Path, det: Detection) -> bool:
    game = root / "game"
    hits = []
    if (root / "renpy").is_dir():
        hits.append("renpy/ 目录")
    hits.extend(_renpy_lib_hits(root))
    if game.is_dir():
        if list(game.glob("*.rpa")):
            hits.append(f"{len(list(game.glob('*.rpa')))} 个 .rpa")
        rpyc = list(game.glob("*.rpyc"))
        if rpyc:
            hits.append(f"{len(rpyc)} 个 .rpyc")
        if (game / "script.rpy").exists() or list(game.glob("*.rpy")):
            hits.append("明文 .rpy 脚本")
        if _renpy_tl_ok(game):
            hits.append("游戏内 tl/ 翻译目录")
    # 顶层也可能直接是 game 内容（打包异常的构建）
    if not hits and list(root.glob("*.rpa")):
        hits.append(f"{len(list(root.glob('*.rpa')))} 个 .rpa（顶层）")

    # 判定：任一强特征即可。明文 .rpy 也算 —— 解包后的项目就是纯 .rpy，
    # 不能因为「没有 rpa/rpyc」就否掉（这是最常见的中间状态）。
    #
    # 审计 P2-1：`game/tl` 只作证据、不进 strong（空 tl/ 会把非 Ren'Py
    # 项目判成 renpy）。P2-2：引擎库目录（lib/py3-linux-* / lib/linux-*）
    # 与 `renpy/` 同级，进 strong —— 残缺包只剩引擎库时也要认得出。
    strong = (
        (root / "renpy").is_dir()
        or bool(_renpy_lib_hits(root))
        or bool(list(game.glob("*.rpa")))
        or bool(list(game.glob("*.rpyc")))
        or bool(list(game.glob("*.rpy")))
        or bool(list(root.glob("*.rpa")))
    )
    if hits and strong:
        det.engine = "renpy"
        # 引擎根 = 含 game/ 的那一层（`game/` 存在即 root；顶层摊着 .rpa 时
        # 同样是 root）。
        det.engine_root = root
        det.evidence.extend(hits)
        for cand in ("renpy.sh", "launch.sh", "start.sh"):
            if (root / cand).exists():
                det.launch = root / cand
                break
        if det.launch is None:
            for p in root.glob("*.sh"):
                det.launch = p
                break
        return True
    return False


def _detect_vxace(root: Path, det: Detection) -> bool:
    """RPG Maker VX Ace / VX / XP（RGSS 系列）。

    和 MV/MZ 的根本区别：文本在 `Data/*.rvdata2`（Ruby Marshal），
    资源常打包在 `Game.rgss3a` —— 没有 System.json。
    """
    # 打包在归档里
    arc = None
    for pat in ("*.rgss3a", "*.rgss2a", "*.rgssad"):
        for p in root.glob(pat):
            arc = p
            break
        if arc:
            break

    # 已解包：Data/*.rvdata2
    ddir = None
    for c in (root / "Data", root / "data", root / "www" / "Data"):
        if (c / "Scripts.rvdata2").exists() or (c / "System.rvdata2").exists():
            ddir = c
            break

    ini = None
    for c in (root / "Game.ini", root / "game.ini"):
        if c.exists():
            ini = c
            break

    if not (arc or ddir or ini):
        return False

    det.engine = "rpgmaker"
    det.root = root
    # P2-14：VX Ace 的 data_dir 就是 `Data/`（大写），语义与 MV/MZ 一致；
    # 引擎根是它的上一级。只有 Game.ini 而没有 Data/ 时不填 data_dir。
    if ddir:
        det.data_dir = ddir
        det.engine_root = ddir.parent
        det.evidence.append(f"Data/*.rvdata2 @ {ddir.relative_to(root) if ddir != root else '.'}")
    else:
        det.engine_root = root
    if arc:
        det.evidence.append(f"归档 {arc.name}（{arc.stat().st_size:,} 字节）")
        det.variant = {".rgss3a": "VX Ace", ".rgss2a": "VX", ".rgssad": "XP"}.get(
            arc.suffix.lower(), "RGSS")
    if ini:
        det.evidence.append("Game.ini")
        try:
            # Game.ini 是 RPG Maker 用 ANSI 码页写的，日文环境下是 cp932。
            # `utf-8 + errors="ignore"` 会把 `Title=` 后面的日文全吃掉，
            # 只留一个空标题（审计 A5 P1-12 同类）。按顺序真解码，
            # 最后才退到 utf-8/ignore 保证不抛。
            txt = ""
            for enc in ("utf-8", "cp932", "shift_jis"):
                try:
                    txt = ini.read_text(encoding=enc)
                    break
                except (UnicodeDecodeError, LookupError):
                    continue
            else:
                txt = ini.read_text(encoding="utf-8", errors="ignore")
            for line in txt.splitlines():
                if line.lower().startswith("library="):
                    lib = line.split("=", 1)[1].strip()
                    det.evidence.append(f"Library={lib}")
                    if "301" in lib:
                        det.variant = det.variant or "VX Ace"
                    elif "202" in lib:
                        det.variant = det.variant or "VX"
                    elif "104" in lib:
                        det.variant = det.variant or "XP"
                elif line.lower().startswith("title="):
                    det.evidence.append(f"标题: {line.split('=',1)[1].strip()}")
        except OSError:
            # 审计 P2-7：Game.ini 读不了不影响主判定（arc/ddir 已定引擎），
            # 只是拿不到 Library=/Title= 这两条线索。留一条警告。
            det.warnings.append("Game.ini 读取失败（版本/标题线索缺失）")

    # 运行时 dll 也能确认版本
    for p in root.glob("System/RGSS*.dll"):
        det.evidence.append(p.name)
        if "301" in p.name:
            det.variant = "VX Ace"
        elif "300" in p.name:
            det.variant = det.variant or "VX"
        elif "202" in p.name:
            det.variant = det.variant or "VX"
        elif "104" in p.name:
            det.variant = det.variant or "XP"
        break

    det.variant = det.variant or "RGSS"

    for cand in ("Game.exe", "game.exe", "Game.sh"):
        if (root / cand).exists():
            det.launch = root / cand
            break

    if not ddir and not arc:
        det.warnings.append("只看到 Game.ini，没找到 Data/*.rvdata2 或 .rgss3a")
    return True


def _detect_rpgmaker(root: Path, det: Detection) -> bool:
    # MV: root/www/data ; MZ: root/data
    sysjson = None
    for d in (root / "data", root / "www" / "data"):
        p = d / "System.json"
        if p.exists():
            sysjson = p
            break
    if sysjson is None:
        found = _glob_any(root, "System.json", limit=3)
        for p in found:
            if p.parent.name == "data":
                sysjson = p
                break
    if sysjson is None:
        return False

    data_dir = sysjson.parent
    det.data_dir = data_dir
    det.root = root
    det.engine = "rpgmaker"
    # 审计 P2-14 / P2-13：引擎根对 MV 是 `www/`（含 data/ 与 js/ 的那层），
    # 对 MZ 是 root 本身。注意 MV 是 `root/www/data` 还是更外层 `data`
    # 一直有歧义，所以统一用「data_dir 的上一级，且该层确有 js/ 或 www/
    # 结构」来锚定，不靠猜层级。
    if data_dir.parent.name == "www" and (data_dir.parent / "js").is_dir():
        det.engine_root = data_dir.parent
    elif (data_dir.parent / "js").is_dir():
        det.engine_root = data_dir.parent
    else:
        # 没有 js/（残缺包）：MZ 用 root，MV 用 www 层（data_dir.parent）。
        det.engine_root = data_dir.parent if data_dir.parent.name == "www" else root
    det.evidence.append(f"System.json @ {data_dir.relative_to(root)}")

    # MV / MZ 区分
    mz_core = list(root.glob("js/rmmz_core.js")) or list(root.glob("www/js/rmmz_core.js"))
    mv_core = list(root.glob("js/rpg_core.js")) or list(root.glob("www/js/rpg_core.js"))
    if mz_core:
        det.variant = "MZ"
        det.evidence.append("js/rmmz_core.js")
    elif mv_core:
        det.variant = "MV"
        det.evidence.append("js/rpg_core.js")
    else:
        det.variant = "MV/MZ"

    # 加密 key
    try:
        sys_data = json.loads(sysjson.read_text(encoding="utf-8"))
        key = sys_data.get("encryptionKey") or ""
        if key:
            det.evidence.append("加密资源（有 encryptionKey）")
            enc = len(_glob_any(root, "*.rpgmvp", limit=1))
            if enc:
                det.evidence.append("发现 .rpgmvp 加密图")
        title = sys_data.get("gameTitle")
        if title:
            det.evidence.append(f"标题: {title}")
    except Exception as e:
        # 审计 P2-7：解析失败不影响引擎判定（已经靠文件名认出来了），
        # 但要留痕 —— 加密 key / 标题 / 变体提示都拿不到了。
        det.warnings.append(f"读 System.json 失败（加密/标题信息缺失）: {e}")

    # 启动入口
    if det.variant == "MZ":
        for cand in (root / "nw", root / "Game.exe", root / "nw.exe"):
            if cand.exists():
                det.launch = cand
                break
    for cand in sorted(root.glob("*.sh")) + sorted(root.glob("*.AppImage")):
        det.launch = det.launch or cand
    for cand in sorted(root.glob("*.exe")):
        det.launch = det.launch or cand
        break
    return True


def _unity_data_dirs(root: Path) -> list[Path]:
    """`*_Data/` 候选，按「像不像真正的运行时数据目录」排序。

    审计 P2-3：旧实现取 `data_dirs[0]`，依赖 `root.iterdir()` 的顺序 ——
    备份 / DLC / 旧版本残留目录可能排在前面，于是 Mono/IL2CPP 判定跟着错。
    这里按证据强度打分，同分按名字排（保证确定性）。
    """
    if not root.is_dir():
        return []
    dirs = [p for p in root.iterdir() if p.is_dir() and p.name.endswith("_Data")]

    def score(d: Path) -> tuple:
        s = 0
        if (d / "Managed" / "Assembly-CSharp.dll").exists():
            s += 100
        if (d / "globalgamemanagers").exists():
            s += 80
        if (d / "resources.assets").exists():
            s += 40
        if (d / "il2cpp_data").is_dir():
            s += 30
        if (d / "Managed").is_dir():
            s += 10
        if list(d.glob("*.assets")):
            s += 5
        return (-s, d.name)

    return sorted(dirs, key=score)


def _detect_unity(root: Path, det: Detection) -> bool:
    data_dirs = _unity_data_dirs(root)
    hits: list[str] = []
    strong: list[str] = []
    variant = ""
    dd: Optional[Path] = None
    if data_dirs:
        dd = data_dirs[0]
        hits.append(f"{dd.name}/")
        strong.append(f"{dd.name}/")
        if (dd / "Managed" / "Assembly-CSharp.dll").exists():
            strong.append("Managed/Assembly-CSharp.dll")
            variant = "Mono"
        elif (dd / "il2cpp_data").is_dir() or (dd / "Managed" / "Metadata").is_dir():
            strong.append("il2cpp_data/")
            variant = "IL2CPP"
        if (dd / "resources.assets").exists():
            strong.append("resources.assets")
        if list(dd.glob("*.assets")):
            strong.append(f"{len(list(dd.glob('*.assets')))} 个 .assets")
        if (dd / "globalgamemanagers").exists():
            strong.append("globalgamemanagers")
    if (root / "UnityPlayer.so").exists():
        hits.append("UnityPlayer.so")
        strong.append("UnityPlayer.so")
    # 有些 Linux 版把 assets 直接放根目录（弱证据，单独不算数）
    if not data_dirs and list(root.glob("*.assets")):
        hits.append("根目录 .assets")

    # 审计 P2-3：至少两项强证据才判 unity —— 单个 `UnityPlayer.so`、一个
    # 游离的 `.assets`、或者一个空的 `*_Data/`（素材包里都能撞上）单独都不算数。
    # 合规的组合：`*_Data/` + Assembly-CSharp.dll / globalgamemanagers /
    # resources.assets / *.assets / UnityPlayer.so。
    if len(strong) >= 2:
        det.engine = "unity"
        det.variant = variant or "Unity"
        # 引擎根是 `*_Data/` 的上一级（就是 root 本身，这里显式写出来，
        # 让 P2-14 的「所有引擎都填 engine_root」成立）。
        det.engine_root = root
        det.evidence.extend(hits)
        for cand in sorted(root.glob("*.x86_64")) + sorted(root.glob("*.sh")) + \
                sorted(root.glob("*.AppImage")):
            det.launch = cand
            break
        # IL2CPP 提醒
        if variant == "IL2CPP":
            det.warnings.append(
                "IL2CPP 游戏静态改文本基本不可行，建议用 BepInEx + XUnity 运行时路线"
            )
        return True
    return False


# 其他引擎的线索表（只提示，不处理）
OTHER_ENGINES = [
    (("*.xp3",), "KiriKiri (XP3)", "kiriKiri2 / xp3 解包工具"),
    (("*.arc",), "BGI / Ethornell", "arc_unpacker"),
    (("*.int",), "CatSystem2", "GARbro / IntParse"),
    (("*.pfs",), "Artemis", "GARbro"),
    (("*.pac",), "RealLive", "rlvm / GARbro"),
    (("nscript.dat",), "NScripter", "nsdec"),
    (("*.wolf", "Data.wolf"), "Wolf RPG", "WolfDec / GARbro"),
    (("*.ks", "*.tjs"), "吉里吉里 (KAG)", "KAG 脚本明文，可直接改"),
]


def detect(path: str | os.PathLike) -> Detection:
    root = normalize_input(path)
    det = Detection(engine="unknown", root=root)

    if _detect_renpy(root, det):
        return det
    if _detect_vxace(root, det):
        return det
    # Unity 要排在 rpgmaker 之前。
    #
    # 审计 P0-14：`_detect_rpgmaker` 只要看到 `Game.ini` 就返回 True，而
    # `Game.ini` 不是 RPG Maker 独有的 —— 有些 Unity 打包工具、以及从
    # RM 移植到 Unity 的项目都会留着它。旧的顺序里 rpgmaker 先返回，
    # 于是这类游戏被当成 RPG Maker：`_data_dir()` 找不到 `System.json`
    # 直接抛 RuntimeError，或者更糟 —— 找到某个同名目录，按错误的
    # 结构去读 `Map*.json`，提取出 0 条却报告成功。
    #
    # Unity 的判据（`*_Data/` + `Managed/Assembly-CSharp.dll` + `*.assets`）
    # 比「有个 Game.ini」强得多，所以让它先认领。
    if _detect_unity(root, det):
        return det
    if _detect_rpgmaker(root, det):
        return det

    # 都不匹配：给线索
    #
    # 审计 P2-6：旧实现 `list(root.glob(pat)) or list(root.rglob(pat))[:1]`
    # 会先把全树所有匹配物化成 list 再切一片 —— 几万文件的素材包上，8 组
    # pattern 逐个全树遍历，探测阶段就卡几十秒；而且 `break` 只跳出内层
    # `for pat`，外层 8 个引擎继续跑，`det.variant` 被最后一个命中的覆盖。
    # 现在：用统一的 `_glob_any(limit=1)` 短路，命中一条就跳出外层（for-else），
    # variant 只在为空时才写。
    for pats, name, tool in OTHER_ENGINES:
        hit = None
        for pat in pats:
            top = next(iter(root.glob(pat)), None)
            if top or _glob_any(root, pat, limit=1):
                hit = pat
                break
        if hit:
            det.evidence.append(f"疑似 {name} → 可用 {tool}")
            det.variant = det.variant or name
            break
    if not det.evidence:
        try:
            sample = [p.name for p in list(root.iterdir())[:12]]
            det.evidence.append("目录内容: " + ", ".join(sample))
        except OSError:
            # 审计 P2-7：根目录不可读（权限/已卸载的挂载点）。这时没有
            # 任何目录内容可展示，但仍要把「读不了」告诉用户，而不是
            # 让 evidence 空着让上层以为「目录是空的」。
            det.evidence.append("目录不可读（权限不足或挂载点已失效）")
    return det


if __name__ == "__main__":
    import sys
    for arg in sys.argv[1:]:
        d = detect(arg)
        print(f"== {arg}")
        print(f"   引擎: {d.summary()}")
        print(f"   根目录: {d.root}")
        if d.launch:
            print(f"   启动: {d.launch}")
        if d.data_dir:
            print(f"   数据: {d.data_dir}")
        for e in d.evidence:
            print(f"   · {e}")
        for w in d.warnings:
            print(f"   ! {w}")
