# -*- coding: utf-8 -*-
"""语种整理：只挑一套源语言来翻，别把游戏自带的其他语言当原文重翻。

要解决的具体问题
----------------
Unity（以及部分 RPG Maker / Ren'Py 多语言包）会把同一份剧本按语言各存一份
资源。`resources.assets` 里就是 N 个同名 TextAsset，只有 path_id 不同：

    pid280  El leve olor a cloro, el silbato de la competición...   (西语)
    pid312  淡淡的消毒水味，比赛的哨声，还有放眼望去满池子穿着紧身泳衣的女人...  (简体)
    pid339  淡淡的消毒水味，比賽的哨聲，還有放眼望去滿池子穿著緊身泳衣的女人......  (繁体)
    pid381  ほのかな塩素の匂い、競技用ホイッスルの音、そして...          (日文)

提取器不看语言，把 4 份全拆进待翻列表（实测 Lifeguard Holic：73476 条里
47099 条是 ta，来自 51 个 TextAsset 的 8 个语种版本）。后果有三：

1. **把官方中文当原文重翻**。机翻打不过官中，纯属把好东西弄坏。
2. **同一句被翻 3~5 遍**，时间、token、钱全乘上去了。实际只翻 1/5 就够。
3. 中文译文写回繁体那份资源时，游戏语言设成简体还是显示繁体。

处理策略（按使用者的口径）
--------------------------
* 游戏**自带中文**（简体或繁体）→ 直接告诉用户「不用翻了，游戏本身就有中文」，
  不进入翻译。想强制重翻给 `lang_force`。
* 游戏**没中文**但有多语种 → 优先只翻**英文**；没英文退**日文**；其他语言不管。
* 单语种游戏（RPG Maker 的 data/、Ren'Py 的 script）走不到这里 —— 没有对齐
  结构，`plan()` 会直接放行。

判语种只是「挑哪套版本」，不追求精确。真正的权威信号是**资源块级别的语言纯度**：
pid280 的 4959 条里 3186 条西语、pid312 的 4740 条里 3360 条中文 —— 整块判
比逐条判稳得多。所以先按 (file, ta_name, pid) 聚成块，块内取众数定 `block_lang`；
少数 block 语言混杂的才退回逐条判。
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

# ------------------------------------------------------------------ 字符集
# 假名（平假名 + 片假名 + 半角片假名）
KANA = re.compile(r"[\u3041-\u309f\u30a0-\u30ff\u31f0-\u31ff\uff66-\uff9f]")
# 汉字（含扩展 A）。中日共用，只能靠假名区分。
HAN = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
HANGUL = re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]")
CYRILLIC = re.compile(r"[\u0400-\u04ff]")
THAI = re.compile(r"[\u0e00-\u0e7f]")
LATIN = re.compile(r"[A-Za-z\u00c0-\u024f]")

# 西语特有的变音符（ñ á é í ó ú ü ¿ ¡）—— 出现就是强信号
_ES_ACCENT = re.compile(r"[\u00f1\u00c1\u00e9\u00ed\u00f3\u00fa\u00fc\u00bf\u00a1]"
                        r"|[\u00d1\u00c9\u00cd\u00d3\u00da\u00dc]")
# 西语高频虚词。用整词边界匹配，避免 `la` 命中 `lamp`。
_ES_WORDS = re.compile(
    r"\b(?:el|la|los|las|un|una|unos|unas|de|del|que|en|y|es|son|"
    r"est[aá]n?|estoy|por|para|con|sin|pero|como|m[aá]s|muy|"
    r"yo|t[uú]|[eé]l|ella|nosotros|ellos|mi|tu|su|me|te|se|lo|le|les|"
    r"no|s[ií]|ya|aqu[ií]|ahora|todo|todos|nada|algo|bien|mal|"
    r"hacer|tener|quiero|puedo|voy|vas|va|fue|era|hay)\b", re.I)
# 英语高频虚词
_EN_WORDS = re.compile(
    r"\b(?:the|an?|and|or|of|to|in|on|at|is|are|was|were|be|been|being|"
    r"have|has|had|do|does|did|not|no|yes|you|your|yours|i|my|me|mine|"
    r"he|she|it|we|they|them|their|this|that|these|those|with|for|but|"
    r"from|about|just|like|what|when|where|who|how|why|"
    r"can|could|would|should|will|shall|may|might|must|"
    r"there|here|all|some|any|more|very|really|please|thanks|thank|"
    r"get|got|go|going|come|want|need|know|think|say|said|see|look)\b", re.I)

# 这些行不是台词，是资源里的结构串：注释键（`# gallery_aoi_1`）、
# `Key.Sub: value` 的键部分。判语种时跳过，否则整块纯度被稀释。
_STRUCT_LINE = re.compile(r"^\s*[#!;]|^\s*[A-Za-z_][\w.]*\s*:\s*$")

# 语言代号
ZH = "zh"      # 中文（不分简繁 —— 使用者要求简繁都算「自带中文」）
JA = "ja"
EN = "en"
ES = "es"
KO = "ko"
RU = "ru"
TH = "th"
OTHER = "other"   # 结构串 / 纯符号 / 判不出
EMPTY = "empty"

#: 支持的语种 → 中文名（日志和结论里用）
LANG_NAMES = {
    ZH: "中文", JA: "日文", EN: "英文", ES: "西班牙文",
    KO: "韩文", RU: "俄文", TH: "泰文", OTHER: "（无法判定）",
}


def lang_of(s: str) -> str:
    """粗判一条文本的语种。

    只用于「挑哪套版本」，不追求精确。判不出统一回 OTHER，调用方不应把
    OTHER 当成「非目标语言」丢掉 —— 里面混着英文 UI（`Search...`）和结构串。
    """
    if not s or not s.strip():
        return EMPTY
    t = s.strip()
    if _STRUCT_LINE.match(t):
        return OTHER

    n = len(t)
    kana = len(KANA.findall(t))
    han = len(HAN.findall(t))
    hangul = len(HANGUL.findall(t))
    cyr = len(CYRILLIC.findall(t))
    thai = len(THAI.findall(t))
    latin = len(LATIN.findall(t))

    # 表音文字区先排 —— 这些字符集和汉字/拉丁互不重叠，判错概率极低
    if hangul and hangul >= n * 0.25:
        return KO
    if cyr and cyr >= n * 0.25:
        return RU
    if thai and thai >= n * 0.25:
        return TH

    # 有假名 → 日文。阈值放低（15%）：日文台词常夹大量汉字，
    # `美波のところへ行って話しかける？` 假名只占 1/3 也仍是日文。
    if kana >= 2 and kana >= n * 0.15:
        return JA
    # 汉字多且几乎没假名 → 中文（简繁一视同仁）
    if han and han >= n * 0.30 and kana <= 1:
        return ZH
    # 少量汉字夹在拉丁里（`Confirmation.No: 不`）—— 当结构串
    if han and latin:
        return OTHER
    if han:
        return ZH

    if latin:
        es_hit = len(_ES_ACCENT.findall(t)) * 3 + len(_ES_WORDS.findall(t))
        en_hit = len(_EN_WORDS.findall(t))
        if es_hit > en_hit and es_hit >= 1:
            return ES
        if en_hit >= 1:
            return EN
        # 纯拉丁但没有虚词（`Search...` / `Last save`）：当英文 UI。
        # 这些必须保留 —— 它们是界面文字，本来就该翻。
        return EN
    return OTHER


def block_lang(counter: Counter) -> tuple[str, float]:
    """给一个资源块（同一 pid 的所有条目）定语言。

    返回 `(语言, 纯度)`。纯度 = 众数占比（排除 OTHER/EMPTY 后算）。
    纯度低于 `0.40` 说明这块是混排的，调用方应退回逐条判。
    """
    total = sum(v for k, v in counter.items() if k not in (OTHER, EMPTY))
    if total <= 0:
        return OTHER, 0.0
    best, cnt = OTHER, 0
    for lang, c in counter.items():
        if lang in (OTHER, EMPTY):
            continue
        # 中文和日文都靠汉字，混在一起时按各自计数竞争即可
        if c > cnt:
            best, cnt = lang, c
    return best, cnt / total


# ------------------------------------------------------------------ 分组
#: ta 条目的对齐键：(文件, TextAsset 名, 行号)。
#: 同一行号在不同 pid 下就是同一句台词的不同语言版本 —— 实测验证过
#: （Lifeguard Holic 的 Main: line 2 在 pid280/312/339/381 下分别是西/简/繁/日）。
TA_KEY = "ta"
#: mb 条目的对齐键：(文件, path_id, 偏移)。MonoBehaviour 没有多语言复制，
#: 同一位置只会有一条，所以每个组只有一个成员，走「逐条判」那条路。
MB_KEY = "mb"


def _group_key(it: dict):
    kind = it.get("kind")
    if kind == TA_KEY:
        pid = it.get("ta_path_id")
        return (TA_KEY, it.get("file"), it.get("ta_name"), it.get("line"),
                pid if pid is not None else 0)
    if kind == MB_KEY:
        return (MB_KEY, it.get("file"), it.get("mb_path_id"), it.get("mb_offset"))
    # 其他引擎（RPG Maker / Ren'Py）没有对齐概念，每条自成一组
    return ("raw", it.get("id"))


def _pid_of(it: dict) -> object:
    """取「哪一套版本」的标识。ta 用 path_id，mb / 其他回 None。"""
    if it.get("kind") == TA_KEY:
        return it.get("ta_path_id")
    return None


@dataclass
class Block:
    """一个资源块（一套语言版本的一个 TextAsset）。"""
    file: str
    name: str
    pid: object
    kind: str
    lang: str = OTHER
    purity: float = 0.0
    n: int = 0
    counts: Counter = field(default_factory=Counter)

    @property
    def label(self) -> str:
        return f"{self.name}#{self.pid}"


@dataclass
class LangPlan:
    """语种判定结论 + 要保留哪些条目。"""
    # 游戏是否自带中文（简繁都算）
    has_chinese: bool = False
    # 自带中文时，中文块占全部内容的比例（用于日志说明）
    chinese_ratio: float = 0.0
    # 判定出的源语言：en / ja / zh / ""（空 = 不整理，原样放行）
    source: str = ""
    # 各语种条目数（判语种统计，日志用）
    counts: Counter = field(default_factory=Counter)
    # 每个 (file, name) 下各 pid 的块信息
    blocks: list[Block] = field(default_factory=list)
    # 被丢弃的条目数
    dropped: int = 0
    # 每个剧本实际挑中的语言（{剧本名: 语言}）
    per_name: dict[str, str] = field(default_factory=dict)
    # 统一语言（各剧本一致时才有值；不一致留空，看 per_name）
    uniform: str = ""
    # 一句话结论（给 GUI / CLI 显示）
    note: str = ""
    # 是否应该直接中止（自带中文且没开 force）
    should_skip: bool = False
    # 无法判定语言、原样保留的条目数
    unknown: int = 0


def _blocks_of(items: list[dict]) -> tuple[dict, list[Block]]:
    """把 ta 条目按 (file, name, pid) 聚成块，并统计每块语言。"""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for it in items:
        if it.get("kind") != TA_KEY:
            continue
        pid = it.get("ta_path_id")
        if pid is None:
            continue
        groups[(it.get("file"), it.get("ta_name"), int(pid))].append(it)

    blocks: list[Block] = []
    by_name: dict[tuple, list[Block]] = defaultdict(list)
    for (f, name, pid), rows in groups.items():
        c: Counter = Counter()
        for it in rows:
            c[lang_of(it.get("src") or "")] += 1
        b = Block(file=f or "", name=name or "", pid=pid, kind=TA_KEY,
                  n=len(rows), counts=c)
        b.lang, b.purity = block_lang(c)
        blocks.append(b)
        by_name[(f, name)].append(b)
    return by_name, blocks


def plan(items: list[dict], *, source: str = "auto",
         force: bool = False) -> tuple[LangPlan, list[dict]]:
    """判断这个游戏的语种情况，并决定翻译从哪套版本取源。

    `source`：
      * `auto` —— 自带中文→中止；否则 en → ja → 其他
      * `en` / `ja` / `zh` —— 强制指定源语言（找不到就回 auto 的次序）

    `force`：自带中文也要翻（用户不满意官中时才用）。
    """
    lp = LangPlan()

    # ---- 全局语种统计（逐条判，只用于「有没有中文」的粗筛和日志）
    for it in items:
        lp.counts[lang_of(it.get("src") or "")] += 1

    by_name, blocks = _blocks_of(items)
    lp.blocks = blocks

    # ---- 判断「自带中文」
    # 单看 zh 条数会误判：某几条台词本来就是中文（人名、拟声）也会被算进去。
    # 要求是**块级证据**：存在一个完整的中文块，体量与同剧本的其他语言块相当。
    zh_vote = 0
    total_vote = 0
    for key, bl in by_name.items():
        if len(bl) < 2:
            continue          # 只有一套版本，谈不上「自带某语言」
        total_vote += 1
        biggest = max(b.n for b in bl)
        has_zh_block = any(
            b.lang == ZH and b.purity >= 0.40 and b.n >= biggest * 0.35
            for b in bl)
        if has_zh_block:
            zh_vote += 1
    if total_vote and zh_vote / total_vote >= 0.5:
        lp.has_chinese = True
        total_n = sum(b.n for b in blocks) or 1
        zh_n = sum(b.n for b in blocks if b.lang == ZH)
        lp.chinese_ratio = zh_n / total_n

    # 也认「整个游戏只有中文」这种：没有任何多语言块，但中文占了绝大多数
    if not lp.has_chinese and blocks and lp.counts:
        all_zh = sum(b.n for b in blocks if b.lang == ZH)
        all_ta = sum(b.n for b in blocks) or 1
        if all_zh / all_ta >= 0.60:
            lp.has_chinese = True
            lp.chinese_ratio = all_zh / all_ta

    # ---- 自带中文：告诉用户，不翻
    if lp.has_chinese and not force:
        lp.should_skip = True
        lp.note = (
            f"游戏自带官方中文（约占文本 {lp.chinese_ratio:.0%}），"
            f"不需要汉化 —— 在游戏设置里把语言切到中文即可。")
        lp.dropped = len(items)
        return lp, []

    # ---- 选源语言
    # 候选次序：显式指定 → en → ja → 其他（es 等）→ 不整理
    order: list[str] = []
    if source in (EN, JA):
        order.append(source)
    order += [EN, JA] if source not in (EN, JA) else []
    if source == "auto":
        order += [ES]
    seen = set()
    picked = ""
    for cand in order:
        if cand in seen:
            continue
        seen.add(cand)
        if any(b.lang == cand and b.purity >= 0.40 for b in blocks):
            picked = cand
            break

    if not picked:
        # 没有可识别的多语种块：单语种游戏，原样放行
        lp.source = ""
        lp.note = "没有检测到多语种副本，按原样翻译。"
        return lp, list(items)

    lp.source = picked
    lp.note = f"检测到多语种副本，只翻 {LANG_NAMES.get(picked, picked)} 版本。"

    # ---- 逐剧本挑版本（**不能**全局只认一套）
    # 每个 TextAsset 名的语种版本集合并不相同：Main 有 西/简/繁/日 四套、
    # DefaultUI 有 英/日/韩/俄/泰/西/简 七套。全局定一个 `picked` 会漏掉
    # 「这个剧本没有该语言版本」的情况 —— 例如强翻英文时 Main 没有英文版，
    # 若不单独回退就会退到「体量最大」的日文版，把日文塞进 en 的队列。
    #
    # 规则：每个剧本内按 显式指定 → en → ja → (es) 的次序找，各自独立回退。
    pref: list[str] = []
    if source in (EN, JA, ZH):
        pref.append(source)
    if source != "auto":
        pass
    for cand in (EN, JA):
        if cand not in pref:
            pref.append(cand)
    if source == "auto":
        pref.append(ES)

    keep_pids: dict[tuple, set] = {}
    per_name: dict[str, str] = {}
    for key, bl in by_name.items():
        # 单版本资源（`ThaiProjectWords`、`TypeCache`）不参与过滤
        if len(bl) < 2:
            keep_pids[key] = set()
            continue
        chosen: list[Block] = []
        for cand in pref:
            chosen = [b for b in bl if b.lang == cand and b.purity >= 0.40]
            if chosen:
                break
        if not chosen:
            # 这套剧本没有任何可识别语言版本：保留体量最大的一套，
            # 至少别整块丢（它可能只是全是结构串，`CharacterNames` 那样）
            biggest = max(bl, key=lambda b: b.n)
            chosen = [biggest]
        keep_pids[key] = {b.pid for b in chosen}
        if key[1]:
            per_name[str(key[1])] = chosen[0].lang

    # 全局 source 只用来写结论；真正每块的语言记在 per_name 里
    lp.per_name = per_name
    uniq = set(per_name.values())
    if len(uniq) == 1:
        lp.uniform = next(iter(uniq))
        lp.source = lp.uniform
        lp.note = (f"检测到多语种副本，只翻"
                   f"{LANG_NAMES.get(lp.uniform, lp.uniform)}版本。")
    elif uniq:
        mixed = "、".join(
            f"{n}={LANG_NAMES.get(l, l)}" for n, l in sorted(per_name.items()))
        lp.note = f"检测到多语种副本，各剧本独立挑源语言：{mixed}"

    # ---- 过滤
    out: list[dict] = []
    for it in items:
        kind = it.get("kind")
        if kind == TA_KEY:
            key = (it.get("file"), it.get("ta_name"))
            allowed = keep_pids.get(key)
            if not allowed:
                # 没有对齐信息 / 只有一套版本：原样保留
                out.append(it)
                continue
            pid = it.get("ta_path_id")
            if pid is not None and int(pid) in allowed:
                out.append(it)
            else:
                lp.dropped += 1
            continue
        # mb 没有多语言副本可替换 —— 同一 (path_id, offset) 只会有一条，
        # 删掉就是永久丢失。实测 Lifeguard Holic 的 26377 条 mb 全是英文界面串，
        # 一条中文都没有。所以**一律保留**，不做语言过滤。
        out.append(it)
        if kind == MB_KEY:
            lg = lang_of(it.get("src") or "")
            if lg not in (OTHER, EMPTY) and lg != picked:
                lp.unknown += 1
        continue
    return lp, out


def summarize(lp: LangPlan) -> str:
    """把判定结论压成一行，给日志用。"""
    parts = []
    for lang, c in lp.counts.most_common(6):
        if lang in (EMPTY,):
            continue
        parts.append(f"{LANG_NAMES.get(lang, lang)} {c}")
    head = "语种分布：" + "、".join(parts) if parts else "语种分布：无"
    if lp.should_skip:
        head += f"；自带中文，整体跳过 {lp.dropped} 条"
    elif lp.dropped:
        head += f"；丢弃 {lp.dropped} 条其他语言副本"
    return head
