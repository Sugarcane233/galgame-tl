# -*- coding: utf-8 -*-
"""术语表自动生成。

要解决的具体问题：同一个角色名在不同批次里被翻成「艾蕾娜 / 埃琳娜 / 艾莲娜」，
同一个招式名这回叫「斩击」下回叫「切裂」——读者一眼看出是机翻。术语表把这些词
钉死，配合 llm.mask_glossary 的占位符替换（翻译时先把术语换成 ⟨G0⟩，翻完再换回
固定译名），全篇只会出现一种写法。

两条互补的路子，缺一不可：

1. **静态扫描**（零成本、最可靠）
   Ren'Py 的 `define e = Character("Eileen")` 是作者的权威定义，直接抄。
   但只覆盖「有 Character 定义的人名」，地名、组织名、招式名它没有。

2. **语料统计 + 模型确认**
   从台词统计片假名串、带敬称的汉字姓名、拉丁名，按频次排。
   高频且不是常见词的，大概率是专有名词。把候选连同样本台词一起交给模型，
   让它挑出真名词并给统一译名。
   只看统计会瞎猜（模型爱把 レベル 也叫术语），所以必须让它**从候选里挑**，
   而不是自由发挥，这样漏收和误收都可控。
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Callable, Optional

# ---------------------------------------------------------------- 候选识别

# 片假名串（含长音符）。2 个字符起，日文外来语/人名的主要形态。
# **必须在敬称前断开**：`リリスちゃん` 整串会被贪婪匹配成一个词，导致真正的
# 人名「リリス」反而抓不到。这里用先行断言在敬称/助词处截断。
KANA_RE = re.compile(
    r"[ァ-ヺヽヾー]{2,}?"
    r"(?=さん|ちゃん|君|くん|様|さま|殿|先生|先輩|先辈|っち"
    r"|は|が|を|に|で|と|も|の|へ|や|か|ね|よ|な|だ|です|ます|$|[。、！？…\s「」『』（）])"
)
# 片假名人名 + 敬称：「リリスちゃん」「エレナさん」这类是明确的人名信号，
# 出现 2 次就够，不该被 min_freq=3 卡掉。
KANA_NAME_RE = re.compile(
    r"([ァ-ヺヽヾー]{2,})(?=さん|ちゃん|君|くん|様|さま|殿|先生|先輩|先辈|っち)")
# 汉字姓名 + 敬称。必须带敬称才算，否则「今日」「本当」这种全被当成名字。
KANJI_NAME_RE = re.compile(
    r"([一-龥]{2,4})(?=さん|ちゃん|君|くん|様|さま|殿|先生|先輩|先辈|っち)")
# 拉丁名：首字母大写，至少 3 个字母，前后不是字母。
LATIN_NAME_RE = re.compile(r"(?<![A-Za-z])([A-Z][a-z]{2,15})(?![A-Za-z])")
# 归一化之后的形状校验（审计 A2 P2-8）：候选统计先把词写成 `Simon` 再看形状，
# 这样原文里的 SIMON / simon / Simon 都能进同一格；全大写的名字不再漏收。
_LATIN_NAME_ONLY_RE = re.compile(r"^[A-Z][a-z]{2,15}$")
# 任意拉丁词（含全小写），用来统计大小写形态。
_LATIN_WORD_RE = re.compile(r"(?<![A-Za-z])[A-Za-z]{3,20}(?![A-Za-z])")
# 普通名词在句中会小写出现（"the king"），专有名词基本不会（"King Simon"）。
# 实测 The Last Sovereign 11882 条台词：12 个真名的小写形态占比全是 0%，
# 而 Master 62.5% / Lust 77% / Goddess 82.5% / Aura 43.5% / Strike 31.6% /
# King 8.0% / Lady 3.8% 这类普通词都在 3% 以上。用 3% 一刀切正好分开，
# 同时保住 Emperor(0%) / Synergy(1.2%) / Incubus(1.0%) / Cumdump(0.8%) 这些
# 真称号——它们只在特指某位时才大写，小写出现是极个别笔误。
LATIN_LOWER_CUT = 0.03
# 汉字术语：2-6 个汉字。光靠正则判断不了词性（「今日」「本当」也匹配），
# 所以不按 n-gram 硬扫（那样 150 个候选里 140 个是废话），只认两个更强信号：
# ① 被引号/书名号括起来（作者在强调它）；② 整段汉字连写且反复出现。
QUOTED_HANJI_RE = re.compile(r"[「『\"“]([一-龥]{2,8})[」』\"”]")
# 连续汉字串。日文里名词基本被假名隔开，所以「最长的连续汉字段」通常就是一个词：
# 「聖剣の力」→「聖剣」「力」，「魔導書を開け」→「魔導書」。
KANJI_RUN_RE = re.compile(r"[一-龥]{2,6}")

# 这些 kind 不是「人物说的台词」，统计术语时会带进界面词和配置串，
# 所以 collect_candidates 里跳过；其余 kind（dialogue / mb / ta / 未标注）
# 一律当台词处理 —— 宁可多统计，也不要把某个引擎整片漏掉。
#
# `ta` 曾经在这个集合里，注释写「Unity 的 TextAsset 多为脚本/配置，非台词」。
# 这个判断是错的：实测 Lifeguard Holic 的 47099 条 `ta` 里，
# Main#381 有 3579 条纯日文剧本、Main#312/339 各 3360 条官中剧本，
# 全是正文台词；真正的配置串（`# gallery_aoi_1` 这类）只占少数。
# 把整个 kind 排掉 → Unity 游戏的术语候选恒为 0，自动术语表整个失效
# （这跟本函数上面那段注释自己写的警告完全矛盾）。
# 器噪的那部分交给下游的 min_freq 门槛 + STOP_* 停用表 +
# `_too_lower` 大小写检查 + `_is_onomatopoeia` 拟声过滤去筛，不用 kind 一刀切。
_NON_DIALOGUE_KINDS = frozenset({
    "string",    # Ren'Py 的 menu 项 / 界面文案，RPG Maker 的非 401 字符串
    "choice",    # 选项按钮
    "name",      # 数据库里的角色名（本身就是术语，已随 items 进了，不用再统计）
})

# 常见外来语/界面词：长得像术语但其实是通用词。
# 收进表里反而有害——它们本来就该按上下文灵活翻。
STOP_KANA = {
    "レベル", "スキル", "ダメージ", "アイテム", "ゲーム", "セーブ", "ロード",
    "メニュー", "ウィンドウ", "テキスト", "ボタン", "クリック", "スタート",
    "オプション", "コンフィグ", "バック", "タイトル", "システム", "ヒント",
    "エラー", "データ", "ファイル", "フォルダ", "マウス", "キーボード",
    "ショートカット", "スペース", "キー", "タイプ", "モード", "ページ",
    "サイズ", "カラー", "フォント", "ボイス", "サウンド", "ミュージック",
    "ストーリー", "キャラ", "キャラクター", "シーン", "イベント", "マップ",
    "ステージ", "ポイント", "コイン", "ゴールド", "エネミー", "モンスター",
    "ボス", "パーティ", "クエスト", "ミッション", "スピード", "パワー",
    "ハート", "ラブ", "キス", "エッチ", "セックス", "オーガズム", "クリトリス",
    "ペニス", "ヴァギナ", "アナル", "フェラ", "パイズリ", "手コキ", "中出し",
    "ロリ", "ショタ", "オナニー", "ヌード", "ランジェリー", "コンドーム",
    "バイブ", "ローター", "ローション", "スワップ", "プレイ", "エロ", "アダルト",
    "シーン", "ストーリー", "エンド", "バッド", "グッド", "トゥルー", "ルート",
}

# 常用汉字词（不当姓名）。姓名通常是「姓+名」或罕见组合，但没语料没法判断，
# 所以只排除最确定的几个高频通用词。
STOP_KANJI = {
    "今日", "明日", "昨日", "本当", "大丈", "自分", "相手", "気持", "気分",
    "時間", "場所", "人間", "世界", "学校", "会社", "仕事", "家族", "友達",
    "先生", "先輩", "後輩", "彼女", "彼氏", "主人", "奥様", "旦那", "子供",
    "部屋", "電話", "番号", "名前", "顔面", "身体", "普通", "全部", "半分",
}
# 注：上面「先生」「先輩」「主人」出现在敬称正则时会带出前 2-4 个汉字，
# 已由 STOP_KANJI 挡掉；真正的姓名如「田中さん」→ 抽到「田中」，不在表里。

STOP_LATIN = {
    "The", "And", "But", "You", "She", "Her", "His", "Him", "They", "Them",
    "What", "When", "Where", "Why", "How", "Who", "Yes", "Not", "Now", "All",
    "This", "That", "There", "Then", "With", "Have", "Will", "Can", "Are",
    "Was", "Were", "For", "From", "About", "Just", "Like", "Look", "Come",
    "Don", "Did", "Does", "Get", "Got", "Let", "May", "Might", "Must", "Need",
    "Okay", "Well", "Yeah", "Ohh", "Ahh", "Hmm", "Mmm", "God", "Oh",
    # Unity / Fungus 这类框架的默认值，不是台词也不是人名
    "None", "Null", "Menu", "Text", "New", "Empty", "Item", "Items",
    "Back", "Next", "Close", "Open", "Save", "Load", "Start", "Quit",
}

# 拟声词判定：把重复字母压成一个后只剩 1-3 个字符的（Mmmm / Oooh / Aaah /
# Mmmmmgggh），或者是纯元音串的，都不是术语。真名字压完至少 3 个字符
# （Kaylee / Mistress / Atlas），所以这个阈值不会误杀。
_ONO_MATOPOEIA = re.compile(r"^[A-Za-z]{2,}$")


def _is_onomatopoeia(word: str) -> bool:
    """判断一个拉丁词是不是拟声词/感叹词。"""
    if not _ONO_MATOPOEIA.match(word):
        return False
    # 必须先 lower 再压缩：'Oooh' 里的首字母 O 是大写，直接 sub 时
    # 和后面的 o 不构成反向引用，压缩不掉（实测得到 'ooh' 而不是 'oh'）。
    squeezed = re.sub(r"(.)\1+", r"\1", word.lower())
    # 压缩后 ≤2 字符的一定是拟声（Hehe→he / Mmmm→m / Oooh→oh）；
    # 3 字符要留给真词（Nya / Kay / Ash / Max 都可能只是短名），
    # 交给下面的元音规则判断。
    # 必须同时要求原词 >= 4 字符：压缩后只剩 1~2 个字母的拟声，原词必然
    # 是靠重复撑起来的（Mmmm / Oooh / Aaah / Hmmm）。而 Ai / Yuu 这类
    # 两三个字母的日语罗马字名压缩后也只剩 2 个字母，却完全没有重复结构，
    # 加长度门槛就能和拟声分开（实测 Aoi 之外 Ai / Yuu 也会被误杀）。
    if len(squeezed) <= 2 and len(word) >= 4:
        return True
    vowels = sum(1 for c in squeezed if c in "aeiouy")
    # 完全没有元音：Mmmgh / Nnngh / Mmmph / Mmmng —— 真英文词一定有元音
    if vowels == 0:
        return True
    # 元音占比过高：Oooh / Aaaah / Mmmeaoww
    #
    # 必须加 len >= 4（2026-12-08 实测误杀）：日语罗马字名大量是「连续元音」
    # 结构，Aoi（葵）压缩后 3 个字符、元音占 3/3 = 100%，被这条直接判成
    # 感叹词踢出候选 —— 而 Aoi 正是这类游戏里最常出现的女主名。同类还有
    # Ai / Yuu / Uo。短词的拟声（Oooh→oh / Aaaah→ah）已经被上面的
    # `len(squeezed) <= 2` 拦掉了，这里只管 4 字符以上的长串。
    if len(squeezed) >= 4 and vowels / len(squeezed) > 0.75:
        return True
    # 四字符 ABAB 重复：Hehe / Haha / Mimi（笑声类）。限定长度 4 且前后
    # 两半完全相同，才不至于把 Kaylee / Clara / Type 这类真名字误杀。
    if len(squeezed) == 4 and squeezed[:2] == squeezed[2:]:
        return True
    # 注意：不要再加「辅音+元音交替」这类模式 —— 实测会把 Kaylee / Clara /
    # Type 这种真名字一起判成拟声。剩下的漏网（Mmmeaoww）交给模型自己拒，
    # ANALYST_SYSTEM 里已经写明「感叹词、拟声词不要收」。
    return False

# Ren'Py 的 Character("显示名", ...) 定义。`Character(_("名字"))` 这种也吃。
_CHAR_DEF_RE = re.compile(
    r'\bCharacter\s*\(\s*(?:_\s*\(\s*)?["\']([^"\']{1,40})["\']')
# `define ds1 = "Daisy"` 这种把显示名赋给变量的写法（Savior 里满地都是）
_DEF_NAME_RE = re.compile(
    r'^\s*define\s+\w+\s*=\s*["\']([^"\']{1,24})["\']\s*$', re.M)


def _read_text_local(p: Path) -> tuple[str, str]:
    """按统一口径读本地文本，返回 (正文, 实际使用的编码)。

    审计 A2 P2-10：旧代码各处编码口径不一 —— 有的严格 utf-8（BOM / cp932
    片段直接抛），有的 `errors="replace"`（坏字节变成 U+FFFD 静默流进术语
    候选和译名）。这里统一成「utf-8-sig → cp932 → utf-8/replace」：
    先吃 BOM，再容忍日文 Windows 导出的 Shift_JIS 源文件，最后才降级替换。
    调用方拿得到实际编码，就能在替换模式生效时打日志。
    """
    raw = p.read_bytes()
    for enc in ("utf-8-sig", "cp932"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace"), "utf-8/replace"


def scan_character_defs(root: Path, engine: str,
                        log: Optional[Callable[[str], None]] = None) -> list[str]:
    """从源码里抄专有名词的权威定义。

    只在 Ren'Py 上有意义（Character 是引擎概念）。RPG Maker 的人名在
    Actors.json 里，已经随 extract 进 items 了，这里不重复处理。
    """
    if engine != "renpy":
        return []
    game = root / "game"
    if not game.is_dir():
        return []
    found: list[str] = []
    seen: set[str] = set()
    for p in sorted(game.rglob("*.rpy")):
        parts = set(p.relative_to(game).parts)
        if parts & {"tl", "cache", "saves", "__pycache__"}:
            continue
        try:
            txt, enc = _read_text_local(p)
        except Exception as e:
            # 审计 A2 P2-9：这里原来 `except: continue`，一个读不了的文件
            # 就等于「这个文件里没有人名定义」，故障和「确实没有」混在一起。
            if log:
                log(f"[术语] 读 {p.name} 失败（{type(e).__name__}: {str(e)[:60]}），跳过")
            continue
        if enc == "utf-8/replace" and log:
            log(f"[术语] {p.name} 编码无法识别，按 utf-8/replace 读（可能含 U+FFFD）")
        for m in _CHAR_DEF_RE.finditer(txt):
            name = m.group(1).strip()
            # 排除把变量名/插值当名字的写法，如 Character("[mc]")
            if not name or "[" in name or "%" in name or len(name) > 20:
                continue
            if name not in seen:
                seen.add(name)
                found.append(name)
        for m in _DEF_NAME_RE.finditer(txt):
            name = m.group(1).strip()
            if len(name) < 2 or "[" in name or "%" in name:
                continue
            if name not in seen:
                seen.add(name)
                found.append(name)
    return found


def collect_candidates(items: list[dict], min_freq: int = 3,
                       top_n: int = 150) -> list[tuple[str, int, str]]:
    """统计专有名词候选。返回 [(原文, 频次, 类型)]，按可信度+频次降序。

    只看台词（dialogue），不看 UI 文案——UI 里的 "Back"/"Save" 不是术语。
    """
    freq: dict[str, int] = {}
    kind: dict[str, str] = {}
    lower: dict[str, int] = {}          # 小写形态出现次数，判普通名词用

    def bump(word: str, k: str):
        if len(word) < 2 or len(word) > 20:
            return
        freq[word] = freq.get(word, 0) + 1
        # 已有的类型不降级（汉字姓名比片假名更可信）
        if word not in kind or _rank(k) < _rank(kind[word]):
            kind[word] = k

    for it in items:
        # 不能只认 kind=="dialogue"。各引擎给对话起的 kind 名不一样：
        #   rpgmaker(MV/MZ) → dialogue / string / choice / ta
        #   rpgmaker_vxace → dialogue（CommonEvents）/ choice（选项）/ name（数据库名）
        #   renpy          → dialogue / string
        #   unity          → mb（MonoBehaviour 裸字节）/ ta（TextAsset）
        # 只筛 dialogue 会让 Unity 游戏的候选数恒为 0，自动术语表整个失效。
        if it.get("kind") in _NON_DIALOGUE_KINDS:
            continue
        src = it.get("src") or ""
        if not src:
            continue
        # 先统一次大小写形态。英文台词里普通名词会小写出现，专有名词不会。
        for m in _LATIN_WORD_RE.finditer(src):
            w = m.group(0)
            cap = w[:1].upper() + w[1:].lower()
            if w[:1].islower():
                lower[cap] = lower.get(cap, 0) + 1
        for m in KANJI_NAME_RE.finditer(src):
            w = m.group(1)
            if w not in STOP_KANJI:
                bump(w, "kanji")
        # 引号强调的汉字词：作者明确在标记它，可靠性仅次于 Character 定义
        for m in QUOTED_HANJI_RE.finditer(src):
            w = m.group(1)
            if w not in STOP_KANJI:
                bump(w, "quoted")
        # 连续汉字串：只收出现 3 次以上的（「聖剣」「魔導書」这类专有名词会反复
        # 出现，「本当」「今日」在停用表里，剩下的偶发词频次过不了门槛）
        for m in KANJI_RUN_RE.finditer(src):
            w = m.group(0)
            if w not in STOP_KANJI:
                bump(w, "kanji_run")
        for m in KANA_NAME_RE.finditer(src):
            w = m.group(1)
            if w not in STOP_KANA:
                bump(w, "kana_name")
        for m in KANA_RE.finditer(src):
            w = m.group(0)
            if w not in STOP_KANA:
                bump(w, "kana")
        # 拉丁名：先归一化成「首大写 + 其余小写」再判形（审计 A2 P2-8）。
        # 旧实现直接拿 `LATIN_NAME_RE = [A-Z][a-z]{2,15}` 去匹配原文，全大写
        # 的人名（`SIMON:` 这种说话人标签、全大写喊话 `SIMON!`）一个都吃不到，
        # 而 `_LATIN_WORD_RE` 虽然匹配到了，`w[:1].islower()` 为 False 也不算
        # 小写形态 —— 这个名字既不进候选、也不进小写统计，整条线索消失。
        # 现在只保留「原文首字母大写」这一个信号（句中小写的普通词照旧被挡），
        # 形状改由归一化后的 `Simon` 判断，SIMON / Simon 合并到同一格。
        for m in _LATIN_WORD_RE.finditer(src):
            raw = m.group(0)
            if not raw[:1].isupper():
                continue
            w = raw[:1].upper() + raw[1:].lower()
            if not _LATIN_NAME_ONLY_RE.match(w):
                continue
            if w not in STOP_LATIN:
                bump(w, "latin")

    # 带敬称的姓名（汉字或片假名）出现 2 次就够——「リリスちゃん」这种是
    # 明确的人名信号，不该被通用门槛卡掉。
    rows = [(w, c, kind[w]) for w, c in freq.items()
            if c >= min_freq or (kind[w] in ("kanji", "kana_name") and c >= 2)]
    # 拉丁词再过一道大小写检查：小写形态占比过高的直接踢掉，
    # 「King」「Lady」「Master」「Lust」这类普通称谓/名词就进不了候选。
    rows = [r for r in rows
            if kind[r[0]] != "latin" or not _too_lower(r[0], r[1], lower)]
    # 拟声词 / 感叹词（Mmmm / Oooh / Aaah），以及压完只剩两三个字母的
    rows = [r for r in rows
            if kind[r[0]] != "latin" or not _is_onomatopoeia(r[0])]
    rows.sort(key=lambda r: (_rank(r[2]), -r[1]))
    return rows[:top_n]


def _too_lower(word: str, cap: int, lower: dict[str, int]) -> bool:
    """小写形态占比超过阈值 → 当成普通名词（不是专有名词）。"""
    lo = lower.get(word, 0)
    total = cap + lo
    if total <= 0:
        return False
    return (lo / total) > LATIN_LOWER_CUT


def _rank(k: str) -> int:
    """越小越可信。char=Character定义，quoted=引号强调，姓名带敬称最可靠。"""
    return {"char": 0, "quoted": 1, "kanji": 2, "kana_name": 3,
            "kanji_run": 4, "kana": 5, "latin": 6}.get(k, 9)


# ---------------------------------------------------------------- 模型确认

ANALYST_SYSTEM = (
    "你是游戏本地化团队的术语管理员。任务是给一款日文游戏建立术语表，"
    "确保全篇译名统一。\n"
    "\n"
    "给你的是一批从台词里统计出来的高频词候选，以及若干条样本台词做语境参考。\n"
    "你要判断每个候选是不是「需要统一译名的专有名词」，是的话给出简体中文译名。\n"
    "\n"
    "算专有名词（要收）：\n"
    "- 人名、昵称、称呼（エレナ / 田中さん / 先輩 这类指人的）\n"
    "- 地名、店名、学校名、组织名\n"
    "- 作品内独有的招式、道具、称号、种族、专有设定\n"
    "\n"
    "不算（不要收）：\n"
    "- 普通名词、动词、形容词、感叹词、拟声词\n"
    "- 日常外来语（レベル / スキル / ダメージ / ゲーム 这类通用词）\n"
    "- 界面按钮文字（セーブ / ロード / バック 这类）\n"
    "- 单独一个假名或一个汉字的词\n"
    "- 普通称谓和普通名词的大写形式：英文里句首、称呼、强调都会大写，\n"
    "  像 King / Lady / Master / Goddess / Lust 这种在句中也会小写出现的词，\n"
    "  不是专有名词，不要收。只有当它明确是某个角色的固定称号时才收。\n"
    "- 人名的复数形式（Simons / Yarras 这类），译名跟着本名走就行\n"
    "\n"
    "译名要求：\n"
    "1. 音译人名用常见汉字，不用生僻字；\n"
    "2. 已有通用译法的用通用译法；\n"
    "3. 同一个词只出一条，不要重复；\n"
    "4. 译名要短，不要把解释写进去。\n"
    "\n"
    '只输出 JSON：{"terms":[{"src":"原文","dst":"中文","kind":"人名|地名|组织|招式|道具|称呼|设定"}]}\n'
    "没有合适的就输出 {\"terms\":[]}。不要解释，不要 markdown 代码块。"
)


def _pick_samples(items: list[dict], limit: int = 40) -> list[str]:
    """挑样本台词：覆盖尽量多的说话人，各取前几句。

    **kind 过滤必须与 `collect_candidates()` 用同一套**（审计 A2 P2-7）。
    旧实现这里硬筛 `kind == "dialogue"`，而 `collect_candidates()` 早就放宽成
    黑名单了（就是因为 Unity 的 kind 是 `mb` / `ta`）。结果：Unity 游戏能
    生成候选词，但 `by_who` 恒空 → `samples = []` → 拼给模型的 prompt 里
    一句例句都没有，只有孤零零的词表，模型只能靠猜，术语确认质量大幅下降，
    而且全程零提示。
    """
    by_who: dict[str, list[str]] = {}
    for it in items:
        if it.get("kind") in _NON_DIALOGUE_KINDS:
            continue
        src = (it.get("src") or "").strip()
        if len(src) < 4:
            continue
        who = it.get("who") or "_"
        lst = by_who.setdefault(who, [])
        if len(lst) < 6:
            lst.append(src)
    out: list[str] = []
    # 轮转取样，保证不被人数多的角色占满
    for i in range(6):
        for who in by_who:
            if i < len(by_who[who]):
                out.append(by_who[who][i])
                if len(out) >= limit:
                    return out
    if out:
        return out

    # 一个说话人标签都没取到时，退回「所有非 prompt 类条目」（审计 A2 P2-7）。
    # 有些引擎（尤其 Unity 的 mb）根本不带 who 字段，走上面的轮转会全空。
    for it in items:
        if it.get("kind") in _NON_DIALOGUE_KINDS:
            continue
        src = (it.get("src") or "").strip()
        if len(src) >= 4:
            out.append(src)
            if len(out) >= limit:
                break
    return out


def _scan_json_object(t: str, start: int) -> str | None:
    """从 `t[start]`（必须是 `{`）开始做括号配对扫描，返回深度归 0 的那一段。

    审计 A2 P2-1：旧实现用 `t.find("{")` + `t.rfind("}")` 截取，模型在 JSON
    之后追加解释文字（或一次吐多个对象）时，`t[i:j+1]` 会把中间的废话全包
    进来 → `json.loads` 失败 → 整片术语静默丢弃。配对扫描只认第一个完整
    对象，后面的解释文字不影响。

    两个必须跳过的坑：
    * 字符串字面量里的 `{` / `}` / `[` / `]` 不计深度；
    * 字符串里的 `\\"` 是转义引号，不能当成字符串结束（否则 `{"a":"x\\"}"}`
      会被截在错误位置）。
    """
    depth = 0
    in_str = False
    esc = False
    for k in range(start, len(t)):
        ch = t[k]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[": 
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0:
                return t[start:k + 1]
            if depth < 0:
                return None      # 括号不配对（多出来的右括号），交给调用方判失败
    return None                  # 扫到结尾深度都没归 0 → 被截断


def _extract_json_obj(text: str) -> dict:
    """从模型输出里抠 JSON 对象。容忍 ```json 包裹和前后废话。"""
    t = (text or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t)
    i = t.find("{")
    if i < 0:
        return {}
    blob = _scan_json_object(t, i)
    if not blob:
        return {}
    try:
        obj = json.loads(blob, strict=False)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def build(backend, items: list[dict], root: Optional[Path] = None,
          engine: str = "", existing: Optional[dict] = None,
          log: Optional[Callable[[str], None]] = None,
          min_freq: int = 3, top_n: int = 120) -> dict[str, str]:
    """生成术语表。返回 {原文: 译文}。

    existing 里的词会被保留、不覆盖——手工维护的优先级永远高于自动生成。
    """
    log = log or (lambda *a: None)
    existing = existing or {}
    out: dict[str, str] = {}

    # 静态定义的人名先行收下（但译名还得靠模型，这里只保证不漏词）
    chars = scan_character_defs(root, engine, log) if root else []
    cands = collect_candidates(items, min_freq=min_freq, top_n=top_n)
    cand_words = [c[0] for c in cands]
    for c in chars:
        if c not in cand_words:
            cand_words.append(c)

    # 已经在表里的不必再问模型
    todolist = [w for w in cand_words if w not in existing]
    log(f"[术语] 候选 {len(cand_words)} 个（其中 {len(cand_words) - len(todolist)} 个已在表里）")
    if not todolist:
        return dict(existing)

    samples = _pick_samples(items)
    # 候选太多就分片，每片不超过 60 个，避免模型漏答
    chunks = [todolist[i:i + 60] for i in range(0, len(todolist), 60)]
    got = 0
    for idx, chunk in enumerate(chunks, 1):
        user = _build_user_prompt(chunk, samples)
        try:
            # think=True：筛术语必须让模型推理「这个词是不是专有名词」。
            # 实测 4.6B 模型关掉思考会对一批人名候选直接吐 {"terms":[]}，
            # 术语表整个失效；打开后才给出正确结果（多花 2~3 秒，值得）。
            # 非本机后端不认这个参数，会忽略。
            raw = backend.chat(ANALYST_SYSTEM, user, temperature=0.1, think=True)
        except Exception as e:
            log(f"[术语] 第 {idx} 片调用失败：{e}")
            continue
        obj = _extract_json_obj(raw)
        if not obj:
            # 审计 A2 P2-1：解析失败原来静默变成 0 条，和多片同时失败时的
            # 「确认 0 条」无法区分。这里把原文头部打出来，能一眼看出是模型
            # 没输出 JSON、还是被截断了（配对扫描返回 None 就是截断）。
            log(f"[术语] 第 {idx} 片返回无法解析为 JSON，"
                f"原文前 200 字：{(raw or '')[:200]!r}")
        terms = obj.get("terms") or []
        if not isinstance(terms, list):
            log(f"[术语] 第 {idx} 片的 terms 不是数组（是 {type(terms).__name__}），跳过")
            terms = []
        n0 = len(out)
        for t in terms:
            if not isinstance(t, dict):
                continue
            src = str(t.get("src") or "").strip()
            dst = str(t.get("dst") or "").strip()
            if not src or not dst or src == dst:
                continue
            if src not in chunk:      # 模型自己加的词不收，防幻觉
                continue
            if src in existing:
                continue
            out[src] = dst
        got += len(out) - n0
        log(f"[术语] 第 {idx}/{len(chunks)} 片：确认 {len(out) - n0} 条")

    merged = dict(existing)
    merged.update(out)
    return merged






def _build_user_prompt(cands: list[str], samples: list[str]) -> str:
    lines = ["候选词（每行一个）："]
    lines.extend(f"- {c}" for c in cands)
    if samples:
        lines.append("")
        lines.append("样本台词（只是语境参考，不要翻译它们）：")
        lines.extend(f"- {s}" for s in samples[:40])
    lines.append("")
    lines.append("请判断哪些是专有名词并给统一中文译名，输出 JSON。")
    return "\n".join(lines)


# ---------------------------------------------------------------- 存取

def load(path: str | Path, log=None) -> dict[str, str]:
    """读术语表。**绝不静默吞掉损坏**（审计 P0-10）。

    旧实现 `except Exception: return {}` 很危险：文件一旦损坏（手改留下
    尾逗号、磁盘写一半、编码不对），下面这句 `return {}` 就返回空表；
    接着 `pipeline._step_glossary()` 拿这份空表去 merge 新候选，再
    `glossary.save()` 覆盖写回 —— 用户手工维护的几十条术语**不可逆丢失**，
    而且全程没有任何提示。

    现在：坏文件先改名成 `.broken`（保留证据），再返回空表并让调用方
    通过 log 看到这件事。调用方看到 `log` 就该提示用户去抢救。
    """
    p = Path(path)
    if not p.exists():
        return {}
    try:
        # 编码口径统一（审计 A2 P2-10）：旧代码严格 utf-8，带 BOM 或被
        # 写成 cp932 的术语表直接抛 UnicodeDecodeError，然后被下面的 except
        # 当成「文件损坏」改名成 .broken —— 一个完好的表被扔掉。
        txt, enc = _read_text_local(p)
        if enc == "utf-8/replace" and log:
            log(f"[术语] {p.name} 编码无法识别，按 utf-8/replace 读（可能含 U+FFFD）")
        obj = json.loads(txt)
    except Exception as e:
        bak = p.with_suffix(p.suffix + ".broken")
        try:
            p.rename(bak)
            where = f"，原文件已改名 {bak.name}"
        except Exception:
            where = "，改名备份失败"
        if log:
            log(f"[术语] 读取失败（{type(e).__name__}: {str(e)[:80]}）{where}；"
                f"本次按空表处理，新生成的术语会写到一个新文件里")
        return {}

    if not isinstance(obj, dict):
        bak = p.with_suffix(p.suffix + ".broken")
        try:
            p.rename(bak)
            where = f"，原文件已改名 {bak.name}"
        except Exception:
            where = "，改名备份失败"
        if log:
            log(f"[术语] 顶层不是对象（是 {type(obj).__name__}）{where}")
        return {}

    out: dict[str, str] = {}
    bad = 0
    for k, v in obj.items():
        if not k or not v:
            continue
        if not isinstance(k, str) or not isinstance(v, str):
            bad += 1
            continue
        out[k] = v
    if bad and log:
        log(f"[术语] 跳过 {bad} 条非字符串条目")
    return out


def save(path: str | Path, terms: dict[str, str]) -> None:
    """原子写：先写同目录临时文件再 os.replace。

    旧实现直接 `p.write_text(...)`，进程在写一半时被杀（主人点取消、
    机器断电）就会留下半个 json —— 下次 load 失败、术语全丢。
    `os.replace` 在同一文件系统上是原子的，外面看到的要么是旧内容
    要么是新内容，不会看到半截。
    """
    p = Path(path)
    # 写前校验（审计 A2 P2-2）：旧实现是 `{str(k): str(v) for ...}`，
    # 数字 42 被悄悄写成 "42"，None / 0 直接丢条目 —— 读写一个来回术语表
    # 就被静默改写了。这里不做类型转换，发现脏条目直接报错让人看见。
    bad = [(k, v) for k, v in terms.items()
           if not isinstance(k, str) or not k.strip()
           or not isinstance(v, str) or not v.strip()]
    if bad:
        raise ValueError(
            f"术语表里有 {len(bad)} 条不是「非空字符串 → 非空字符串」，拒绝写入："
            + ", ".join(f"{k!r}:{v!r}" for k, v in bad[:5]))
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + f".{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(terms, f, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(tmp, p)


def merge(base: dict[str, str], extra: dict[str, str]) -> dict[str, str]:
    """base（手工维护的）优先，extra 只补空缺。"""
    out = dict(base)
    for k, v in extra.items():
        if k not in out:
            out[k] = v
    return out
