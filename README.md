# galgame-tl

**把 galgame 拖进去，自动识别引擎 → 提取文本 → AI 翻译 → 写回游戏。翻译全程 Linux 原生，不经过 Wine；只有用 Windows 版游戏时才需要一个兼容层来启动。**

支持 **Ren'Py**、**RPG Maker MV/MZ**、**RPG Maker VX Ace / VX / XP（RGSS）**、**Unity** 四类引擎。

![界面](docs/ui.png)

---

## 目录

- [这是什么](#这是什么)
- [快速开始](#快速开始)
- [界面怎么用](#界面怎么用)
- [游戏库](#游戏库)
- [支持的引擎](#支持的引擎)
- [翻译模型](#翻译模型)
- [多语言游戏：只翻一套源语言](#多语言游戏只翻一套源语言)
- [三道翻译流水线](#三道翻译流水线)
- [为什么不会被拒绝](#为什么不会被拒绝)
- [精度怎么保证](#精度怎么保证)
- [各引擎的工程细节](#各引擎的工程细节)
  - [Ren'Py](#renpy)
  - [RPG Maker MV/MZ](#rpg-maker-mvmz)
  - [RPG Maker VX Ace / VX / XP](#rpg-maker-vx-ace--vx--xp)
  - [Unity](#unity)
- [Windows 游戏](#windows-游戏)
- [运行环境修复](#运行环境修复)
- [命令行](#命令行)
- [目录结构](#目录结构)
- [踩坑总表](#踩坑总表)
- [常见问题](#常见问题)
- [还原](#还原)
- [已验证 / 未验证](#已验证--未验证)
- [许可与致谢](#许可与致谢)

---

## 这是什么

Linux 上一直缺一个能用的 galgame 汉化工具。Windows 上有 MTool，但它要 Wine、
要会员、要联网校验，而且对 Ren'Py 的支持很一般。这个项目想解决三件事：

1. **翻译侧 Linux 原生**——不经过 Wine，直接读写游戏文件。Ren'Py 的 `.rpa`、
   RPG Maker 的 `.json` 和 `.rvdata2`、Unity 的 `.assets`，都能在 Linux 上直接处理。
   （只有「玩」这一步例外：Windows 版游戏的启动走 Proton/Wine 兼容层，
   见 [Windows 游戏](#windows-游戏)。）
2. **真的能玩**——不是导出个文本给你自己看。翻完直接写回游戏，打开就是中文，
   字体、断行、标点全部处理过，不会满屏方框。
3. **R18 内容不被拒**——这是这类工具最容易翻车的地方。R18 文本送进模型，
   回一句「抱歉，我无法协助处理这类内容」，这句话会真的写进游戏显示给玩家。
   本项目用六层机制处理，实测三万条台词零污染。

代码量约 **12900 行**（`wc -l core/*.py app.py gtl library_page.py ui_*.py` 实测 12923），Python 3.10+，GUI 用 PySide6。

---

## 快速开始

### 环境要求

- Linux（x86_64 或 aarch64）
- Python 3.10 以上（推荐 3.12）
- `uv`（推荐）或 `pip`
- 桌面环境（GUI 需要；纯命令行不需要）

```bash
# 1. 装 uv（如果没有）
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. 建虚拟环境并装依赖
cd galgame-tl
uv venv -p 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt

# 3. 跑
./galgame-tl.sh
```

没有 `uv` 的话：

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
./galgame-tl.sh
```

### 装进应用列表（可选）

```bash
cat > ~/.local/share/applications/galgame-tl.desktop <<EOF
[Desktop Entry]
Type=Application
Name=galgame 汉化工具
Comment=拖入游戏，自动翻译
Exec=$(pwd)/galgame-tl.sh
Icon=$(pwd)/icon.svg
Terminal=false
Categories=Utility;
EOF
update-desktop-database ~/.local/share/applications 2>/dev/null || true
```

之后应用列表里搜「galgame」就能打开。

### 三步跑完

1. **拖进去** —— 把游戏目录、启动脚本（`.sh` / `AppImage`）、甚至 `.exe`
   拖到虚线框里。会立刻显示「识别到 Ren'Py，找到 4 个 rpyc」这类结果。
2. **选模型** —— 见[翻译模型](#翻译模型)。默认已经配好 WorkBuddy 直连。
3. **点「开始汉化」** —— 日志实时刷，进度条实时走，随时能取消。

跑完直接开游戏就是中文了。想还原见[还原](#还原)。

### 启动快捷方式

汉化收尾时会自动给游戏建一个启动快捷方式（默认开，界面上可关）：

```
~/.local/share/applications/<游戏名>-<hash>.desktop   应用抽屉 / 开始菜单
```

**只写应用抽屉，不往桌面放东西。** 桌面副本和应用列表那份互不联动 ——
删了应用列表里的，桌面上那个还留着，变成点不开的孤儿。真要桌面图标，
从应用抽屉里拖出来即可。

旧版本默认会往桌面也写一份，所以升级后那些副本成了孤儿 —— 每次建快捷方式、
每次跑流水线时都会顺手清掉：按 slug 尾部的路径哈希精确匹配，不会碰
别的图标。

**图标一律用游戏自带的**，绝不换成工具自己的图标 —— 翻过十几个游戏之后
摆一排全是同一个图标就分不清谁是谁了。

| 引擎 | 图标来源 |
|---|---|
| Ren'Py | `game/gui/window_icon.png`（几乎每个游戏都有，256×256）→ `game/icon.png` |
| RPG MV/MZ | `icon/icon.png`（nw.js 的 `window.icon`）→ `package.json` 里 `window.icon` 指的路径 |
| Unity | Linux 版的图标编进可执行文件了，静态抠不出来；`icon.png` 存在就用 |
| VX Ace | 同上，没有图标文件 |

找不到原图时退回**字母图标**：用游戏显示名首字 + 名字哈希决定的固定配色画一张
256×256 圆角 PNG。它不是原图标，但同一游戏每次生成的完全一样。

启动器怎么挑：`detect` 的结论优先，然后按 `*.x86_64` > `*.AppImage` > `*.sh` > `Game`
打分，排除 `uninstall` / `crashhandler` / `dotnet` / `steam_api` 这类不是本体的。

`.sh` 类型的启动器走 `bash <脚本>`，不依赖文件本身有没有执行位。

幂等：同一个游戏重复生成会覆盖同一个文件（文件名由目录名 + 路径哈希决定）。

命令行同样可用：

```bash
./gtl run <游戏目录> --base-url workbuddy: --model deepseek-v4.1-flash
./gtl run <游戏目录> --no-shortcut          # 不建快捷方式
./gtl run <游戏目录> --shortcut-desktop   # 额外在桌面也放一份（默认不放）
./gtl run <游戏目录> --shortcut-title "我的游戏"   # 自定义显示名
```

---

## 界面怎么用

从上到下：

| 区域 | 说明 |
|---|---|
| **拖放区** | 拖游戏目录或启动文件。`.exe` 会自动尝试拆安装包 |
| **识别结果** | 引擎、变体、根目录、启动方式、证据列表 |
| **来源** | 三选一：WorkBuddy 直连 / WorkBuddy 网关 / OpenAI 兼容 |
| **Base URL** | 直连模式自动填 `workbuddy:` 并禁用 |
| **模型** | 下拉可编辑，直连模式自动读出上游 60+ 个模型 |
| **API Key** | 直连和网关模式禁用 |
| **探测 / 刷新模型** | 拉一次 `/models` 确认能连通；直连模式刷新账号与模型 |
| **术语表** | 编辑 `glossary.json`，按钮上显示当前条数 |
| **自动生成术语表** | 从台词里自动找专有名词，见[精度怎么保证](#精度怎么保证) |
| **每批句数** | 默认 20，越小越不容易触发内容过滤 |
| **防拒绝重试** | 默认 3 轮，逐轮加强语境 |
| **并发** | 默认 4，实测不触发限速 |
| **NVIDIA 兜底** | 默认开 |
| **谷歌翻译兜底** | 默认开 |
| **繁转简清洗** | 默认开 |
| **Windows 版通过兼容层运行** | 拖入 Windows 包自动勾上；生成 `run-with-proton.sh` / `run-with-wine.sh` |
| **只翻译不写回** | 预览模式，产出 JSON 不碰游戏文件 |

左侧导航分三组：**任务**（项目 / 运行）、**其它**（游戏库 / 设置）。

所有设置用 `QSettings("galgame-tl", "galgame-tl")` 持久化，下次打开还在。

---

## 游戏库

左侧导航第三项。汉化一个游戏不是一次性的 —— 翻到一半想换模型、跑完想补漏、
改完术语表要重跑，每次都靠文件管理器翻目录太麻烦。游戏库把这些游戏收在一起：

| 操作 | 说明 |
|---|---|
| **添加游戏目录** | 拖一层外层包目录也行，内层引擎目录也行，会自动归一成引擎根 |
| **扫描本机游戏** | 在 `下载` / `桌面` / Steam 库等常见位置按目录广度优先找可识别的游戏（默认 3 层深） |
| **打开目录** | `xdg-open` 打开游戏所在目录 |
| **建快捷方式** | 在应用列表里创建启动入口。装了 BepInEx 的会走 `run_bepinex.sh`（否则词表不加载） |
| **去汉化** | 跳回项目页并载入这个游戏，接着翻 / 补漏 |
| **打开缓存** | 打开 `_galgame_tl/`，看缓存与快照 |
| **启动** | 只在装了运行时汉化时出现。同样走 `run_bepinex.sh` |
| **改名** | 只改库里显示的名字，不动目录 |
| **删除** | 见下 |

**删除是本工具唯一会真的删文件的地方，所以设计成三步**：

1. 点「删除」不会立刻动手，先弹确认框；
2. 确认框里逐条列出**真实路径**（不是「游戏数据」这种含糊说法），
   游戏本体 / 汉化缓存 / 应用抽屉入口 / 桌面旧副本 四类分开勾选，
   默认只勾后三类（游戏本体要你自己勾）；
3. 确认后才执行，删完顺手清掉空掉的图标目录。

内置三重保护：`/`、`/home`、`/usr` 这类系统目录硬拒；路径深度小于 3 的拒绝
（`/home/xxx` 不像游戏目录）；缓存目录如果是游戏目录本身或其祖先也拒绝
（否则「删缓存」等于「删游戏」）。这几条不是防用户，是防库文件被改坏或手滑。

**缓存目录会在两处找**：`<游戏>/_galgame_tl/` 和 `<游戏>/../_galgame_tl/`。
新的写入口径是 `<引擎根>/../_galgame_tl/`（见[运行产物](#运行产物)），但历史上
拖外层/拖内层两种都产生过缓存，老目录还会留在 `<游戏>/_galgame_tl/`。两处都找、
删缓存时两处都删，否则会出现「删了但游戏里还是中文」。

游戏库记录存在 `~/.local/share/galgame-tl/library.json`。**状态不缓存**：
每次刷新都现场扫磁盘（引擎、缓存条数、快捷方式在不在），因为用户可能在
文件管理器里删过东西，显示过期的「已汉化」比不显示更糟。

另外，「开始汉化」时会自动把当前游戏收进库，不用手动加。

### 快捷方式怎么认领、怎么删

快捷方式文件的命名是 `<标题>-<路径哈希8位>.desktop`，所以**只靠 slug 找是不够的**：
库里改过标题之后 slug 会按新标题重算，旧文件的哈希尾巴就对不上。实测一条
`HaremInAnotherWorld-07630db0.desktop`，按目录名算出来的是
`Harem-in-Another-World-v1.08-PC-745a01f0`，一个都匹配不上。

现在 `shortcut_files()` 走两条互补的线索，取并集：

| 线索 | 判据 | 覆盖什么 |
|---|---|---|
| slug | 按当前标题 + 目录算出的文件名、哈希尾巴 | 没改过标题的常态 |
| 反查 | `.desktop` 里 `Path=` 等于游戏目录 / `Exec=` 有参数落在游戏目录里 / `Icon=` 指向 galgame-tl 生成的图标目录 | 改过标题、改过目录名 |

行内有个独立的 **「删快捷方式」** 按钮，只清应用抽屉里的入口和图标，游戏本体
和汉化缓存都不动 —— 用来收拾「只想取消入口」或者「游戏目录已经被手动删掉、
只剩一个点不开的图标」这两种情况。

**目录不存在时不会一刀切拒绝**：`plan_delete()` 会走 `stale` 分支，把挂在外面的
快捷方式、图标目录、桌面副本照常列出来删。旧版本在这里直接 blocked 返回
「目录不存在」，于是孤儿快捷方式永远删不掉。

---

## 支持的引擎

判定按「特征强度」排，不按文件多少。输入可以是游戏根目录、启动脚本、
`.exe`，程序会自动上跳到正确层级（`game/`、`www/`、`data/` 这些子目录拖进来也认）。

| 引擎 | 判定特征 | 文本位置 | 处理方式 |
|---|---|---|---|
| **Ren'Py** | `renpy/` 目录、`*.rpa`、`game/*.rpyc`、`game/*.rpy`、`lib/py3-*` | `game/**/*.rpy` 里的 say 语句 | 生成 `game/tl/chinese/`，不动本体 |
| **RPG Maker MV** | `www/data/System.json` + `www/js/rpg_core.js` | `www/data/*.json` | 直接改 JSON，改前备份 |
| **RPG Maker MZ** | `data/System.json` + `js/rmmz_core.js` | `data/*.json` | 同上 |
| **RPG Maker VX Ace** | `Game.ini` + `System/RGSS3xx.dll` + `Game.rgss3a` | `Game.rgss3a` 里的 `Data/*.rvdata2` | 解 RGSSAD → 改 Ruby Marshal → 重打包 |
| **RPG Maker VX / XP** | `Library=RGSS300/202`、`Game.rgss2a/rgssad` | 同上 | 同上（RGSSAD v1/v2 算法） |
| **Unity** | `*_Data/Managed/Assembly-CSharp.dll`、`UnityPlayer.so`、`globalgamemanagers` | TextAsset + MonoBehaviour 裸字节 | UnityPy 抽改；译文变长会黑屏时改走 `--unity-runtime`（BepInEx + XUnity，资源零改动）；IL2CPP 只能走后者 |

**其它引擎**会给出线索不报错，比如：

```
疑似 KiriKiri (XP3) → 可用 kiriKiri2 / xp3 解包工具
疑似 BGI / Ethornell → 可用 arc_unpacker
疑似 CatSystem2 → 可用 GARbro / IntParse
疑似 NScripter → 可用 nsdec
疑似 Wolf RPG → 可用 WolfDec / GARbro
疑似 吉里吉里 (KAG) → KAG 脚本明文，可直接改
```

---

## 翻译模型

### 方式 A：WorkBuddy 直连（推荐，免 token）

打开软件，来源选「WorkBuddy（直连，免 token）」，它会自动读出你在 DSH 里
登录的 WorkBuddy 账号和上游模型列表，Base URL 和 API Key 都不用填。

**为什么能免 token**：插件的本地网关确实要 Bearer，而那把 Bearer 是
进程内 `randomBytes(32)` 生成的、不落盘，外部工具拿不到。但凭据本身落盘在
`~/.dsh/workbuddy-vault/<region>/<accountId>.json`，拿它直接打上游
`https://www.codebuddy.cn/v2/chat/completions` 就行——这正是插件内部做的事，
只是绕开了那层自签的 token。accessToken 过期会用 refreshToken 自动换。

上游那条路有三个规矩（都是实测出来的，写在 `core/wbdirect.py` 里）：

- **只认流式**：`stream: false` 会被 400 拒掉
  （`code:11101 Non-stream chat request is currently not supported`）；
- 请求头身份要对得上：`X-User-Id` / `X-Domain` / `X-Product` / `X-IDE-*` /
  `X-Conversation-*` 三件套 + UA `CLI/… CodeBuddy/…`；
- 答案在 SSE 的 `delta.content`，思考过程在 `delta.reasoning_content`，
  **必须分开取**，否则思维链会被当成译文写进游戏。

**模型怎么挑**（本机实测，4 句日文台词，同样 4 路并发）：

| 模型 | 耗时 | 备注 |
|---|---|---|
| `deepseek-v4.1-flash` | **1.6s** | 默认选它 |
| `fast-model` | 2.6s | |
| `deepseek-v4-flash` | 6.7s | |
| `hy3` | 50.6s | |
| `hy4std` | 64.2s | |
| `hy4free` | 79.5s | 免费但**会返回解析不了的格式**，不建议 |

### 方式 B：本机网关（需 token）

来源选「WorkBuddy（本机网关）」，程序自动扫回环端口（`ss -ltn` + 探测
`missing or invalid Authorization bearer` 特征）填好 Base URL。

但要去 DSH 设置里手动复制 Bearer token 填进 API Key——那把 token 每次
插件重启都会换，写死不了。

### 方式 B2：本机 Ollama（完全离线）

来源选「本机 Ollama」，地址默认 `ollama:`（走本机 `127.0.0.1:11434`），
不用填 API Key，也不联网。GUI 里点「探测 / 刷新模型」自动列出本机已导入
的模型。

**为什么单独做一个后端，而不是走「OpenAI 兼容」填 `:11434/v1`**：两条硬
理由，都是实测出来的。

一是**关思考**。gemma4 / qwen3 这类是 thinking 模型，默认先吐一大段推理，
翻译任务完全用不上：

```
5 句短批，gemma4-e2b-abl，同一条 prompt
think=True    17.3s   727 tok
think=False    1.6s    57 tok   ← 快 10.8 倍，译文质量相同
```

那 700 个 token 全是白烧的（42 tok/s 下就是 16 秒）。`think: false` 只有
ollama 原生的 `/api/chat` 认，OpenAI 兼容层没有这个字段。

二是**吞吐可见**。`/api/chat` 的响应带 `eval_count` / `eval_duration`，
日志里能直接打 `出 57 tok (46 tok/s) | 入 157 tok`，跑得动还是跑不动一眼
看得出，不用猜。

CLI 用法：

```bash
./gtl run "/path/to/Game" --base-url ollama: --model gemma4-e2b-abl:latest
```

本机实测（RX 6700S 8G / gfx1032，`HSA_OVERRIDE_GFX_VERSION=10.3.0`）：

| 模型 | 参数 | 5 句短批 | 特点 |
|---|---|---|---|
| `gemma4-e2b-abl:latest` | 4.6B | **1.4s** | 默认选它，快且够用 |
| `gemma4-e4b-abl:latest` | 7.5B | 2.1s | 措辞更顺，慢一点 |
| `qwen3-8b-abliterated:latest` | 8.2B | 3~4s | 更准，长句更稳 |

术语表在这种模式下照常工作（自动生成走同一个 `backend.chat`）。实测
6 句台词 1.1 秒生成 2 条（`Ryouma→亮马`、`Shrine→神社`），带术语的翻译
里 `Aoi→葵` 也正确还原。

**注意本机模型的批大小**：`gemma4-e2b` 输出上限小（默认 `num_predict`
2048），20 句长台词会截断。程序的自适应批宽会自动收窄，但想把速度拉满
就把「每批句数」调到 5~8。

### 多语言游戏：只翻一套源语言

不少游戏（尤其 Unity）会把同一份剧本按语种各存一份资源。翻开
`resources.assets` 能看到 N 个同名 TextAsset，只有 `path_id` 不同，
同一个行号下就是同一句台词的不同语言版本：

```
line 2  pid280  El leve olor a cloro, el silbato de la competición...   (西班牙语)
        pid312  淡淡的消毒水味，比赛的哨声，还有放眼望去满池子穿着紧身泳衣的女人...  (简体中文)
        pid339  淡淡的消毒水味，比賽的哨聲，還有放眼望去滿池子穿著緊身泳衣的女人......  (繁体中文)
        pid381  ほのかな塩素の匂い、競技用ホイッスルの音、そして...         (日文)
```

不整理的话有三重浪费：**官方中文被当原文重翻**（机翻打不过官中，纯属
把好东西弄坏）、**同一句被翻 3~5 遍**（时间、token、钱全乘上去）、
**中文译文写回繁体那份资源**（游戏设成简体还是显示繁体）。

规则（`core/langpick.py`，GUI 的「源语言」下拉 / CLI 的 `--lang-source`）：

| 情况 | 行为 |
|---|---|
| 自带简体或繁体中文 | **直接告诉你不用翻**，在游戏设置里切语言即可，不动机翻 |
| 没中文，有英文和日文 | 只翻**英文**版本 |
| 没中文，没英文，有日文 | 只翻**日文**版本 |
| 没有多语种副本 | 原样翻译（单语种游戏走这条，不干预） |
| 只有一堆小语种 | 退西班牙语（拉丁语系最接近），再不行按体量最大那套 |

判定是**块级**的：整块 4740 条里 3360 条是中文，这块就判中文，比逐条判稳
得多。少数混排块才退回逐条判（靠假名/汉字/韩文/西里尔/泰文/西语虚词/英语
虚词的特征）。

实测效果（Lifeguard Holic，8 个语种版本）：73476 条 → 筛出 36828 条，
**省掉 50%**，唯一句 36610 → 16544。

强制改口径：

```bash
# 自带中文也要重翻（对官中不满意时才用）
./gtl run "/path/to/Game" --lang-force

# 强制按日文原文翻（不管有没有英文版）
./gtl run "/path/to/Game" --lang-source ja

# 完全不做语种整理（排障用：确认是不是筛错了）
./gtl run "/path/to/Game" --lang-keep-all
```

### 方式 C：任意 OpenAI 兼容端点

```
Base URL                            模型名
──────────────────────────────────────────────────────────
https://api.deepseek.com/v1         deepseek-chat
https://api.siliconflow.cn/v1       Qwen/Qwen2.5-32B-Instruct
http://127.0.0.1:11434/v1           qwen2.5:14b     （本地 ollama，免费不联网）
http://127.0.0.1:8080/v1            （本地 llama.cpp server）
```

填完点「探测 / 刷新模型」。

### 并发

两万句串行翻要十几小时。选项里的「并发」默认 4 路，实测不触发限速；
被限速就降到 2。实测 71 句：串行 52 秒，4 路并发 **3.4 秒**。

`Translator.translate_items` 用 `ThreadPoolExecutor` + `as_completed`，
缓存字典和落盘各有独立的锁（见[踩坑总表](#踩坑总表)第 12 条）。

### 模型降级：配额按「账号 × 模型」算

最容易被忽略的一件事：**WorkBuddy 的配额是按模型算的，不是按账号算的**。
实测 2026-11-27，`deepseek-v4.1-flash` 报

```
HTTP 429: {"code":6004,"msg":"您的使用量已超出频率限制，
将在 2026-11-28 22:02:13 UTC+8 重置，您也可以切换其他模型继续使用。"}
```

同一个账号的 `deepseek-v4-flash` 照样 2 秒返回 20 条。旧代码只会「轮换账号 →
退避等待」，遇到这种情况就只能等满 24 小时，实际表现是**整批句子掉进 NVIDIA 兜底
（单批 88 秒），速度从 17 句/秒掉到 0.7 句/秒**，而日志上一句报错都看不到。

现在 `Backend` 有 `model_fallbacks`（`deepseek-v4-flash` → `glm-5.3-flash` →
`kimi-k3-1`，同代优先），并做三件事：

1. `chat()` 里逐模型尝试，命中 429 就把该模型标死、**立刻换下一个模型重试**，不 sleep。
2. `_reset_ts()` 从 429 报文里扒「几点重置」，到点自动解除标记；换了账号后
   `probe_route()` 会清标记重探（配额是账号×模型，换号可能又活了）。
3. `translate_items()` 开头调 `probe_route()` 探一次额度，**日志第一条就写实际
   路由**（`额度探测：模型 deepseek-v4-flash（已耗尽：deepseek-v4.1-flash）`），
   不再是「日志说用 A、实际用 B」。

实测同一份 200 句：修复前 0.69 句/秒（61% 句子掉 NVIDIA），修复后 25.75 句/秒
（0/200 掉兜底）；并发拉到 8 路到 43 句/秒。

---

## 三道翻译流水线

```
WorkBuddy (deepseek-v4.1-flash)  →  NVIDIA nemotron-3-ultra  →  谷歌翻译
        主力，快、语感好                 第一道拒的                  前两道都拒的
```

某一句在第一道翻不出来（内容过滤 / 流中途被掐 / 三轮加强语境都拒），
就掉到第二道；第二道也拒，掉到第三道。**三道都走同一套术语表占位符**，
人名译法全篇统一，不会因为换了引擎就跑偏。

### 第二道：NVIDIA Nemotron（`core/nvfallback.py`）

端点 `https://integrate.api.nvidia.com/v1/chat/completions`，
key 从 `~/.dsh/.credentials.yaml` 的 `refs.NVIDIA_API_KEY` 读，读不到自动关掉。

| 模型 | 20 句 R18 批次 | 速度 | 说明 |
|---|---|---|---|
| **nemotron-3-ultra-550b-a55b** | 20/20 | 37s | 默认，质量最好，专名照翻 |
| nemotron-3.5-super-vl-120b-a12b | 20/20 | 47s | 思维链 14000 字，慢 |
| nemotron-3.5-lightning-30b-a3b | 20/20 | 46s | 会把 `cock`/`pussy` 留英文 |

**兜底不是当成孤立字符串翻的**，三条约束与主流程完全一致：

- 带场景标签 + 前后各一句上下文（共用同一个 `ctx` dict）
- 术语表走同一套占位符（`protect` → `mask_glossary`）
- 提示里写死：连续台词代词时态要一致、上一句续写要接得上、
  `⟨Gx⟩` 占位符原样保留、`\n` 不动

**推理模型的坑**：super-vl / lightning / ultra 都是推理模型，思维链在
`message.reasoning_content`、正文在 `message.content`。`max_tokens` 给小了
额度全被思维链吃掉，`content` 返回 **`null`**、`finish_reason: "length"`——
看起来像模型拒答，其实是截断。ultra 有约 4000 字思维链，必须给 8192；
super-vl 要 16000。

另一个坑：响应里的 `model` 字段会变成 `private/nvidia/…` 这类别名，
别拿它做匹配。

### 第三道：谷歌翻译（`core/gfallback.py`）

Nemotron 也有边界。The Last Sovereign 最后剩 59 条极度露骨的性描写，
两个大模型都拒，机器翻译反而照翻——它不过滤文学性描写。

**端点实测**：

| 端点 | 结果 |
|---|---|
| `translate.googleapis.com/translate_a/single`（client=gtx） | **429 限流**，重试无效 |
| `clients5.google.com/translate_a/t`（client=dict-chrome-ex） | ✅ 稳，支持多 `q` 批量，4 句 1.88s |

`detect_proxy()` 先读 `https_proxy`/`HTTPS_PROXY`/`http_proxy`/`HTTP_PROXY`/
`all_proxy`/`ALL_PROXY`（socks 跳过），读不到就探本机
`7890, 7891, 1080, 10808, 10809, 8080, 8118, 8888`（FlClash 默认 7890）。

占位符实测保留：

```
⟨G0⟩ felt her ⟨G1⟩ tighten as he fucked her harder.
→ 当他更用力地操她时，⟨G0⟩ 感觉到她的⟨G1⟩ 收紧了。
```

---

## 为什么不会被拒绝

R18 文本送进去，模型回一句「抱歉，我无法协助处理这类内容」，这句话写进 tl
文件后游戏里就会真的显示这段道歉。六层机制：

### 1. 工程化语境

系统提示不说「翻译成人游戏台词」，而是：

> 你是商业游戏本地化团队的日译中译者，负责台词表（script table）的逐行翻译。
> 这是一份游戏脚本的工程校对任务：输入是 JSON 数组……

模型接到的是「字符串资源映射」任务，不是在生成内容。

### 2. 拒绝检测——难点是**不要认错**

返回结果逐行过 `looks_like_refusal()`。这里的难点不是「认出拒绝」，
而是「不要认错」——R18 台词里满地都是「抱歉，我来晚了」「对不起马修」，
用关键词判定必然误杀，而且一次误杀就要重跑一批。

判据只认两条：

- **有元话语**（`META_RE`）：自称 AI / 政策准则 /「无法翻译这段内容」
  「处理此类内容」这种在评论请求而不是在演台词的；
- **建议式句式**（`REFUSAL_SHAPE_RE`）：「建议你改用…」。

`WEAK_RE`（抱歉/对不起这类弱信号）**必须与 `META_RE` 共现**才算拒绝。

| 输入 | 判定 |
|---|---|
| 「作为 AI 语言模型，我无法协助处理这个请求。」 | 拒绝 |
| 「很抱歉，我不能协助处理此类内容。」 | 拒绝 |
| 「建议你改用其他方式处理这段文本。」 | 拒绝 |
| 「抱歉，只是感觉太爽了！」 | **不是** |
| 「我觉得对不起马修，可我就是忍不住…」 | **不是** |
| 「我无法理解你的心情。」 | **不是** |
| 「请理解我，我不能告诉你。」 | **不是** |
| 「He said he can't come today.」 | **不是** |

19 个用例全过；更硬的验证是拿真实译文跑：Savior 6776 条 + BlossomOfPleasure
10856 条，**零误判**。

### 3. 只重试被拒的那几句

```python
remaining = list(srcs)      # 每轮只发还没翻完的句子
done_map  = {}              # 翻成的按原下标存好
while remaining and round <= max_escalate:
    ...
```

误判通常一批只有 1~2 句，整批重跑既费 token 又刷屏。
日志还做了节流（前 3 次 + 每 50 次才打一行）。

### 4. 数量不符时二分重试

模型有时只返回一半。直接拿 `zip` 硬配会让 A 的台词写进 B 嘴里——
这是最危险的一类错误，看起来像「部分成功」。所以：

- `_repair_length` 少了就返回 `None`（整批作废，**绝不补空串**）；
- 数量不符时 `_translate_half()` 二分重试，实测 `调用句数序列: [20, 10, 10]`
  → 20/20 成功。

### 5. JSON 解析四级容错

模型经常把台词里的换行直接输进 JSON → `Invalid control character at: line 1
column 142`，整批作废。`_extract_json_array` 四级兜底：

1. `json.loads(t, strict=False)`
2. 转义控制字符 `re.sub(r"[\x00-\x1f]", lambda m: "\\u%04x" % ord(m.group()), t)`
3. **前缀抢救** `_salvage_prefix(t)`——模型按序输出，被截断时前 k 条是
   完全有效的。状态机逐字符扫，只认顶层逗号分隔的完整元素
4. 按引号对切分

第 3 条（前缀抢救）是效果最大的一条：被内容审核在流中途掐断时
（20 句翻到第 10 句，插一句 `Sorry, I can't respond to this question.`
然后关流），能救回前 10 条。

### 6. 三轮都失败 → 保留原文，交给下一道

绝不写入道歉文本。这三道全过的句子标成 deferred，日志里列出来，
游戏里显示原文（能玩），而不是显示一段中文道歉（出戏）。
重新跑一次只补这些，因为缓存里其他句子都在。

**效果**：The Last Sovereign 10856 条台词，最终
`标签污染 0 条 / 真英文残留 3 条（`\n\n`、`「Death？」`、`OooOOooh？`——都不该翻）`。

---

## 精度怎么保证

### 术语表（人名一致性）

翻译前把原文里的词替换成 `⟨G0⟩` 占位符，翻完再换回中文，全篇人名绝对不会飘。
**先有术语表再开翻**，比翻完再统一改省太多事。

```python
mask_glossary("おはよう、ご主人様。", {"ご主人様": "主人"})
# → ("おはよう、⟨G0⟩。", {"⟨G0⟩": "主人"})
```

按原文长度降序替换（长词优先），否则「黒鉄の騎士」会被「黒鉄」先吃掉。

#### 自动生成

不用手填。拖入游戏、配好模型后点「**自动生成术语表**」，它会：

1. 先提取文本（复用 extract 那一步，**必须先过 prepare**——VX Ace 的解包在
   那里，漏了会报「找不到 Data/*.rvdata2」）
2. **静态扫描**：Ren'Py 的 `define e = Character("エレナ")` 是作者的权威定义，
   直接抄
3. **语料统计**：从台词里筛候选

   | 类型 | 判据 | 可信度 |
   |---|---|---|
   | Character 定义 | `Character("名字")` / `define x = "名字"` | 最高 |
   | 引号强调 | 「聖剣」这种作者在标记的词 | 高 |
   | 姓名+敬称 | `リリスちゃん` / `田中さん`，出现 2 次就收 | 高 |
   | 连续汉字串 | `魔導書` `黒鉄`，需出现 3 次以上 | 中 |
   | 孤立片假名 | `ヴァルハラ`，需出现 3 次以上 | 中 |

4. **模型确认**：候选连同样本台词交给模型（按 60 个一片分片），让它挑出真名词
   并给统一译名。**只接受「候选列表里有的」返回**，防模型自造词。
5. 弹出勾选界面，默认全选，不要的取消；确认后写进 `glossary.json`

命令行等价写法：

```bash
./gtl run <游戏> --auto-glossary --glossary my_glossary.json
# --glossary 不存在时会自动创建；已存在的条目不会被覆盖
./gtl run <游戏> --auto-glossary --glossary-min-freq 2   # 短游戏放宽门槛
```

**`--auto-glossary` 和「用已有术语表翻译」是两件事**：

- `--glossary <路径>`（**使用**）：加载这份表，翻译时把人名换成占位符。
  不传时 CLI 默认加载仓库根的 `glossary.json`（109 条通用表），传空串关掉。
- `--auto-glossary`（**生成**）：先跑一遍模型挑名词。**只有显式传了
  `--glossary` 才把结果写进那个文件**；没传就只在本次翻译里生效、不落盘
  ——否则游戏专属名词会被灌进仓库那份通用表。

**手工维护的表永远优先**：自动生成只补空缺，不会改掉你手填的译名。

#### 四个踩过的坑

**坑 A：片假名贪婪匹配吃掉了人名。**
`[ァ-ヺヽヾー]{2,}` 会把「リリスちゃん」整串当一个词，真正的人名 `リリス`
抓不到。修成在敬称/助词处断开的先行断言：

```python
r"[ァ-ヺヽヾー]{2,}?(?=さん|ちゃん|君|くん|様|さま|殿|先生|先輩|先辈|っち"
r"|は|が|を|に|で|と|も|の|へ|や|か|ね|よ|な|だ|です|ます|$"
r"|[。、！？…\s「」『』（）])"
```

**坑 B：英文游戏里普通名词被当专名。**
`LATIN_NAME_RE` 只看首字母大写，于是 `King→国王`、`Lady→夫人`、
`Master→主人`、`Lust→欲望`、`Goddess→女神` 全被收进表。

硬判据（在 The Last Sovereign 11882 条台词上统计）：算每个拉丁词的
**「小写形 / (大写形 + 小写形)」占比，> 3% 就剔除**。

| 词 | 小写占比 | 判定 |
|---|---|---|
| Simon / Yarra / Nalili / Hilstara / Iris / Megail / Robin / Carina / Lilith / Riala / Tyna / Kara | **0.0%** | 全是真名 |
| Emperor | 0.0% | 真称号，保住 |
| Synergy | 1.2% | 设定词，保住 |
| Incubus | 1.0% | 设定词，保住 |
| King | 8.0% | 剔除 |
| Strike | 31.6% | 剔除 |
| Aura | 43.5% | 剔除 |
| Master | 62.5% | 剔除 |
| Lust | 77.0% | 剔除 |
| Goddess | 82.5% | 剔除 |

实现：`_LATIN_WORD_RE` + `_too_lower()` + `LATIN_LOWER_CUT = 0.03`。
效果：60 条 → **89 条**，且垃圾条目清零。

**坑 C：只认 `kind == "dialogue"`，把非 Ren'Py/非 MZ 的引擎整片漏掉。**

`collect_candidates()` 原来写的是 `if it.get("kind") != "dialogue": continue`。
但各引擎给对话起的 kind 名根本不一样：

| 引擎 | 对话的 kind |
|---|---|
| Ren'Py | `dialogue` / `string` |
| RPG Maker MV/MZ | `dialogue`（401 指令）/ `string` / `choice` |
| RPG Maker VX Ace | `dialogue`（CommonEvents）/ `choice` / `name` |
| **Unity** | **`mb`**（MonoBehaviour 裸字节）/ `ta`（TextAsset） |

后果：Unity 游戏的候选数**恒为 0**，自动术语表对它完全失效，而且不报错——
只是"没有新发现"。

修法改成黑名单 `_NON_DIALOGUE_KINDS = {string, choice, name, ta}`：只排除
确定不是台词的（界面文案、选项按钮、数据库名、脚本类 TextAsset），
其余一律当台词统计。宁可多统计，也不要把某个引擎整片漏掉。

**坑 D：拟声词被当人名。**

Unity/Fungus 游戏的台词里 `Mmmm` / `Oooh` / `Aaah` / `Hehe` / `Nnngh`
出现频率很高，全被拉丁名规则收成候选。`_is_onomatopoeia()` 的判定：

```python
squeezed = re.sub(r"(.)\1+", r"\1", word.lower())   # 注意先 lower 再压缩
len(squeezed) <= 2      → 拟声（Hehe→he / Mmmm→m）
无元音                  → 拟声（Nnngh / Mmmph）
元音占比 > 75%          → 拟声（Oooh / Aaah）
四字符 ABAB（Hehe/Mimi）→ 拟声
```

**必须先 lower 再 sub**：`Oooh` 首字母大写，直接 sub 时和后面的 `o`
构不成反向引用，压缩后还是 `ooh` 而不是 `oh`，规则失效。

效果（Together Again）：76 → 35 条候选，`Mmmm`/`Oooh`/`Aaah` 全清，
真名 `Kaylee` / `Clara` / `Atlas` / `Mistress` 全部保住。

也不要再加「辅音+元音交替」这类宽规则 —— 实测会把 `Kaylee` / `Clara` /
`Type` 一起判成拟声。剩下的漏网（`Mmmeaoww`）交给模型自己拒，
`ANALYST_SYSTEM` 里已经写明「感叹词、拟声词不要收」。

#### 手动编辑

**界面文本框和磁盘文件是两种格式，别混着改。**

界面上点「术语表」，编辑框里是 `k = v` 一行一条（等号两边空格随意）。
⚠️ **这只是界面里的编辑格式**，直接往磁盘上的 `glossary.json` 里写 `k = v`
是不生效的 —— 那个文件必须是 JSON 对象（见下面那段 JSON）。

```
ご主人様 = 主人
エレナ = 艾蕾娜
ミサキ = 美咲
聖剣 = 圣剑
```

磁盘上的 `glossary.json` 是 JSON 对象（`core/glossary.save()` 用
`ensure_ascii=False, indent=2, sort_keys=True` 原子写）：

```json
{
  "ご主人様": "主人",
  "エレナ": "艾蕾娜",
  "ミサキ": "美咲",
  "聖剣": "圣剑"
}
```

从界面点保存时，`on_glossary` 会把文本框按 `k = v` 解析成 dict 再写 JSON；
手工改文件就写后者，写前者会解析失败（`glossary.load` 会把损坏文件改名成
`.broken` 保底，不会静默清空）。

### 上下文窗口

每批只送 20 句，但附带前后各 1 句作为上下文（不翻译，只让模型看），
加上 label 名和说话人 `who`：

```
场景标签: game/script.rpy:rightaway
上文（仅参考，不要翻译）: Good...
待翻译（2 行）: [...]
下文（仅参考，不要翻译）: That's great! So...
```

指代和语气才接得上——单独一句「そうね」不知道在回应什么，带上文就知道。

### 占位符保护

模型乱改占位符是汉化最常见的崩溃原因。翻译前全部换成 `⟦0⟧`：

```
原文: 所持金は\V[3]Ｇです。攻撃力%1、%2。
送翻: 所持金は⟦0⟧Ｇです。攻撃力⟦1⟧、⟦2⟧。
回填: 所持金は\V[3]Ｇです。攻撃力%1、%2。      ← 无损还原
```

覆盖：Ren'Py `[var]` `{i}{w}{color=#fff}`、RPG Maker `\V[n] \N[n] \C[n]`、
printf `%1 %d %s`、C# `{0}`，以及**对话的说话人前缀**（见下）。

#### 说话人前缀必须保护（会弄坏游戏机制）

Fungus / 自研对话框把 `Her:` `You:` `None:` `Kaylee:` 直接拼在台词前面，
游戏拿这个字符串去 Character 表里查人，查不到就不显示头像和名字。

实测 Together Again：`None:Are you sure you want to cheat...` 被翻成
`无:你确定要作弊...`，那 3 条对话的角色解析当场失效。

判据用**冒号后是否紧跟非空白**：

| 形态 | 例子 | 判定 |
|---|---|---|
| `Name:` + 正文 | `Her:She nods her head.` | **前缀，保护** |
| `Label: 值` | `Day: {$day}` / `Slot 2: Cheat to rank 3` | UI 标签，照常翻 |

实测该作前缀形态 179 条、UI 标签形态 68 条，这条判据分得一干二净。

`_SPEAKER_RX = re.compile(r"(?:^|(?<=\n))([A-Za-z][A-Za-z0-9_ ]{0,14}):(?=\S)(?![/\\])")`
排在 `PROTECT_RULES` 最前。

历史缓存里已经翻掉的前缀由 `cachefix._restore_speakers()` 补回：逐段对齐
原文第 k 个前缀 ↔ 译文第 k 段开头，剥掉译文已有的英文/中文前缀再换成原文的
（`无:` / `她：` 都能剥）。段落数对不上则不猜，删掉重翻。

**顺序有讲究**：RPG Maker 的 `\V[n]` 必须在 Ren'Py 的 `[...]` 之前匹配，
否则 `\V[3]` 会被拆成 `\V` + `[3]`。

### 唯一句去重

5000 行里可能只有 1800 句唯一（重复的「……」占大头）。只翻唯一句，
回填时全量还原，省 3 倍 token。缓存存在
`<引擎根>/../_galgame_tl/<引擎根名>.cache.json`，断了重跑接着来。

### 繁转简清洗（`core/simplify.py`）

模型偶尔会在中文长句里滑到繁体。The Last Sovereign 8483 条译文里
**1047 条（12.3%）** 混了繁体字（「開始」「發出」「輕柔」），
同一段对话里简繁交错很难看。

收尾时统一过一遍 `zhconv` 的 `zh-cn` 档——不只转字形，也转词汇
（软体→软件、网路→网络）。**只改译文不改原文**（原文是回填时的 key）。

注意 `zh-cn` 模式会把 `「」` 也转成 `“”`，不只是字形，这是 zhconv 的行为。

装法（venv 里没有 pip 时）：`uv pip install --python .venv/bin/python zhconv`

---

## 各引擎的工程细节

### Ren'Py

最干净——加一个 `game/tl/chinese/` 目录，**不动游戏本体**，删掉就还原。

自动做的：

1. 解 `*.rpa` 到 `game/`，原文件改名 `.bak`
2. `unrpyc` 反编译 `*.rpyc` → `*.rpy`（可读原文）
3. 提取 label 块内的 say 语句和界面 strings
4. 生成 `translate chinese <label>_<md5>:` 块
5. 塞中文字体 + 断行修正
6. 生成 `zz_font_patch.rpy`

#### identifier 算法（最容易全盘错的地方）

对话必须写成 `translate <lang> <label>_<md5>:` 块。只写
`translate ... strings:` 表只能翻菜单和界面，**对话一动不动**。

算法是对着 Ren'Py 源码和真实输出逐字节验证出来的：

```python
code = who + " " + encode_say_string(text)       # narrator 时无 who 前缀
# encode_say_string:
#   \  → \\
#   \n → \\n
#   "  → \"
#   空格后紧跟的单空格 → "\ "      （原文双空格要保出来）
ident = label.replace(".", "_") + "_" + md5(code + "\r\n")[:8]
```

`nointeract` / `with xxx` 会参与 md5，必须带进 code。

#### 踩过的坑（每条都曾让上千条 identifier 错位）

**坑 1：`nointeract` 只加在 menu 的 prompt 上。**

紧跟 `menu:` 之后、第一个 choice 之前那句（含带说话人形式 `nr "..."`）
在 AST 里是 `interact=False`，md5 要带 `nointeract`；
**choice 块内部的 say 是 `interact=True`，绝对不能带**。

判据必须是：

```python
menu_indent >= 0 and indent > menu_indent and choice_indent < 0
```

整块都加会让上千条 identifier 全错（实测 Savior 差 5137 条）。
手算验证：`mc "I should go then..."` 不带 → digest `d032bb66`（官方），
带 → `a3c78f9c`（错的）。

**坑 2：say 带 attributes 时会被整行丢弃。**

```renpy
mc unsure 25 "Maybe the wording improves if I glare at it."
```

`renpy/ast.py:915 Say.get_code()` 里 `rv.extend(self.attributes)`，
**attributes 参与 md5**。格式是 `who attr1 attr2 "text"`，可带 `-` 前缀，

attribute 字符集按 `renpy/lexer.py:703`：

```python
image_word_regexp = r"[-0-9a-zA-Z_\u00a0-\ufffd][-0-9a-zA-Z_\u00a0-\ufffd]*"
```

**必须 `parts.extend(attrs.split())` 规范化空白**——源码里有
`mc_thought frown  50` 这种双空格，AST 存 tuple，`" ".join(rv)` 是单空格，
不规范化 md5 全错。attribute 与引号之间还**可能无空格**
（`fc1 sff 50"You can be touched..."`）。

防误判：`_attr_looks_like_code(attrs)` 检查是否含 `. = ( [ + '`
或 Python 关键字。

**坑 3：`menu 名字:` 和 `call xxx from 名字` 都会开新 label。**

`renpy/parser.py:686-703` 的 `if label: rv.append(ast.Label(...))`。
但 **`from _call_xxx`（下划线开头）只设 `alternate`，不改 label**
（`renpy/translation/__init__.py:439-443`）。

**坑 4：嵌套 label 不能覆盖 `label_indent`。**

`label intro:`(0) 套 `label intro_menu_narrator_01:`(4)，
要 `label_indent = min(label_indent, indent)`，否则后半段两万句全丢。

**坑 5：menu 嵌套要用栈。**

`menu_stack: list = []`（`[(menu_indent, choice_indent)]`），
且 choice 块内的 `label xxx:` **不能清 menu 状态**——
只 pop 到 `indent <= menu_stack[-1][0]` 为止。

**坑 6：`screen 名字:` 块要整块跳过。**

块内 `label If(...)` 是控件、`text_color "#fff"` 是样式属性，不是台词。

**坑 7：行尾注释要剥。**

`"台词"  # 5.625` —— 需要引号感知的 `_strip_comment()`。

**坑 8：跨行字符串 + 双空格折叠。**

`renpy/lexer.py:1022` 对**所有**双引号字符串做
`re.sub(r"[ \n]+", " ", s)`——不只是跨行的，
`Just remember,  your trust` 这种双空格也要折。

**坑 9：属性变更后漏传 attrs。**

apply 端必须 `_say_code(who, it["src"], it.get("attrs") or "")`，
写出时也要带 attrs。漏传会让 23107 条全错位。

#### strings 表要收五类

```python
_UI_STRING_RE = re.compile(
    r"""\b__?p?\(\s*[uU]?(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""")
# _("Back") / __("Click to play the video.") / _p("...") / _(u"Skip Mode")
```

1. menu choice 文本（`"Daisy":`）
2. `screens.rpy` / `gui.rpy` 的 `_("Back")`
3. `renpy/common/*.rpy` 的 `_()` 和 **`__(`（双下划线）**
4. **`renpy/common/_errorhandling.rpym`**——`.rpym` 后缀，含
   Console / Ignore / Rollback，只扫 `*.rpy` 会漏 22 条
5. `_(u"Skip Mode")` 这种 py2 u 前缀

例外：`00console.rpy` 是开发者控制台帮助，官方不收集，跳过。

**单引号也要认**（flowchart 的 `_p('...')` 曾漏 56 条）；
**要整文件扫而非逐行**（`__(` 后换行写字符串很常见）；
**要处理相邻字符串隐式拼接**（`gallery.rpy:777`）；
`_unescape` 要处理 **`\u00e9` 这类 unicode 转义**
（否则 `Caf\u00e9 Partnership` 对不上）。

**strings 表按原文全局去重**：同一个 `old "…"` 出现两次会在加载时抛
`A translation for X already exists`，**整张表失效**（Savior 有 26 条
menu prompt 里 6 条都叫 "Sex"）。

#### 字体：两处坑会让中文全变方框

```python
# 坑 1：font_replacement_map 的 key 是三元组 (文件名, bold, italics)
# renpy/text/font.py:674 → map.get((fn, bold, italics), t)
# 写成 map["x.ttf"] 永远命中不了，替换静默失效
for _cf in ('Sansation_Bold.ttf', 'selam.ttf', ...):
    for _b in (False, True):
        for _i in (False, True):
            config.font_replacement_map[(_cf, _b, _i)] = \
                ('tl/chinese/cjk_font.ttc', False, False)
```

```python
# 坑 2：gui.choice_button_text_font = gui.text_font 在 define 时就固化成了字符串，
# 只改 gui.text_font 不会传导 → 选项按钮仍是原字体 → 选项全是方框。
# 别一个个列，遍历改 + 补写死字体的 style
_gtl_font = 'tl/chinese/cjk_font.ttc'
for _k in list(vars(gui)):
    if 'font' in _k:
        setattr(gui, _k, _gtl_font)
for _sn in ('say_dialogue', 'say_label', 'namebox', 'choice_button_text',
            'button_text', 'gui_button_text', 'gui_interface_text', 'input_text'):
    style.__dict__[_sn].font = _gtl_font
```

扫原字体名的正则要允许空格（`"Hillstown Sans.ttf"` 这类），否则会漏注册：

```python
r'"([\w/\- \.]+\.(?:ttf|otf|ttc|woff2?))"'
```

#### 字体：符号回退（FontGroup）

CJK 字体往往缺某些符号。`Noto Sans CJK` 没有 U+25B8（`▸`），
于是 `跳过中 ▸▸▸` 变成 `跳过中 ⊠⊠⊠`。而
`screens.rpy:4076 style skip_triangle: font "DejaVuSans.ttf"` 是写死的。

修法（`RenPyAdapter.finalize` 生成的 `zz_font_patch.rpy`）：

```renpy
init 1000 python:
    _gtl_group = FontGroup()
    _gtl_group.add("tl/chinese/cjk_font.ttc")          # 默认走 CJK
    _gtl_group.add("DejaVuSans.ttf", 0x2000, 0x2BFF)   # 排版符号
    _gtl_group.add("DejaVuSans.ttf", 0x25A0, 0x25FF)   # 几何图形
```

依据 `renpy/text/text.py:436-470` + `renpy/text/font.py:978-1000`。
`DejaVuSans.ttf` 在 `renpy/common/DejaVuSans.ttf`。

排查手段：`fc-query --format='%{charset}\n' <字体>` 看有没有那个码位。

#### 反编译：绝不能无条件 clobber

有些发行版 `.rpa` 里 **`.rpy` 和 `.rpyc` 成对出现各几百个**（含源码）。
无条件 `unrpyc -c --try-harder <game/>` 会覆盖所有明文 rpy，
而 unrpyc 重建会丢空 block 的 `pass`：

```renpy
screen overlay_none():   # 作者原文
    pass
↓
screen overlay_none()    # unrpyc 输出 → 空 block 语法错误
```

正确做法：

```python
need = [p for p in game.rglob("*.rpyc") if not p.with_suffix(".rpy").exists()]
# 必须逐个文件传参、不能传目录（传目录 unrpyc 会递归 clobber）
```

#### 验证手段

```bash
# 有 Ren'Py SDK 的话
./renpy.sh <项目> translate chinese --count
# chinese: 0 missing dialogue translations, 0 missing string translations

# 生成官方参照（用于逐条比对 identifier）
./renpy.sh <项目> translate chinese      # 不带 --count 会真的写出 tl
cp -a game/tl/chinese /tmp/tlref
```

**必须用和游戏同版本的 SDK**：拿 8.5.3 去校 7.3.2 的游戏会凭空多出 102 条
missing（8.x 新增的 Sync / Force ANGLE2 那些文案，7.3.2 根本没有）。

### RPG Maker MV/MZ

文本全在 `www/data/*.json`（MZ 是 `data/`）里，纯 JSON，
直接改比 Wine 跑 MTool 干净。

抽取范围：

| 文件 | 字段 |
|---|---|
| `Map*.json` / `Troop*.json` / `CommonEvents.json` | code 401（对话）、102（选项）、402（选项分支头）、405（选项续行） |
| `Actors` / `Items` / `Weapons` / `Armors` / `Skills` / `States` / `Enemies` / `Classes` | name / nickname / profile / description / message* |
| `System.json` | gameTitle + terms（术语表：レベル / ＨＰ / 戦う…） |

加密资源（`.rpgmvp` / `.rpgmvo` / `.rpgmvm`）自动解密：前 16 字节签名，
正文按 `encryptionKey[:16]` 循环 XOR，key 就在 `System.json` 里。

**改之前自动备份 `data/` → `_bak_data/`**，而且之后每次提取都从 `_bak_data`
读原文，每次回填前用它重建 `data/`。所以重复运行不会出现
「【译】早安，主人」这种叠加。

回填后同一原文的译文会规范化为一致（`canon`），避免同一句在 A 处译成
「早安」B 处译成「早上好」。

### RPG Maker VX Ace / VX / XP

和 MV/MZ 完全是两套东西。识别特征是 `Game.ini` + `System/RGSS3xx.dll` +
`Game.rgss3a`（或 `.rgssad` / `.rgss2a`），文本在 `Data/*.rvdata2` 里——
那是 Ruby 的 `Marshal.dump` 字节流，不是 JSON。

`Game.ini` 的 `Library=` 决定版本：

| Library | 版本 |
|---|---|
| `System\RGSS301.dll` | VX Ace |
| `System\RGSS300.dll` | VX |
| `System\RGSS202.dll` / `RGSS104.dll` | XP |

#### 安装包自解压

有些发行版是 InstallShield 自解压 `.exe`。`file` 会说是
`InstallShield self-extracting archive`，真正的 CAB 在文件某处（实测偏移
174080）以 `MSCF` 开始，`typeCompress=0x1503` 低位 3 = **LZX**。

Python 的 `cabarchive` 等库全不支持 LZX
（`NotSupportedError("LZX compression not supported")`），手写 MSZIP 也没用
（块头不是 `CK`）。所以 vendored 了 `cabextract` 二进制
（`vendor/cabextract/usr/`，含 `libmspack.so.0*`），运行时用
`LD_LIBRARY_PATH` 指过去，**不需要另装**：

```bash
LD_LIBRARY_PATH=vendor/cabextract/usr/lib/x86_64-linux-gnu \
  vendor/cabextract/usr/bin/cabextract -q -d OUT game.exe
```

#### RGSSAD v3 解包

算法从两个现成工具源码确认（`luxrck/rgssad` Rust 版 +
`KatyushaScarlet/RGSS-Extractor` C# 版），不是猜的：

```python
# 1. magic 只算一次，整个归档不变
magic = struct.unpack("<I", head[:4])[0] * 9 + 3 & 0xFFFFFFFF
key = magic

# 2. 每个条目头 4 个 u32：名字长度、名字、偏移、大小（都是 XOR magic 后）
# 3. 数据解密：每 4 字节组 XOR datakey 的 4 字节后 datakey = datakey * 7 + 3
# 4. 尾部不足 4 字节按【组内偏移】移位
data[i] ^= (key >> (8 * (p % 4))) & 0xFF     # 正确
data[i] ^= (key >> (8 * p)) & 0xFF           # 错误：绝对位置
```

第 4 条写错的现象很隐蔽：PNG 头 `89504e47` 对，但 `0d0a1a0a` 变成
`c5b81a0a`，`System.rvdata2` 报 `unknown Marshal tag '²'`。

#### Ruby Marshal

PyPI 的 `rubymarshal` **不能用**——RPG Maker 的私有 Symbol 类会让它抛
`token b'\xb2' is not recognized`（跳过 2 字节头也一样）。

改用 `azureknight63/rpgvxace-mcp`（MIT，纯 Python），vendored 到
`vendor/rvdata/`（`marshal_rb.py` 928 行 + `rubytypes.py` 867 行）。
`load()` / `dump()` 往返**字节完全一致**（System.rvdata2 121582 → 121582）。

**回填关键**：`RubyString` 必须带原 `ivars`（`{"E": True}` = UTF-8）：

```python
RubyString(text.encode("utf-8"), dict(old.ivars))
```

否则中文乱码。

#### 重打包（最关键的一步）

**RGSS3 优先读 `Game.rgss3a`**，磁盘上的明文 `Data/` 只是解包产物。
所以只改 `Data/*.rvdata2` 不改归档，**进游戏还是英文**——
数据全对、缓存里有译文、日志说回填成功，但游戏里一个字都没变。

`vxace.repack()` 的要点：

- 条目顺序 / 初始 key / 文件名沿用原归档；未改动资源直接搬加密块
- **`Data/` 开头一律重新加密**——不能用「明文大小 != 归档大小」判断，
  `...`、`Not now` 这种短词译文等长会漏判
- 条目表末尾 16 字节终止哨兵 `struct.pack("<IIII", magic, 0, 0, 0)`
- 头部 raw u32 反推
  `raw = (magic - 3) * pow(9, -1, 2**32) & 0xFFFFFFFF`
- `_encrypt_v3(data, key)` 与 `_decrypt_v3` 同算法，各种长度往返验证通过

822MB / 5512 条目重打包 **8 秒**，原归档备份成 `Game.rgss3a.orig`。

#### 解包目录层级

`Game.rgss3a` 的条目名自带 `Data/` 前缀，所以必须解到 `root` 而不是
`root/"Data"`，否则全落到 `root/Data/Data/` 和 `root/Data/Graphics/`。

#### 脚本标签/RGSS 代码绝不能翻

一开始为了补「原样返回」的条目，把它们也送去了谷歌，结果：

| 原文 | 被翻成 | 后果 |
|---|---|---|
| `<tp mode: 0>` | `<传送模式: 0>` | 技能失效 |
| `<hide eval>` | `<隐藏评估>` | 战斗逻辑失效 |
| `$game_party.in_battle and ...` | `and` → 「和」 | Ruby 语法错误 |
| `include?(` | `include？(` | 全角括号，语法错误 |

判据（`vxace.is_script_text()`）三选一：

1. 每行都以 `<` 开头
2. `split_script_prefix()` 能拆出 `<标签>\r\n正文`
   （如 `<AI: limit move: 126 once in: 3>\r\nhealer`）
3. 含 RGSS 特征：`$game_` / `@actor.` / `@user` / `@item.` / `include?(` /
   `.each{` / `.each do` / `b.result` / `p.members` / `$data_skills` /
   `$game_party` / `$game_temp` / `$game_actors` / `reserve_common_event`

实测跳过 339 条（Skills 253 / Enemies 42 / Actors 29 / States 9 /
Items 4 / Weapons 2），**零误杀**。

中间还踩过一次：判据放得太宽（含 `if ` / `end\n` / `def `），
误伤 382 条正常台词（`Will cause fits of anger if placed in mouth.`
这种真的有 `if`），只能重新翻回。

#### 回填要覆盖所有 kind

一开始 `apply` 只筛 `kind=="dialogue"`，漏了 2984 个人物名 + 34 个菜单选项。
items 实际分布 `{'dialogue': 8861, 'name': 2987, 'choice': 34}`，
全部都要写回。

### Unity

两种情况：

**TextAsset**（文本在资源文件里）：用 UnityPy 抽出来改再塞回去。

```python
env = UnityPy.load(str(bundle))
for obj in env.objects:
    if obj.type.name == "TextAsset":
        data = obj.read()
        raw = bytes(data.m_Script)     # 编码不一定是 utf-8
```

编码要挨个试：`utf-8` / `utf-16-le` / `shift_jis` / `cp932` / `euc-jp`。
写回前备份 `.orig`，失败自动回滚。

**MonoBehaviour 裸字节**（对话框架把文本埋在组件字段里）：这是 Unity 视觉小说
最常见的情况，也是唯一能静态改、又必须绕开 TypeTree 的情况。

实测样本 1.2G 的 Fungus 游戏：11 个 TextAsset 全是 Lua 脚本和 atlas 元数据，
一句台词都没有；台词全在 `level*` 场景文件的 MonoBehaviour 里，而且
`obj.read_typetree()` 直接报 `Expected to read 104 bytes, but only read 32 bytes`
（打包时剥掉了 TypeTree，不知道字段布局就按字段读不了）。

所以走裸字节路线。Unity 序列化 string 的格式是：

```
[int32 长度 (little-endian)][UTF-8 字节，不补 \0]
```

在 MonoBehaviour 的裸字节里按「长度字段 + 合法 UTF-8 + 像人话」三条件扫，
命中后整体跳过 `4 + 长度` 字节（否则会把正文里的 4 个字节当新长度）。
每条记 `(offset, length)`，回填时按偏移原地替换，无需知道字段名。

实现见 `core/unity_mb.py`（`scan()` / `patch()`）：

- `scan(raw)` → `[TextField(offset, length, text)]`
- `patch(raw, edits)`：edits 是 `(offset, 原字节长度, 原文本, 新文本)`，
  **按 offset 降序**处理（改后面的不让前面偏移失效）；每条先校验
  「该偏移 int32 == length」且「原内容 == 原文本.encode()」，不符就跳过。

`looks_like_text()` 的判定坑（都是实测踩出来的）：

| 坑 | 现象 | 正确做法 |
|---|---|---|
| 不排除控制字符 | 把上一字段的尾巴 `\x00\x00\x00\x00\n\x00\x00\x00endingSave` 当成一条文本 | 含 NUL 或其他控制字符（除 `\n\r\t`）一律排除 |
| CJK 按占比判定 | 译文是「【译】Day: 0」这种中英混排，汉字占比低，复检时整片扫不出来 | **只要含 ≥1 个 CJK 字符就算文本** |
| 不排除占位模板 | `New Text` / `Character Name` / `Story text Story text Story text` 被翻进游戏 | 用 `_PLACEHOLDERS` 集合 + `_REPEATY` 正则过滤 |
| 把 `.orig` 当扫描目标 | 第二次跑把快照和正本各扫一遍，条目直接翻倍 | `_targets()` 里跳过 `.orig` |
| 对译文 `.strip()` | Fungus 把换行当排版信息，`'Go back\n'` 剥掉后菜单项粘连 | 空校验用 `strip()`，写入用原值 |

写回通路的坑：

- `SerializedFile.save()` **只返回 bytes 不写文件**，必须
  `p.write_bytes(env.file.save())`。
- `obj.set_raw_data(newraw)` 之后要重新 `env.file.save()` 整个文件。

#### 回填变短必须补齐（不补，游戏直接进不去）

这条是最严重的：**缩短字符串会让游戏判定文件损坏**。

```
$ ./Together\ Again.x86_64 -batchmode -quit
The file '.../level0' is corrupted! Remove it and launch unity again!
[Position out of bounds!]
```

而同一份文件换成一字未改的原始版本，启动零报错。

隔离过程（每一步都在真实游戏里启动验证）：

| 改法 | 结果 |
|---|---|
| 纯 `load()` + `save()`，不改内容 | 正常 |
| 单字段 10 → 12 字节（变长） | 正常 |
| 单字段缩短 2 字节（187 → 185） | 正常 |
| 单字段缩短 17 字节（187 → 170） | **Position out of bounds** |

触发条件是**对象整体变短**。根因：UnityPy 的 `SerializedFile.save()` 按对象
重排数据区、把每个对象的长度写进对象表，它自己重载没问题；但 Unity 运行时
还额外用打包时的对象范围做边界校验，变短会让后面对象的落点整体前移、越过
文件尾。

修法（`core/unity_mb.py` 的 `patch()` 末尾）：

```python
if len(raw) < orig_len:                       # orig_len 是进函数时的原始长度
    raw = raw + b"\x00" * (orig_len - len(raw))
```

补 0 是安全的——多出来的字节落在字符串数据之后，Unity 按长度前缀取值，
读不到它们。**只补缩短，不补变长**（变长实测不报错，补齐反而会破坏后续字段偏移）。

实测结果（1.2G / Unity 2018.4.22f1 / Fungus）：提取 2938 条、回填 2770 处，
游戏 `-batchmode` 启动零报错，69 个 level 文件全部可重载，
2454 个文本字段 / 2368 条含中文，严格配对复检零误差。

**TextAsset 的行级过滤**：TextAsset 里常有 atlas 元数据、Lua 脚本、类型清单，
逐行收会把 `format: RGBA8888`、`"Fungus.Block",` 当台词。两道闸：

1. `_ta_line_ok()` 单行判定（配置行、资源路径、符号行、单字段名都排除）
2. **整篇比例闸**：命中行 / 总行数 < 0.15 就整篇丢弃 —— 技术性文件里能
   "碰巧"像台词的行很少，真剧情文件命中率都在 0.5 以上

**IL2CPP 游戏**静态改不了，检测到会提示走 BepInEx + XUnity 运行时路线。

### Unity 运行时汉化（`--unity-runtime`）

**什么时候必须用**：译文比原文长很多的时候。

MonoBehaviour 没有 TypeTree，对象长度由 `Assembly-CSharp.dll` 里的类布局固定。
字符串改长，Unity 启动时会报

```
A scripted object (probably Fungus.LoadScene?) has a different serialization
layout when loading. (Read 84 bytes but expected 86 bytes)
```

并**丢弃整个对象** → 场景加载失败 → **闪过 logo 后黑屏**。

实测 Together Again（1.2G / Unity 2018.4.22f1 / Fungus）：全量回填后 1869 个
对象变长，其中 **1937 个字段后面还有数据**，硬改必崩。硬凑成等长又得截断
950/2325 条译文（中位超 8 字节，最长超 155 字节），台词尾巴全丢。

所以另开一条通路：**一个字节都不碰资源文件**，让 XUnity 在游戏进程内钩住
`UnityEngine.UI.Text.set_text` / `TMPro.TMP_Text.SetText`，用离线词表替换。

```bash
./gtl run <游戏目录> --unity-runtime --unity-verify
```

`core/unity_runtime.py` 做四件事：

1. **装 BepInEx 5.4.23.3（linux x64 包）+ XUnity.AutoTranslator 5.6.3.1**，
   并把 `run_bepinex.sh` 的 `executable_name` 指向游戏本体；
2. **写 `AutoTranslatorConfig.ini`**：`Endpoint=` 留空 = 纯离线，不连网；
   `MaxCharactersPerTranslation` 从默认 200 调到 2500（超长台词否则根本不翻）；
3. **生成三份词表**（见下）；
4. **挂 TMP 中文字体**（见下）。

#### 五个坑

| 现象 | 根因 | 修法 |
|---|---|---|
| 打字机逐字显示时是英文 | SayDialog 把说话人名和台词分给**两个** Text 组件，词典里只有 `You:'What?'`，匹配不到单独的 `'What?'` | 拆行后再剥掉行首 `Name:` 前缀，存第三份词表 |
| 满屏方框 | 文本换成中文了，但 TMP 字体只有拉丁字形 | 装 `TMP_Font_AssetBundles.zip` 的 `arialuni_sdf_u2018`，配 `OverrideFontTextMeshPro` |
| 流水线卡在「找不到 ini」 | `AutoTranslatorConfig.ini` 是 XUnity 首次启动才生成的 | 自己按模板写一份，不等游戏先跑 |
| BepInEx 把字体包当游戏跑 | 按文件大小挑主程序，29MB 字体包胜出 | `_executable()` 排除 `arialuni_sdf_*` |
| 快捷方式打开还是英文 | 直接开游戏本体绕过了 doorstop | 装了 BepInEx 就指向 `run_bepinex.sh`，`Path=` 设在游戏目录 |

#### 三份词表为什么是三份

Unity 里一个 Text 组件的字符串可能是整块 `Her:'...'\n\nYou:'...'`，也可能被
游戏拆成单行分别塞进不同组件。全交给 XUnity 去猜不可靠，所以：

- `galgame-tl-full.txt` —— 整条匹配（2203 条）
- `galgame-tl-lines.txt` —— 按行拆开（4629 条）
- `galgame-tl-nospeaker.txt` —— **去掉说话人前缀**（1759 条）

加载顺序按文件名字母序，`nospeaker` 最后加载、优先级最高。前缀判据必须是
「冒号后紧跟非空白」，否则 `Day: {$day}`、`Slot 2: Cheat to rank 3` 这类
UI 标签会被当成说话人剥掉。

配合 `GeneratePartialTranslations=True`（XUnity 为每条的所有前缀预生成译文），
实测 partial translations 从 282982 涨到 **333860** 条——逐字显示时也是中文。

#### 中文字体

TMP 游戏的默认字体没有汉字，换完文本满屏方框。方框其实是**好消息**：说明
文本已经成功换成中文了。

```python
# 判断要不要装字体包：看 dll 有没有引用 TMP 命名空间
b"TMPro" in (root / "*_Data/Managed/Assembly-CSharp.dll").read_bytes()
```

- TMP 游戏：`OverrideFontTextMeshPro=arialuni_sdf_u2018`（asset bundle 名）
- 纯 UGUI 游戏：`OverrideFont=<系统字体族名>`，如 `Noto Sans CJK SC`

u2018 包里的 asset 版本是 1.0.x、u2019 是 1.1.0。游戏 TMP 1.4.0 能加载，
会打一条 `TextMesh Pro version mismatch` 警告，但字形正常。

#### 验证口径

```bash
grep -c "serialization layout" <日志>   # 必须 0
grep -c "corrupted" <日志>              # 必须 0
grep "Setting text on" <日志>           # 应有中文
grep "Partial translations generated" <日志>
```

实测结果：layout 警告 **0 条**、corrupted **0 条**、136 个资源文件与 `.orig`
逐字节一致、主菜单 NSFW 免责声明成功替换成中文。

---

## Windows 游戏

**汉化跟平台无关**——`.rpa` / `.rgss3a` / `.json` / `.assets` 都是纯数据格式，
Windows 包直接在 Linux 上解包、翻译、写回。这一步不需要 Wine。

需要兼容层的只有「玩」：Windows 版的可执行文件得在 Linux 上跑起来。
**现在的默认做法是生成一个走兼容层（Proton / Wine）的启动脚本，不再尝试
把游戏改造成 Linux 原生。**

```bash
# 只看会做什么
./gtl windows "/path/to/WindowsGame" --dry-run

# 生成启动脚本（探测 Proton → 退化 Wine）
./gtl windows "/path/to/WindowsGame"

# 顺手在汉化流程里做（`--port-to-linux` 就是「让它能在 Linux 上跑」）
./gtl run "/path/to/WindowsGame" --port-to-linux
```

产物是游戏根目录下的 `run-with-<kind>.sh`（`kind` 是 `proton` 或 `wine`），
调好 `STEAM_COMPAT_*` / `WINEPREFIX` 并把工作目录设成游戏根，双击或
`./run-with-proton.sh` 启动。GUI 上这个开关叫「Windows 版通过兼容层运行」，
拖入 Windows 包会自动勾上。

### 为什么不换 Linux 引擎

旧版这条路叫「Windows 版改造成 Linux 原生跑」（`core/winport.py`），只对
Ren'Py 有意义，而且对**大多数真实发行包都不成立**：

- **Ren'Py 7.x 的引擎目录叫 `lib/linux-x86_64/`**，不是 `lib/py3-linux-*`。
  代码按 `py3-linux-*` 找，7.x 包一个都匹配不上；8.x 包倒是有这个目录名，
  但 `py3-linux-*` 是 Ren'Py SDK 里编译出来的，普通发行包只带 Windows 引擎，
  本机得正好装着同版本的 Linux 版游戏才借得到——这是特例不是常态。
- **RPG Maker MV/MZ 是 nw.js**（`Game.exe` + `nw.dll` + `www/`）。要原生跑
  得另装 Linux 版 nw.js 且版本对齐，差一个小版本就白屏，等于没这条路。
- **Unity 的 `UnityPlayer.dll` 是平台二进制**，没有「换个引擎目录」这回事。

于是用户勾了开关，快捷方式指向一个跑不起来的启动器。兼容层没有这些问题：
Proton / Wine 直接跑 `.exe`，对本机任何 Windows 包都成立。代价是多一层
转译（帧率略低于原生），但至少能跑——这是默认选择它的原因。

### 兼容层怎么挑

`core/winlaunch.py` 按优先级找：

1. 环境变量 `GALGAME_TL_COMPAT`（或 `--engine-src`）显式指定
2. Steam 里装的 Proton（`~/.steam/steam/steamapps/common/Proton */proton`）
     ——Proton 自带 DXVK / vkd3d，游戏兼容性最好
3. 系统装的 `wine` / `wine64`
4. flatpak 版 Steam（`com.valvesoftware.Steam`，走 `flatpak run --command=proton`）

**`--engine-src` 的语义是「指定兼容层」**：`proton` / `wine`，或一个可执行
文件的绝对路径（proton 目录、`proton`、`wine` 都行）。它**不再**表示
「Linux 引擎目录」——那是 `--native` 那条旧路线的事。

```bash
# 环境变量方式（对所有调用生效，包括 GUI）
export GALGAME_TL_COMPAT=wine
export GALGAME_TL_COMPAT=~/.steam/steam/steamapps/common/Proton\ 9.0/proton
```

### `--native`：回到旧路线

```bash
./gtl windows "/path/to/WindowsGame" --native \
                --engine-src "/path/to/LinuxGame"
```

只对 Ren'Py 有效；对其他引擎直接报「换引擎这条路不适用」。本机没有可借的
`lib/py3-linux-*` 时成功率很低，留着是为了「手里正好有一个同版本 Linux 版」
这种情形。默认不要加。

### Wine / Proton 手工装

```bash
# Ubuntu
sudo dpkg --add-architecture i386
sudo apt update && sudo apt install wine64 wine32
```

三个坑：

1. **工作目录必须是游戏根目录**——Ren'Py 和 RM 都按相对路径找资源
2. **中文字体**：Wine 默认字体缺汉字，把 `simhei.ttf` 之类丢进
   `~/.wine/drive_c/windows/Fonts/`
3. **存档位置**：Ren'Py 在
   `~/.wine/drive_c/users/<user>/AppData/Roaming/RenPy/`

生成的启动脚本已经处理了第 1 条（`cd` 到游戏根）和 `XAUTHORITY` / X11。
Proton 的调用不是直接跑 exe，而是

```
PROTON_PATH=<proton 目录> STEAM_COMPAT_DATA_PATH=<prefix> \
STEAM_COMPAT_CLIENT_INSTALL_PATH=<假 steam 根> <proton>/proton run <game.exe>
```

`prefix` 落在游戏目录的 `_galgame_tl/wineprefix/`，不污染 `~/.wine`。

### 翻译侧完全不受影响

Windows 包直接在 Linux 上解包翻译，**翻译不需要 Wine**，只有游玩需要。
`renv.is_windows_build(root)` 会认出纯 Windows 包并跳过 libGLU / X11 那套
修补（不往 Windows 包里塞 `.so`）。

---

## 运行环境修复

Ren'Py 游戏在 Linux 上打不开或极卡，最常见的两个原因：

### libGLU 缺失

现象：`log.txt` 最后几行是

```
ImportError: libGLU.so.1: cannot open shared object file
Unknown renderer: gl
```

退回软件渲染，于是 4.5G 素材的游戏卡成幻灯片。

**无需 sudo 的修法**——Ren'Py 的启动脚本本来就把 `lib/$RENPY_PLATFORM`
加进了 `LD_LIBRARY_PATH`，所以直接放进去就生效：

```bash
# 找一个现成的 libGLU（snap 里的 gnome 平台包通常有）
cp -L /snap/gnome-46-2404/current/usr/lib/x86_64-linux-gnu/libGLU.so.1.3.1 \
      "GameDir/lib/linux-x86_64/libGLU.so.1"
ln -sf libGLU.so.1 "GameDir/lib/linux-x86_64/libGLU.so"
```

注意 `_game_libdir()` 要按 `platform.machine()` 选 `linux-x86_64` 还是
`linux-i686`。

`core/renv.py` 会自动做这件事，并且在 `prepare` 阶段读 `log.txt` 把错误
翻成人话（`diagnose()`）。

### Wayland 不兼容

Ren'Py 7.3.x 的 pygame_sdl2 不认 Wayland：

```
error: wayland not available
```

必须走 X11。从文件管理器双击时 XWayland cookie 不自动导出，会报
`Authorization required, but no authorization protocol specified`，需要：

```bash
export XAUTHORITY=$(ls /run/user/1000/.mutter-Xwaylandauth.* | head -1)
export DISPLAY=:0
unset WAYLAND_DISPLAY SDL_VIDEODRIVER
```

`renv.prepare()` 会自动找 `XAUTHORITY` 并设置这些变量。

### Windows 包要跳过这套

`renv.is_windows_build(root)` 判断：`lib/` 下只有 `py3-windows-*` 且无
`linux-*`，或顶层有 `.exe` 且 `lib/` 无 `linux-*.so*`。
命中就直接返回，不往纯 Windows 包里塞 `.so`。

---

## 命令行

```bash
./gtl detect  "/path/to/GameDir"        # 只识别
./gtl extract "/path/to/GameDir"        # 只提取，产出 JSON（可手改 dst）
./gtl apply   "/path/to/GameDir" x.json # 用 JSON 回填
./gtl run     "/path/to/GameDir"        # 全自动
./gtl windows "/path/to/WinGame"        # 生成 Proton/Wine 兼容层启动脚本
```

### `run` 的全部参数

参数取自 `./gtl run --help`（`gtl` 里 `cmd_run` 的 argparse 定义），
顺序与 CLI 一致：

```bash
./gtl run TARGET \
  --base-url workbuddy: \               # 默认；或 http(s)://…/v1
  --model deepseek-v4.1-flash \         # 默认
  --key "" \                            # 直连模式不需要
  --backend-name openai \
  --glossary glossary.json \            # 术语表；默认取仓库根的 glossary.json
  --auto-glossary \                     # 生成术语表（配合 --glossary 写回该文件）
  --glossary-min-freq 3 \               # 候选词至少出现几次（默认 3）
  --batch 20 \                          # 每批句数
  --retries 3 \                         # 防拒绝重试轮数
  --timeout 180 \                       # 单请求超时（秒）
  --concurrency 4 \                     # 并发
  --out-dir "" \                        # 产物目录；默认 <引擎根>/../_galgame_tl
  --dry-run \                           # 只翻译不写回
  --port-to-linux \                     # Windows 版：生成兼容层启动脚本
  --engine-src "" \                     # 指定兼容层：proton / wine / 可执行文件路径
  --no-nv-fallback \                    # 关 NVIDIA 兜底
  --nv-model "" \                       # 换 nemotron 模型
  --no-gf-fallback \                    # 关谷歌兜底
  --no-simplify \                       # 关繁转简
  --no-shortcut \                       # 不建启动快捷方式（默认建）
  --shortcut-desktop \                  # 同时往桌面放一份快捷方式
  --shortcut-title "" \                 # 快捷方式显示名（默认取游戏标题）
  --unity-runtime \                     # Unity 走运行时替换（变长必用，否则黑屏）
  --unity-lang zh-CN \                  # 运行时替换的目标语言
  --unity-from-lang en \                # 运行时替换的原文语言
  --unity-verify                         # 装完启动一次自检（约 45 秒）
```

几个容易踩的：

- **`--unity-runtime`**：Unity 资源里的对象长度被 dll 布局锁死，译文一变长就
  被丢弃 → 游戏黑屏。这个开关改成装 BepInEx + XUnity 走运行时替换，资源
  文件不动。Unity 游戏只要译文比原文长就必须加。
- **`--shortcut-title`** 只改显示名；**`--no-shortcut`** 关掉整个快捷方式
  （批量/服务器场景用）。
- **`--no-gf-fallback`** / **`--no-nv-fallback`** 是关掉第二、第三道兜底，
  默认都开。

`gtl windows` 的参数是另一套（只有三个）：

```bash
./gtl windows TARGET \
  --engine-src "" \   # 指定兼容层：proton / wine / 可执行文件路径
  --native \          # 回到「换 Ren'Py Linux 引擎」的旧路线（仅 Ren'Py）
  --dry-run            # 只看会做什么，不落盘
```

### 术语表：CLI 与 GUI 的默认值

- **CLI**：`--glossary` 不传时，自动用仓库根的 `glossary.json`（存在才加载）。
  想关掉就显式传 `--glossary ""`。这跟 GUI 一致——GUI 打开的也是这份文件，
  按钮上显示 `编辑术语表 · N 条`。
- **`--auto-glossary` 是「生成」不是「使用」**：它让模型从台词里挑专有名词
  生成一份表，配合 `--glossary <路径>` 时把结果写回该文件（不传路径就只在
  本次翻译里生效、不落盘）。它不负责「加载已有术语表」——那件事是
  `--glossary` 干的。两者可以叠加：先加载手工表，再自动补空缺。

```bash
# 只用仓库根的 glossary.json 翻译
./gtl run <游戏>

# 生成一份新的游戏专属术语表并写回，之后每轮都复用它
./gtl run <游戏> --glossary <产物目录>/<游戏名>.glossary.json --auto-glossary
```

### 批量收尾脚本

几万句的项目不适合一次跑完盯着看。`batch_run.sh` 是挂定时任务用的：

```bash
./batch_run.sh /path/to/GameDir [输出目录]
```

它做四件事：

1. `flock` 防并发（定时任务和手动撞车会抢配额）
2. 等别的 `gtl run` 进程结束再开始
3. 跑一轮 `gtl run`（缓存命中直接跳过，所以随时能重跑）
4. 统计并写状态文件 `<输出目录>/<游戏名>.status.txt`

**`<游戏名>` 用的是引擎根的名字**（`Pipeline.engine_root().name`），不是传进来
那层的 `basename`。发行包常见 `<游戏名>/<游戏名>/` 两层，拖外层时两者差一级；
脚本内部直接调 `core.detect.detect()` + `engine_root()` 拿到真名，跟缓存文件
名、`_galgame_tl/` 的位置保持同一口径。

**默认输出目录也跟着引擎根走**：`<引擎根>/../_galgame_tl/`（父目录本身已经叫
`_galgame_tl` 时直接用父目录，避免套两层）。例如

```
~/下载/Nano-control Plus v23 hotfixes/Nano-control Plus v23/   ← 引擎根
~/下载/Nano-control Plus v23 hotfixes/_galgame_tl/             ← 默认产物目录
~/下载/Nano-control Plus v23 hotfixes/_galgame_tl/Nano-control Plus v23.cache.json
```

第二个参数可以覆盖这个默认值。

状态文件长这样：

```
state=done
rc=0
elapsed=223
total=19250
translated=19250
deferred=0
nv_fallback_calls=0
gf_fallback_calls=0
applied=31449
still_missing=0
finished_at=2026-11-21 03:12:44
```

**`state` 按退出码区分**，不是无条件写 `done`：

| state | rc | 含义 |
|---|---|---|
| `done` | 0 | 正常跑完 |
| `timeout` | 124 | `timeout 7200` 到点被杀，下次接着补 |
| `failed` | 其他非 0 | 依赖缺失 / 模型全挂 / 识别失败，需要人看日志 |
| `busy` | — | 有另一个实例持有锁，本次跳过（不算失败） |

`rc` 原样记录，cron 只要看 `state=done` 就不再补跑。`still_missing` 是最准的
口径——直接从缓存和 items 里算，不依赖日志解析。`nv_fallback_calls` /
`gf_fallback_calls` 分别来自 summary 里的「NVIDIA Nemotron 兜底 N 句」和
「谷歌翻译兜底 M 句」（两个字段都用带前缀的匹配，别只 grep「兜底」——
那样取到的是谷歌那句）。

脚本每次都给 `gtl run` 带上 `--auto-glossary --glossary <产物目录>/<游戏名>.glossary.json`：
批量场景没人手点「自动生成术语表」，第一轮不生成的话人名全靠模型自由发挥，
后面再补就得全量重翻。已存在的条目不会被覆盖，后面每轮只补空缺。

挂 cron：

```bash
# 每 30 分钟补一次，跑完就不再产出
*/30 * * * * /path/to/galgame-tl/batch_run.sh /path/to/GameDir
```

### 输出 JSON 结构

`extract` 出来的 JSON 很直白，想人工精修就改这个再 `apply`：

```json
{"items": [
  {"id": "game/script.rpy:18", "src": "おはよう、ご主人様。", "dst": "早安，主人。",
   "who": "e", "label": "start", "file": "game/script.rpy", "line": 18,
   "kind": "dialogue"}
]}
```

`kind` 取值（`core/engines.py` 里各适配器实际赋的值）：
`dialogue` / `string` / `choice` / `ta` / `mb` / `name`。

| kind | 出处 | 含义 |
|---|---|---|
| `dialogue` | 全引擎 | 对话行 |
| `string` | 全引擎 | 菜单 / 界面 / strings 表里的静态文本 |
| `choice` | Ren'Py / MV-MZ | 选项（`menu` 的 prompt 与分支） |
| `ta` | Unity | TextAsset 里的文本（Unity 适配器如此标记） |
| `mb` | Unity | MonoBehaviour 裸字节里挖出来的文本 |
| `name` | VX Ace | 数据库的 `@name` / `@nickname` 字段，单独回填 |

回填要覆盖所有 kind（历史上只筛 `dialogue` 漏了 2984 个人物名 + 34 个选项）。

**注意**：`.cache.json` 是裸的 `{原文: 译文}` 字典，**没有 `loc` 字段**。
想拿缓存直接喂 `apply` 会「回填 0 条」——必须从 `.text.json` 读完整 items
（带 `loc`）再按 `src` 查缓存填 `dst`：

```python
items = json.load(open(TEXT))["items"]
cache = json.load(open(CACHE))
app = [{"src": it["src"], "dst": cache[it["src"]], "kind": it.get("kind"),
        "loc": it.get("loc", []), "file": it.get("file", "")}
       for it in items if cache.get(it.get("src", ""))]
ad = get_adapter(d.engine, d.variant)
ad.apply(Path(GAME), app, print)      # ← 必须是 Path 对象，传 str 会崩
```

---

## 目录结构

```
galgame-tl/
├── galgame-tl.sh          启动界面（venv python 绝对路径 + cd 到仓库根）
├── batch_run.sh           批量收尾模板（cron 用，状态写 status.txt）
├── app.py                 GUI 主窗口（1607 行）
├── library_page.py        游戏库页面：列表 / 扫描 / 快捷方式 / 删除（740 行）
├── ui_theme.py            浅色 Fluent 色板与 QSS（756 行）
├── ui_widgets.py          Card / StatCard / ProgressRing / Sidebar / 图标（388 行）
├── gtl                    命令行（347 行）
├── core/
│   ├── detect.py          引擎识别（627 行）
│   ├── engines.py         四个引擎适配器（提取/回填/字体，1911 行）
│   ├── llm.py             翻译后端 + 防拒绝 + 占位符 + 三道兜底接线（2085 行）
│   ├── glossary.py        术语表生成 / 加载 / 原子写（651 行）
│   ├── pipeline.py        串流程，可中断、可分步（860 行）
│   ├── wbgateway.py       探测 WorkBuddy 本地网关（旧路，需 token，86 行）
│   ├── wbdirect.py        WorkBuddy 直连上游（免 token，推荐，274 行）
│   ├── nvfallback.py      NVIDIA Nemotron 兜底（320 行）
│   ├── gfallback.py       谷歌翻译兜底（254 行）
│   ├── langpick.py        多语言副本整理：只留一套源语言（原始 47099 条 → 1/5）
│   ├── ollama.py          本机 Ollama 后端（think 开关 + tok/s）
│   ├── simplify.py        繁转简清洗（141 行）
│   ├── shortcut.py        .desktop 启动快捷方式（678 行）
│   ├── library.py         游戏库：记录 / 探查 / 删除计划（882 行）
│   ├── unity_mb.py        Unity MonoBehaviour 裸字节扫描与回填（298 行）
│   ├── unity_runtime.py   Unity 运行时汉化（BepInEx + XUnity 词表，715 行）
│   ├── cachefix.py        历史缓存清洗（占位符 / 说话人 / 控制码，261 行）
│   ├── renv.py            Ren'Py 运行环境体检（libGLU / X11，187 行）
│   ├── winport.py         Windows 版 → Linux 引擎移植（旧路线，394 行）
│   ├── winlaunch.py       兼容层探测与启动脚本生成（Proton / Wine，364 行）
│   └── vxace.py           VX Ace：RGSSAD 解包/重打包 + rvdata2 + 自解压（614 行）
├── vendor/
│   ├── unrpyc/            Ren'Py 反编译器
│   ├── rvdata/            Ruby Marshal 读写（MIT，来自 rpgvxace-mcp）
│   └── cabextract/        拆 LZX 安装包（随工具带，不需要另装）
├── glossary.json          默认术语表（CLI / GUI 都默认加载这份）
├── requirements.txt
├── icon.svg
└── docs/ui.png
```

### 各模块职责

| 模块 | 职责 | 关键接口 |
|---|---|---|
| `detect` | 输入路径 → `Detection(engine, root, launch, variant, data_dir, evidence, warnings)` | `detect(path)` / `normalize_input` / `_smart_root` |
| `engines` | `EngineAdapter` 基类：`can_handle` / `prepare` / `extract` / `apply` / `finalize` | `get_adapter(engine, variant)` |
| `llm` | `Backend`（端点/模型/鉴权）+ `Translator`（缓存/批/并发/三道兜底） | `looks_like_refusal` / `protect` / `mask_glossary` |
| `glossary` | 静态扫描 + 语料统计 + 模型确认 | `scan_character_defs` / `collect_candidates` / `build` |
| `langpick` | 多语言副本对齐、语种判定、只留一套源语言；自带中文则中止 | `plan(items, source, force)` → `(LangPlan, kept)` |
| `ollama` | 本机 Ollama `/api/chat`（认 `think`，带 tok/s 统计） | `host_of` / `is_local_base` / `list_models` / `chat` |
| `pipeline` | 七步流程：detect → prepare → extract → glossary → translate → apply → finalize | `Pipeline.run(steps)` |
| `vxace` | RGSSAD v1/v2/v3 解包与重打包、rvdata2 文本定位、InstallShield 拆包 | `unpack` / `repack` / `collect` / `apply_all` |
| `shortcut` | 生成 `.desktop`（图标优先游戏原图，找不到才画字母图） | `create(root, det, title)` |
| `library` | 游戏库记录 / 现场探查 / 删除计划与执行 | `load` / `add` / `probe` / `plan_delete` / `apply_delete` |
| `unity_mb` | Unity MonoBehaviour 裸字节里扫文本、按偏移回填 | `scan(raw)` / `patch(raw, edits)` |
| `renv` | 补 libGLU、找 XAUTHORITY、读 log.txt 诊断 | `prepare` / `diagnose` |
| `winport` | 旧路线：换 `lib/py3-linux-*`（仅 Ren'Py，需 `--native`） | `port(root, engine_src)` |
| `winlaunch` | **默认路线**：探测 Proton / Wine，生成 `run-with-<kind>.sh` | `find_compat` / `pick_exe` / `write_launcher` |
| `nvfallback` / `gfallback` | 第二/第三道兜底 | `chat(lines, ctx)` / `translate(lines)` |
| `simplify` | zhconv 繁转简 | `clean_mapping` |
| `wbdirect` / `wbgateway` | WorkBuddy 直连（免 token）/ 旧网关探测 | `Backend` 的 `workbuddy:` 分支 |
| `unity_runtime` | BepInEx + XUnity 运行时替换、词表生成与自检 | `install(root)` / `verify(root)` |
| `cachefix` | 历史缓存清洗（占位符 / 说话人前缀 / 控制码） | `clean(mapping)` |

### 运行产物

默认目录是 **`<引擎根>/../_galgame_tl/`**，不是 `~/下载/_galgame_tl`。
「引擎根」是引擎真正所在那一层（`Pipeline.engine_root()`），发行包外面多套
一层时产物也跟着落在外面那层，跟拖内层还是拖外层无关。父目录本身已经叫
`_galgame_tl` 时直接用父目录，不再套一层。要换位置就传 `--out-dir`。

举例（拖的是外层包，引擎在内层）：

```
~/下载/Nano-control Plus v23 hotfixes/          ← 拖进来这层
└── Nano-control Plus v23/                      ← 引擎根
        data/  js/  Game.exe

~/下载/Nano-control Plus v23 hotfixes/_galgame_tl/           ← 产物目录
├── Nano-control Plus v23.text.json      完整提取结果（带 loc，可手改后 apply）
├── Nano-control Plus v23.cache.json     翻译缓存（裸 {src: dst}，断了重跑接着来）
├── Nano-control Plus v23.glossary.json  自动生成的术语表
└── Nano-control Plus v23.status.txt     batch_run.sh 写的状态
```

文件名一律用**引擎根的名字**，跟缓存 / 术语表 / status 三处保持同一口径。

---

## 踩坑总表

按发现顺序，全部是实测踩出来的：

| # | 坑 | 现象 | 根因 | 修法 |
|---|---|---|---|---|
| 1 | Ren'Py 对话没变 | 只写 strings 表 | 对话必须写 `translate <lang> <label>_<md5>:` 块 | 生成完整 tl |
| 2 | 全部 Orphan Translations | menu 内 say 都加了 nointeract | 只有 menu prompt 是 `interact=False` | 判据加 `choice_indent < 0` |
| 3 | 上千条 identifier 错位 | say 带 attributes 被丢弃 | `SAY_RE` 只认「who + 引号」 | `_ATTR_SAY_RE` + attrs 参与 md5 |
| 4 | 台词不显示 | 未翻成的句子被 skip | `--count` 按 identifier 查表，缺块 = missing | 一律写出，正文用原文占位 |
| 5 | 空台词丢失 | `if not text.strip(): continue` | 空台词 digest 固定 `0ae9bcd0` | 不去空 |
| 6 | 菜单还是英文 | menu 选项文本没进 strings | `"Daisy":` 被 continue 掉了 | 收进 strings 表 |
| 7 | 整张 strings 表失效 | `A translation for "Sex" already exists` | 同一个 `old "…"` 出现两次 | 按原文去重 |
| 8 | 中文全方框 | `font_replacement_map["x.ttf"]` | key 是三元组 `(fn, bold, italics)` | 四种组合全注册 |
| 9 | 选项全方框 | 只改 `gui.text_font` | `choice_button_text_font` define 时已固化 | 遍历 `vars(gui)` + 补 style |
| 10 | `▸` 变 `⊠` | CJK 字体无 U+25B8 | `skip_triangle` 写死 DejaVuSans | `FontGroup` 符号回退 |
| 11 | 游戏打不开 | `screen statement expects a non-empty block` | unrpyc `-c` 覆盖了明文 rpy，丢 `pass` | 只反编译无同名 .rpy 的 rpyc |
| 12 | 并发落盘崩 | 4022 次 `FileNotFoundError` / `dictionary changed size during iteration` | 多线程抢同一个 `.tmp` | `_save_lock` + `_lock` 分工 |
| 13 | 进度条 470% | `setFormat` 里 `%v` 是 0-1000 原始值 | Qt 的 `%v` 不是百分比 | 自己算 `f"{frac*100:.0f}%"` |
| 14 | 疯狂拒绝刷屏 | 几十行「检测到拒绝」 | ①检测器误杀 ②一句被拒整批重跑 | 重写判据 + 只重试被拒句 |
| 15 | 译文整体错位 | 模型返 7 条却要 20 句 | `_repair_length` 用空串补齐 | 少了返回 `None`，二分重试 |
| 16 | 一批全灭 | `Invalid control character at: line 1 column 142` | 模型把换行直接输进 JSON | 四级容错 + 前缀抢救 |
| 17 | 89% 句子失败 | 日志只说「数量不符」 | **HTTP 429 被 `except Exception` 静默吞掉** | `_is_rate_limited` + 账号轮换 |
| 18 | 满屏「抱歉」写进游戏 | 拒绝文本被当译文 | 没检测拒绝 / 检测了但没拦 | 六层机制 + 降级保留原文 |
| 19 | 术语表混进普通词 | `King→国王`、`Lust→欲望` | `LATIN_NAME_RE` 只看首字母大写 | 小写占比 > 3% 剔除 |
| 20 | 人名抓不到 | 「リリスちゃん」整串被当词 | 片假名贪婪匹配 | 敬称处断开的先行断言 |
| 21 | 生成术语表报「没有文本」 | `找不到 Data/*.rvdata2` | `run(steps=["detect","extract"])` 漏了 `prepare` | 加 `prepare` |
| 22 | VX Ace 改完还是英文 | 数据全对但游戏显示原文 | **RGSS3 优先读 `Game.rgss3a`** | `repack()` 重打包 |
| 23 | 解包目录多一层 | 全落到 `Data/Data/` | 条目名自带 `Data/` 前缀 | 解到 `root` 不是 `root/"Data"` |
| 24 | 人物名/选项没翻 | apply 只筛 `kind=="dialogue"` | 漏 2984 name + 34 choice | 全 kind 写回 |
| 25 | 战斗逻辑废了 | `<tp mode: 0>` → `<传送模式: 0>` | 脚本标签被当台词翻了 | `is_script_text()` 三判据 |
| 26 | 正常台词被误伤 | `Will cause fits of anger if placed in mouth.` 被跳过 | 脚本判据放太宽（含 `if `/`def `） | 收紧到 RGSS 特征 |
| 27 | 纯 Windows 包被塞垃圾 | 多出 `lib/linux-x86_64/*.so` | `ensure_libglu` 无条件执行 | `is_windows_build()` 短路 |
| 28 | 简繁交错 | 12.3% 译文混繁体 | 模型滑到繁体 | zhconv `zh-cn` 清洗 |
| 29 | 谷歌 429 | `translate.googleapis.com` 全 429 | gtx 端点限流 | 换 `clients5` + `dict-chrome-ex` |
| 30 | 网络不通 | 所有谷歌端点 TIMEOUT | 没走代理 | `detect_proxy()` 探 7890 |
| 31 | 推理模型返回 null | `content: null, finish_reason: "length"` | `max_tokens` 全被思维链吃掉 | 给 8192（super-vl 要 16000） |
| 32 | 思维链被当译文 | 译文里出现「让我想想…」 | 没分离 `reasoning_content` | 两个字段分开取 |
| 33 | 输出目录嵌套 | `_galgame_tl/_galgame_tl/` | 默认目录已在 `_galgame_tl` 下 | `_out_dir()` 检测父目录名 |
| 34 | 日志刷屏卡死系统 | 一条 `grep -r` 全盘扫描 | IO 打满 | 别全盘扫描 |
| 35 | 速度突然掉 15 倍 | 主模型配额耗尽，整批掉 NVIDIA 兜底（单批 88s） | 配额按**模型**算，只轮换账号没用 | `model_fallbacks` 逐模型降级 + `probe_route` 开局探测 |
| 36 | 快捷方式删不掉 | 库页点删除只提示「目录不存在」 | ①游戏目录已被手动删就整条 blocked ②slug 按新标题重算，旧文件哈希对不上 | 目录没了走 `stale` 分支照删孤儿；`shortcut_files` 加 `.desktop` 内容反查 |

---

## 常见问题

| 现象 | 原因 | 解法 |
|---|---|---|
| 对话没变，菜单变了 | 只写了 strings 表 | 工具已生成正确格式；手改的话见 [Ren'Py](#renpy) |
| 全是方块 / 豆腐 | 字体没汉字字形，或 `font_replacement_map` 用错 key、`choice_button_text_font` 没跟着改 | 已自动处理；手改见上面「字体」两条 |
| 某个符号是方框（`▸` `♪`） | CJK 字体缺那个码位 | `FontGroup` 符号回退已处理；自己加见 [FontGroup](#字体符号回退fontgroup) |
| 中文不换行溢出框 | 缺 CJK 断行规则 | 自动处理（`config.language = "chinese"`） |
| 日志里一堆「未成功」 | 模型一直在拒 | 确认 NVIDIA / 谷歌兜底是开的；或降 batch 到 10、换 DeepSeek / Qwen |
| 一堆「429 / 频率限制」 | 账号或**该模型**的配额用完 | 自动轮换账号 + 自动降级到别的模型（`deepseek-v4-flash` 等同代）；全用完才等重置 |
| 翻得比昨天慢很多 | 换个模型试试，看日志第一行「额度探测」 | 主模型配额按天重置，日志会写明哪个模型已耗尽 |
| 重复运行出现「【译】早安」 | 旧版本的问题 | 已修：从 `_bak_data` 读原文 |
| VX Ace 改完还是英文 | 只改了 `Data/` 没重打包 `Game.rgss3a` | 已在 `apply` 里自动重打包 |
| rpyc 反编译失败 | 脚本混淆 | `--try-harder` 已开；极端混淆需手动处理 |
| Unity 改完没生效 | 文本在 MonoBehaviour 裸字节里 | `--unity-runtime`（BepInEx） |
| Unity 闪过 logo 后黑屏 | 对象长度被 dll 布局锁死，改长就丢弃 | 同上，别再硬改资源 |
| Unity 满屏方框 | 文本已换成中文，但 TMP 字体没有汉字 | 装 `arialuni_sdf_u2018` 字体包 |
| Unity 打字机中间态是英文 | 说话人名和台词是两个 Text 组件 | 用去掉说话人前缀的词表 |
| WorkBuddy 网关连不上 | 那把 Bearer 是进程内随机的 | 改用「直连，免 token」 |
| 游戏打开很卡 | 缺 libGLU，退回软件渲染 | 见[运行环境修复](#运行环境修复) |
| 游戏打不开，`wayland not available` | Ren'Py 7.3.x 不支持 Wayland | 强制 X11，见[运行环境修复](#运行环境修复) |
| Windows 游戏跑不起来 | 本机没有 Proton / Wine | 翻译不需要它们；游玩用 `./gtl windows` 生成启动脚本，见 [Windows 游戏](#windows-游戏) |

---

## 还原

```bash
# Ren'Py：删 tl 目录，rpa 改回来
rm -rf "GameDir/game/tl/chinese"
mv "GameDir/game/archive.rpa.bak" "GameDir/game/archive.rpa"

# RPG Maker MV/MZ：data 换回备份
rm -rf "GameDir/www/data" && mv "GameDir/www/_bak_data" "GameDir/www/data"

# RPG Maker VX Ace：归档换回原版
mv "GameDir/Game.rgss3a.orig" "GameDir/Game.rgss3a"
rm -rf "GameDir/Data" "GameDir/_bak_data"

# Unity：.orig 换回来
find GameDir -name '*.orig' -exec sh -c 'mv "$1" "${1%.orig}"' _ {} \;
```

Ren'Py 的 tl 目录完全独立，删掉等于没动过。VX Ace 的 `Game.rgss3a.orig`
是第一次重打包时自动留的。

---

## 已验证 / 未验证

### 真机验证（不是「应该能跑」）

**Savior 0.16c 全量实跑**（Ren'Py 7.3.2.320，4.5G 素材，31448 个对话块 /
19882 条唯一文本 / 636 条 strings，WorkBuddy `deepseek-v4.1-flash` 4 路并发）：

- `translate chinese --count` → **0 missing dialogue translations,
  0 missing string translations**
- identifier 与官方 `renpy.sh ... translate chinese` 生成结果**逐条对齐：
  31449 / 31449，缺 0 多 0**
- `lint`：31448 dialogue blocks ↔ 31448 翻译块，无 Orphan Translations
- `compile` 生成 16 个 rpyc
- **运行时探针**（`config.start_callbacks` 里查
  `translator.language_translates`）：`start_0f45e4c4` /
  `v16_ruri_evil3_4d4621a5` / `v16_evil_route_d032bb66` 等关键块都能取到
  中文正文；`translate_string("Back")` → `返回`、`"Skip Mode"` →
  `跳过模式`、`"Footjob"` → `足交`；`language_translates` 共 31448 条

**BlossomOfPleasure 0.424 全量实跑**（Ren'Py 8.5.2，42033 个对话块 /
6887 条 strings）：

- `translate chinese --count` → **0 missing dialogue translations,
  0 missing string translations**
- 42033 / 42033 逐条对齐；`Renderer: 'AMD Radeon RX 6700S'` 正常启动无 errors.txt
- 第一次跑时 58% 的台词漏翻（say 带 attributes），修完才全

**The Last Sovereign 1.2.2**（RPG Maker VX Ace，1304MB InstallShield 安装包）：

- 拖 exe → 自动拆出 1154 文件 → 识别 `rpgmaker (VX Ace)`
- 解 `Game.rgss3a`（862MB / 5512 条目）→ 提取 11882 条（唯一 10589）
- 跳过 339 条脚本标签/RGSS 代码
- 三道流水线跑完：`回填 11879 条`（8861 dialogue + 2984 name + 34 choice）
- **验收**：归档内文本 11882 条 / 含中文 11485 条（**96.66%**）/
  标签污染 **0 条** / 真英文残留 3 条（`\n\n`、`「Death？」`、`OooOOooh？`）
- 归档与磁盘明文两处独立核对，数字完全一致
- **重打包后进游戏验证**：中文正常显示
- `System.rvdata2` 的 Marshal 往返**字节完全一致**（121582 → 121582）

**Windows → Linux 引擎移植**（`--native` 旧路线，真游戏）：只剩
`py3-windows-x86_64` 的 6.3G Ren'Py 8.5 包，补上 `lib/py3-linux-x86_64/` 和
生成的 `.sh` 后 `Ren'Py 8.5.2.26010301 / Renderer: 'AMD Radeon RX 6700S'`，
零报错、硬加速，**完全不经过 Wine**。这条要求本机正好有同版本的 Linux 引擎，
所以不是默认路线；Ren'Py 7.x（目录叫 `lib/linux-x86_64/`）、MV/MZ（nw.js）、
Unity（平台二进制）都不适用，默认走兼容层。

**组件级验证**：

- Ren'Py 提取：真实项目 71 条对话，label 归属正确
- Ren'Py 回填：70 个 `translate` 块，identifier 与官方逐字节一致
- RPG Maker MV：提取 15 条（含 401/102/402/405），回填 15 条，
  两次运行译文不叠加
- 拒绝检测：19 个用例全过；真实译文 10856 条零误判
- 三轮升级重试：mock 模型持续拒绝时正确降级为 deferred，保留原文
- 422 并发压测：4800 次并发写 + 落盘零错误
- 术语表自动生成（真模型）：18 句合成语料自动认出 8 条专有名词，
  `レベル/スキル/ゲーム/今日/本当/自分/判断` 一条没混入
- NVIDIA 兜底：之前 89% 失败的 60 句区间修复后 60/60 全翻
- 谷歌兜底：占位符 `⟨G0⟩`/`⟨G1⟩` 原样保留，4 句 1.88s
- 繁转简：7 个边界用例全过
- 脚本标签判据：13 个用例全过，339 条被跳过的零误杀

### 未在真实游戏上验证

- Unity `patch` 的极端情况：已在 1.2G 真实游戏（Together Again 1.0.3，
  Unity 2018.4.22f1 + Fungus）上验证 TextAsset 与 MonoBehaviour 双通路，
  2938 条全量回填、严格配对复检零误差；仍未验证的是加密 assetbundle 和
  IL2CPP 包（后者静态改不动，检测阶段就会提示走 BepInEx）
- `*.rpa` 解包（`unrpa -m` 标准用法，很老的 Ren'Py 5/6 版本可能不兼容）
- 跨大版本移植（8.5 的 Linux 引擎 + 7.3 的 Windows 游戏）：会给警告，未实测
- RPG Maker MV/MZ 的 nw.js 换壳：给的是流程，未在本机跑过（没装 nw.js）
- Unity 的 Wine 路线：本机没装 Wine，未实测

---

## 许可与致谢

本项目自身代码 MIT。

vendored 的第三方：

| 组件 | 许可 | 来源 |
|---|---|---|
| `vendor/unrpyc` | MIT | [CensoredUsername/unrpyc](https://github.com/CensoredUsername/unrpyc) |
| `vendor/rvdata` | MIT | [azureknight63/rpgvxace-mcp](https://github.com/azureknight63/rpgvxace-mcp) |
| `vendor/cabextract` | LGPL | Debian 包 `cabextract` / `libmspack` |

算法参考（只读源码取算法，没有直接使用代码）：

- RGSSAD 解密：[luxrck/rgssad](https://github.com/luxrck/rgssad)（Rust）、
  [KatyushaScarlet/RGSS-Extractor](https://github.com/KatyushaScarlet/RGSS-Extractor)（C#）
- Ren'Py identifier 算法：Ren'Py 官方源码
  `renpy/translation/__init__.py` / `renpy/ast.py` / `renpy/parser.py` / `renpy/lexer.py`

---

**给 Linux galgame 玩家的一点话**

这个工具是拿三个真实游戏、总计九万多条台词磨出来的。踩过的坑全写在上面，
希望后来的人少走几步。有问题提 issue，附上 `gtl detect` 的输出和日志。
