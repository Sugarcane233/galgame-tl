"""把 detect → prepare → extract → translate → apply → finalize 串成一条流水线。

GUI 和 CLI 共用这一份，避免两边逻辑漂移。

关键设计
--------
* **每一步都可中断**：长任务（反编译、跑几千条翻译）都通过 `should_stop` 回调
  检查，用户点「取消」能立刻停，且已翻好的部分留在缓存里，下次接着来。
* **每步都可单跑**：`Pipeline.run(steps=["extract"])` 这样用，调试/分步执行
  不必全量重跑。
* **进度是一条流**：所有对外输出走 `emit(kind, payload)`，GUI 挂到日志区和进度条，
  CLI 挂到 stdout。
"""
from __future__ import annotations

import json
import os
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .detect import Detection, detect
from .engines import get_adapter
from .llm import Backend, Translator

STEPS = ["detect", "prepare", "extract", "glossary", "translate", "apply", "finalize"]

#: 语种代号 → 中文名（结论里用）
LANG_LABEL = {
    "zh": "中文", "ja": "日文", "en": "英文", "es": "西班牙文",
    "ko": "韩文", "ru": "俄文", "th": "泰文",
}



@dataclass
class PipelineOptions:
    target: str = ""
    backend: Optional[Backend] = None
    glossary: dict[str, str] = field(default_factory=dict)
    batch_size: int = 20
    context_lines: int = 2
    max_escalate: int = 3
    # 并发请求数。串行翻 19000 句要十几小时，实测 4 路不会触发限速。
    concurrency: int = 4
    out_dir: str = ""
    # 只翻译、不改文件（预览模式）
    dry_run: bool = False
    # 自动生成术语表（用模型从台词里找专有名词，配合下面的 auto_glossary_save）
    auto_glossary: bool = False
    # 生成后写到哪。空 = 只用在本次翻译，不落盘
    auto_glossary_save: str = ""
    # 自动生成的候选门槛：出现几次才算候选
    glossary_min_freq: int = 3
    # Windows 版游戏：让它在 Linux 上能跑。
    # 走兼容层（Proton 优先，其次 Wine）——Uniess 原来那条「换 Ren'Py Linux
    # 引擎」只对 Ren'Py 有效，而且要求本机正好有可借的 py3-linux-*，实测
    # 多数机器没有；RPG Maker（nw.js）和 Unity 更是完全没有这条路。
    port_to_linux: bool = False
    # 显式指定兼容层："proton" / "wine" / 某个可执行文件路径（留空 = 自动挑）
    engine_src: str = ""
    # 主模型翻不出来的句子交给 NVIDIA Nemotron 兜底。
    # DeepSeek 那边对露骨性描写是内容过滤直拒 + 流中途掐断，实测 3% 过不去；
    # nemotron-3-ultra 同一批 20/20 全过。key 从 ~/.dsh/.credentials.yaml 的
    # refs.NVIDIA_API_KEY 读，没有就自动关掉。
    nv_fallback: bool = True
    # 留空 = nemotron-3-ultra-550b（质量最好）；备选 super-vl-120b / lightning-30b
    nv_model: str = ""
    # 第三道兜底：前两道（大模型）都拒的句子交给谷歌翻译。
    # 机器翻译不内容过滤，剩下的露骨句它能翻；质量差一档，但比留英文强。
    # 需要代理（gfallback 自己探环境变量与本机 7890）。
    gf_fallback: bool = True
    # 收尾时把译文里混入的繁体统一成简体（zhconv 的 zh-cn 档，连词汇一起转）。
    # 模型偶尔会滑到繁体，实测 TLS 8483 条译文有 1047 条混了繁体字。
    simplify: bool = True
    # 汉化完成后给游戏建一个带原图标的启动快捷方式（.desktop）。
    # 图标一律用游戏自带的（Ren'Py 的 window_icon.png / MZ 的 icon/icon.png），
    # 找不到才退回按名字生成的字母图标。
    make_shortcut: bool = True
    # 往桌面目录也放一份。**默认关**：桌面副本与应用列表那份互不联动，
    # 删了一边另一边成孤儿；要桌面图标从应用抽屉拖更干净。
    shortcut_on_desktop: bool = False
    # 快捷方式的显示名；留空 = 自动取（package.json 的 window.title 或目录名）
    shortcut_title: str = ""

    # ---- Unity 专用 ----
    # 回填方式。False = 直接改资源文件（默认，翻完即用，但受对象长度限制）；
    # True = 运行时替换（装 BepInEx + XUnity.AutoTranslator，资源一个字节都不动）。
    #
    # 什么时候必须开 True：Unity 的 MonoBehaviour 没有 TypeTree，对象长度由
    # Assembly-CSharp.dll 的类布局固定。译文变长会让 Unity 报
    # `A scripted object has a different serialization layout when loading.`
    # 并丢弃该对象 → 场景加载不出来 → 闪过 logo 后黑屏。硬凑等长又要截断译文
    # （实测 950/2325 条放不下，最长超 155 字节）。
    unity_runtime: bool = False
    # 运行时模式下的目标语言（XUnity 的 Language 值，简体中文是 zh-CN）
    unity_lang: str = "zh-CN"
    # 运行时模式下的原文语言（XUnity 的 FromLanguage，供在线翻译器参考；
    # 纯离线词表用不上，但必须填对，否则 XUnity 会跳过某些文本）
    unity_from_lang: str = "en"
    # 装完 BepInEx 后启动游戏一次做自检（约 45 秒）
    unity_verify: bool = False

    # ---- 语种整理 ----
    # 多语言游戏会把同一份剧本按语种各存一份资源（Unity 的 resources.assets
    # 里就是 N 个同名 TextAsset）。不整理的话：官方中文被当原文重翻、
    # 同一句翻 3~5 遍。实测 Lifeguard Holic 73476 条里只有 1/5 需要翻。
    #
    # 策略（按使用者口径）：自带中文（简繁都算）→ 告知并跳过；否则优先
    # 只翻英文，没英文退日文，其他语言不管。
    lang_arrange: bool = True
    # 源语言：auto（自带中文跳过 / en → ja）/ en / ja / zh（强制按中文原文重翻）
    lang_source: str = "auto"
    # 自带中文也强行重翻（对官中不满意时才开）
    lang_force: bool = False
    # 完全不做语种整理，所有条目都当原文翻（排障用）
    lang_keep_all: bool = False


@dataclass
class PipelineResult:
    ok: bool = False
    engine: str = ""
    variant: str = ""
    root: str = ""
    extracted: int = 0
    unique: int = 0
    translated: int = 0
    applied: int = 0
    deferred: int = 0
    refused: int = 0
    elapsed: float = 0.0
    error: str = ""
    # 用户主动中止（区别于异常失败）：界面据此显示「已停止」而不是「出错」
    stopped: bool = False
    warnings: list[str] = field(default_factory=list)
    json_path: str = ""
    # NVIDIA 兜底接手的句子数（主模型翻不了的那些）
    nv_used: int = 0
    # 谷歌翻译兜底接手的句子数（前两道都拒的那些）
    gf_used: int = 0
    # 繁转简清洗了几条
    simplified: int = 0
    # 语种整理：判定出的源语言 / 游戏是否自带中文 / 丢弃的其他语言副本数
    lang_source: str = ""
    has_chinese: bool = False
    lang_dropped: int = 0
    # 非空 = 这一趟不该继续（自带中文，无需汉化）
    skip_reason: str = ""
    # 术语表统计（自动生成时才有意义）
    glossary_terms: int = 0
    glossary_added: int = 0
    # Windows → Linux 移植结果（一句话）
    ported: str = ""
    # 快捷方式
    shortcut_path: str = ""
    shortcut_icon: str = ""        # original / generated
    shortcut_launch: str = ""
    # Unity 运行时模式：词表条数、要不要用 run_bepinex.sh 启动
    runtime_entries: int = 0
    runtime_lines: int = 0
    runtime_launcher: str = ""
    runtime_notes: list[str] = field(default_factory=list)
    runtime_verified: str = ""     # "" / "ok" / 具体问题

    def summary(self) -> str:
        # 自带中文这种情况不是失败，得排在 ok 判断之前 ——
        # 否则「无需汉化」会被打成「失败：」（error 是空的，读起来更莫名其妙）。
        if self.skip_reason:
            return self.skip_reason
        if not self.ok:
            return f"失败：{self.error}"
        lines = [
            f"引擎 {self.engine}" + (f" ({self.variant})" if self.variant else ""),
            f"提取 {self.extracted} 条（唯一 {self.unique}）",
            f"译出 {self.translated} 条，写入 {self.applied} 条",
        ]
        if self.deferred:
            lines.append(f"未成功 {self.deferred} 条（已保留原文，不是脏数据）")
        if self.refused:
            lines.append(f"触发拒绝重试 {self.refused} 次")
        if self.nv_used:
            lines.append(f"NVIDIA Nemotron 兜底 {self.nv_used} 句")
        if self.gf_used:
            lines.append(f"谷歌翻译兜底 {self.gf_used} 句")
        if self.simplified:
            lines.append(f"繁转简清洗 {self.simplified} 条")
        if self.has_chinese and not self.skip_reason:
            lines.append("游戏自带中文（已按设置强行重翻）")
        if self.lang_dropped:
            # lang_source 有值说明各剧本语种统一；空说明逐剧本挑（看 note）
            tail = (f"（只翻{LANG_LABEL.get(self.lang_source, self.lang_source)}版）"
                    if self.lang_source else "（各剧本独立挑源语言）")
            lines.append(f"跳过 {self.lang_dropped} 条其他语言副本" + tail)
        if self.glossary_terms:
            lines.append(f"术语表 {self.glossary_terms} 条"
                         + (f"（新增 {self.glossary_added}）" if self.glossary_added else ""))
        if self.shortcut_path:
            src = "游戏原图标" if self.shortcut_icon == "original" else "生成的字母图标"
            lines.append(f"启动快捷方式已创建（{src}）")
        if self.runtime_entries:
            lines.append(f"运行时汉化已就绪（词表 {self.runtime_entries} 条"
                         + (f" / 单行 {self.runtime_lines} 条" if self.runtime_lines else "")
                         + "，资源文件未改动）")
            if self.runtime_launcher:
                lines.append(f"请用这个启动游戏：{self.runtime_launcher}")
            if self.runtime_verified == "ok":
                lines.append("自检通过：零 serialization 警告、零 corrupted、文本已替换")
            elif self.runtime_verified:
                lines.append(f"自检有问题：{self.runtime_verified}")
        for n in self.runtime_notes:
            lines.append(f"· {n}")
        lines.append(f"耗时 {self.elapsed:.1f}s")
        return " / ".join(lines[:2]) + "\n" + "\n".join(lines[2:])


class Pipeline:
    def __init__(self, opts: PipelineOptions,
                 emit: Optional[Callable[[str, object], None]] = None,
                 should_stop: Optional[Callable[[], bool]] = None):
        self.opts = opts
        self._emit = emit or (lambda kind, payload: None)
        self._should_stop = should_stop or (lambda: False)
        self.det: Optional[Detection] = None
        self.items: list[dict] = []
        self.cache_path = ""
        self.result = PipelineResult()
        self.port_result = None

    # ------------------------------------------------------------ 事件
    def log(self, msg: str):
        self._emit("log", msg)

    def stage(self, name: str, pct: Optional[float] = None):
        self._emit("stage", {"name": name, "pct": pct})

    def progress(self, done: int, total: int):
        self._emit("progress", {"done": done, "total": total})

    def stopped(self) -> bool:
        return self._should_stop()

    def _halt_if_stopped(self, where: str) -> bool:
        """在每个阶段边界检查一次「用户点了停止」。

        为什么必须在边界查（审计 P0-02）
        ------------------------------
        旧代码只在 `_step_translate` 内部把 `should_stop` 传下去，
        `Pipeline.run()` 自己完全不看这个标记。后果：用户点停止 →
        翻译阶段提前返回（留下大量没有 `dst` 的条目）→ **`apply` 和
        `finalize` 照常执行** → 半成品译文写进游戏、快捷方式照建，
        最后 `r.ok = True`，界面上显示「完成」。用户以为跑完了，
        实际游戏里一半是中文一半是原文，而且 `_bak_data` 已经被这份
        半成品覆盖过一轮。

        所以每跨一个阶段都问一次：停了就记 `error` 并中止，
        `r.ok` 保持 False（下面 `run()` 只有在完整走完才置 True）。
        """
        if not self.stopped():
            return False
        self.result.error = f"用户中止（停在 {where} 之前），未回填"
        self.result.stopped = True
        self.log(f"[中止] 已停止，跳过 {where} 及其后的步骤（不会写回游戏）")
        return True

    # ------------------------------------------------------------ 主流程
    def run(self, steps: Optional[list[str]] = None) -> PipelineResult:
        steps = steps or STEPS
        t0 = time.time()
        r = self.result
        # 审计 P2-12：用「已完成的步骤」而不是「steps 里写了什么」做前置判断。
        done: set[str] = set()
        try:
            if "detect" in steps:
                self._step_detect()
                done.add("detect")

            if not self.det or not self.det.ok:
                r.error = "无法识别游戏引擎"
                r.elapsed = time.time() - t0
                return r

            root = self.det.root
            r.engine, r.variant, r.root = self.det.engine, self.det.variant, str(root)
            r.warnings.extend(self.det.warnings)

            adapter = get_adapter(self.det.engine, self.det.variant)
            if adapter is None:
                r.error = f"{self.det.engine} 还没有适配器"
                r.elapsed = time.time() - t0
                return r

            if self._halt_if_stopped("准备"):
                return r
            if "prepare" in steps:
                self.stage("prepare", 0.05)
                self.log(f"[准备] {self.det.summary()} @ {root}")
                adapter.prepare(root, self.log)
                done.add("prepare")
                # Windows 包：生成兼容层启动脚本（Proton / Wine）。
                # 这一步对所有引擎都成立 —— 不再只对 Ren'Py 换 Linux 引擎。
                if self.opts.port_to_linux:
                    self._step_compat()
                # Ren'Py 特有的"能开但卡"问题：补 libGLU、选 X11。
                # 这里做一次顺手修，用户点开游戏就不用自己折腾。
                if self.det.engine == "renpy":
                    try:
                        from . import renv
                        if not renv.is_windows_build(root):
                            for line in renv.diagnose(root):
                                self.log(f"[运行环境] {line}")
                            renv_env = renv.prepare(root)
                            for line in renv_env.notes:
                                self.log(f"[运行环境] {line}")
                    except Exception as e:
                        # 审计 P2-7：renv 只影响「能不能顺畅启动」，失败不阻断
                        # 汉化，但要让用户看见 —— 写进 warnings 而不是只打日志。
                        msg = f"运行环境检查失败（不影响汉化）: {e}"
                        self.log("[运行环境] " + msg)
                        r.warnings.append(msg)

            if self._halt_if_stopped("提取"):
                return r
            if "extract" in steps:
                self.stage("extract", 0.15)
                self.log("[提取] 扫描文本…")
                self.items = adapter.extract(root, self.log)
                if not self.items:
                    r.error = "没有提取到任何文本"
                    r.elapsed = time.time() - t0
                    return r
                # 幂等由适配器保证：RPG Maker 从 _bak_data 原始快照读，
                # Ren'Py 每次整目录重建 tl/chinese。这里不需要逐行猜语言
                # （「残念」「当然」这类纯汉字日文词字形上和中文无法区分）。
                # 语种整理：把游戏自带的其他语言副本剔掉，只留一套源语言；
                # 自带官方中文就整个跳过，别拿机翻去糟蹋好东西。
                # 放在 extract 之后、glossary 之前 —— 术语统计和翻译都只看
                # 筛过的条目，否则同一句被数好几遍、频次全错。
                if self.opts.lang_arrange and not self.opts.lang_keep_all:
                    try:
                        self._step_langpick(r)
                    except Exception as e:
                        # 语种判定只是优化，判不出来也得能继续翻
                        msg = f"语种整理失败（不影响翻译，按原样处理）: {e}"
                        self.log("[语种] " + msg)
                        r.warnings.append(msg)
                else:
                    self.log("[语种] 已按设置跳过语种整理")

                if r.skip_reason:
                    # 自带中文：把话说明白然后整体停下，不进术语/翻译
                    self.log("[语种] " + r.skip_reason)
                    r.ok = True
                    r.elapsed = time.time() - t0
                    return r

                # 统计必须放在语种整理**之后** —— 否则 r.extracted 是整理前的
                # 条数，跟 self.items 对不上（GUI 显示「提取 73476」实际只翻 36828）。
                # 但 lang_arrange=False 时也要有值，所以统一在这里算一次。
                r.extracted = len(self.items)
                r.unique = len({i["src"] for i in self.items})
                self._dump_json()
                done.add("extract")

            if self._halt_if_stopped("术语表"):
                return r
            if "glossary" in steps and self.opts.auto_glossary:
                # 审计 P2-12：旧实现在 backend 缺失 / items 为空时静默什么都不做，
                # r.ok 仍然 True，用户看到 glossary_terms=0 以为「没有专有名词」。
                # 这里把跳过的原因显式说出来。
                if not self.opts.backend:
                    self.log("[术语] 跳过：没有配置翻译模型（自动术语表要用模型筛词）")
                elif not self.items:
                    self.log("[术语] 跳过：当前步骤集里没有提取到台词"
                             "（glossary 需要 extract 的产物，请一并跑 extract）")
                else:
                    self.stage("glossary", 0.2)
                    self._step_glossary()
                done.add("glossary")

            if self._halt_if_stopped("翻译"):
                return r
            if "translate" in steps:
                if not self.opts.backend:
                    r.error = "没有配置翻译模型"
                    r.elapsed = time.time() - t0
                    return r
                self.stage("translate", 0.25)
                self._step_translate()
                done.add("translate")

            # 翻译阶段结束时用户可能刚点停止：这时候绝不能 apply ——
            # 半成品写进游戏比不写更糟（原文被覆盖、快照被叠加）。
            if self._halt_if_stopped("回填"):
                return r
            if "apply" in steps:
                self.stage("apply", 0.9)
                if self.opts.dry_run:
                    self.log("[回填] 预览模式，跳过写入")
                elif self.opts.unity_runtime and self.det.engine == "unity":
                    # 运行时模式：一个字节都不写进资源文件，改由 XUnity 在游戏
                    # 进程里替换文本。直接改会因对象长度变化让游戏黑屏。
                    self.log("[回填] 运行时模式：跳过资源写入，稍后用词表替换")
                else:
                    self.log("[回填] 写入游戏…")
                    r.applied = adapter.apply(root, self.items, self.log)
                    self._dump_json()
                done.add("apply")

            # 审计 P2-11：ported 已在 `_step_compat` 里按 launcher.exists()
            # 设好（这样提前 return 的路径也不会丢）。这里只做一次兜底同步。
            if self.port_result is not None and not r.ported:
                lp = getattr(self.port_result, "launcher", None)
                if lp is not None and Path(lp).is_file():
                    r.ported = self.port_result.summary()

            if self._halt_if_stopped("收尾"):
                return r
            if "finalize" in steps:
                self.stage("finalize", 0.97)
                adapter.finalize(root, self.log)
                done.add("finalize")

            # 审计 P2-12：运行时词表的前置条件是「已经有译文」，不是
            # 「steps 里有 finalize」。旧条件在 `steps=["extract","translate"]`
            # 这种调试用法下会跳过运行时安装，而资源回填又已被 unity_runtime
            # 开关关掉 —— 游戏一个字节没改却报成功。
            _have_dst = any((it.get("dst") or "").strip() for it in self.items)
            if (self.opts.unity_runtime and self.det.engine == "unity"
                    and ("translate" in done or _have_dst)
                    and not self.opts.dry_run):
                self.stage("runtime", 0.98)
                self._step_unity_runtime()
                done.add("runtime")

            # 快捷方式的前置是「游戏文件已就位」（apply 或 finalize 跑过），
            # 而不是字面上的 "finalize" in steps。
            if ({"apply", "finalize"} & done) and self.opts.make_shortcut \
                    and not self.opts.dry_run:
                self.stage("shortcut", 0.99)
                self._step_shortcut()
                done.add("shortcut")

            # 最后再查一次：走到这里才算真的完整跑完。
            if self.stopped():
                r.error = "用户中止（收尾阶段），结果可能不完整"
                r.stopped = True
            else:
                # 部分失败不能直接算成功（审计 A5 P1-7）。
                #
                # 旧实现只要没抛异常就 `r.ok = True`。而翻译阶段是「翻不出的
                # 保留原文」—— 全模型被拒、NVIDIA 长期 503、谷歌也不通的时候
                # 一条都没翻成功，仍然 `ok=True`，界面显示「完成」。用户看到
                # 一句没变还以为工具坏了。
                # 这里按「失败占比」判：一条没成功且确实有待翻的，判失败；
                # 少量失败只报警告（保留原文是设计行为）。
                n_items = len(self.items)
                n_done = sum(1 for it in self.items if (it.get("dst") or "").strip())
                r.ok = True
                if n_items and "translate" in steps and n_done == 0:
                    r.ok = False
                    r.error = (f"一条都没翻译成功（{self.result.refused} 条被拒、"
                               f"{self.result.nv_used} 条走 NVIDIA 也没成功）；"
                               f"游戏数据未改动")
                elif self.result.refused and n_items and self.result.refused > n_items * 0.5:
                    r.error = (f"超过一半句子没能翻译（{self.result.refused}/{n_items}），"
                               f"这些位置会显示原文")
        except Exception as e:
            # 审计 P2-7：保留异常类型 + 完整栈（旧实现 limit=3 会把真正的
            # 调用点截掉），并且把栈同时塞进 log 供 GUI 展开。
            r.error = f"{type(e).__name__}: {e}"
            r.warnings.append(f"{type(e).__name__}: {e}")
            self.log("[错误] " + r.error)
            self.log(traceback.format_exc())
        finally:
            r.elapsed = time.time() - t0
            self.stage("done", 1.0)
        return r

    # ------------------------------------------------------------ 各步
    def _step_detect(self):
        self.stage("detect", 0.01)
        self.log(f"[识别] {self.opts.target}")
        self.det = detect(self.opts.target)
        if self.det.ok:
            self.log(f"  → {self.det.summary()}，根目录 {self.det.root}")
            for e in self.det.evidence:
                self.log(f"    · {e}")
            for w in self.det.warnings:
                self.log(f"    ! {w}")
        else:
            self.log("  → 没能识别。已知线索：")
            for e in self.det.evidence:
                self.log(f"    · {e}")

    def _step_langpick(self, r: PipelineResult) -> None:
        """剔掉游戏自带的其他语言副本，只留一套源语言。

        判不出来（单语种游戏 / 结构对不上）就原样放行，绝不因为这一步失败
        而中断汉化。自带官方中文时把 `skip_reason` 填上，`run()` 据此整体停下。
        """
        from . import langpick

        self.log("[语种] 分析文本里的语言版本…")
        lp, kept = langpick.plan(
            self.items,
            source=self.opts.lang_source or "auto",
            force=self.opts.lang_force,
        )
        r.lang_source = lp.source
        r.has_chinese = lp.has_chinese
        r.lang_dropped = lp.dropped

        # 语种分布（让用户看见判定依据，而不是只信一个结论）
        for line in langpick.summarize(lp).split("；"):
            self.log("  " + line)

        if lp.should_skip:
            r.skip_reason = lp.note
            self.items = []
            r.extracted = 0
            r.unique = 0
            return

        if lp.dropped:
            self.log(f"[语种] {lp.note}")
            self.log(f"[语种] 丢弃 {lp.dropped} 条其他语言副本，"
                     f"待翻 {len(kept)} 条（原 {len(self.items)} 条，"
                     f"省下 {lp.dropped / max(1, len(self.items)):.0%}）")
        else:
            self.log(f"[语种] {lp.note}")
        self.items = kept
        r.extracted = len(kept)

    def _step_glossary(self):
        """从已提取的台词里生成术语表，写回 self.opts.glossary。

        放在 translate 之前、extract 之后——此时 items 已在手，不用重新扫盘。
        生成失败不阻断流程：术语表只是让译名更统一，没有它照样能翻。
        """
        from . import glossary as gl

        self.log("[术语] 从台词里筛专有名词…")
        try:
            merged = gl.build(
                self.opts.backend, self.items,
                root=self.det.root if self.det else None,
                engine=self.det.engine if self.det else "",
                existing=self.opts.glossary,
                log=self.log,
                min_freq=self.opts.glossary_min_freq,
            )
        except Exception as e:
            self.log(f"[术语] 生成失败（不影响翻译）: {e}")
            return

        added = len(merged) - len(self.opts.glossary)
        self.opts.glossary = merged
        self.result.glossary_terms = len(merged)
        self.result.glossary_added = added
        self.log(f"[术语] 共 {len(merged)} 条（本次新增 {added} 条）")

        if added and self.opts.auto_glossary_save:
            try:
                gl.save(self.opts.auto_glossary_save, merged)
                self.log(f"[术语] 已写入 {self.opts.auto_glossary_save}")
            except Exception as e:
                # 审计 P2-7：写失败必须让用户知道「没落盘」，不能只在日志里
                # 留一行看着像成功。加进 warnings，summary 之后能带出来。
                msg = f"术语表未落盘（{self.opts.auto_glossary_save}）: {e}"
                self.log("[术语] " + msg)
                self.result.warnings.append(msg)
        elif added:
            self.log("[术语] 只在本次生效，没落盘（可在界面上点「保存术语表」）")

    def engine_root(self) -> Path:
        """引擎真正所在的那一层。

        为什么不能用 det.root
        ---------------------
        det.root 是「用户拖进来的那层」。发行包常常多套一层：

            Nano-control Plus v23 hotfixes/        ← 用户可能拖这层
                Nano-control Plus v23/             ← 引擎真正在这一层
                    data/  js/  Game.exe

        拖外层和拖内层都能识别成功，但 det.root 差一级 ——
        缓存文件名（`<root.name>.cache.json`）和 `_galgame_tl/` 的位置
        都跟着变，于是同一份游戏在主人眼里「又从 0 条开始翻了」，
        白烧几万条的额度（实测 43537 条重跑）。

        引擎根是确定的，按引擎类型有各自唯一的锚点（审计 P0-13）：
          - RPG Maker: `data/`（或 `www/data/`）的上一级 —— `det.data_dir`；
          - Ren'Py:    `game/` 的上一级；
          - Unity:     `*_Data/` 的上一级。

        旧实现只处理了第一种，Ren'Py / Unity 直接 `return det.root`，
        于是「拖外层 vs 拖内层」照样漂移 —— 而这两种引擎恰恰是最容易
        套外层目录的（解压出来的发行包常是 `<游戏名>/<游戏名>/`）。

        审计 P2-14：探测阶段已经把这三种情况都算进了 `det.engine_root`，
        这里直接取，不再用 `data_dir.parent` 反推（反推对 MV 的
        `www/data` 会得到 `www`，层级与 MZ 的 `data` 不一致 —— P2-13）。
        """
        d = self.det
        if d is None:
            return Path(self.opts.target)
        er = getattr(d, "engine_root", None)
        if er:
            return Path(er)
        # 兼容旧调用（手动构造的 Detection）：退回原逻辑
        dd = getattr(d, "data_dir", None)
        if dd:
            return Path(dd).parent

        base = Path(d.root)
        engine = (d.engine or "").lower()
        # 只往下看一层：发行包最多多套一层，看得太深会误把资源子目录
        # （比如 Ren'Py 的 game/gui/、Unity 的 StreamingAssets/）当成根。
        candidates = [base] + [c for c in base.iterdir() if c.is_dir()] if base.is_dir() else [base]

        def _has_marker(c: Path) -> bool:
            try:
                if engine == "renpy":
                    return (c / "game").is_dir() and (
                        (c / "game" / "script.rpy").exists()
                        or (c / "game" / "tl").is_dir()
                        or (c / "renpy").is_dir()
                        or any((c / "game").glob("*.rpy")))
                if engine == "unity":
                    return any(p.is_dir() and p.name.endswith("_Data") for p in c.iterdir())
            except OSError:
                return False
            return False

        for c in candidates:
            if _has_marker(c):
                return c
        return base

    def _cache_stem(self) -> str:
        """缓存 / text.json 的文件名主干。

        审计 P2-13 残留：直接用 `engine_root().name` 时，MV 游戏会得到
        通用名 `www`（MZ 得到游戏名），两个从同一父目录解包出来的 MV
        游戏就共用 `www.cache.json` —— 译文串味。凡是引擎根名属于
        「结构层名」的，补上父目录名。
        """
        er = self.engine_root()
        generic = {"www", "game", "data", "lib", "tl"}
        if er.name.lower() in generic and er.parent.name:
            return f"{er.parent.name}__{er.name}"
        return er.name

    def _out_dir(self) -> Path:
        """输出目录。显式指定优先，否则用游戏目录旁边的 _galgame_tl/。

        注意"旁边"要看情况：从 .exe 自解压出来的游戏本来就住在
        `~/下载/_galgame_tl/<包名>/`，再拼一层就成了
        `_galgame_tl/_galgame_tl/`（GUI 上真出现过）。父目录已经叫
        `_galgame_tl` 时直接用父目录。
        """
        if self.opts.out_dir:
            return Path(self.opts.out_dir)
        parent = self.engine_root().parent
        if parent.name == "_galgame_tl":
            return parent
        return parent / "_galgame_tl"

    def _step_translate(self):
        out_dir = self._out_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        # 缓存名也用引擎根：拖外层 / 拖内层必须落到同一个文件
        self.cache_path = str(out_dir / f"{self._cache_stem()}.cache.json")

        tr = Translator(
            backend=self.opts.backend,
            glossary=self.opts.glossary,
            cache_path=self.cache_path,
            batch_size=self.opts.batch_size,
            context_lines=self.opts.context_lines,
            max_escalate=self.opts.max_escalate,
            log=self.log,
            concurrency=self.opts.concurrency,
            nv_fallback=self.opts.nv_fallback,
            nv_model=self.opts.nv_model,
            gf_fallback=self.opts.gf_fallback,
        )
        if tr.nv_fallback:
            self.log(f"[翻译] NVIDIA 兜底已启用（{tr.nv_model or 'nemotron-3-ultra'}）"
                     f"：主模型过不去的露骨内容交给它")
        if tr.gf_fallback:
            self.log("[翻译] 谷歌翻译兜底已启用（第三道）：大模型全拒的句子交给它，"
                     "人名与控制码仍走占位符")
        # 历史缓存里可能留着旧版 protect/restore 的脏数据（占位符闭合符被模型
        # 抄成形近字、控制码被吃掉）。不清的话这些句子命中缓存，脏译文会被
        # 原样写回游戏。清洗器只删不猜，修不好的条目下次当未翻译重翻。
        if tr.cache:
            from . import cachefix
            cleaned, cstats = cachefix.clean(tr.cache, self.opts.glossary)
            # 审计 P2-10：`repaired` 与「表长差」是两个口径（修复的条目可能
            # 仍保留在表里），直接相减会出负数。优先用 clean 自己返回的
            # removed / needs_retry；没有就钳到 0。
            removed = cstats.get("removed")
            if removed is None:
                removed = max(0, len(tr.cache) - len(cleaned))
            needs_retry = cstats.get("needs_retry")
            if needs_retry is None:
                needs_retry = max(0, removed - int(cstats.get("repaired", 0)))
            if removed or cstats.get("repaired"):
                self.log(f"[缓存] 清洗出 {cstats.get('repaired', 0)} 条可修复、"
                         f"{max(0, int(needs_retry))} 条需重翻，已更新缓存")
                tr.cache = cleaned
                tr._save_cache()
        self.log(f"[翻译] 模型 {self.opts.backend.model} @ {self.opts.backend.base_url}"
                 f"（{self.opts.concurrency} 路并发）")
        if self.opts.glossary:
            self.log(f"[翻译] 术语表 {len(self.opts.glossary)} 条")

        def on_progress(done, total):
            self.progress(done, total)
            self._emit("stage", {"name": "translate",
                                 "pct": 0.25 + 0.6 * (done / max(1, total))})

        res = tr.translate_items(self.items, progress=on_progress,
                                 stop_flag=_StopFlag(self._should_stop))
        self.result.translated = res["stats"]["translated"]
        self.result.deferred = res["stats"]["deferred"]
        self.result.refused = res["stats"]["refused"]
        self.result.nv_used = res["stats"].get("nv_used", 0)
        self.result.gf_used = res["stats"].get("gf_used", 0)
        # 简体化清洗：模型偶尔滑到繁体（实测 TLS 有 12% 的句子混了繁体字），
        # 这里统一转成大陆简体，连词汇一起（软体→软件、网路→网络）。
        # 放在写回 items 之前，缓存、text.json、游戏数据三处保持一致。
        if self.opts.simplify and tr.cache:
            from . import simplify as sp
            ok_s, why = sp.available()
            if ok_s:
                tr.cache, n_fix = sp.clean_mapping(tr.cache, self.log)
                self.result.simplified = n_fix
                if n_fix:
                    tr._save_cache()      # 清洗后的缓存要重落盘，否则下次又读到繁体
            else:
                self.log(f"[清洗] 跳过：{why}")

        # 把译文写回 items
        for it in self.items:
            d = tr.cache.get(it["src"])
            if d:
                it["dst"] = d
        if res["failed"]:
            preview = "、".join(s[:24] for s in res["failed"][:4])
            self.log(f"[翻译] {len(res['failed'])} 条未成功（保留原文）: {preview}…")
            self._emit("deferred", res["failed"])

    def _step_compat(self):
        """生成走兼容层（Proton / Wine）的启动脚本。

        为什么不再「换 Linux 引擎」
        --------------------------
        原来那条路（core/winport.py）只对 Ren'Py 有意义，而且要求本机正好
        有可借的 `lib/py3-linux-*`。实测：Ren'Py 7.x 的目录叫 `lib/linux-x86_64/`
        （名字都对不上），发行包里也常常只带 Windows 引擎；RPG Maker MV/MZ 是
        nw.js，Unity 是 UnityPlayer.dll —— 这两个引擎根本没有「换个引擎目录
        就能跑」这回事。结果就是用户勾了开关，快捷方式指向一个跑不起来的
        东西。

        兼容层没有这些问题：Proton / Wine 直接跑 .exe，本机任何 Windows 包
        都成立。代价是多一层转译（帧率略低于原生），但至少能跑。
        """
        try:
            from . import winlaunch
            root = Path(self.det.root) if self.det else Path(self.opts.target)
            self.log("[兼容层] " + "；".join(winlaunch.describe()))
            exe = winlaunch.pick_exe(root, self.det)
            if exe is None:
                self.log("[兼容层] 没找到游戏本体的 .exe，跳过")
                return
            compat = winlaunch.find_compat(self.opts.engine_src)
            if compat is None:
                self.log("[兼容层] 本机没有 Proton / Wine，跳过。"
                         "装一个：sudo apt install wine")
                return
            sh = winlaunch.write_launcher(root, exe, compat,
                                          log=self.log)
            # 审计 P2-11：写完立刻确认文件真的在，并把结果写进 PipelineResult。
            # 放在这里而不是 run() 末尾 —— extract 空返回时 run() 会提前 return，
            # 旧代码于是在「脚本已落盘」的情况下报 ported=""。
            if sh is not None and Path(sh).is_file() and Path(sh).stat().st_size > 0:
                self.port_result = winlaunch.CompatResult(
                    ok=True, root=root, exe=exe, compat=compat, launcher=sh)
                self.result.ported = self.port_result.summary()
                self.log(f"[兼容层] 启动脚本 {sh.name} → {exe.name}（{compat.summary()}）")
            else:
                self.log("[兼容层] 启动脚本没有落盘，忽略这次结果")
        except Exception as e:
            # 审计 P2-7：write_launcher 可能已经写出了半截脚本（写完 chmod 前
            # 抛错、磁盘满）。把握手失败当「无产物」处理 —— 半截脚本的路径
            # 拿不到，这里只清掉本次可能留下的同名候选，避免下次被当成有效
            # 启动器。
            self.port_result = None
            self.log(f"[兼容层] 生成启动脚本失败（不影响汉化）: {e}")
            try:
                # write_launcher 的文件名固定是 run-with-<kind>.sh；写一半
                # （磁盘满/中断）会留下 0 字节文件，删掉它免得下次被当成有效启动器。
                for leftover in Path(root).glob("run-with-*.sh"):
                    if leftover.stat().st_size == 0:
                        leftover.unlink(missing_ok=True)
                        self.log(f"[兼容层] 已清掉半成品 {leftover.name}")
            except Exception as e2:
                self.log(f"[兼容层] 清理半成品也失败（可手动删）: {e2}")

    def _step_shortcut(self):
        """收尾时给游戏建启动快捷方式。

        放在 finalize 之后：此时文件已经回填完、字体补丁也写好了，
        快捷方式指向的启动器才是"已经改好的那个游戏"。
        失败只记日志，不影响汉化结果。
        """
        from . import shortcut as sc

        root = Path(self.det.root) if self.det else Path(self.opts.target)
        # 旧版本默认往桌面也写一份，升级后那些副本成了孤儿（删应用列表里
        # 那个它们不会跟着消失）。除非这次明确要桌面副本，否则先清掉。
        if not self.opts.shortcut_on_desktop:
            try:
                sc.remove_desktop_copies(root, self.opts.shortcut_title, self.log)
            except Exception as e:
                # 审计 P2-7：残留在桌面的旧副本不影响本次结果，吞掉但留痕。
                self.log(f"[快捷方式] 清理桌面副本失败（忽略）: {e}")

        try:
            res = sc.create(
                root,
                det=self.det,
                title=self.opts.shortcut_title,
                also_desktop=self.opts.shortcut_on_desktop,
                prefer_compat=self.opts.port_to_linux,
                log=self.log,
            )
        except Exception as e:
            # 审计 P2-7：快捷方式不是汉化产物本体，失败只告警。
            msg = f"快捷方式生成失败（不影响汉化）: {e}"
            self.log("[快捷方式] " + msg)
            self.result.warnings.append(msg)
            return
        if not res.ok:
            self.log(f"[快捷方式] {res.error}")
            return
        self.result.shortcut_path = res.desktop_path
        self.result.shortcut_icon = res.icon_source
        self.result.shortcut_launch = res.launch
        self.log(f"[快捷方式] {res.summary()}")

    def _step_unity_runtime(self):
        """Unity 运行时汉化：装 BepInEx + XUnity、改配置、写离线词表。

        为什么要有这一步
        ----------------
        Unity 的 MonoBehaviour 对象长度由 Assembly-CSharp.dll 里的类布局
        固定。直接改资源文件让字符串变长，Unity 启动时报
        `A scripted object has a different serialization layout when loading.`
        并丢弃对象 → 场景加载失败 → 黑屏。所以这里不动资源，改由 XUnity
        在进程内钩住 set_text 替换。

        词表来源是本次翻译的缓存（`self.cache_path`），所以必须跑完
        translate。缓存里是 `{原文: 译文}`，直接转成 XUnity 的
        `原文=译文` 格式。
        """
        from . import unity_runtime as urt

        root = Path(self.det.root) if self.det else Path(self.opts.target)
        cache: dict[str, str] = {}
        if self.cache_path and Path(self.cache_path).is_file():
            try:
                raw = json.loads(Path(self.cache_path).read_text(encoding="utf-8"))
                # 顶层必须是 dict（审计 A0-19）。旧实现直接当 dict 用，
                # 缓存被写坏成 `[]` 时 `cache.items()` 抛 AttributeError，
                # 整个 runtime 阶段炸掉、游戏装不上 BepInEx。
                if isinstance(raw, dict):
                    cache = {k: v for k, v in raw.items()
                             if isinstance(k, str) and isinstance(v, str) and v.strip()}
                else:
                    self.log(f"[运行时] 缓存顶层不是对象（{type(raw).__name__}），"
                             f"改用 items 里的译文")
            except Exception as e:
                # 缓存坏了还有 items 兜底（下面就是），说明「退回了哪条路」。
                self.log(f"[运行时] 读缓存失败，改用 items 里的译文: {e}")
        if not cache:
            # 缓存读不到就退回用 items 的 dst（同样的内容，只是没去重）
            # 键值都取 str —— 与缓存分支保持一致的类型口径（审计 A0-19）
            cache = {str(it["src"]): str(it["dst"]) for it in self.items
                     if it.get("src") and it.get("dst") and str(it["dst"]).strip()}
        if not cache:
            self.log("[运行时] 没有译文可写，跳过")
            return

        res = urt.apply_runtime(
            root, cache,
            lang=self.opts.unity_lang,
            from_lang=self.opts.unity_from_lang,
            log=self.log,
        )
        self.result.runtime_entries = res.entries
        self.result.runtime_lines = res.lines
        self.result.runtime_launcher = res.launcher or ""
        self.result.runtime_notes = list(res.notes)
        for n in res.notes:
            self.log(f"[运行时] {n}")
        if not res.ok:
            self.log("[运行时] 安装失败，退回不了资源回填（本次未写资源文件）")
            return
        self.log(f"[运行时] 完成：词表 {res.entries} 条 / 单行 {res.lines} 条")

        if self.opts.unity_verify:
            self.log("[运行时] 启动自检（约 45 秒）…")
            v = urt.verify(root, self.log)
            if v.get("ok"):
                self.result.runtime_verified = "ok"
            else:
                self.result.runtime_verified = (
                    v.get("error") or
                    f"layout 警告 {v.get('layout_warnings')} 条 / "
                    f"corrupted {v.get('corrupted')} 条"
                )
                self.log(f"[运行时] 自检发现问题：{self.result.runtime_verified}")

    def _dump_json(self):
        out_dir = self._out_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        # 名字也用引擎根，和缓存保持一致
        p = out_dir / f"{self._cache_stem()}.text.json"
        payload = {
            "meta": {
                "root": str(self.det.root),
                "engine": self.det.engine,
                "variant": self.det.variant,
                "count": len(self.items),
                "unique": len({i["src"] for i in self.items}),
            },
            "items": self.items,
        }
        # 原子写（审计 A5 P1-8）：这份 text.json 是用户唯一能拿出游戏之外
        # 复核/二次分发的产物，进程在写一半时被杀（点取消、断电）会留下
        # 截断的 json，下次既读不出来也不像坏掉了 —— 只是大小奇怪。
        # 写临时文件再 os.replace，外面看到的永远是完整版本。
        tmp = p.with_suffix(p.suffix + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
        self.result.json_path = str(p)
        self.log(f"[保存] {p}")


class _StopFlag:
    """给 Translator 用的 stop_flag 适配（它只要求有 is_set()）"""
    def __init__(self, fn):
        self._fn = fn

    def is_set(self):
        return self._fn()
