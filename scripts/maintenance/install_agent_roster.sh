#!/bin/sh
# 저장소의 에이전트 정의서(agents/roster/wt-*.md)를 Claude Code의 사용자 에이전트 폴더에 연결한다.
#   install_agent_roster.sh            링크로 연결 (git pull 만으로 최신 유지)
#   install_agent_roster.sh --remove   이 스크립트가 만든 연결만 해제
# 이름이 같은 다른 에이전트가 이미 있으면 건드리지 않고 알린다.
set -eu
ROOT=$(cd "$(dirname "$0")/../.." && pwd -P)
SRC="$ROOT/agents/roster"
MODE=${1:-link}

for target in "$HOME/.claude/agents"; do
  parent=$(dirname "$target")
  if [ ! -d "$parent" ]; then
    echo "건너뜀 (도구 폴더 없음): $parent"
    continue
  fi
  mkdir -p "$target"
  for agent in "$SRC"/wt-*.md; do
    dest="$target/$(basename "$agent")"
    if [ -L "$dest" ]; then
      case "$(readlink "$dest")" in
        "$SRC"/*) rm -f "$dest" ;;
        *) echo "그대로 둠 (다른 에이전트가 같은 이름을 씀): $dest"; continue ;;
      esac
    elif [ -e "$dest" ]; then
      echo "그대로 둠 (다른 에이전트가 같은 이름을 씀): $dest"
      continue
    fi
    case "$MODE" in
      --remove) echo "해제: $dest" ;;
      *) ln -s "$agent" "$dest"; echo "연결: $dest" ;;
    esac
  done
done
