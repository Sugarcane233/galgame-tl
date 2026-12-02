# -*- coding: utf-8 -*-
"""给汉化完的游戏生成启动快捷方式（.desktop）。

需求的来源：翻完一个游戏，玩家还得自己跑到下载目录里找那个 .x86_64 / .sh
双击，翻过的十几个游戏放在一起分不清谁是谁。这里做一件事——把游戏的
启动器和**它自己的图标**绑成一个桌面条目，图标一律用游戏原图，绝不换成
galgame-tl 的图标（那样主人一眼看不出是哪个游戏）。

图标从哪来（按可靠性排序，各引擎不同）
--------------------------------------
Ren'Py   game/gui/window_icon.png（256x256 RGBA，几乎每个游戏都有）
         → 退回 game/icon.png、根目录 icon.png
RPG MV/MZ 根目录 icon/icon.png（nw.js 的 window.icon）
         → 退回 package.json 里 window.icon 指的文件
RPG VX Ace 没有图标文件，从 Game.exe 里抠 PE 资源（vendor 里有 pefile？没有，
         那就退回用窗口标题生成字母图标，见下）
Unity    Linux 版的图标编译进可执行文件，静态抠不出来；
         _Data 里偶有 icon.png，多数没有 → 退回字母图标

「字母图标」是最后的兜底：用游戏的显示名首字 + 固定配色画一张 256x256 PNG。
它不是游戏原图标，但至少同一个游戏每次生成的完全一样（颜色由名字哈希决定），
而且比空图标好看。

.desktop 写到哪里
-----------------
只写 ~/.local/share/applications/<slug>.desktop（应用抽屉 / 开始菜单可见）。

桌面目录（~/桌面、~/Desktop）**默认不写**。理由：桌面副本和应用列表里的
那份互不联动 —— 删了应用列表里的，桌面上那个还留着，变成点不开的孤儿；
而用户通常只想要应用抽屉里有个图标。真要桌面图标，从应用抽屉里拖出来
比程序偷偷写一份干净得多。

`create(..., also_desktop=True)` 仍保留桌面写入能力（给脚本用），
`remove_desktop_copies()` 可以把旧版本留下的桌面副本清掉。

幂等
----
同一游戏重复生成会覆盖同一个文件（slug 由目录名决定），不会堆一堆副本。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

# 图标搜索：相对游戏根目录，按优先级排列
_ICON_CANDIDATES = {
    "renpy": (
        "game/gui/window_icon.png",
        "game/icon.png",
        "game/gui/icon.png",
        "icon.png",
        "game/gui/main_menu.png",
    ),
    "rpgmaker": (
        "icon/icon.png",
        "icon/icon.ico",
        "www/icon/icon.png",
        "Game/icon/icon.png",
    ),
    "unity": (
        "icon.png",
        "Icon.png",
        "*_Data/icon.png",
        "*_Data/*.png",
    ),
    "rpgmaker_vxace": (
        "icon.png",
        "Icon.png",
    ),
}

# 字母图标配色：按名字哈希取，保证同一游戏每次一样
_LETTER_COLORS = (
    (0x3B, 0x7D, 0xDD), (0x7C, 0x5C, 0xFF), (0x2E, 0xA0, 0x6A),
    (0xD9, 0x7B, 0x2E), (0xC0, 0x4A, 0x6B), (0x2A, 0x9D, 0xB8),
    (0x8A, 0x5A, 0xC0), (0xB0, 0x8A, 0x2E),
)

# 这些字段里的引号/反斜杠要转义，否则 .desktop 解析出错
_SAFE_NAME = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff._-]+")


@dataclass
class ShortcutResult:
    ok: bool = False
    desktop_path: str = ""          # ~/.local/share/applications 下那个
    desktop_icon_path: str = ""     # 拷贝出来的图标
    icon_source: str = ""           # original / generated
    launch: str = ""                # 实际的启动命令
    messages: list[str] = field(default_factory=list)
    error: str = ""

    def summary(self) -> str:
        if not self.ok:
            return f"快捷方式生成失败：{self.error}"
        src = "游戏原图标" if self.icon_source == "original" else "生成的字母图标"
        return f"快捷方式已创建（图标：{src}）"


# ---------------------------------------------------------------- 定位

def _launch_candidates(root: Path, det) -> list[Path]:
    """按可靠性列出可能的启动器。先看 detect 给的，再自己扫。"""
    out: list[Path] = []
    seen: set[str] = set()

    def add(p):
        if not p:
            return
        pp = Path(p)
        if not pp.is_absolute():
            pp = root / pp
        try:
            rp = str(pp.resolve())
        except Exception:
            rp = str(pp)
        if rp in seen or not pp.is_file():
            return
        seen.add(rp)
        out.append(pp)

    if det is not None and getattr(det, "launch", None):
        add(det.launch)
    # 引擎各自的常见命名
    for pat in ("*.x86_64", "*.x86", "*.sh", "*.AppImage", "Game", "nw", "nw.exe",
                "*.exe"):
        for p in sorted(root.glob(pat)):
            if p.is_file():
                add(p)
    return out


def _pick_launch(root: Path, det, prefer_compat: bool = False) -> Optional[Path]:
    """挑一个真正能跑的启动器。

    优先级：detect 的结论 > 根目录可执行的 *.x86_64 / *.AppImage > *.sh > Game
    排除明显不是游戏本体的（uninstall、crash handler、dotnet 之类）。

    prefer_compat=True（用户勾了「Windows 转 Linux」）时改走兼容层：
    生成/复用一个 `run-with-<proton|wine>.sh`，直接返回它。这是唯一对
    **所有** Windows 包都成立的启动方式 —— 原来的「换 Ren'Py Linux 引擎」
    只对 Ren'Py 有效，而且需要本机正好有可借的 py3-linux-*（实测多数机器
    没有，RPG Maker / Unity 更是完全没有这条路）。
    """
    if prefer_compat:
        from . import winlaunch
        exe = winlaunch.pick_exe(root, det)
        if exe is not None:
            compat = winlaunch.find_compat()
            if compat is not None:
                return winlaunch.write_launcher(root, exe, compat)

    bad = re.compile(
        r"(unins|uninst|crash|handler|UnityCrashHandler|dotnet|mono|"
        r"steam_api|linuxdeploy|\.so$)", re.I)
    cands = [p for p in _launch_candidates(root, det)
             if not bad.search(p.name)]

    # Windows 二进制不能当 Linux 启动器（审计 A7 B4）。
    #
    # `_launch_candidates` 里含 `*.exe` / `.dll`，用在「探测线索」没问题，
    # 但直接把 `.desktop` 的 Exec 指向 `Game.exe` 在 Linux 上起不来
    # （除非系统装了 wine 的 binfmt 且用户配好了）。旧实现挑中 .exe 照样
    # 返回，`create()` 里 `res.ok=True`，界面显示「快捷方式已创建」，
    # 用户双击打不开还以为是自己环境的问题。
    #
    # 现在：`.exe` / `.dll` 一律不算候选；一个都剩不下就返回 None，
    # 让 `create()` 给出「这是 Windows 包，请勾选兼容层启动」的明确错误。
    _WIN = (".exe", ".dll", ".bat", ".cmd", ".msi")
    cands = [p for p in cands if p.suffix.lower() not in _WIN]
    if not cands:
        return None

    # 装了 BepInEx（Unity 运行时汉化）就必须走 run_bepinex.sh，直接开游戏本体
    # 会绕过 doorstop，词表根本不加载 —— 玩家看到的是英文，还以为汉化没生效。
    if (root / "BepInEx" / "core" / "BepInEx.Preloader.dll").is_file():
        runner = root / "run_bepinex.sh"
        if runner.is_file():
            runner.chmod(0o755)
            return runner

    def score(p: Path) -> tuple:
        ex = os.access(p, os.X_OK)
        n = p.name.lower()
        s = 0
        if det is not None and getattr(det, "launch", None):
            try:
                if p.resolve() == Path(det.launch).resolve():
                    s += 100
            except Exception:
                pass
        if n.endswith(".x86_64") or n.endswith(".x86"):
            s += 40
        elif n.endswith(".appimage"):
            s += 35
        elif n.endswith(".sh"):
            s += 20
        elif n == "game":
            s += 15
        elif n.endswith(".exe"):
            s -= 10            # .exe 在 Linux 上跑不了，只能是 hint
        if ex:
            s += 10
        return (-s, len(p.name), n)

    cands.sort(key=score)
    return cands[0]


def _game_title(root: Path) -> str:
    """游戏的显示名：优先 package.json 的 window.title，否则用目录名。"""
    pj = root / "package.json"
    if pj.is_file():
        try:
            d = json.loads(pj.read_text(encoding="utf-8", errors="replace"))
            w = d.get("window") or {}
            t = (w.get("title") or d.get("displayName") or d.get("name") or "").strip()
            if t:
                return t
        except Exception:
            pass
    return root.name


def _slug(text: str, extra: str = "") -> str:
    """做文件名用的稳定 slug。带 extra（游戏根路径）的哈希避免同名撞车。"""
    base = _SAFE_NAME.sub("-", text).strip("-")[:48] or "galgame"
    h = hashlib.sha1((str(text) + "|" + extra).encode("utf-8")).hexdigest()[:8]
    return f"{base}-{h}"


# ---------------------------------------------------------------- 图标

def find_icon(root: Path, engine: str) -> Optional[Path]:
    """找游戏自带的图标文件。找不到返回 None。"""
    pats = _ICON_CANDIDATES.get(engine or "", ()) + _ICON_CANDIDATES["renpy"][:2]
    for pat in pats:
        if "*" in pat:
            for p in sorted(root.glob(pat)):
                if p.is_file() and p.stat().st_size > 512:
                    return p
            continue
        p = root / pat
        if p.is_file() and p.stat().st_size > 512:
            return p
    # 从 package.json 的 window.icon 里取（MZ 有些游戏改了路径）
    pj = root / "package.json"
    if pj.is_file():
        try:
            d = json.loads(pj.read_text(encoding="utf-8", errors="replace"))
            ic = ((d.get("window") or {}).get("icon") or "").strip()
            if ic:
                p = root / ic
                if p.is_file() and p.stat().st_size > 512:
                    return p
        except Exception:
            pass
    return None


def _make_letter_icon(title: str, out: Path) -> bool:
    """用标题首字画一张 256x256 圆角底 + 白色字的 PNG。"""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return False
    size = 256
    h = int(hashlib.sha1(title.encode("utf-8")).hexdigest(), 16)
    r, g, b = _LETTER_COLORS[h % len(_LETTER_COLORS)]
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    # 圆角方底，半径 20% 是现代图标的主流比例
    dr.rounded_rectangle((0, 0, size - 1, size - 1), radius=size // 5,
                         fill=(r, g, b, 255))
    ch = (title.strip()[:1] or "G").upper()
    font = None
    for cand in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    ):
        if os.path.exists(cand):
            try:
                font = ImageFont.truetype(cand, size // 2)
                break
            except Exception:
                continue
    if font is None:
        font = ImageFont.load_default()
    try:
        box = dr.textbbox((0, 0), ch, font=font)
        w, hh = box[2] - box[0], box[3] - box[1]
        dr.text(((size - w) / 2 - box[0], (size - hh) / 2 - box[1]), ch,
                font=font, fill=(255, 255, 255, 255))
    except Exception:
        dr.text((size // 3, size // 3), ch, font=font, fill=(255, 255, 255, 255))
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        im.save(out, "PNG")
        return True
    except Exception:
        return False


def prepare_icon(root: Path, engine: str, title: str, dest_dir: Path,
                 log: Callable[[str], None]) -> tuple[Optional[Path], str]:
    """把图标落到 dest_dir，返回 (路径, 来源)。来源是 original / generated / 空。

    三条失败路径都必须**把半成品删掉**（审计 A4 P2-5）：
    旧实现在 `.ico` 转换失败时会留下一个 0 字节的 `icon.png`，
    `prepare_icon` 却返回 `(None, "")` —— 于是 `create()` 不写 `Icon=`，
    这个残留文件既不被引用也不被删除。更麻烦的是
    `library.apply_delete()` 只在**整个** `galgame-tl-icons/` 为空时才
    `rmdir`，一个空壳 `<slug>/icon.png` 就能让整个目录永远收不掉，
    长期累积一堆空壳。
    """
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        # mkdir 失败（权限/只读盘）原来会直接抛到 `create()`，脚本直调
        # `create()` 时直接崩；这里降级成「没图标」。
        log(f"  ! 图标目录建不了（{e}），跳过图标")
        return None, ""

    out = dest_dir / "icon.png"

    def _fail(msg: str) -> None:
        """失败清理：删掉可能写了一半的 out + 空目录。"""
        log(msg)
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass
        _prune_dir(dest_dir)

    src = find_icon(root, engine)
    if src is not None:
        try:
            if src.suffix.lower() == ".png":
                # 原子落盘：先 copy 到临时名再 replace，避免留下半截 png
                tmp = out.with_suffix(".png.tmp")
                shutil.copy2(src, tmp)
                os.replace(tmp, out)
                return out, "original"
            # .ico / .jpg 之类转成 png：.desktop 的 Icon= 只认 png/svg/xpm
            try:
                from PIL import Image
                im = Image.open(src).convert("RGBA")
                tmp = out.with_suffix(".png.tmp")
                im.save(tmp, "PNG")
                if tmp.stat().st_size <= 0:
                    raise OSError("生成的 PNG 是 0 字节")
                os.replace(tmp, out)
                return out, "original"
            except Exception as e:
                _fail(f"  ! 图标 {src.name} 转 PNG 失败（{e}），改用生成图标")
        except Exception as e:
            _fail(f"  ! 拷贝图标失败（{e}），改用生成图标")

    if _make_letter_icon(title, out):
        try:
            if out.stat().st_size > 0:
                return out, "generated"
        except OSError:
            pass
        _fail("  ! 生成的字母图标是空的")
    else:
        _fail("  ! 生成字母图标失败（Pillow 未装？）")
    return None, ""


def _prune_dir(dest_dir: Path) -> None:
    """目录空了就删掉它（一路往上删到 galgame-tl-icons 为止）。"""
    cur = Path(dest_dir)
    for _ in range(3):
        try:
            if not cur.is_dir() or any(cur.iterdir()):
                return
            cur.rmdir()
        except OSError:
            return
        if cur.name == "galgame-tl-icons":
            return
        parent = cur.parent
        if parent.name != "galgame-tl-icons":
            return
        cur = parent


# ---------------------------------------------------------------- .desktop

def _exec_arg(a: str) -> str:
    """把单个参数转成 Exec= 里的写法。

    .desktop 的 Exec 是按空白切参数的，所以**含空格的单个参数**要加引号；
    双引号内的 `"`、`` ` ``、`$`、`\\` 要反斜杠转义（freedesktop 规范）。
    注意：不能把整条命令用引号包起来 —— 那样会被当成一个可执行文件名。
    """
    # `%` 也要处理（审计 A4 P2-6）：freedesktop 把 Exec 里的 `%f` `%u`
    # `%i` 等当字段码，路径里出现 `%` 会被桌面环境替换成别的东西，
    # 启动命令直接错。规范要求字面量 `%` 写成 `%%`。
    a = str(a).replace("%", "%%")
    special = " \t\n\"\\$`"
    if a == "" or any(c in a for c in special):
        esc = (a.replace("\\", "\\\\").replace('"', '\\"')
               .replace("`", "\\`").replace("$", "\\$"))
        return f'"{esc}"'
    return a


def _quote_exec(*args: str) -> str:
    return " ".join(_exec_arg(a) for a in args)


def _desktop_entry(title: str, exec_args: tuple[str, ...], workdir: Path,
                   icon_path: Optional[Path]) -> str:
    def one_line(s: str) -> str:
        """把任意文本压成合法的 .desktop 字符串值。

        不止是「去掉换行」（审计 A4 P2-6）：freedesktop 的 .desktop 是
        逐行 `key=value`，值里出现裸换行会把后面内容变成新的键值行；
        控制字符（`\x00-\x1f`）同样非法；标题里带 `=` 会让解析方
        （`core/library.py:_desktop_of()` 用 `partition("=")`）截断。
        """
        s = str(s or "")
        # 控制字符 → 空格（\t 也一起，它是合法的但会让某些解析器困惑）
        s = re.sub(r"[\x00-\x1f\x7f]", " ", s)
        # 换行已被上面覆盖，这里再兜一次不同平台的 \r\n
        s = s.replace("\r", " ").replace("\n", " ").strip()
        return s

    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Version=1.0",
        f"Name={one_line(title)}",
        f"Comment={one_line('汉化版 · ' + title)}",
        f"Exec={_quote_exec(*exec_args)}",
        # Path=/Icon= 也必须过 one_line（审计 A4 P2-6）：
        # 目录名里带换行会把后面整段变成新键值行，桌面环境直接忽略条目。
        f"Path={one_line(str(workdir))}",
    ]
    if icon_path is not None:
        lines.append(f"Icon={one_line(str(icon_path))}")
    lines.extend([
        "Terminal=false",
        "Categories=Game;",
        "StartupNotify=true",
        # 让桌面环境把它和已有的游戏窗口归成一类
        f"StartupWMClass={one_line(title)}",
    ])
    return "\n".join(lines) + "\n"


def _ensure_exec(p: Path, log: Callable[[str], None]) -> None:
    """启动器得是可执行的，否则双击没反应。"""
    try:
        mode = p.stat().st_mode
        if not mode & stat.S_IXUSR:
            p.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            log(f"  已给 {p.name} 加上执行权限")
    except Exception as e:
        log(f"  ! 加执行权限失败: {e}")


def _applications_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base) if base else Path.home() / ".local" / "share"
    return root / "applications"


def _desktop_dirs() -> list[Path]:
    """找桌面目录。中文系统是 ~/桌面，英文是 ~/Desktop。"""
    cands: list[Path] = []
    try:
        out = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True,
                             text=True, timeout=5)
        d = out.stdout.strip()
        if d and d != str(Path.home()):
            cands.append(Path(d))
    except Exception:
        pass
    for name in ("桌面", "Desktop"):
        cands.append(Path.home() / name)
    seen: set[str] = set()
    out2: list[Path] = []
    for c in cands:
        if c.is_dir():
            k = str(c.resolve())
            if k not in seen:
                seen.add(k)
                out2.append(c)
    return out2


def create(root: Path, det=None, title: str = "",
           also_desktop: bool = False,
           prefer_compat: bool = False,
           log: Optional[Callable[[str], None]] = None) -> ShortcutResult:
    """给游戏建启动快捷方式。

    root  游戏根目录
    det   Detection 对象（拿 engine / launch 线索），可为 None
    title 显示名，空则自动取
    also_desktop
          是否同时往桌面目录放一份。**默认关** —— 用户要的是应用抽屉里的
          图标，桌面上再铺一个只会多一份要清理的东西（而且两处副本不会
          联动，删了一个另一个还留着）。真要桌面图标自己从应用抽屉拖。
    prefer_compat
          勾了「Windows 转 Linux」时传 True：不折腾引擎，直接用 Proton/Wine
          跑 .exe。对本机任何 Windows 包都成立。
    """
    log = log or (lambda *a: None)
    res = ShortcutResult()
    root = Path(root)
    if not root.is_dir():
        res.error = f"目录不存在: {root}"
        return res

    engine = getattr(det, "engine", "") if det is not None else ""

    launch = _pick_launch(root, det, prefer_compat)
    if launch is None:
        # 区分「压根没有可执行文件」和「只有 Windows 的 exe」——后者是
        # 最常见的情况，提示要直接告诉用户去勾哪个开关，而不是笼统的
        # 「没找到可执行的启动器」（审计 A7 B4）。
        from . import winlaunch
        has_exe = winlaunch.pick_exe(root, det) is not None
        if has_exe and not prefer_compat:
            res.error = ("这是个 Windows 包（只有 .exe），Linux 上不能直接启动。"
                         "请勾选「Windows 版通过兼容层运行」再生成快捷方式。")
        elif has_exe and prefer_compat:
            res.error = ("这是 Windows 包，需要兼容层，但本机没找到 Proton / Wine。"
                         "装一个：sudo apt install wine")
        else:
            res.error = "没找到可执行的启动器（目录里既没有 Linux 可执行文件，也没有 .exe）"
        return res

    # 标题也从游戏根取（package.json 的 window.title 通常比目录名干净：
    # 「Nano-control Plus v23 hotfixes」→「Nano-control」）
    game_root = launch.parent if launch.parent.is_dir() else root
    title = (title or "").strip() or _game_title(game_root)
    if game_root != root and title == _game_title(root) == root.name:
        title = _game_title(game_root)
    log(f"[快捷方式] 目标 {title}")
    log(f"  启动器 {launch.name}")
    _ensure_exec(launch, log)
    res.launch = str(launch)

    # 图标去「游戏根」找 —— 发行包常常多套一层
    # （Nano-control Plus v23 hotfixes/Nano-control Plus v23/icon/icon.png），
    # 在外层找只会退化成字母图标。
    slug = _slug(title, str(root))
    app_dir = _applications_dir()
    icon_dir = app_dir / "galgame-tl-icons" / slug
    icon_path, icon_src = prepare_icon(game_root, engine, title, icon_dir, log)
    if icon_src != "original" and game_root != root:
        # 外层再试一次（有些包把 icon 放在最外面）
        icon_path2, icon_src2 = prepare_icon(root, engine, title, icon_dir, log)
        if icon_src2 == "original":
            icon_path, icon_src = icon_path2, icon_src2
    res.icon_source = icon_src
    if icon_path:
        res.desktop_icon_path = str(icon_path)
        log(f"  图标 {icon_path.name}（{'游戏原图' if icon_src == 'original' else '生成'}）")

    # 启动命令：.sh 走 bash 更保险（有些游戏 .sh 没执行位或 shebang 怪）。
    # 这里必须传**参数列表**，让每个参数各自决定要不要加引号 ——
    # 把整串包成一个引号参数会让桌面环境找不到可执行文件。
    if launch.suffix.lower() == ".sh":
        exec_args = ("bash", str(launch))
    else:
        exec_args = (str(launch),)

    body = _desktop_entry(title, exec_args, launch.parent, icon_path)

    app_dir.mkdir(parents=True, exist_ok=True)
    dest = app_dir / f"{slug}.desktop"
    try:
        dest.write_text(body, encoding="utf-8")
        dest.chmod(0o755)
        res.desktop_path = str(dest)
        log(f"  写入 {dest}")
    except Exception as e:
        res.error = f"写 .desktop 失败: {e}"
        # 失败时别留半截文件（A4 P2-5 同族：桌面环境会去读它）
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        return res

    # 生成后回读自校验（审计 A4 P2-6 的收尾）：用 library 的解析器
    # 过一遍，确认 key=value 没被路径里的怪字符搞坏。解析不出就报错，
    # 免得用户双击没反应又查不出原因。
    try:
        from . import library as _lib
        parsed = _lib._desktop_of(dest)
        if not parsed.get("Exec") or not parsed.get("Name"):
            res.error = ".desktop 生成后回读校验失败（Exec/Name 缺失）"
            return res
    except Exception:
        pass          # 校验本身失败不该阻断正常流程

    if also_desktop:
        for d in _desktop_dirs():
            try:
                tgt = d / f"{slug}.desktop"
                tgt.write_text(body, encoding="utf-8")
                tgt.chmod(0o755)
                # GNOME 需要 trusted 标记才显示图标；gio 不在就跳过
                try:
                    subprocess.run(
                        ["gio", "set", str(tgt), "metadata::trusted", "true"],
                        capture_output=True, timeout=5)
                except Exception:
                    pass
                log(f"  桌面图标 {tgt}")
            except Exception as e:
                log(f"  ! 桌面图标写入失败（{d}）: {e}")

    res.ok = True
    res.messages.append(res.summary())
    return res


# ---------------------------------------------------------------- 清理桌面残留

def _desktop_copies_of(root: Path, title: str = "") -> list[Path]:
    """桌面目录里属于这个游戏的 .desktop 副本（不删，只找）。

    slug 里带路径哈希（`<目录名>-<sha1前8位>`），所以只认尾部哈希对得上
    的文件 —— 不能按名字模糊匹配，否则会把用户的其它图标一起扫进来。
    """
    title = (title or "").strip() or _game_title(Path(root))
    slug = _slug(title, str(root))
    tail = slug.rsplit("-", 1)[-1]
    out: list[Path] = []
    for d in _desktop_dirs():
        try:
            cands = list(d.glob(f"*-{tail}.desktop")) + [d / f"{slug}.desktop"]
        except Exception:
            continue
        for p in cands:
            if p.is_file() and p not in out:
                out.append(p)
    return out


def remove_desktop_copies(root: Path, title: str = "",
                          log: Optional[Callable[[str], None]] = None) -> list[Path]:
    """删掉这个游戏遗留在桌面目录里的 .desktop 副本。

    旧版本默认会往桌面也写一份；现在默认只写应用列表，所以升级后桌面
    上那些副本是孤儿 —— 它们不随应用列表里的删除一起消失，用户得自己
    一份份删。这里一次性收干净。
    """
    log = log or (lambda *a: None)
    removed: list[Path] = []
    for p in _desktop_copies_of(Path(root), title):
        try:
            p.unlink()
            removed.append(p)
            log(f"[快捷方式] 清掉桌面副本 {p}")
        except Exception as e:
            log(f"  ! 删不掉 {p}: {e}")
    return removed
