"""游戏库页面 —— 把汉化过的游戏集中起来，方便反复回来操作。

设计取舍
--------
* **状态不缓存**。每次刷新都现场扫磁盘（引擎、缓存条数、快捷方式在不在），
  因为用户很可能在文件管理器里删过东西；显示过期的「已汉化」比不显示更糟。
  扫描很便宜：识别引擎只看几个标志文件，缓存只读一个 JSON 的 len()。
* **删除必须过确认框，且确认框里列出真实路径**。用户点「删除」时看到的
  那几条路径就是最终会被 `rmtree` 的路径 —— 不写「删除游戏数据」这种
  含糊说法。删除计划由 `library.plan_delete()` 生成，UI 只负责展示与勾选。
* **打开目录用 xdg-open**，不自己实现文件管理器。

这个模块只碰 UI，所有磁盘操作都走 `core.library`。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea, QSizePolicy,
    QVBoxLayout, QWidget,
)

import ui_theme
from core import library as lib
from core import shortcut as sc


def display_path(raw) -> str:
    """P2-11（UI 侧）：库里存的是原文路径，删除计划用的是 resolve() 之后
    的路径。两处显示不一样，用户勾选时看到的和真正被删的不是同一串文字。
    这里统一走 resolve（不存在的路径退化为原样），保证列表、确认框、
    执行三处是同一个字符串。
    """
    try:
        return str(Path(raw).expanduser().resolve())
    except (OSError, RuntimeError):
        return str(raw)


def open_path(p) -> bool:
    """P2-7：跨平台打开目录。

    `core.library.open_in_file_manager` 只认 xdg-open，在 Windows/macOS 上
    恒失败，而且用 Popen 立即 return True —— xdg-open 起不来也报成功，
    调用方的 toast 永远不出现。这里按平台分派，并用 run(timeout) 拿到
    真实退出码：只有「命令确实启动成功」才返回 True。
    """
    import os
    import subprocess
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(p))            # type: ignore[attr-defined]
            return True
        cmd = ["open", str(p)] if sys.platform == "darwin" else ["xdg-open", str(p)]
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=8)
        if r.returncode != 0:
            return False
        return True
    except Exception:
        return False
from ui_widgets import Card, icon


# ---------------------------------------------------------------- 扫描线程

class ScanWorker(QThread):
    """后台扫描常见目录。QThread 里不能碰控件，只发信号。"""

    found = Signal(str, str, str)      # path, engine, variant
    finished_ok = Signal(int, float)   # 数量, 耗时
    failed = Signal(str)

    def __init__(self, depth: int = lib.SCAN_DEPTH, parent=None):
        super().__init__(parent)
        self.depth = depth
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        t0 = time.time()
        try:
            res = lib.scan(depth=self.depth, stop=lambda: self._stop)
            for root, det in res:
                self.found.emit(str(root), det.engine, det.variant)
            self.finished_ok.emit(len(res), time.time() - t0)
        except Exception as e:
            self.failed.emit(str(e))


# ---------------------------------------------------------------- 单个条目

class BrokenRow(QFrame):
    """P2-9：probe() 抛异常时的占位行。

    以前探查失败就 `continue`，这一行直接从书库消失（缓存目录权限坏掉、
    磁盘掉线都会触发）。显示一条带错误原因的占位行，比静默少一个游戏好得多。
    """

    def __init__(self, entry, err: Exception, page: "LibraryPage"):
        super().__init__()
        self.entry = entry
        self.page = page
        self.setObjectName("gameRow")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(12)

        box = QVBoxLayout()
        box.setSpacing(3)
        title = QLabel(entry.title or entry.root.name or "（未命名）")
        title.setObjectName("gameTitle")
        box.addWidget(title)

        msg = QLabel(f"⚠ 状态读取失败：{type(err).__name__}: {err}")
        msg.setObjectName("gameMeta")
        msg.setWordWrap(True)
        box.addWidget(msg)

        path_lbl = QLabel(display_path(entry.root))
        path_lbl.setObjectName("gamePath")
        path_lbl.setWordWrap(True)
        path_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.addWidget(path_lbl)
        lay.addLayout(box, 1)

        retry = QPushButton("重试")
        retry.setObjectName("ghost")
        retry.clicked.connect(page.refresh)
        lay.addWidget(retry, 0, Qt.AlignTop)

        forget = QPushButton("移除记录")
        forget.setObjectName("ghost")
        forget.clicked.connect(lambda: page.forget(entry.path))
        lay.addWidget(forget, 0, Qt.AlignTop)


class GameRow(QFrame):
    """游戏库里的一行：图标 + 标题 + 状态 + 一排操作按钮。"""

    def __init__(self, entry: lib.GameEntry, status: lib.GameStatus, page, parent=None):
        super().__init__(parent)
        self.setObjectName("gameRow")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.entry = entry
        self.status = status
        self.page = page

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(12)

        # 图标（游戏原图 or 字母图）
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(44, 44)
        self.icon_label.setObjectName("gameIcon")
        self._load_icon()
        top.addWidget(self.icon_label, 0, Qt.AlignTop)

        textbox = QVBoxLayout()
        textbox.setSpacing(3)
        title = QLabel(entry.title or entry.root.name)
        title.setObjectName("gameTitle")
        textbox.addWidget(title)

        sub = QLabel(status.summary())
        sub.setObjectName("gameMeta")
        sub.setWordWrap(True)
        textbox.addWidget(sub)

        path_lbl = QLabel(display_path(entry.root))
        path_lbl.setObjectName("gamePath")
        path_lbl.setWordWrap(True)
        path_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        textbox.addWidget(path_lbl)
        top.addLayout(textbox, 1)

        self.size_label = QLabel(
            lib.human_size(status.size_bytes) if status.exists else "—")
        self.size_label.setObjectName("gameSize")
        self.size_label.setAlignment(Qt.AlignRight | Qt.AlignTop)
        top.addWidget(self.size_label, 0)
        outer.addLayout(top)

        # 操作条
        bar = QHBoxLayout()
        bar.setSpacing(8)

        b_dir = QPushButton("打开目录")
        b_dir.setObjectName("ghost")
        b_dir.setIcon(icon("folder", ui_theme.TEXT_DIM, 16))
        b_dir.setToolTip("用文件管理器打开游戏所在目录")
        b_dir.clicked.connect(self.on_open_dir)
        bar.addWidget(b_dir)

        b_short = QPushButton("建快捷方式")
        b_short.setObjectName("ghost")
        b_short.setIcon(icon("external", ui_theme.TEXT_DIM, 16))
        b_short.setToolTip("在应用列表里创建启动入口（装了运行时汉化的会走 run_bepinex.sh）")
        b_short.clicked.connect(self.on_make_shortcut)
        if not status.exists:
            b_short.setEnabled(False)
        bar.addWidget(b_short)

        b_tl = QPushButton("去汉化")
        b_tl.setObjectName("ghost")
        b_tl.setIcon(icon("translate", ui_theme.TEXT_DIM, 16))
        b_tl.setToolTip("在项目页打开这个游戏，接着翻 / 补漏")
        b_tl.clicked.connect(self.on_translate)
        bar.addWidget(b_tl)

        if status.cache_dir:
            b_cache = QPushButton("打开缓存")
            b_cache.setObjectName("ghost")
            b_cache.setIcon(icon("disk", ui_theme.TEXT_DIM, 16))
            b_cache.setToolTip(f"缓存与快照：{status.cache_dir}")
            b_cache.clicked.connect(self.on_open_cache)
            bar.addWidget(b_cache)

        if status.runtime_ready:
            b_run = QPushButton("启动")
            b_run.setObjectName("ghost")
            b_run.setIcon(icon("play", ui_theme.TEXT_DIM, 16))
            b_run.setToolTip("启动游戏（装了运行时汉化的会走 run_bepinex.sh，词表才生效）")
            b_run.clicked.connect(self.on_launch)
            bar.addWidget(b_run)

        b_ren = QPushButton("改名")
        b_ren.setObjectName("ghost")
        b_ren.setToolTip("只改游戏库里显示的名字，不动目录")
        b_ren.clicked.connect(self.on_rename)
        bar.addWidget(b_ren)

        # 单独一个「删快捷方式」入口。删除对话框里那一栏是连带删除，
        # 但用户常有「只想清掉启动入口、游戏和缓存都留着」的需求；
        # 而且游戏目录被手动删掉之后，只剩这一条路能收拾孤儿图标。
        if status.shortcut_path:
            b_unc = QPushButton("删快捷方式")
            b_unc.setObjectName("ghost")
            b_unc.setIcon(icon("trash", ui_theme.TEXT_DIM, 16))
            b_unc.setToolTip(f"只删应用抽屉里的启动入口与图标：{status.shortcut_path}")
            b_unc.clicked.connect(self.on_remove_shortcut)
            bar.addWidget(b_unc)

        bar.addStretch(1)

        b_del = QPushButton("删除")
        b_del.setObjectName("danger")
        b_del.setIcon(icon("trash", "#d14343", 16))
        b_del.setToolTip("删除游戏本体 / 汉化缓存 / 快捷方式（会先列清单让你确认）")
        b_del.clicked.connect(self.on_delete)
        bar.addWidget(b_del)
        outer.addLayout(bar)

    # -------------------------------------------------------- 内部

    def _load_icon(self):
        """优先显示游戏原图标；没有就用首字母块，不联网不下载。"""
        path: Optional[Path] = None
        try:
            if self.status.exists:
                path = sc.find_icon(self.entry.root, self.entry.engine or self.status.engine)
        except Exception:
            path = None
        if path and path.is_file():
            from PySide6.QtGui import QPixmap
            pm = QPixmap(str(path))
            if not pm.isNull():
                self.icon_label.setPixmap(
                    pm.scaled(44, 44, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                return
        # 退回首字母块
        from PySide6.QtGui import QColor, QFont, QPainter, QPixmap
        pm = QPixmap(44, 44)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        hue = abs(hash(self.entry.title or self.entry.root.name)) % 360
        p.setBrush(QColor.fromHsv(hue, 90, 210))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(0, 0, 44, 44, 10, 10)
        f = QFont()
        f.setPixelSize(20)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor("#ffffff"))
        ch = (self.entry.title or self.entry.root.name or "?")[:1].upper()
        p.drawText(pm.rect(), Qt.AlignCenter, ch)
        p.end()
        self.icon_label.setPixmap(pm)

    # -------------------------------------------------------- 事件

    def on_open_dir(self):
        if not open_path(self.entry.root):
            self.page.toast("打不开目录（文件管理器不可用）")

    def on_open_cache(self):
        # P2-7：以前不接返回值，文件管理器没起来时点了毫无反馈
        if not self.status.cache_dir:
            self.page.toast("这个游戏还没有汉化缓存")
            return
        p = Path(self.status.cache_dir)
        if not p.is_dir():
            self.page.toast("缓存目录已经不在了")
            return
        if not open_path(p):
            self.page.toast("打不开缓存目录（文件管理器不可用）")

    def on_translate(self):
        self.page.goto_project(self.entry.root)

    def on_launch(self):
        """启动游戏。

        装了 BepInEx 的必须走 `run_bepinex.sh` —— 直接开游戏本体的话
        doorstop 不加载，XUnity 不注入，词表等于没装（用户会看到纯英文，
        还以为汉化失败）。这个判断在 `shortcut._pick_launch()` 里已经做过
        一次，这里复用同一套逻辑，避免两处口径不一致。
        """
        import subprocess
        try:
            launch = sc._pick_launch(self.entry.root, None)
        except Exception as e:
            self.page.toast(f"找不到启动器: {e}")
            return
        if launch is None:
            self.page.toast("没找到可执行的启动器")
            return
        args = ["bash", str(launch)] if launch.suffix.lower() == ".sh" else [str(launch)]
        try:
            subprocess.Popen(args, cwd=str(launch.parent),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.page.log(f"[启动] {launch.name}")
            self.page.toast("已启动")
        except Exception as e:
            self.page.toast(f"启动失败: {e}")

    def on_rename(self):
        from PySide6.QtWidgets import QInputDialog
        cur = self.entry.title or self.entry.root.name
        name, ok = QInputDialog.getText(self.page.win, "改个名字",
                                        "游戏库里显示的名字（不动目录）:", text=cur)
        if not ok or not name.strip():
            return
        self.entry.title = name.strip()
        lib.save(self.page.entries)
        self.page.log(f"[库] 改名 → {self.entry.title}")
        self.page.refresh()

    def on_remove_shortcut(self):
        """只删启动入口与图标，游戏本体、缓存、库记录都不动。"""
        files = lib.shortcut_files(self.entry.title or self.entry.root.name,
                                   self.entry.root)
        live = [p for p in files if p.exists()]
        if not live:
            self.page.toast("没找到快捷方式")
            self.page.refresh()
            return
        names = "\n".join(f"  {p}" for p in live[:6])
        more = "" if len(live) <= 6 else f"\n  ……还有 {len(live) - 6} 项"
        ans = QMessageBox.question(
            self.page.win, "删除快捷方式",
            f"只删下面这些启动入口和图标，游戏本体和汉化缓存都不动：\n\n{names}{more}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans != QMessageBox.Yes:
            return
        done = 0
        errs: list[str] = []
        for p in live:
            ok, err = lib._safe_rm(p)
            if ok:
                done += 1
                self.page.log(f"[快捷方式] ✓ {p}")
            else:
                errs.append(f"{p}: {err}")
                self.page.log(f"[快捷方式] ✗ {p} —— {err}")
        if errs:
            QMessageBox.warning(self.page.win, "没删干净",
                                "以下项目没删掉：\n\n" + "\n".join(errs[:8]))
        self.page.toast(f"已删除 {done} 项快捷方式")
        self.page.refresh()

    def on_make_shortcut(self):
        if not self.status.exists:
            self.page.toast("目录不存在")
            return
        try:
            # 顺手清掉旧版本遗留在桌面的副本：现在只往应用抽屉写，
            # 桌面那份留着既是孤儿，也会让用户误以为有两条入口。
            sc.remove_desktop_copies(self.entry.root, self.entry.title, self.page.log)
            res = sc.create(self.entry.root, title=self.entry.title,
                            log=self.page.log)
        except Exception as e:
            self.page.toast(f"建快捷方式失败: {e}")
            return
        if res.ok:
            self.page.log(f"[快捷方式] {res.summary()} → {res.desktop_path}")
            self.page.toast("快捷方式已创建")
        else:
            self.page.toast(res.error or "建快捷方式失败")
        self.page.refresh()

    def on_delete(self):
        dlg = DeleteDialog(self.entry, self.page)
        if dlg.exec() != QDialog.Accepted:
            return
        opts = dlg.selection()
        if not any(opts.values()):
            self.page.toast("什么都没选")
            return
        # P2-12：以前这里重新现场算一遍 desktop_copies()，和对话框里展示的
        # 清单不是同一份（TOCTOU：用户看到 2 项、实际删了 3 项），而且失败
        # 只写日志、不计入 errs。现在统一用对话框构造时那份快照。
        done = 0
        errs: list[str] = []
        if opts.get("desktop", False):
            for dp in dlg.desktop_paths:
                try:
                    dp.unlink()
                    done += 1
                    self.page.log(f"[删除] ✓ {dp}")
                except FileNotFoundError:
                    self.page.log(f"[删除] · 已不存在 {dp}")
                except OSError as e:
                    errs.append(f"{dp}: {e}")
                    self.page.log(f"[删除] ✗ {dp} —— {e}")
        d2, e2 = lib.apply_delete(dlg.plan, game=opts.get("game", False),
                                  cache=opts.get("cache", False),
                                  shortcut=opts.get("shortcut", False),
                                  log=self.page.log)
        done += d2
        errs.extend(e2)
        if errs:
            QMessageBox.warning(self.page.win, "删除未完全成功",
                                "以下项目没删掉：\n\n" + "\n".join(errs[:8]))
        # P2-11：用 plan.root（已 resolve，就是真正被删的那个路径）判断记录
        # 是否还有意义，别再拿未规范化的原文路径去 is_dir()。
        still = Path(dlg.plan.root) if dlg.plan.root else Path(self.entry.path)
        if opts.get("game", False) or not still.is_dir():
            # 游戏本体没了，记录也没意义了
            self.page.forget(self.entry.path)
        self.page.log(f"[删除] 共处理 {done} 项")
        self.page.toast(f"已删除 {done} 项" if not errs
                        else f"已删除 {done} 项，{len(errs)} 项失败")
        self.page.refresh()


# ---------------------------------------------------------------- 删除确认

class DeleteDialog(QDialog):
    """删除确认。列出的就是会被删的真实路径，没有含糊措辞。"""

    def __init__(self, entry: lib.GameEntry, page, parent=None):
        super().__init__(parent or page.win)
        self.setWindowTitle("删除确认")
        self.setMinimumWidth(620)
        self.entry = entry
        self.plan = lib.plan_delete(entry, log=page.log)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(14)

        head = QLabel(f"即将删除「{entry.title or entry.root.name}」")
        head.setObjectName("dlgTitle")
        lay.addWidget(head)

        if not self.plan.ok:
            warn = QLabel(f"⚠️ {self.plan.blocked}\n\n这条记录不会被动，请检查路径。")
            warn.setWordWrap(True)
            warn.setObjectName("warnbox")
            lay.addWidget(warn)
            bb = QDialogButtonBox(QDialogButtonBox.Close)
            bb.rejected.connect(self.reject)
            bb.clicked.connect(lambda *_: self.reject())
            lay.addWidget(bb)
            self.chk_game = self.chk_cache = self.chk_short = None
            self.chk_desk = None
            return

        tip = QLabel("永久删除，不进回收站。勾选的项目会立即执行。")
        tip.setObjectName("dlgTip")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        self.chk_game = self._check(
            lay, "游戏本体", self.plan.game_paths, checked=False,
            size=self.plan.game_bytes)
        self.chk_cache = self._check(
            lay, "汉化缓存与快照", self.plan.cache_paths, checked=True,
            size=self.plan.cache_bytes)
        # P2-12：这份清单是「用户看到的」与「真正被删的」唯一来源，
        # 执行阶段不再重新计算（否则两次独立扫描之间文件一变就对不上）。
        desk = lib.desktop_copies(entry)
        self.desktop_paths = [Path(p) for p in desk]
        self.chk_short = self._check(
            lay, "应用抽屉里的启动入口与图标", self.plan.shortcut_paths,
            checked=True)
        self.chk_desk = self._check(
            lay, "桌面上的旧副本", [str(p) for p in desk], checked=True)

        if self.plan.stale:
            note = QLabel("游戏目录已经不存在了，这里只能清理它在系统里留下的启动入口和图标。")
            note.setObjectName("infobox")
            note.setWordWrap(True)
            lay.insertWidget(1, note)

        for chk, paths in ((self.chk_game, self.plan.game_paths),
                           (self.chk_cache, self.plan.cache_paths),
                           (self.chk_short, self.plan.shortcut_paths),
                           (self.chk_desk, [str(p) for p in desk])):
            if not paths:
                chk.setEnabled(False)
                chk.setText(chk.text() + "（没有）")

        lay.addStretch(1)
        bb = QDialogButtonBox()
        self.btn_ok = bb.addButton("删除", QDialogButtonBox.DestructiveRole)
        self.btn_ok.setObjectName("danger")
        bb.addButton("取消", QDialogButtonBox.RejectRole)
        bb.rejected.connect(self.reject)
        # P2-14：bb 里没有 AcceptRole 按钮，accepted 永远不会发 —— 这条连接
        # 是死的，删掉，只保留 btn_ok 自己的 clicked。
        self.btn_ok.clicked.connect(self.accept)
        lay.addWidget(bb)

    def _check(self, lay: QVBoxLayout, label: str, paths: list[str],
               checked: bool, size: int = -1) -> QCheckBox:
        """一个可勾选项 + 它涉及的路径清单。

        `size` 只在确实有路径时才拼进标签 —— 否则会出现
        「汉化缓存与快照（0 B） （没有）」这种又长又矛盾的写法。
        """
        if paths and size >= 0:
            label = f"{label}（{lib.human_size(size)}）"
        box = QFrame()
        box.setObjectName("delItem")
        v = QVBoxLayout(box)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(4)
        chk = QCheckBox(label)
        chk.setChecked(checked and bool(paths))
        v.addWidget(chk)
        for p in paths:
            lbl = QLabel(p)
            lbl.setObjectName("delPath")
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            v.addWidget(lbl)
        lay.addWidget(box)
        return chk

    def selection(self) -> dict:
        # P2-14：两个分支都必须返回完整四键。以前 blocked 分支缺 "desktop"，
        # 调用方一旦用下标就 KeyError。
        if not self.plan.ok:
            return {"game": False, "cache": False, "shortcut": False,
                    "desktop": False}
        return {
            "game": bool(self.chk_game and self.chk_game.isChecked()),
            "cache": bool(self.chk_cache and self.chk_cache.isChecked()),
            "shortcut": bool(self.chk_short and self.chk_short.isChecked()),
            "desktop": bool(getattr(self, "chk_desk", None) and self.chk_desk.isChecked()),
        }


# ---------------------------------------------------------------- 页面

class LibraryPage(QWidget):
    """游戏库整页。`refresh()` 会重建全部行（条目数不多，重建最简单）。"""

    def __init__(self, win, log, goto_project, toast):
        super().__init__()
        self.win = win
        self.log = log
        self.goto_project = goto_project      # 回调：把某个游戏带到项目页
        self.toast = toast                    # 回调：右下角轻提示
        self.entries: list[lib.GameEntry] = lib.load()
        self.scanner: Optional[ScanWorker] = None
        self._build()
        self.refresh()

    # -------------------------------------------------------- 构建

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        inner = QWidget()
        inner.setObjectName("pageRoot")
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(26, 22, 34, 28)
        lay.setSpacing(14)

        t = QLabel("游戏库")
        t.setObjectName("pageTitle")
        lay.addWidget(t)
        d = QLabel("汉化过的游戏都收在这里。打开目录、建快捷方式、清缓存、"
                   "整包删掉 —— 不用再翻文件管理器。")
        d.setObjectName("pageDesc")
        d.setWordWrap(True)
        lay.addWidget(d)

        # 工具栏
        bar = Card("", "")
        row = QHBoxLayout()
        row.setSpacing(8)
        b_add = QPushButton("添加游戏目录")
        b_add.setObjectName("primary")
        b_add.setIcon(icon("plus", "#ffffff", 16))
        b_add.clicked.connect(self.on_add)
        row.addWidget(b_add)

        b_scan = QPushButton("扫描本机游戏")
        b_scan.setObjectName("secondary")
        b_scan.setIcon(icon("refresh", ui_theme.TEXT_DIM, 16))
        b_scan.setToolTip("在 下载 / 桌面 / Steam 库 等常见位置找可识别的游戏")
        b_scan.clicked.connect(self.on_scan)
        row.addWidget(b_scan)

        b_ref = QPushButton("刷新状态")
        b_ref.setObjectName("ghost")
        b_ref.setIcon(icon("refresh", ui_theme.TEXT_DIM, 16))
        b_ref.clicked.connect(self.refresh)
        row.addWidget(b_ref)

        row.addStretch(1)
        self.count_label = QLabel("")
        self.count_label.setObjectName("gameMeta")
        row.addWidget(self.count_label)
        bar.body.addLayout(row)
        lay.addWidget(bar)

        # 列表容器
        self.list_host = QWidget()
        self.list_host.setObjectName("pageRoot")
        self.list_lay = QVBoxLayout(self.list_host)
        self.list_lay.setContentsMargins(0, 0, 0, 0)
        self.list_lay.setSpacing(10)
        lay.addWidget(self.list_host)

        self.empty = QLabel("库里还没有游戏。点「添加游戏目录」，或让上面那个"
                            "扫描按钮去常见位置翻一遍。")
        self.empty.setObjectName("pageDesc")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setMinimumHeight(120)
        lay.addWidget(self.empty)

        lay.addStretch(1)
        scroll.setWidget(inner)
        outer.addWidget(scroll)

    # -------------------------------------------------------- 数据

    def refresh(self):
        """重建所有行。条目数量级是几十，重建比做增量 diff 简单可靠。"""
        while self.list_lay.count():
            it = self.list_lay.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()
        n = 0
        for e in list(self.entries):
            try:
                st = lib.probe(e)
            except Exception as ex:
                # P2-9：以前直接 continue，整个游戏行从书库里消失，用户只
                # 看到「游戏少了一个」，日志里那行根本不会去看。
                self.log(f"[库] 探查 {e.path} 失败: {ex}")
                self.list_lay.addWidget(BrokenRow(e, ex, self))
                n += 1
                continue
            self.list_lay.addWidget(GameRow(e, st, self))
            n += 1
        self.count_label.setText(f"共 {n} 个游戏" if n else "")
        self.empty.setVisible(n == 0)

    def on_add(self):
        start = getattr(self.win, "last_dir", str(Path.home()))
        d = QFileDialog.getExistingDirectory(self.win, "选择游戏目录（或其外层包目录）", start)
        if not d:
            return
        self.win.last_dir = d
        self.add_path(d)

    def add_path(self, path: str):
        self.entries, e = lib.add(self.entries, path)
        self.entries.sort(key=lambda x: (x.title or "").lower())
        lib.save(self.entries)
        self.log(f"[库] 已加入 {e.title} ({e.path})")
        self.refresh()

    def forget(self, path: str):
        self.entries = lib.remove(self.entries, path)
        lib.save(self.entries)

    # -------------------------------------------------------- 扫描

    def on_scan(self):
        if self.scanner and self.scanner.isRunning():
            self.scanner.stop()
            return
        self.log("[扫描] 在常见目录里找游戏…")
        self.scanner = ScanWorker()
        self.scanner.found.connect(self._on_scan_hit)
        self.scanner.finished_ok.connect(self._on_scan_done)
        self.scanner.failed.connect(lambda m: self.log(f"[扫描] 失败: {m}"))
        self.scanner.start()

    def _on_scan_hit(self, path: str, engine: str, variant: str):
        self.log(f"[扫描] + {Path(path).name}  ({engine}{' '+variant if variant else ''})")
        self.entries, _ = lib.add(self.entries, path)
        lib.save(self.entries)

    def _on_scan_done(self, n: int, secs: float):
        self.log(f"[扫描] 完成，{n} 个可识别的游戏，耗时 {secs:.1f}s")
        self.entries.sort(key=lambda x: (x.title or "").lower())
        lib.save(self.entries)
        self.refresh()
        self.toast(f"扫描到 {n} 个游戏")
