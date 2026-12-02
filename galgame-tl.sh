#!/usr/bin/env bash
# galgame-tl 启动器（桌面图标 / 命令行都走这个）
set -euo pipefail
# P2-13：以前用 readlink -f "$0"。脚本被 `source` 时 $0 是父 shell、
# 指向错误目录（误报「找不到 venv」）；macOS/BSD 的 readlink 也不支持 -f。
# 改用 BASH_SOURCE[0]，再兜一层。
_SRC="${BASH_SOURCE[0]:-$0}"
HERE="$(cd "$(dirname "$_SRC")" 2>/dev/null && pwd -P)" || HERE="$PWD"
# 用 venv 里的解释器绝对路径直接 exec，不需要额外的 --python 参数：
#   * PySide6 / UnityPy 只装在 .venv 里，系统 python 跑 app.py 会 ImportError；
#   * 用绝对路径就不依赖调用者的 cwd。
# 下面仍然 cd 一下：app.py 里有按相对路径找 glossary.json / vendor 的地方，
# 从桌面图标启动时 cwd 可能是 / 或 ~。
PY="$HERE/.venv/bin/python"

if [ ! -x "$PY" ]; then
  echo "找不到 venv: $PY" >&2
  echo "先跑: cd '$HERE' && uv venv -p 3.12 .venv && uv pip install -r requirements.txt" >&2
  exit 1
fi

# Qt 在 Wayland 下有时需要回退，让用户能用 GALGAME_TL_QT_PLATFORM 覆盖
if [ -n "${GALGAME_TL_QT_PLATFORM:-}" ]; then
  export QT_QPA_PLATFORM="$GALGAME_TL_QT_PLATFORM"
fi

# P2-13：以前把任意额外参数原样交给 app.py，而 QApplication(sys.argv) 遇到
# 不认识的 --xxx 会打印 Unknown option 后直接退出 —— 桌面文件带个参数就静默
# 起不来。只透传 Qt 自己能识别的开关及其值，其余丢弃。
QT_ARGS=()
_want_value=0
for a in "$@"; do
  if [ "$_want_value" = 1 ] && [ "${a#-}" = "$a" ]; then
    QT_ARGS+=("$a"); _want_value=0; continue
  fi
  _want_value=0
  case "$a" in
    -platform|-platformpluginpath|-style|-stylesheet)
      QT_ARGS+=("$a"); _want_value=1 ;;
    --style=*|-platform=*|-stylesheet=*)
      QT_ARGS+=("$a") ;;
    -reverse|-widgetcount)
      QT_ARGS+=("$a") ;;
    *) ;;   # 未知参数直接丢
  esac
done

# 缺 PySide6 时桌面图标启动没有终端，会静默消失 —— 先探一下，给出可读提示
if ! "$PY" -c "import PySide6" >/dev/null 2>&1; then
  echo "venv 里缺 PySide6: $PY" >&2
  echo "先跑: cd '$HERE' && uv pip install -r requirements.txt" >&2
  exit 1
fi

cd "$HERE"
if [ ${#QT_ARGS[@]} -gt 0 ]; then
  exec "$PY" "$HERE/app.py" "${QT_ARGS[@]}"
else
  exec "$PY" "$HERE/app.py"
fi
