#!/bin/sh
# SessionStart hook: print every Cursor rule and skill into Claude's context,
# so new files in .cursor/rules/ or .cursor/skills/ are picked up automatically.
cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0

files=$( { find .cursor/rules -type f \( -name '*.mdc' -o -name '*.md' \) 2>/dev/null; find .cursor/skills -name SKILL.md 2>/dev/null; } | sort )
[ -z "$files" ] && exit 0

echo "Project rules and skills from .cursor/ (AGENTS.md requires following these):"
echo "$files" | while IFS= read -r f; do
  printf '\n===== %s =====\n' "$f"
  cat "$f"
done
