"""galgame-tl —— 图形界面（PySide6）

交互设计
--------
1. 拖游戏进去 → 自动识别引擎 → 显示「识别到 Ren'Py，找到 3421 句台词」
2. 选模型（workbuddy 自动探测 / 手动填 OpenAI 兼容端点）
3. 点「开始汉化」→ 后台线程跑流水线，日志实时刷、进度条实时走
4. 跑完显示「写入 3402 句，19 句未成功」，可点「查看未成功」定位

线程模型
--------
流水线在 QThread 里跑，通过信号回主线程更新 UI（Qt 不允许跨线程操作控件）。
取消是协作式的：设 stop 事件，流水线在自己的检查点退出，已翻好的留在缓存里。
"""
from __future__ import annotations

import json
import sys
import threading
import traceback
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QFont
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSizePolicy,
    QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.detect import detect                       # noqa: E402
from core.llm import Backend                          # noqa: E402
from core.pipeline import Pipeline, PipelineOptions   # noqa: E402
import ui_theme                                       # noqa: E402
from ui_widgets import Card, ProgressRing, Sidebar, StatCard   # noqa: E402
import library_page                                            # noqa: E402
from core import library as gamelib                            # noqa: E402

APP_NAME = "galgame-tl"
ORG = "galgame-tl"


def _init_palette(app: QApplication):
    """给 QSS 覆盖不到的地方（占位符文字、选中的行等）补上深色调色板。

    QSS 没有 ::placeholder 这类选择器，QLineEdit 的占位符颜色只能通过
    QPalette.PlaceholderText 控制；不打这套调色板，深色底上会残留浅灰占位符。
    """
    from PySide6.QtGui import QColor, QPalette
    pal = QPalette()
    bg = QColor(ui_theme.BG)
    card = QColor(ui_theme.CARD_ALT)
    text = QColor(ui_theme.TEXT)
    dim = QColor(ui_theme.TEXT_MUTE)
    pal.setColor(QPalette.Window, bg)
    pal.setColor(QPalette.WindowText, text)
    pal.setColor(QPalette.Base, card)
    pal.setColor(QPalette.AlternateBase, QColor(ui_theme.CARD_ALT))
    pal.setColor(QPalette.Text, text)
    pal.setColor(QPalette.PlaceholderText, dim)
    pal.setColor(QPalette.Button, card)
    pal.setColor(QPalette.ButtonText, text)
    pal.setColor(QPalette.Highlight, QColor(ui_theme.ACCENT))
    pal.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.ToolTipBase, QColor(ui_theme.CARD))
    pal.setColor(QPalette.ToolTipText, text)
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor(ui_theme.TEXT_MUTE))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(ui_theme.TEXT_MUTE))
    pal.setColor(QPalette.Disabled, QPalette.WindowText, QColor(ui_theme.TEXT_MUTE))
    app.setPalette(pal)


# --------------------------------------------------------------- 工作线程
class Worker(QObject):
    log = Signal(str)
    stage = Signal(str, float)
    progress = Signal(int, int)
    done = Signal(object)          # PipelineResult
    failed = Signal(str)

    def __init__(self, opts: PipelineOptions | None = None, fn=None):
        super().__init__()
        self.opts = opts
        # P0-06：术语表生成这类长任务也丢进线程跑，靠 fn 挂一个自定义入口，
        # 不用再复制一套 QThread 样板。
        self._fn = fn
        self._stop = threading.Event()
        self._pipe: Pipeline | None = None

    def stop(self):
        self._stop.set()

    def run(self):
        try:
            if self._fn is not None:
                result = self._fn(self._emit, self._stop)
                self.done.emit(result)
                return
            self._pipe = Pipeline(
                self.opts,
                emit=self._emit,
                should_stop=lambda: self._stop.is_set(),
            )
            result = self._pipe.run()
            self.done.emit(result)
        except Exception as e:
            self.failed.emit(f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=5)}")

    def _emit(self, kind, payload):
        if kind == "log":
            self.log.emit(str(payload))
        elif kind == "stage":
            self.stage.emit(payload["name"], payload.get("pct") or 0.0)
        elif kind == "progress":
            self.progress.emit(payload["done"], payload["total"])
        elif kind == "deferred":
            pass


# --------------------------------------------------------------- 拖放区域
class SkinComboBox(QComboBox):
    """自带白底弹出层的下拉框。

    为什么需要子类：popup 是独立 top-level 窗口，Qt 用
    QComboBoxPrivateContainer(QFrame) 包住 QListView。QSS 的
    `QComboBox QAbstractItemView` 只选得到里面的 view，外层容器仍然透明，
    透明 top-level 会露出宿主窗口的黑色底 —— 视觉上就是列表上下两条黑边
    （截图确认过）。容器没有稳定的 objectName 可选，只能在 showPopup 后
    直接给窗口设样式。
    """

    def showPopup(self):
        super().showPopup()
        view = self.view()
        popup = view.window() if view else None
        if popup is None or popup is self:
            return
        popup.setAttribute(Qt.WA_StyledBackground, True)
        popup.setStyleSheet(
            "QFrame { background-color: #ffffff; border: 1px solid #d3d7de;"
            " border-radius: 6px; }"
            " QListView { background-color: #ffffff; border: none;"
            " outline: 0; padding: 2px; }"
        )


class DropZone(QFrame):
    dropped = Signal(str)
    clicked = Signal()          # P2-8：控件自己不碰 MainWindow，交给外面连

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setObjectName("dropzone")
        self.setMinimumHeight(148)
        self.setCursor(Qt.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 24, 24, 24)
        lay.setSpacing(8)

        self.icon = QLabel("⤓")
        self.icon.setAlignment(Qt.AlignCenter)
        self.icon.setStyleSheet(
            f"color:{ui_theme.ACCENT}; font-size:30px; background:transparent;")
        lay.addWidget(self.icon)

        self.title = QLabel("把游戏目录拖到这里")
        f = QFont()
        f.setPointSize(12)
        f.setBold(True)
        self.title.setFont(f)
        self.title.setAlignment(Qt.AlignCenter)
        self.title.setStyleSheet(f"color:{ui_theme.TEXT}; background:transparent;")
        lay.addWidget(self.title)

        self.hint = QLabel("也可以点一下选择目录 · 支持 Ren'Py / RPG Maker MV·MZ·VX Ace / Unity")
        self.hint.setAlignment(Qt.AlignCenter)
        self.hint.setStyleSheet(
            f"color:{ui_theme.TEXT_MUTE}; font-size:12px; background:transparent;")
        lay.addWidget(self.hint)

    def mousePressEvent(self, e):
        # 拖放区兼作按钮：不是每个人都会想到往窗口里拖。
        # P2-8：只认左键 —— 以前右键/中键也会弹目录对话框；而且不再假定
        # 顶层窗口一定是 MainWindow（换容器会 AttributeError），改发信号。
        if e.button() != Qt.LeftButton:
            e.ignore()
            return
        self.clicked.emit()
        e.accept()

    def dragEnterEvent(self, e: QDragEnterEvent):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._set_hover(True)

    def dragLeaveEvent(self, e):
        self._set_hover(False)

    def dropEvent(self, e: QDropEvent):
        # P2-7：必须 acceptProposedAction，否则部分平台判定拖放失败；
        # 并且要校验「是 URL + 真实存在的目录」，断链符号链接/普通文件
        # 直接丢进来会让 detect 拿到半截状态（配合 P1-1 残留）。
        self._set_hover(False)
        md = e.mimeData()
        if not md.hasUrls():
            e.ignore()
            return
        for url in md.urls():
            if not url.isLocalFile():
                continue
            p = url.toLocalFile()
            if p and Path(p).is_dir():
                e.acceptProposedAction()
                self.dropped.emit(p)
                return
        # 拖了文件 / 断链：不静默吞掉，让外面提示一句
        e.acceptProposedAction()
        self.dropped.emit("")

    def _set_hover(self, on: bool):
        self.setProperty("hover", on)
        self.style().unpolish(self)
        self.style().polish(self)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("galgame-tl · galgame 汉化工具")
        self.resize(1180, 820)
        self.setMinimumSize(980, 680)
        self.settings = QSettings(ORG, APP_NAME)
        self.worker: Worker | None = None
        self.thread: QThread | None = None
        self.current_target = ""
        self.detection = None
        self.glossary: dict[str, str] = self._load_glossary_file()
        # 下拉里的模型来自哪个来源：workbuddy / custom。
        # 切到自定义端点时靠它判断要不要清空旧列表。
        self._models_owner = "workbuddy"
        # P1-6：每个来源各自的 (base_url, api_key)，切走时存、切回时恢复
        self._src_cfg: dict[int, tuple[str, str]] = {}
        self._prev_source: int | None = None

        # 运行页的实时统计（on_progress 里更新）
        self._t0 = 0.0
        self._stage_name = ""

        self._build_ui()
        self._load_settings()
        QTimer.singleShot(200, self._on_source_changed_idx)

    def _on_source_changed_idx(self):
        """启动时按已保存的来源初始化，而不是一律去探旧网关。"""
        idx = self.source_combo.currentIndex()
        if idx == 0:
            self._load_wb_accounts()
            saved = self.settings.value("model")
            if saved and self.model_combo.findText(saved) >= 0:
                self.model_combo.setCurrentText(saved)
        elif idx == 1:
            self._autodetect_gateway()

    # ------------------------------------------------------------ UI
    def _field_label(self, text: str, width: int = 86) -> QLabel:
        """表单左侧字段名：竖向居中、次要色、固定宽度让冒号对齐。"""
        lbl = QLabel(text)
        lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        lbl.setFixedWidth(width)
        lbl.setStyleSheet(
            f"color:{ui_theme.TEXT_DIM}; font-size:12px; background:transparent;")
        return lbl

    def _hline(self) -> QFrame:
        line = QFrame()
        line.setObjectName("hline")
        line.setFrameShape(QFrame.NoFrame)
        return line

    def _new_page(self, title: str, desc: str = "") -> tuple[QWidget, QVBoxLayout]:
        """建一个可滚动的空白页并挂到 stack，返回 (外层页面, 内容布局)。

        内容比窗口高时（小窗口 / 笔记本屏）必须能滚，否则底部按钮会被裁掉。
        """
        outer = QWidget()
        outer.setObjectName("pageRoot")
        outer_lay = QVBoxLayout(outer)
        outer_lay.setContentsMargins(0, 0, 0, 0)
        outer_lay.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        inner = QWidget()
        inner.setObjectName("pageRoot")
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(26, 22, 34, 28)
        lay.setSpacing(14)
        if title:
            t = QLabel(title)
            t.setObjectName("pageTitle")
            lay.addWidget(t)
        if desc:
            d = QLabel(desc)
            d.setObjectName("pageDesc")
            d.setWordWrap(True)
            lay.addWidget(d)

        scroll.setWidget(inner)
        outer_lay.addWidget(scroll, 1)
        self.stack.addWidget(outer)
        self._page_outer = outer_lay
        return outer, lay

    def _goto_page(self, idx: int):
        self.stack.setCurrentIndex(idx)

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        row = QHBoxLayout(central)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)

        # ---- 左侧导航
        self.nav = Sidebar()
        self.nav.page_changed.connect(self._goto_page)
        row.addWidget(self.nav)

        self.stack = QStackedWidget()
        row.addWidget(self.stack, 1)

        self._build_page_project()
        self._build_page_run()
        self._build_page_library()
        self._build_page_settings()

        self.nav.add_group("任务")
        self.nav.add_page("项目", "folder")
        self.nav.add_page("运行", "play")
        self.nav.add_group("其它")
        self.nav.add_page("游戏库", "grid")
        self.nav.add_page("设置", "settings")
        self.nav.finish()
        self.nav.select(0)

    # ---------------------------------------------------------- 页 1：项目
    def _build_page_project(self):
        page, root = self._new_page(
            "项目",
            "把游戏目录拖进来，识别引擎 → 提取文本 → 翻译 → 回填，一条龙。")

        # 拖放 + 路径
        c1 = Card("游戏目录", "支持 Ren'Py / RPG Maker MV·MZ·VX Ace / Unity")
        self.drop = DropZone()
        self.drop.dropped.connect(self.on_drop)
        self.drop.clicked.connect(self.on_pick_dir)   # P2-8：控件只发信号
        c1.body.addWidget(self.drop)

        pick = QHBoxLayout()
        pick.setSpacing(8)
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText("还没有选择目录…")
        self.path_edit.setReadOnly(True)
        btn_pick = QPushButton("选择目录")
        btn_pick.setObjectName("ghost")
        btn_pick.clicked.connect(self.on_pick_dir)
        pick.addWidget(self.path_edit, 1)
        pick.addWidget(btn_pick)
        c1.body.addLayout(pick)

        self.info = QLabel("等待拖入游戏…")
        self.info.setWordWrap(True)
        self.info.setObjectName("infobox")
        c1.body.addWidget(self.info)
        root.addWidget(c1)

        # 模型配置
        c2 = Card("翻译模型", "主模型负责正文；两道兜底只在前一道拒绝时才上场。",
                  "translate")
        ml = QGridLayout()
        ml.setHorizontalSpacing(10)
        ml.setVerticalSpacing(10)
        ml.setColumnStretch(1, 1)
        ml.setColumnStretch(3, 1)

        ml.addWidget(self._field_label("来源"), 0, 0)
        self.source_combo = SkinComboBox()
        self.source_combo.addItems([
            "WorkBuddy（直连，免 token）",
            "WorkBuddy（本机网关，需 token）",
            "本机 Ollama（离线，不用联网）",
            "OpenAI 兼容（自定义）",
        ])
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        ml.addWidget(self.source_combo, 0, 1, 1, 3)

        ml.addWidget(self._field_label("Base URL"), 1, 0)
        self.base_edit = QLineEdit()
        self.base_edit.setPlaceholderText("http://127.0.0.1:11434/v1")
        ml.addWidget(self.base_edit, 1, 1, 1, 3)

        ml.addWidget(self._field_label("模型"), 2, 0)
        self.model_combo = SkinComboBox()
        self.model_combo.setEditable(True)
        # 上游有 63 个模型，不限制的话弹出列表会拉到屏幕外
        self.model_combo.setMaxVisibleItems(12)
        self.model_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        ml.addWidget(self.model_combo, 2, 1)

        ml.addWidget(self._field_label("API Key", 72), 2, 2)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.key_edit.setPlaceholderText("sk-…（本地端点可留空）")
        ml.addWidget(self.key_edit, 2, 3)

        btn_probe = QPushButton("探测 / 刷新模型")
        btn_probe.setObjectName("ghost")
        btn_probe.clicked.connect(self.on_probe)
        ml.addWidget(btn_probe, 3, 1, 1, 2)

        self.auto_gloss_btn = QPushButton("自动生成术语表")
        self.auto_gloss_btn.setObjectName("ghost")
        self.auto_gloss_btn.setToolTip(
            "先用模型看完台词里的专有名词（人名/地名/招式），生成术语表再翻译。\n"
            "需要先拖入游戏并选好模型——要先提取文本才能分析。")
        self.auto_gloss_btn.clicked.connect(self.on_auto_glossary)
        ml.addWidget(self.auto_gloss_btn, 3, 3)
        c2.body.addLayout(ml)
        root.addWidget(c2)

        # 选项
        c3 = Card("翻译选项", "数值影响速度与配额消耗；开关决定要不要兜底。",
                  "settings")
        ol = QHBoxLayout()
        ol.setSpacing(10)
        self.batch_spin = QSpinBox()
        self.batch_spin.setRange(1, 100)
        self.batch_spin.setValue(20)
        self.batch_spin.setFixedWidth(84)
        ol.addWidget(self._field_label("每批句数", 64))
        ol.addWidget(self.batch_spin)

        ol.addSpacing(18)
        self.ab_spin = QSpinBox()
        self.ab_spin.setRange(1, 5)
        self.ab_spin.setValue(3)
        self.ab_spin.setFixedWidth(76)
        ol.addWidget(self._field_label("重试", 34))
        ol.addWidget(self.ab_spin)

        ol.addSpacing(18)
        self.conc_spin = QSpinBox()
        self.conc_spin.setRange(1, 16)
        self.conc_spin.setValue(4)
        self.conc_spin.setFixedWidth(76)
        self.conc_spin.setToolTip("同时发出的请求数。串行翻两万句要十几小时，"
                                  "4 路实测不触发限速；被限速就降到 2。")
        ol.addWidget(self._field_label("并发", 34))
        ol.addWidget(self.conc_spin)
        ol.addStretch(1)
        c3.body.addLayout(ol)

        c3.body.addWidget(self._hline())

        oc = QGridLayout()
        oc.setHorizontalSpacing(24)
        oc.setVerticalSpacing(6)
        oc.setColumnStretch(0, 1)
        oc.setColumnStretch(1, 1)

        self.dry_check = QCheckBox("只翻译不写回（预览）")
        self.dry_check.setToolTip("跑完全程但不修改游戏文件，先看看译文质量。")
        oc.addWidget(self.dry_check, 0, 0)

        self.nv_check = QCheckBox("NVIDIA 兜底")
        self.nv_check.setChecked(True)
        self.nv_check.setToolTip(
            "主模型（DeepSeek）对露骨性描写会直接内容过滤，或者在流中途掐断，\n"
            "实测约 3% 的台词过不去。勾上就把这些句子交给 NVIDIA 的\n"
            "nemotron-3-ultra——它同样带术语表和前后文，译名与语气能接上。\n"
            "key 自动从 DSH 凭据里读，读不到就自动关掉。")
        oc.addWidget(self.nv_check, 0, 1)

        self.gf_check = QCheckBox("谷歌翻译兜底")
        self.gf_check.setChecked(True)
        self.gf_check.setToolTip(
            "第三道防线：前两道（DeepSeek / NVIDIA）都拒的句子交给谷歌翻译。\n"
            "机器翻译不过滤文学性描写，剩下的露骨句它能翻（实测 60/60 全过）；\n"
            "质量比大模型差一档，但比留英文强。人名照样走术语表占位符。\n"
            "需要能连上谷歌（自动探环境变量代理与本机 7890 端口）。")
        oc.addWidget(self.gf_check, 1, 0)

        self.simp_check = QCheckBox("繁转简清洗")
        self.simp_check.setChecked(True)
        self.simp_check.setToolTip(
            "模型偶尔会在中文长句里滑到繁体（实测 TLS 8483 条译文有 1047 条混了繁体字）。\n"
            "勾上就在收尾时统一转成大陆简体，连词汇一起转（软体→软件、网路→网络）。\n"
            "需要 zhconv 库。")
        oc.addWidget(self.simp_check, 1, 1)

        self.port_check = QCheckBox("Windows 版通过兼容层运行")
        self.port_check.setToolTip(
            "勾上之后，汉化完成时生成的快捷方式会用 Proton（优先）或 Wine 启动\n"
            "游戏本体的 .exe，Windows 包在任何引擎上都能跑起来。\n\n"
            "优先用 Steam 里装的 Proton（兼容性最好，自带 DXVK）；没有就退回系统\n"
            "的 wine（sudo apt install wine）。想指定某个兼容层，设环境变量\n"
            "GALGAME_TL_COMPAT=proton 或 wine 后重跑。\n\n"
            "注意：这是转译层，帧率略低于原生，但不需要额外找引擎。")
        oc.addWidget(self.port_check, 2, 0, 1, 2)

        self.shortcut_check = QCheckBox("完成后创建启动快捷方式")
        self.shortcut_check.setChecked(True)
        self.shortcut_check.setToolTip(
            "汉化完成后在应用抽屉（开始菜单）里加一个游戏启动项，图标用游戏自带的\n"
            "（Ren'Py 的 window_icon.png / MZ 的 icon/icon.png）；\n"
            "找不到原图才退回按名字生成的字母图标——不会换成工具自己的图标。\n"
            "只在应用抽屉里加，不往桌面放东西。")
        oc.addWidget(self.shortcut_check, 3, 0, 1, 2)

        self.unity_rt_check = QCheckBox("Unity 运行时替换（不动资源文件）")
        self.unity_rt_check.setToolTip(
            "Unity 的 MonoBehaviour 对象长度由 Assembly-CSharp.dll 的类布局锁死。\n"
            "直接改资源文件让译文变长，Unity 会报「different serialization layout」\n"
            "并丢弃该对象 → 场景加载失败 → 闪过 logo 后黑屏（实测必现）。\n\n"
            "勾上就改走运行时替换：装 BepInEx + XUnity.AutoTranslator，游戏启动时\n"
            "用离线词表替换文本。资源文件一个字节都不动，译文不受原长度限制。\n"
            "代价是以后要用 run_bepinex.sh 启动游戏（会顺手做成快捷方式）。\n"
            "只在识别到 Unity 时生效。")
        oc.addWidget(self.unity_rt_check, 4, 0, 1, 2)

        # ---- 语种整理 ----
        self.lang_combo = SkinComboBox()
        self.lang_combo.addItems([
            "自动（自带中文就跳过；否则先英文，没英文退日文）",
            "只翻英文",
            "只翻日文",
            "按中文原文重翻（强制）",
        ])
        self.lang_combo.setToolTip(
            "很多游戏把同一份剧本按语种各存一份（Unity 的 resources.assets 里\n"
            "就是 N 个同名 TextAsset，只有 path_id 不同）。不整理的话：官方中文\n"
            "被当原文重翻、同一句翻 3~5 遍——实测某个游戏 73476 条里只有 1/5 需要翻。\n\n"
            "自动：游戏自带简体或繁体中文 → 直接告诉你不用翻了，不再乱动机翻；\n"
            "否则只翻英文版，没有英文版才退日文版，其他语种一律不管。")
        oc.addWidget(QLabel("源语言"), 5, 0)
        oc.addWidget(self.lang_combo, 5, 1)

        self.lang_force_check = QCheckBox("自带中文也要重翻")
        self.lang_force_check.setToolTip(
            "默认检测到游戏自带官方中文就停下并提示，不浪费你的时间和额度。\n"
            "只有你觉得官中质量不行、想用自己的模型重做一版时才勾这个。")
        oc.addWidget(self.lang_force_check, 6, 0, 1, 2)

        c3.body.addLayout(oc)
        root.addWidget(c3)

        root.addStretch(1)

        # 底部操作条：固定在页面底部（不随内容滚动），随时都能点开始
        footer = QWidget()
        footer.setObjectName("pageFooter")
        fl = QVBoxLayout(footer)
        fl.setContentsMargins(26, 14, 26, 16)
        fl.setSpacing(9)

        ops = QHBoxLayout()
        ops.setSpacing(10)
        self.btn_start = QPushButton("开始汉化")
        self.btn_start.setObjectName("primary")
        self.btn_start.setMinimumHeight(44)
        self.btn_start.setCursor(Qt.PointingHandCursor)
        self.btn_start.clicked.connect(self.on_start)
        self.btn_stop = QPushButton("取消")
        self.btn_stop.setObjectName("secondary")
        self.btn_stop.setMinimumHeight(44)
        self.btn_stop.setCursor(Qt.PointingHandCursor)
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.on_stop)
        ops.addWidget(self.btn_start, 3)
        ops.addWidget(self.btn_stop, 1)
        fl.addLayout(ops)

        # 进度（留在项目页，不切页也能看到）
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        # 文字不画在条上：QSS 的 chunk 会盖住 text-align:center 的字，
        # 深色块配深色字几乎不可读。改在条下面单独一行。
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        fl.addWidget(self.bar)

        self.bar_text = QLabel("尚未开始")
        self.bar_text.setStyleSheet(
            f"color:{ui_theme.TEXT_MUTE}; font-size:11.5px;")
        fl.addWidget(self.bar_text)

        self._page_outer.addWidget(footer)

    # ---------------------------------------------------------- 页 2：运行
    def _build_page_run(self):
        page, root = self._new_page(
            "运行", "翻译过程中的实时进度。切到别的页不影响任务继续跑。")

        # 顶部：进度环 + 四个统计
        top = QHBoxLayout()
        top.setSpacing(14)

        ring_card = Card("任务进度")
        self.ring = ProgressRing()
        ring_card.body.addWidget(self.ring, 0, Qt.AlignHCenter)
        ring_card.setFixedWidth(220)
        top.addWidget(ring_card)

        stats = QGridLayout()
        stats.setHorizontalSpacing(14)
        stats.setVerticalSpacing(14)
        self.stat_done = StatCard("已完成", "句", "check")
        self.stat_remain = StatCard("剩余", "句", "clock")
        self.stat_speed = StatCard("速度", "句 / 秒", "speed")
        self.stat_stage = StatCard("当前阶段", "", "bolt", big=False)
        stats.addWidget(self.stat_done, 0, 0)
        stats.addWidget(self.stat_remain, 0, 1)
        stats.addWidget(self.stat_speed, 1, 0)
        stats.addWidget(self.stat_stage, 1, 1)
        top.addLayout(stats, 1)
        root.addLayout(top)

        # 日志
        c = Card("运行日志", "翻译失败的句子、被拒的批次、写回结果都在这里。",
                 "log")
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("log")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setMinimumHeight(240)
        c.body.addWidget(self.log_view, 1)
        root.addWidget(c, 1)

    # ---------------------------------------------------------- 页 3：设置
    def _build_page_settings(self):
        page, root = self._new_page("设置", "只影响本机，不写进游戏目录。")

        c1 = Card("术语表", "人名、地名、招式名的固定译法。翻译时以占位符形式保护，"
                          "模型改不动。", "book")
        self.glossary_btn = QPushButton(f"编辑术语表 · {len(self.glossary)} 条")
        self.glossary_btn.setToolTip("手动编辑术语表（原文 = 译文，一行一条）")
        self.glossary_btn.clicked.connect(self.on_glossary)
        c1.body.addWidget(self.glossary_btn)
        root.addWidget(c1)

        c2 = Card("关于", "", "doc")
        about = QLabel(
            "galgame-tl · galgame 汉化工具\n\n"
            "支持引擎：Ren'Py · RPG Maker MV/MZ · VX Ace · Unity\n"
            "翻译链路：主模型 → NVIDIA 兜底 → 谷歌翻译兜底\n\n"
            "缓存与快照都写在游戏目录旁的 _galgame_tl/，删掉它等于清空进度。")
        about.setWordWrap(True)
        about.setStyleSheet(f"color:{ui_theme.TEXT_DIM}; font-size:12.5px;")
        c2.body.addWidget(about)
        root.addWidget(c2)

        root.addStretch(1)

    # ---------------------------------------------------------- 页 3：游戏库
    def _build_page_library(self):
        self.library_page = library_page.LibraryPage(
            win=self,
            log=self.log,
            goto_project=self.goto_project,
            toast=self.toast,
        )
        self.stack.addWidget(self.library_page)

    def goto_project(self, path):
        """从游戏库跳到项目页并载入这个游戏。"""
        self.nav.select(0)
        self.on_drop(str(path))

    def resizeEvent(self, e):
        """窗口变化时把提示条重新贴到右下角。"""
        super().resizeEvent(e)
        lbl = getattr(self, "_toast_label", None)
        if lbl is not None and lbl.isVisible():
            lbl.move(self.width() - lbl.width() - 32,
                     self.height() - lbl.height() - 132)

    def toast(self, text: str, ms: int = 2600):
        """轻提示。不打断操作，比弹窗体面 —— 存个 QLabel 挂在状态栏位置。"""
        if not hasattr(self, "_toast_label") or self._toast_label is None:
            lbl = QLabel(self)
            lbl.setObjectName("toast")
            lbl.setAlignment(Qt.AlignCenter)
            lbl.hide()
            self._toast_label = lbl
        lbl = self._toast_label
        lbl.setText(text)
        lbl.adjustSize()
        # 贴在右下角。不能放底部居中 —— 那里正是「开始汉化」页脚按钮的位置，
        # 提示浮上去会挡住最该点的按钮，而且提示不可点穿。
        w = lbl.width() + 32
        h = lbl.height() + 16
        lbl.resize(w, h)
        lbl.move(self.width() - w - 32, self.height() - h - 132)
        lbl.raise_()
        lbl.show()
        # P2-3：以前每次都追加一个 singleShot(ms, lbl.hide)。连续两条提示时，
        # 上一条的定时器到期会把**当前**这条 hide 掉，新提示提前消失。
        # 改成复用一个 QTimer，每次 start() 重启。
        t = getattr(self, "_toast_timer", None)
        if t is None:
            t = QTimer(self)
            t.setSingleShot(True)
            t.timeout.connect(self._hide_toast)
            self._toast_timer = t
        t.start(max(200, int(ms)))

    def _hide_toast(self):
        lbl = getattr(self, "_toast_label", None)
        if lbl is not None:
            lbl.hide()

    # ---------------------------------------------------------- 术语表
    GLOSSARY_PATH = Path(__file__).resolve().parent / "glossary.json"

    def _load_glossary_file(self) -> dict[str, str]:
        # 走 core.glossary.load：它会校验顶层是 dict、坏文件改名成 .broken、
        # 跳过非字符串条目。旧实现 `except: return {}` 会把损坏的术语表
        # 静默当成空表，随后 gui 保存时覆盖写 —— 人工术语不可逆丢失
        # （审计 P0-10）。
        from core import glossary as gl
        return gl.load(self.GLOSSARY_PATH, log=self.log)

    def _save_glossary_file(self):
        # 原子写：写临时文件再 os.replace，避免进程在写一半时被杀留下
        # 半个 json，导致下次启动读不出来。
        from core import glossary as gl
        try:
            gl.save(self.GLOSSARY_PATH, self.glossary)
        except Exception as e:
            self.log(f"[术语] 保存失败: {e}")

    # -------------------------------------------------------- 设置持久化
    def _int_setting(self, s: QSettings, key: str, default: int) -> int:
        """读一个整数配置项。

        P0-07：配置文件里的数值被手改成非数字时，裸 int() 会抛 ValueError，
        而且崩在 __init__ 里、每次都崩，用户自己修不回来。非法值回退默认，
        并把修正后的值写回配置，下次启动就干净了。
        """
        try:
            return int(s.value(key, default))
        except (TypeError, ValueError):
            self.log(f"[设置] {key} 不是合法数字，已回退到 {default}")
            s.setValue(key, default)
            return default

    def _load_settings(self):
        s = self.settings
        idx = self._int_setting(s, "source", 0)
        # 来源索引越界时 setCurrentIndex 不报错但下面的分支会走错，先夹住
        idx = 0 if idx < 0 or idx > 2 else idx
        self.source_combo.setCurrentIndex(idx)
        if idx == 0:
            self.base_edit.setText("workbuddy:")
            self.base_edit.setEnabled(False)
            self.key_edit.setEnabled(False)
            self.key_edit.setPlaceholderText("直连模式不需要（自动读 DSH 登录态）")
        else:
            # P1-6：优先读本来源自己的存档，没有才回退到旧的通用键（兼容老配置）
            self.base_edit.setText(s.value(f"base_url_{idx}", s.value("base_url", "")))
            self.key_edit.setText(s.value(f"api_key_{idx}", s.value("api_key", "")))
        if s.value("model"):
            self.model_combo.setCurrentText(s.value("model"))
        self.batch_spin.setValue(self._int_setting(s, "batch", 20))
        self.ab_spin.setValue(self._int_setting(s, "retries", 3))
        self.conc_spin.setValue(self._int_setting(s, "concurrency", 4))
        self.port_check.setChecked(s.value("port_to_linux", "false") == "true")
        self.nv_check.setChecked(s.value("nv_fallback", "true") == "true")
        self.gf_check.setChecked(s.value("gf_fallback", "true") == "true")
        self.simp_check.setChecked(s.value("simplify", "true") == "true")
        # P1-7：这三个复选框以前没进持久化，每次启动都回到硬编码默认值
        self.dry_check.setChecked(s.value("dry_run", "false") == "true")
        self.shortcut_check.setChecked(s.value("make_shortcut", "true") == "true")
        self.unity_rt_check.setChecked(s.value("unity_runtime", "false") == "true")
        self.last_dir = s.value("last_dir", str(Path.home()))

    def _save_settings(self):
        s = self.settings
        idx = self.source_combo.currentIndex()
        s.setValue("source", idx)
        s.setValue("base_url", self.base_edit.text())
        s.setValue("api_key", self.key_edit.text())
        # P1-6：按来源分键各存一份，否则 WorkBuddy 网关和自定义端点互相覆盖，
        # 切走再切回来自定义地址/key 就没了。
        if idx:
            s.setValue(f"base_url_{idx}", self.base_edit.text())
            s.setValue(f"api_key_{idx}", self.key_edit.text())
        s.setValue("model", self.model_combo.currentText())
        s.setValue("batch", self.batch_spin.value())
        s.setValue("retries", self.ab_spin.value())
        s.setValue("concurrency", self.conc_spin.value())
        s.setValue("port_to_linux", "true" if self.port_check.isChecked() else "false")
        s.setValue("nv_fallback", "true" if self.nv_check.isChecked() else "false")
        s.setValue("gf_fallback", "true" if self.gf_check.isChecked() else "false")
        s.setValue("simplify", "true" if self.simp_check.isChecked() else "false")
        # P1-7：三个复选框补进持久化
        s.setValue("dry_run", "true" if self.dry_check.isChecked() else "false")
        s.setValue("make_shortcut", "true" if self.shortcut_check.isChecked() else "false")
        s.setValue("unity_runtime", "true" if self.unity_rt_check.isChecked() else "false")
        s.setValue("last_dir", getattr(self, "last_dir", str(Path.home())))

    def closeEvent(self, e):
        self._save_settings()
        # P0-04b：只 stop 不 quit/wait，窗口销毁时线程还挂在事件循环上。
        # 先通知协作式停止，再让事件循环退出并等它真结束。
        if self.worker:
            self.worker.stop()
        if self.thread and self.thread.isRunning():
            self.thread.quit()
            if not self.thread.wait(5000):
                # 线程没停住就绝不能关窗：后面 MainWindow 析构会连带
                # QThread 一起回收，直接 abort（QThread: Destroyed while running）。
                QMessageBox.warning(
                    self, "还在收尾",
                    "后台任务还没停下来，现在关闭会丢掉正在写回的内容。\n"
                    "等日志出现「完成 / 崩溃」再关，或稍等几秒重试。")
                e.ignore()
                return
            self._retire_thread()
        elif self.thread is not None:
            # 线程已经停了但还没交还对象：顺手清掉，别留悬空引用
            self._retire_thread()
        super().closeEvent(e)

    # ------------------------------------------------------------ 探测
    def _autodetect_gateway(self):
        try:
            from core.wbgateway import discover
            hits = discover()
        except Exception as e:
            self.log(f"[探测] workbuddy 网关探测失败: {e}")
            hits = []
        if hits:
            self.base_edit.setText(f"http://127.0.0.1:{hits[0]['port']}/v1")
            self.log(f"[探测] 找到 WorkBuddy 网关: 端口 {hits[0]['port']}"
                     + ("（免鉴权）" if hits[0].get("open") else "（需要 Bearer token）"))
            if not hits[0].get("open"):
                self.log("[提示] 这个 token 由插件随机生成且不落盘。两种做法：")
                self.log("       ① 在 DSH 设置 → dsh-connect-workbuddy 里查看本地网关 token 填到上面")
                self.log("       ② 直接改用「OpenAI 兼容」+ DeepSeek/ollama 等端点（更省事）")
            self.on_probe()
        else:
            self.log("[探测] 没找到 WorkBuddy 网关（插件可能没启用），请手动填 Base URL")
        # 网关要 token 才给模型列表，填不上时下拉就空着，看着像坏了。
        # 上游是同一批 WorkBuddy 账号，模型名完全通用，所以直接借直连的目录填上。
        if self.model_combo.count() == 0:
            self._fill_models_from_vault("网关需要 token，模型列表先借用直连账号的目录")

    def _on_source_changed(self, idx: int):
        # P1-6：切换来源前先把「上一个来源」的地址和 key 记下来，
        # 切回来时原样恢复，不再一刀清空。
        prev = getattr(self, "_prev_source", None)
        if prev is not None and prev != idx:
            self._src_cfg[prev] = (self.base_edit.text(), self.key_edit.text())
        self._prev_source = idx

        if idx == 0:
            # 直连模式：不需要填地址和 key，凭据从 DSH 的 vault 读
            self.base_edit.setText("workbuddy:")
            self.base_edit.setEnabled(False)
            self.key_edit.setEnabled(False)
            self.key_edit.clear()
            self.key_edit.setPlaceholderText("直连模式不需要（自动读 DSH 登录态）")
            self._load_wb_accounts()
        elif idx == 1:
            self.base_edit.setEnabled(True)
            self.key_edit.setEnabled(True)
            self.key_edit.setPlaceholderText("粘贴插件网关的 Bearer token")
            if idx in self._src_cfg:
                base, key = self._src_cfg[idx]
                self.base_edit.setText(base)
                self.key_edit.setText(key)
            else:
                self._autodetect_gateway()
        elif idx == 2:
            # 本机 Ollama：地址固定走 `ollama:` 前缀（Backend 认这个前缀就
            # 走 /api/chat，能关思考、能拿 tok/s 统计），不需要 key。
            self.base_edit.setEnabled(True)
            self.base_edit.setPlaceholderText("ollama:（默认本机 11434；"
                                              "也可 ollama:http://host:port）")
            self.key_edit.setEnabled(False)
            self.key_edit.clear()
            self.key_edit.setPlaceholderText("本机模型不需要 key")
            if idx in self._src_cfg:
                base, _ = self._src_cfg[idx]
                self.base_edit.setText(base)
            else:
                self.base_edit.setText("ollama:")
            self._fill_local_models()
        else:
            self.base_edit.setEnabled(True)
            self.key_edit.setEnabled(True)
            self.key_edit.setPlaceholderText("sk-…（本地端点可留空）")
            if idx in self._src_cfg:
                base, key = self._src_cfg[idx]
                self.base_edit.setText(base)
                self.key_edit.setText(key)
            elif not self.base_edit.text() or self.base_edit.text().startswith("workbuddy:"):
                self.base_edit.setText("http://127.0.0.1:11434/v1")
            # 上一批是 WorkBuddy 的模型名，留着会让人以为这个端点也支持，
            # 实际请求会 404。清空后提示重新探测。
            if self._models_owner != "custom":
                self.model_combo.clear()
                self.model_combo.setCurrentText("")
                self._models_owner = "custom"

    def _fill_local_models(self):
        """把本机 ollama 的模型填进下拉。

        失败时给出可操作的提示（服务没起 / 没导入模型），而不是留个空下拉
        让人猜 —— 这条路径的失败原因几乎只有这两种。
        """
        try:
            from core import ollama as ol
            host = ol.host_of(self.base_edit.text())
            models = ol.list_models(host)
        except Exception as e:
            models = []
            self.log(f"[本机] 读模型列表失败: {e}")
        if not models:
            self.model_combo.clear()
            self._models_owner = "local"
            self.log(f"[本机] 没读到模型。检查：\n"
                     f"       ① 服务是否在跑：systemctl --user status ollama\n"
                     f"       ② 有没有导入模型：ollama list\n"
                     f"       ③ 地址是否正确（当前 {self.base_edit.text() or 'ollama:'}）")
            return
        self._apply_models(models, owner="local")
        self.log(f"[本机] {len(models)} 个模型：{', '.join(models[:6])}")

    def _fill_models_from_vault(self, why: str = ""):
        """用 DSH vault 里的 WorkBuddy 账号拉模型目录填进下拉。

        网关模式拿不到 token 时也走这条路：上游是同一批账号，模型名通用，
        至少让下拉不是空的。失败就静默返回，不打扰用户。
        """
        try:
            from core import wbdirect
            accs = wbdirect.discover_accounts()
            if not accs:
                return False
            models = wbdirect.list_models(accs[0])
        except Exception as e:
            self.log(f"[模型] 借直连目录失败: {e}")
            return False
        if not models:
            return False
        if why:
            self.log(f"[模型] {why}")
        self._apply_models(models)
        return True

    def _apply_models(self, models: list[str], owner: str = "workbuddy"):
        """统一填模型下拉 + 挑默认值。两条路径（直连 / 网关）共用。"""
        self._models_owner = owner
        cur = self.model_combo.currentText().strip()
        self.model_combo.clear()
        self.model_combo.addItems(models)
        if cur and cur in models:
            self.model_combo.setCurrentText(cur)
            return
        # deepseek-v4.1-flash 实测 1.6 秒/4 句；hy4free 免费但极慢（4 句 79 秒）
        prefs = ("deepseek-v4.1-flash", "deepseek-v4-flash",
                 "fast-model", "hy4std", "auto")
        if owner == "local":
            # 本机模型优先挑快的、翻译够用的。gemma4-e2b 实测关思考后 1.4s/5 句，
            # 质量够（Go back→返回、Settings→设置 都稳）；qwen3-8b 更慢但更准。
            prefs = ("gemma4-e2b-abl:latest", "gemma4-e4b-abl:latest",
                     "qwen3-8b-abliterated:latest", "qwen3", "gemma4", "llama")
        for pref in prefs:
            if pref in models:
                self.model_combo.setCurrentText(pref)
                return
        self.model_combo.setCurrentIndex(0)

    def _load_wb_accounts(self):
        """直连模式：把 vault 里的账号和上游模型读出来填进下拉。"""
        try:
            from core import wbdirect
            accs = wbdirect.discover_accounts()
        except Exception as e:
            self.log(f"[WorkBuddy] 读账号失败: {e}")
            return
        if not accs:
            self.model_combo.clear()
            self.log("[WorkBuddy] 没找到登录态。先在 DSH 里把 dsh-connect-workbuddy 登好。")
            return
        self.log(f"[WorkBuddy] 找到 {len(accs)} 个账号: "
                 + "、".join(a.label() for a in accs[:3]))
        acc = accs[0]
        if acc.expired():
            self.log("[WorkBuddy] 主账号 token 已过期，首次请求时自动刷新")
        models = []
        try:
            models = wbdirect.list_models(acc)
        except Exception as e:
            self.log(f"[WorkBuddy] 读模型目录失败: {e}")
        if models:
            self._apply_models(models)
            self.log(f"[WorkBuddy] 上游提供 {len(models)} 个模型")
        else:
            self.model_combo.clear()
            self.log("[WorkBuddy] 没读到模型目录，可以手填 hy4free / hy4std")

    def on_probe(self):
        if self.source_combo.currentIndex() == 0:
            self._load_wb_accounts()
            return
        if self.source_combo.currentIndex() == 2:
            self._fill_local_models()
            return
        base = self.base_edit.text().strip()
        if not base:
            self._msg("先填 Base URL")
            return
        be = Backend("probe", base, "", self.key_edit.text().strip(), timeout=15)
        # P0-05：异常从槽函数穿出去会直接终止进程，必须就地接住
        try:
            models = be.list_models()
        except Exception as e:
            self.log(f"[探测] 读模型列表失败: {type(e).__name__}: {e}")
            models = []
            if self._models_owner == "workbuddy":
                # WorkBuddy 的目录是通用的，退回 vault 借一份，下拉不至于空着
                self._fill_models_from_vault("自定义端点探测失败，先借用 WorkBuddy 的模型目录")
        self.model_combo.clear()
        if models:
            self._models_owner = "custom"
            self.model_combo.addItems(models)
            self.log(f"[探测] {base} 提供 {len(models)} 个模型: "
                     + ", ".join(models[:8]) + ("…" if len(models) > 8 else ""))
        else:
            self.log(f"[探测] {base} 没返回模型列表（端点可能不支持 /models，或需要 token）")
            self.log("       可以手填模型名，例如 deepseek-chat / gpt-4o-mini / qwen2.5:14b")

    # ------------------------------------------------------------ 目标
    def on_pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择游戏目录",
                                             getattr(self, "last_dir", str(Path.home())))
        if d:
            self.on_drop(d)      # last_dir 由 _set_target 统一回写（P2-5）

    def _set_target(self, path: str):
        """P2-5：所有入口（对话框 / 拖放 / 游戏库跳转）统一在这里落 last_dir。

        以前只有 on_pick_dir 更新 self.last_dir，拖放和书库跳转都不回写，
        _save_settings 存的一直是旧值，下次「选择目录」又从旧目录（首次 $HOME）开始。
        """
        self.current_target = path
        self.path_edit.setText(path)
        p = Path(path)
        # 记父目录而不是游戏目录本身：下次选目录一般是选同级的另一个游戏
        base = p if p.is_dir() else p.parent
        if base and base.is_dir():
            self.last_dir = str(base)

    def on_drop(self, path: str):
        if not path:
            # P2-7 的兜底：拖进来的是文件或断链，DropZone 发空串过来
            self.toast("只能拖游戏目录进来")
            return
        self._set_target(path)
        self.log(f"[识别] {path}")

        # 拖进来的是自解压安装包（InstallShield / Inno / NSIS）：
        # 先拆开再识别，否则只会看到目录里孤零零一个 exe。
        try:
            p = Path(path)
            if p.is_file() and p.suffix.lower() == ".exe":
                from core import vxace
                if vxace.is_self_extracting_exe(p):
                    # 不要解到附件缓存/游戏旁边（可能只读、也可能把原作目录搞乱）
                    base = Path.home() / "下载" / "_galgame_tl"
                    out = base / p.stem
                    self.log(f"[解包] 这是个自解压安装包，正在拆到 {out.name}/ …")
                    ok, msg = vxace.extract_installer(p, out, log=self.log)
                    if ok:
                        self.log(f"[解包] {msg}")
                        path = str(out)
                        self._set_target(path)
                    else:
                        self.log(f"[解包] 失败：{msg}")
        except Exception as e:
            self.log(f"[解包] 跳过（{e}）")

        try:
            self.detection = detect(path)
        except Exception as e:
            # P1-1：识别失败必须清掉上一份结果，否则「开始汉化」会拿旧引擎/旧根目录去跑，
            # 把上一个游戏的文件写坏。
            self.detection = None
            self.info.setText(f"识别失败：{e}")
            self.log(f"[识别] 失败: {e}")
            return
        d = self.detection
        if d.ok:
            extra = f"，{d.variant}" if d.variant else ""
            self.info.setText(
                f"✅ 识别到 {d.engine}{extra}\n"
                f"根目录：{d.root}\n"
                + ("\n".join(f"· {e}" for e in d.evidence[:4]))
                + ("\n\n⚠ " + "；".join(d.warnings) if d.warnings else "")
            )
            self.log(f"  → {d.summary()} @ {d.root}")
            for e in d.evidence:
                self.log(f"    · {e}")
            for w in d.warnings:
                self.log(f"    ! {w}")

            # Windows 包（任意引擎）：自动勾上兼容层启动
            try:
                from core import winlaunch
                exe = winlaunch.pick_exe(d.root, d)
                if exe is not None:
                    self.port_check.setChecked(True)
                    compat = winlaunch.find_compat()
                    how = compat.summary() if compat else "本机还没有 Proton/Wine"
                    self.log(f"[识别] Windows 包（{exe.name}）→ 已勾选兼容层启动（{how}）")
                    extra = ("\n\n🐧 Windows 包：已勾上兼容层启动，"
                             f"快捷方式会用 {compat.summary() if compat else '兼容层'}"
                             " 运行 " + exe.name)
                    self.info.setText(self.info.text() + extra)
            except Exception as e:
                self.log(f"[识别] Windows 包检查失败: {e}")
        else:
            self.info.setText("⚠ 没识别出引擎。已知线索：\n"
                              + "\n".join(f"· {e}" for e in d.evidence[:6]))
            self.log("  → 未识别，线索：")
            for e in d.evidence:
                self.log(f"    · {e}")

    # ------------------------------------------------------------ 术语表
    def on_glossary(self):
        text = "\n".join(f"{k} = {v}" for k, v in self.glossary.items())
        dlg = QMessageBox(self)
        dlg.setWindowTitle("术语表（每行一条：原文 = 译文）")
        dlg.setText("人名、专有名词在这里固定，全篇一致：\n\n"
                    "ご主人様 = 主人\nエレナ = 艾蕾娜")
        dlg.setDetailedText(text or "")
        # 用 QInputDialog 更直接
        from PySide6.QtWidgets import QInputDialog
        text, ok = QInputDialog.getMultiLineText(
            self, "术语表", "每行一条：原文 = 译文（留空则清空）", text)
        if not ok:
            return
        g = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip():
                g[k.strip()] = v.strip()
        self.glossary = g
        self._save_glossary_file()
        self.glossary_btn.setText(f"编辑术语表 · {len(g)} 条")
        # P2-6：后台已经拿了旧术语表的快照，现在改的只对下一轮生效 ——
        # 不说清楚，用户会觉得「明明加了术语怎么没翻译上」。
        if self._is_running():
            self.toast("本次运行仍用旧术语表，下次生效")
            self.log(f"[术语] {len(g)} 条（已保存；本次运行仍用启动时的旧表，下次生效）")
        else:
            self.log(f"[术语] {len(g)} 条（已保存到 glossary.json）")

    def on_auto_glossary(self):
        """从当前游戏的台词里自动生成术语表。

        需要先有文本，所以这里先跑一次 detect+extract 拿 items，问模型，
        生成后弹预览让主人勾选，再存进 glossary.json。

        P0-06：整段以前在主线程同步跑，提取 + 逐个名词问模型能卡几分钟，
        界面直接白屏；一旦抛异常还会穿出槽函数把进程带走。现在只在这里做
        校验，真正的活儿丢进 Worker（和 on_start 同一套线程模式）。
        """
        if not self.current_target:
            QMessageBox.information(self, "还没有游戏",
                                    "先把这个游戏的启动文件拖进来，识别出引擎后再生成。")
            return
        if not self.detection or not self.detection.ok:
            QMessageBox.warning(self, "引擎没识别出来",
                                "先在日志里看识别线索，确认能提取文本再生成术语表。")
            return
        if self.thread is not None and self.thread.isRunning():
            self._msg("有任务正在跑，等它结束再生成术语表。")
            return
        base = self.base_edit.text().strip()
        model = self.model_combo.currentText().strip()
        if not base or not model:
            QMessageBox.information(self, "先配好模型",
                                    "填 Base URL 和模型名（点「探测 / 刷新模型」）。")
            return

        backend = Backend(
            name=self.source_combo.currentText(),
            base_url=base,
            model=model,
            key=self.key_edit.text().strip(),
            wb=True if base.startswith("workbuddy:") else None,
            local=base.startswith("ollama:") or "11434" in base,
        )
        if not self._preflight(backend):
            return

        target = self.current_target
        det = self.detection
        existing = dict(self.glossary)
        # 主线程先取好文案，子线程里不碰控件
        self.auto_gloss_btn.setEnabled(False)
        self.btn_start.setEnabled(False)
        self.log("[术语] 后台开始：先把台词提取出来…")

        def work(emit, stop_flag):
            """在 Worker 线程里跑：提取 → 让模型看专有名词。返回 dict。"""
            opts = PipelineOptions(target=target, backend=backend)
            p = Pipeline(opts, emit=emit,
                         should_stop=lambda: stop_flag.is_set())
            # prepare 不能漏：VX Ace 要在这里解 Game.rgss3a，没有它 extract 拿不到 Data/*.rvdata2
            p.run(steps=["detect", "prepare", "extract"])
            items = p.items
            if not items:
                return {"error": "没能从游戏里提取到文本，无法分析术语。"}
            emit("log", f"[术语] 提取到 {len(items)} 条")
            from core import glossary as gl
            emit("log", "[术语] 分析台词里的专有名词…（会调用模型）")
            merged = gl.build(
                backend, items,
                root=p.det.root if p.det else det.root,
                engine=p.det.engine if p.det else det.engine,
                existing=existing,
                log=lambda m: emit("log", m),
            )
            return {"merged": merged}

        self.thread = QThread()
        self.worker = Worker(fn=work)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.log.connect(self.log)
        self.worker.done.connect(self._on_glossary_done)
        self.worker.failed.connect(self._on_glossary_failed)
        self.thread.start()

    def _on_glossary_done(self, payload):
        """术语生成结束（主线程）：恢复按钮，走勾选 → 保存。"""
        self._cleanup_thread()
        self.auto_gloss_btn.setEnabled(True)
        self.btn_start.setEnabled(True)
        if not isinstance(payload, dict) or "merged" not in payload:
            reason = (payload or {}).get("error", "未知原因") if isinstance(payload, dict) else payload
            self.log(f"[术语] 生成中止: {reason}")
            QMessageBox.warning(self, "没有文本", str(reason))
            return
        merged = payload["merged"]
        new = {k: v for k, v in merged.items() if k not in self.glossary}
        if not new:
            QMessageBox.information(self, "没有新发现",
                                    f"现有 {len(self.glossary)} 条已经覆盖了能识别到的专有名词。")
            return
        picked = self._pick_terms(new)
        if picked is None:
            self.log("[术语] 已取消，未改动术语表")
            return
        self.glossary.update(picked)
        self._save_glossary_file()
        self.glossary_btn.setText(f"编辑术语表 · {len(self.glossary)} 条")
        if self._is_running():
            # P2-6：翻译任务跑着时自动生成术语表只影响下一轮
            self.toast("本次运行仍用旧术语表，下次生效")
            self.log(f"[术语] 新增 {len(picked)} 条，共 {len(self.glossary)} 条"
                     "（已保存；本次运行仍用旧表，下次生效）")
        else:
            self.log(f"[术语] 新增 {len(picked)} 条，共 {len(self.glossary)} 条（已保存）")

    def _on_glossary_failed(self, msg: str):
        """术语生成抛异常（主线程）：兜住异常，别让它穿出槽函数。"""
        self._cleanup_thread()
        self.auto_gloss_btn.setEnabled(True)
        self.btn_start.setEnabled(True)
        self.log(f"[术语] 生成失败: {msg}")
        QMessageBox.warning(self, "生成失败", msg[:800])

    def _on_pipeline_emit(self, kind, payload):
        """把流水线的事件接到界面上（同步调用，不走线程）。"""
        if kind == "log":
            self.log(payload)
        elif kind == "stage":
            self.on_stage(payload.get("name", ""), payload.get("pct") or 0.0)
        elif kind == "progress":
            self.on_progress(payload.get("done", 0), payload.get("total", 0))

    def _pick_terms(self, new: dict[str, str]) -> dict[str, str] | None:
        """勾选界面。取消返回 None。"""
        from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QVBoxLayout,
                                       QListWidget, QListWidgetItem, QLabel)
        dlg = QDialog(self)
        dlg.setWindowTitle(f"自动识别到 {len(new)} 个专有名词")
        dlg.resize(480, 460)
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel("勾选的会写进术语表，全篇译名固定。不需要的取消勾选。"))
        lst = QListWidget()
        for src, dst in sorted(new.items()):
            it = QListWidgetItem(f"{src}   →   {dst}")
            it.setData(Qt.UserRole, (src, dst))
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked)
            lst.addItem(it)
        lay.addWidget(lst)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if dlg.exec() != QDialog.Accepted:
            return None
        out = {}
        for i in range(lst.count()):
            it = lst.item(i)
            if it.checkState() == Qt.Checked:
                src, dst = it.data(Qt.UserRole)
                out[src] = dst
        return out

    # ------------------------------------------------------------ 预检
    def _preflight(self, backend: Backend) -> bool:
        base = backend.base_url
        # P0-05：list_models 抛异常时整个槽函数会炸穿，这里吞掉并当成「不支持 /models」，
        # 交给后面的最小 chat 探测判定端点死活。
        try:
            models = backend.list_models()
        except Exception as e:
            self.log(f"[预检] 读模型列表出错（{type(e).__name__}: {e}），改用 chat 探测")
            models = []
        if models:
            self.log(f"[预检] 端点正常，{len(models)} 个模型可用")
            if backend.model not in models:
                self.log(f"[预检] ⚠ 模型「{backend.model}」不在列表里，"
                         f"可能填错（列表里有: {', '.join(models[:5])}…）")
            return True
        # /models 不支持（一些代理/自建服务没有），退回最小 chat 探测
        old = backend.max_tokens
        backend.max_tokens = 8
        try:
            backend.chat("Reply with exactly: ok", "ok", temperature=0.0)
            self.log("[预检] 端点正常（/models 不可用，chat 探测通过）")
            return True
        except Exception as e:
            self.log(f"[预检] 端点不可用: {e}")
            self._msg(f"连不上 {base}\n\n{e}\n\n检查：地址对不对、服务起了没、"
                      f"要不要 API Key。")
            return False
        finally:
            backend.max_tokens = old

    # ------------------------------------------------------------ 运行
    def _lang_source(self) -> str:
        """下拉选择 → langpick 的 source 代号。"""
        return {0: "auto", 1: "en", 2: "ja", 3: "zh"}.get(
            self.lang_combo.currentIndex(), "auto")

    def on_start(self):
        if self.thread is not None and self.thread.isRunning():
            # P0-04：上一轮线程还没收干净就新建，旧 QThread 的引用会被覆盖
            # 并在 GC 时被析构 → 进程 abort。先拦住。
            self._msg("上一轮任务还在收尾，等它结束再开始。")
            return
        self._stop_stop_timer()
        if not self.current_target:
            self._msg("先把游戏拖进来")
            return
        if not self.detection or not self.detection.ok:
            self._msg("引擎没识别出来，先在日志里看线索")
            return
        base = self.base_edit.text().strip()
        model = self.model_combo.currentText().strip()
        if not base or not model:
            self._msg("先填 Base URL 和模型名（点「探测 / 刷新模型」）")
            return

        backend = Backend(
            name=self.source_combo.currentText(),
            base_url=base,
            model=model,
            key=self.key_edit.text().strip(),
            wb=True if base.startswith("workbuddy:") else None,
            local=base.startswith("ollama:") or "11434" in base,
        )
        # 开跑前先确认端点活着：填错地址时立刻报错，而不是跑一分钟后
        # 在日志里刷几千条「未成功」。
        # 顺序：先试 /models（几乎零成本，多数端点支持）；不支持再发一个
        # 1 token 的 chat。两步都失败才拦下。
        if not self._preflight(backend):
            return
        opts = PipelineOptions(
            target=self.current_target,
            backend=backend,
            # P2-6：传快照而不是引用。跑着的时候 on_glossary 会整体替换
            # self.glossary、on_auto_glossary 会就地 update()，后台拿到的
            # 仍是同一个旧对象时，界面显示新表、翻译按旧表走。
            glossary=dict(self.glossary),
            batch_size=self.batch_spin.value(),
            max_escalate=self.ab_spin.value(),
            concurrency=self.conc_spin.value(),
            dry_run=self.dry_check.isChecked(),
            port_to_linux=self.port_check.isChecked(),
            nv_fallback=self.nv_check.isChecked(),
            gf_fallback=self.gf_check.isChecked(),
            simplify=self.simp_check.isChecked(),
            make_shortcut=self.shortcut_check.isChecked(),
            unity_runtime=self.unity_rt_check.isChecked(),
            # GUI 里不开自检：自检要占住一个游戏窗口 45 秒，从界面跑很怪。
            # 要查问题用 CLI 的 --unity-verify。
            unity_verify=False,
            lang_arrange=True,
            lang_source=self._lang_source(),
            lang_force=self.lang_force_check.isChecked(),
        )

        # 开跑就把这个游戏收进游戏库：反正都要翻，之后回来补漏、
        # 建快捷方式、清缓存都得靠它，省得再手动加一次。
        try:
            self.library_page.add_path(self.current_target)
            self.library_page.entries.sort(key=lambda x: (x.title or "").lower())
            gamelib.save(self.library_page.entries)
        except Exception as e:
            self.log(f"[库] 收录失败（不影响翻译）: {e}")

        self.log_view.clear()
        self.bar.setValue(0)
        self.bar_text.setText("准备中…")
        self._t0 = 0.0
        self.stat_done.set_value("0")
        self.stat_remain.set_value("0")
        self.stat_speed.set_value("0.0")
        self.ring.set_value(0.0, "启动中")
        self.nav.select(1)
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)

        self.thread = QThread()
        self.worker = Worker(opts)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.log.connect(self.log)
        self.worker.stage.connect(self.on_stage)
        self.worker.progress.connect(self.on_progress)
        self.worker.done.connect(self.on_done)
        self.worker.failed.connect(self.on_failed)
        self.thread.start()

    def _is_running(self) -> bool:
        th = getattr(self, "thread", None)
        return th is not None and th.isRunning()

    def on_stop(self):
        if self.worker:
            self.log("[取消] 正在通知流水线停止…（已翻好的会保留在缓存里）")
            self.worker.stop()
            self.btn_stop.setEnabled(False)
            # P1-2：线程若在预期时间内没退出，按钮会一直灰着、界面像死了。
            # 加一个超时复位，给主人一个明确反馈而不是干等。
            self._stop_stop_timer()
            self._stop_timer = QTimer(self)
            self._stop_timer.setSingleShot(True)
            self._stop_timer.timeout.connect(self._on_stop_timeout)
            self._stop_timer.start(15000)

    def _on_stop_timeout(self):
        """取消后迟迟没结束：把按钮放开，避免界面看起来死锁。"""
        self.btn_stop.setEnabled(True)
        self.log("[取消] 15 秒内没停下来（可能卡在网络请求上），按钮已放开，可再点一次取消。")

    STAGE_LABEL = {
        "detect": "识别引擎", "prepare": "准备（解包/反编译）",
        "extract": "提取文本", "glossary": "生成术语表", "translate": "翻译",
        "apply": "写回游戏", "finalize": "字体与收尾",
        "runtime": "配置运行时替换",
        "shortcut": "创建快捷方式", "done": "完成",
    }

    # P2-2：全流程只有一个进度源。stage 与 progress 以前各算一套百分比
    # 往同一批控件上写（stage 用 int(pct*1000) 全量程，progress 用
    # 1000*0.25 + 600*frac），流水线交替发这两种事件时进度条会明显回跳。
    # 现在统一成「阶段起点 + 阶段内比例」，两个通道都走 _paint_progress()。
    STAGE_SPAN = {
        "detect": (0.00, 0.04), "prepare": (0.04, 0.12),
        "extract": (0.12, 0.22), "glossary": (0.22, 0.26),
        "translate": (0.26, 0.86), "apply": (0.86, 0.95),
        "finalize": (0.95, 0.97), "runtime": (0.97, 0.99),
        "shortcut": (0.99, 1.00), "done": (1.0, 1.0),
    }

    def _paint_progress(self, frac: float):
        """唯一的进度绘制入口。frac 是总进度 0~1。"""
        frac = max(0.0, min(1.0, frac))
        self._pct = frac
        self.bar.setValue(int(frac * 1000))
        self.ring.set_value(frac, getattr(self, "_stage_name", ""))

    def on_stage(self, name: str, pct: float):
        label = self.STAGE_LABEL.get(name, name)
        self._stage_name = label
        self._stage_key = name
        self.setWindowTitle(f"galgame-tl · {label}")
        self.stat_stage.set_value(label)
        lo, hi = self.STAGE_SPAN.get(name, (0.0, 1.0))
        # 阶段内的 pct 只在本段内插值，不会把总进度往回拉
        self._paint_progress(lo + (hi - lo) * max(0.0, min(1.0, pct)))
        # 速度只在翻译阶段有意义：done 计的是「翻了多少句」，
        # 从识别阶段开始计时会把前面解包/提取的几十秒算进去，速度偏低。
        import time
        if name == "translate":
            if not self._t0:
                self._t0 = time.monotonic()
        else:
            self._t0 = 0.0

    def on_progress(self, done: int, total: int):
        # 注意 %v 是进度条的原始值（这里是 0~1000），不是百分比 ——
        # 直接拼 %v 会显示成 "470%"。百分比要自己算。
        frac = done / max(1, total)
        if total:
            self.bar_text.setText(f"翻译 {frac*100:.0f}%　·　{done:,} / {total:,} 句")
        # 翻译段在总进度里的区间取和 on_stage 同一张表，两路事件不会互相打架
        lo, hi = self.STAGE_SPAN["translate"]
        self._stage_name = "翻译"
        self._paint_progress(lo + (hi - lo) * max(0.0, min(1.0, frac)))

        # 运行页统计
        self.stat_done.set_value(f"{done:,}")
        self.stat_remain.set_value(f"{max(0, total - done):,}")
        import time
        if self._t0 and done > 0:
            elapsed = max(1e-6, time.monotonic() - self._t0)
            self.stat_speed.set_value(f"{done / elapsed:.1f}")

    def _stop_stop_timer(self):
        """P1-2：任务正常结束（或被关窗）时把取消超时计时器收掉。"""
        t = getattr(self, "_stop_timer", None)
        if t is not None:
            t.stop()
            t.deleteLater()
            self._stop_timer = None

    def _reset_running_state(self, ok: bool, label: str):
        """P2-1：跑完/崩溃/取消共用一套复位。

        以前 on_failed 只重置了环、阶段名和两个按钮，窗口标题、进度条、
        进度条文字、_stage_name 全留在上一次的「翻译 47% · 1200/2500 句」，
        和「失败」自相矛盾。
        """
        self._stop_stop_timer()
        self._cleanup_thread()
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.setWindowTitle("galgame-tl · galgame 汉化工具")
        self._stage_name = label
        self._stage_key = ""
        self.bar.setValue(1000 if ok else 0)
        self.bar_text.setText("完成" if ok else "失败")
        self.ring.set_value(1.0 if ok else 0.0, label)
        self.stat_stage.set_value(label)
        self._t0 = 0.0

    def on_done(self, result):
        ok = bool(getattr(result, "ok", False))
        self._reset_running_state(ok, "完成" if ok else "失败")
        summary = result.summary() or ""
        self.log("=" * 50)
        self.log(summary)
        if result.json_path:
            self.log(f"提取结果: {result.json_path}")
        if ok and getattr(result, "skip_reason", ""):
            # 自带官方中文：这不是「完成」，明说是「不用翻」，
            # 否则一个什么都没做的任务也弹 ✅ 会让人以为白等了。
            self.info.setText(self.info.text() +
                              f"\n\n💡 无需汉化\n{result.skip_reason}")
            self._notify_ok()
        elif ok:
            # P2-4：summary() 返回空串时 splitlines()[0] 会 IndexError，
            # 异常穿出槽函数直接把主线程带崩。
            lines = summary.splitlines()
            first = lines[0] if lines else "完成"
            self.info.setText(self.info.text() + f"\n\n✅ 完成：{first}")
            self._notify_ok()
        else:
            self.info.setText(self.info.text() + f"\n\n❌ {getattr(result, 'error', '失败')}")

    def on_failed(self, msg: str):
        self._reset_running_state(False, "失败")
        self.log("[崩溃] " + msg)

    def _notify_ok(self):
        """跑完自动切到运行页看总结，省得主人自己点。"""
        self.nav.select(1)

    def _cleanup_thread(self) -> bool:
        """收线程。返回 True 表示线程确实停了、引用已清空。

        P0-04：wait() 的返回值以前被忽略，线程没停也照样置 None，
        窗口/属性一释放，QThread 就在运行中被析构 → "Destroyed while thread
        is still running" → abort。现在没停住就保留引用，等它自己结束。
        """
        th = self.thread
        if th is not None and th.isRunning():
            th.quit()
            if not th.wait(5000):
                self.log("[线程] 后台线程 5 秒内没退出，保留引用等它自然结束"
                         "（强行回收会让进程 abort）")
                return False
        self._retire_thread()
        return True

    def _retire_thread(self):
        """线程已确认停止后，用 deleteLater 交还对象，而不是等 GC 撞上运行中的线程。

        P1-10：Worker/QThread 每轮都换新的，不 deleteLater 会一轮泄漏一组。
        """
        wk, th = self.worker, self.thread
        if wk is not None:
            wk.deleteLater()
        if th is not None:
            th.deleteLater()
        self.thread = None
        self.worker = None

    # ------------------------------------------------------------ 工具
    def log(self, msg: str):
        self.log_view.appendPlainText(msg)
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _msg(self, text: str):
        QMessageBox.information(self, "galgame-tl", text)


def _qt_argv(argv: list[str]) -> list[str]:
    """P2-13：只把 Qt 认识的那几个开关交给 QApplication。

    QApplication(sys.argv) 遇到不认识的 `--xxx` 会打印 `Unknown option`
    然后直接退出 —— 桌面文件 / 脚本多带一个参数就静默起不来。
    """
    out = [argv[0] if argv else "app.py"]
    i = 1
    takes_value = ("-platform", "-platformpluginpath", "-style", "-stylesheet")
    while i < len(argv):
        a = argv[i]
        if a in takes_value and i + 1 < len(argv):
            out += [a, argv[i + 1]]
            i += 2
            continue
        if a.startswith(("-platform=", "-style=", "-stylesheet=")) or a in (
                "-reverse", "-widgetcount", "-nograb", "-dograb",
                "-sync", "-debug"):
            out.append(a)
        i += 1
    return out


def main():
    app = QApplication(_qt_argv(sys.argv))
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(ORG)
    # Fusion 是唯一在所有平台上都尊重 QSS 的内置样式；
    # 用系统原生样式（Windows / macOS）会让自绘控件半途而废。
    app.setStyle("Fusion")
    _init_palette(app)
    # P2-3：用 get_qss() 而不是模块级 QSS 常量 —— 后者在 import 时就把
    # 图标绝对路径焊死了，缓存目录被清理后 QSS 会一直指向不存在的文件。
    app.setStyleSheet(ui_theme.get_qss())
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
