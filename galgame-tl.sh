#!/usr/bin/env bash
# galgame-tl 启动器（桌面图标 / 命令行都走这个）
set -euo pipefail
HERE="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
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

cd "$HERE"
exec "$PY" "$HERE/app.py" "$@"
