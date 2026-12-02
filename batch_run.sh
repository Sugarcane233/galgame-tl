#!/usr/bin/env bash
# 批量收尾脚本模板：跑一轮 → 统计还缺多少 → 把状态写成一个文件
#
# 用法
# ----
#   ./batch_run.sh /path/to/GameDir [/path/to/out_dir]
#
# 适合挂成定时任务（cron / systemd timer），跑完自己写状态文件，
# 不用人盯着几万句翻译。缓存命中的句子会跳过，所以随时能重跑。
#
# 改这三行就够了：
TOOL="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
GAME="${1:?用法: $0 <游戏目录> [输出目录]}"

# NAME / OUT 必须和 Pipeline 内部的口径一致（审计 P0-2 / P0-3）：
#   * 缓存与产物名用的是 `Pipeline.engine_root().name`（引擎真正所在那一层），
#     不是 `basename "$GAME"`。拖外层发行包时两者差一级（发行包常见
#     `<游戏名>/<游戏名>/`），用 basename 就会去找一个永远不存在的术语表 /
#     缓存 → 术语表永不加载、still_missing 恒 -1。
#   * 默认产物目录是 `<引擎根>/../_galgame_tl/`（父目录已经叫 _galgame_tl 时
#     直接用父目录），不是固定的 ~/下载/_galgame_tl。
# 所以这里直接问工具本身，不自己猜目录层级。
# NAME 里可能有空格（"Nano-control Plus v23"），用 TAB 当字段分隔，
# 默认 IFS 会把名字切成两半。
IFS=$'\t' read -r NAME OUT_DEFAULT <<EOF
$(GTL_TOOL="$TOOL" "$TOOL/.venv/bin/python" - "$GAME" <<'PY'
import os, sys
from pathlib import Path
sys.path.insert(0, os.environ["GTL_TOOL"])
try:
    from core.detect import detect
    from core.pipeline import Pipeline, PipelineOptions
    p = Pipeline(PipelineOptions(target=sys.argv[1]))
    p.det = detect(sys.argv[1])
    print("{}\t{}".format(p.engine_root().name, p._out_dir()))
except Exception:
    # 识别失败也要能给出一个可用的名字/目录，别让脚本空着跑
    g = Path(sys.argv[1]).resolve()
    print("{}\t{}".format(g.name, g.parent / "_galgame_tl"))
PY
)
EOF
unset IFS
OUT="${2:-$OUT_DEFAULT}"

GLOSSARY="$OUT/$NAME.glossary.json"
CACHE="$OUT/$NAME.cache.json"
TEXT="$OUT/$NAME.text.json"
STATUS="$OUT/$NAME.status.txt"
LOCK="/tmp/galgame-tl_$(echo "$NAME" | tr -cd 'A-Za-z0-9._-').lock"
RUNLOG="/tmp/galgame-tl_$(echo "$NAME" | tr -cd 'A-Za-z0-9._-').run.log"

# 想换模型 / 关掉某道兜底，改这行
GTL_ARGS=(--model deepseek-v4.1-flash --batch 20 --concurrency 4)

cd "$TOOL" || exit 1
mkdir -p "$OUT"

# 防止两个实例同时跑（定时任务 + 手动 撞车会抢配额）
exec 9>"$LOCK"
if ! flock -n 9; then
    echo "state=busy" > "$STATUS"
    echo "另一个实例正在跑，本次跳过"
    exit 0
fi

log() { echo "[$(date +%H:%M:%S)] $*"; }

# 0) 有别的 gtl 进程在跑就等着，别抢配额
for _ in $(seq 1 120); do
    pgrep -f "gtl run .*$NAME" >/dev/null || break
    sleep 10
done

log "开始跑批: $NAME（产物目录 $OUT）"
START=$(date +%s)

# 1) 全量跑（缓存命中的直接跳过，所以这一步只补没翻过的）
#
# 为什么每次都带 --auto-glossary（审计 P1-3）：
# 命令行 `--glossary` 只负责「用已有术语表翻译」，不会自己生成。批量场景下
# 第一轮没人手动点「自动生成术语表」，于是整场跑下来人名全靠模型自由发挥，
# 后续再补术语表就得全量重翻（缓存里已经是错译名）。戴着 --auto-glossary
# 跑，第一轮就把术语表建出来并写到 $GLOSSARY；已存在的条目不会被覆盖，
# 后面每轮只是补空缺，代价很小。
ARGS=("$GAME" --out-dir "$OUT" "${GTL_ARGS[@]}")
ARGS+=(--glossary "$GLOSSARY" --auto-glossary)
GTL_REEXEC=1 timeout 7200 .venv/bin/python gtl run "${ARGS[@]}" > "$RUNLOG" 2>&1
RC=$?
ELAPSED=$(( $(date +%s) - START ))

# 2) 从日志里抠统计
grab() { grep -oE "$1 [0-9]+" "$RUNLOG" 2>/dev/null | grep -oE "[0-9]+" | tail -1; }
TOTAL=$(grab "唯一句子")
PENDING=$(grab "待翻")
TRANSLATED=$(grab "译出")
DEFERRED=$(grab "未成功")
# 兜底计数必须带前缀：summary 里「NVIDIA Nemotron 兜底 N 句」后面还有
# 「谷歌翻译兜底 M 句」，只 grab "兜底" 的 tail -1 取到的是后一句（审计 P2-2）。
NVUSED=$(grab "NVIDIA Nemotron 兜底")
GFUSED=$(grab "谷歌翻译兜底")
APPLIED=$(grab "写入")

# 3) 缓存里还剩多少没翻的（这是最准的口径）
MISSING=-1
if [ -f "$CACHE" ] && [ -f "$TEXT" ]; then
    MISSING=$("$TOOL/.venv/bin/python" - "$CACHE" "$TEXT" <<'PY'
import json, sys
try:
    cache = json.load(open(sys.argv[1], encoding="utf-8"))
    items = json.load(open(sys.argv[2], encoding="utf-8"))
    items = items["items"] if isinstance(items, dict) else items
    srcs = {it.get("src", "") for it in items if it.get("src")}
    print(len(srcs - set(cache)))
except Exception:
    print(-1)
PY
)
fi

# 4) 状态按退出码区分（审计 P0-4）
# `gtl run` 的 RC 是有意义的：0 才算真的跑完；124 是 timeout 7200 到点被杀；
# 其他非 0（依赖缺失、模型全挂、识别失败）都是失败。无条件写 done 会让
# cron 以为已完工，再也不会补跑。
case "$RC" in
    0)   STATE=done ;;
    124) STATE=timeout ;;
    *)   STATE=failed ;;
esac

{
    echo "state=$STATE"
    echo "rc=$RC"
    echo "elapsed=$ELAPSED"
    echo "total=$TOTAL"
    echo "pending_before=$PENDING"
    echo "translated=$TRANSLATED"
    echo "deferred=$DEFERRED"
    echo "nv_fallback_calls=$NVUSED"
    echo "gf_fallback_calls=$GFUSED"
    echo "applied=$APPLIED"
    echo "still_missing=$MISSING"
    echo "finished_at=$(date '+%Y-%m-%d %H:%M:%S')"
} > "$STATUS"

log "完成 state=$STATE rc=$RC 耗时=${ELAPSED}s 译出=$TRANSLATED 未成功=$DEFERRED 仍缺=$MISSING"
log "状态已写入 $STATUS，完整日志 $RUNLOG"
