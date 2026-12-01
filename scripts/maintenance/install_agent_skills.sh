#!/bin/sh
# 저장소의 프로젝트 스킬(agents/skills/wt-*)을 각 에이전트 도구의 사용자 스킬 폴더에 연결한다.
#   install_agent_skills.sh            링크로 연결 (git pull 만으로 최신 유지)
#   install_agent_skills.sh --copy     복사 (링크를 따라가지 못하는 도구용)
#   install_agent_skills.sh --remove   이 스크립트가 만든 연결만 해제
# 이름이 같은 다른 스킬이 이미 있으면 건드리지 않고 알린다.
set -eu
ROOT=$(cd "$(dirname "$0")/../.." && pwd -P)
SRC="$ROOT/agents/skills"
MODE=${1:-link}
MARK=".whale_tracking_skill"

for target in "$HOME/.claude/skills" "$HOME/.codex/skills" "$HOME/.gemini/config/skills" "$HOME/.agents/skills"; do
  parent=$(dirname "$target")
  if [ ! -d "$parent" ]; then
    echo "건너뜀 (도구 폴더 없음): $parent"
    continue
  fi
  mkdir -p "$target"
  for skill in "$SRC"/wt-*/; do
    name=$(basename "$skill")
    dest="$target/$name"
    ours=no
    if [ -L "$dest" ]; then
      case "$(readlink "$dest")" in "$SRC"/*) ours=yes ;; esac
    elif [ -f "$dest/$MARK" ]; then
      ours=yes
    fi
    if [ -e "$dest" ] || [ -L "$dest" ]; then
      if [ "$ours" = no ]; then
        echo "그대로 둠 (다른 스킬이 같은 이름을 씀): $dest"
        continue
      fi
      rm -rf "$dest"
    fi
    case "$MODE" in
      --remove) echo "해제: $dest" ;;
      --copy) cp -R "${skill%/}" "$dest"; : > "$dest/$MARK"; echo "복사: $dest" ;;
      *) ln -s "${skill%/}" "$dest"; echo "연결: $dest" ;;
    esac
  done
done
