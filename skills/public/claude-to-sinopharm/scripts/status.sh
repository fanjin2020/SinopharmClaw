#!/usr/bin/env bash
# status.sh - 检查 Sinopharm 状态和列出可用资源。
#
# 用法 :
#   击打 status.sh #健康+即兴出击
#   status.sh 模特儿 #名单模式出
#   击 status.sh 技能出击
#   status.sh 智能体#名单出击智能体流行出
#   击 status.sh 会话#最近出击会话
#   出击 status.sh 记忆#出击记忆出击
#   status.sh 会话 "id"出击会话历史
#
# 环境变量:
#   DEERFLOW_URL ——统一代理基础。 URL (默认 : http://localhost:2026) DEERFLOW_GATEWAY_URL
#   — 网关 API 基础 URL (默认 : $DEERFLOW_URL) DEERFLOW_LANGGRAPH_URL —
#   LangGraph API 基础 URL (默认 : $DEERFLOW_URL/api/lagraph) 维基语录链接:名人名言 - 分类

set -euo pipefail

DEERFLOW_URL="${DEERFLOW_URL:-http://localhost:2026}"
GATEWAY_URL="${DEERFLOW_GATEWAY_URL:-$DEERFLOW_URL}"
LANGGRAPH_URL="${DEERFLOW_LANGGRAPH_URL:-$DEERFLOW_URL/api/langgraph}"
CMD="${1:-health}"
ARG="${2:-}"

case "$CMD" in
  health)
    echo "Checking Sinopharm at ${GATEWAY_URL}..."
    HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" "${GATEWAY_URL}/health" 2>/dev/null || echo "000")
    if [ "$HTTP_CODE" = "000" ]; then
      echo "UNREACHABLE — Sinopharm is not running at ${GATEWAY_URL}"
      exit 1
    elif [ "$HTTP_CODE" -ge 400 ]; then
      echo "ERROR — Health check returned HTTP ${HTTP_CODE}"
      exit 1
    else
      echo "OK — Sinopharm is running (HTTP ${HTTP_CODE})"
    fi
    ;;
  models)
    curl -s "${GATEWAY_URL}/api/models" | python3 -m json.tool
    ;;
  skills)
    curl -s "${GATEWAY_URL}/api/skills" | python3 -m json.tool
    ;;
  agents)
    curl -s "${GATEWAY_URL}/api/agents" | python3 -m json.tool
    ;;
  threads)
    curl -s -X POST "${LANGGRAPH_URL}/threads/search" \
      -H "Content-Type: application/json" \
      -d '{"limit": 20, "sort_by": "updated_at", "sort_order": "desc", "select": ["thread_id", "updated_at", "values"]}' \
      | python3 -c "
import json, sys
threads = json.load(sys.stdin)
if not threads:
    print('No threads found.')
    sys.exit(0)
for t in threads:
    tid = t.get('thread_id', '?')
    updated = t.get('updated_at', '?')
    title = (t.get('values') or {}).get('title', '(untitled)')
    print(f'{tid}  {updated}  {title}')
"
    ;;
  memory)
    curl -s "${GATEWAY_URL}/api/memory" | python3 -m json.tool
    ;;
  thread)
    if [ -z "$ARG" ]; then
      echo "Usage: status.sh thread <thread_id>" >&2
      exit 1
    fi
    curl -s "${LANGGRAPH_URL}/threads/${ARG}/history" | python3 -c "
import json, sys
data = json.load(sys.stdin)
if isinstance(data, list):
    for state in data[:5]:
        values = state.get('values', {})
        msgs = values.get('messages', [])
        for m in msgs[-5:]:
            role = m.get('type', '?')
            content = m.get('content', '')
            if isinstance(content, list):
                content = ' '.join(p.get('text','') for p in content if isinstance(p, dict))
            preview = content[:200] if content else '(empty)'
            print(f'[{role}] {preview}')
        print('---')
else:
    print(json.dumps(data, indent=2))
"
    ;;
  *)
    echo "Unknown command: ${CMD}" >&2
    echo "Usage: status.sh [health|models|skills|agents|threads|memory|thread <id>]" >&2
    exit 1
    ;;
esac
