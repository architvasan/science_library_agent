#!/usr/bin/env bash
# Daily driver for science_library_agent.
#   1) fetch a fresh candidate pool   2) enrich free-form review notes
#   3) build the human-feedback digest 4) let headless Claude pick + commit
#
# Manual:     scripts/daily_run.sh
# Dry (no LLM): scripts/daily_run.sh --fetch-only
#
# All paths come from config.json via src/config_env.py (single source of truth).
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
BOOT_PY="${PYTHON:-python3}"

# resolve config into SLA_* env vars
if ! eval "$("$BOOT_PY" "$REPO/src/config_env.py" 2>/dev/null)"; then
  echo "[daily_run] ERROR: could not read config. Run scripts/setup.py first (config.json missing?)." >&2
  exit 1
fi
PY="${SLA_PYTHON:-$BOOT_PY}"
mkdir -p "$SLA_LOG_DIR"
LOG="$SLA_LOG_DIR/daily_$(date +%Y-%m-%d).log"
POOL="$(mktemp "${TMPDIR:-/tmp}/sla_pool_XXXX.json")"
DIGEST="$(mktemp "${TMPDIR:-/tmp}/sla_digest_XXXX.md")"
DECISIONS="$(mktemp "${TMPDIR:-/tmp}/sla_decisions_XXXX.json")"
cleanup() { rm -f "$POOL" "$DIGEST" "$DECISIONS"; }
trap cleanup EXIT

export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$HOME/.local/bin:$PATH"
echo "===== $(date '+%Y-%m-%d %H:%M:%S') daily run start =====" >> "$LOG"

# 1) fetch fresh candidates (excludes everything already in the corpus)
"$PY" "$REPO/src/fetch_candidates.py" --out "$POOL" \
  --per-subject "${SLA_PER_SUBJECT:-8}" --per-source "${SLA_PER_SOURCE:-40}" >> "$LOG" 2>&1
if [[ ! -s "$POOL" ]]; then
  echo "[daily_run] ERROR: candidate pool not produced; aborting." >> "$LOG"; exit 2
fi

# 2) make any free-form review notes Bases-ready (safe; keeps your prose)
"$PY" "$REPO/src/enrich_notes.py" >> "$LOG" 2>&1 || true

# 3) build the feedback digest from your review notes
"$PY" "$REPO/src/read_reviews.py" --out "$DIGEST" >> "$LOG" 2>&1 || echo "(no digest)" > "$DIGEST"

if [[ "${1:-}" == "--fetch-only" ]]; then
  echo "[daily_run] fetch-only: pool=$POOL digest=$DIGEST" >> "$LOG"
  echo "pool: $POOL"; echo "digest: $DIGEST"; trap - EXIT; exit 0
fi

# 4) locate the Claude Code CLI
CLAUDE_BIN="${SLA_CLAUDE_BIN:-}"
[[ -z "$CLAUDE_BIN" ]] && CLAUDE_BIN="$(command -v claude || true)"
if [[ -z "$CLAUDE_BIN" ]]; then
  for c in "$HOME/.local/bin/claude" "$HOME/.claude/local/claude" "/opt/homebrew/bin/claude"; do
    [[ -x "$c" ]] && CLAUDE_BIN="$c" && break
  done
fi
if [[ -z "$CLAUDE_BIN" ]]; then
  echo "[daily_run] ERROR: 'claude' CLI not found. Set claude_bin in config.json." >> "$LOG"; exit 3
fi

ADD_CMD="$PY $REPO/src/add_papers.py --in $DECISIONS"
PROMPT="LIBRARY_DIR=$SLA_LIBRARY_DIR
STATE_PATH=$SLA_STATE_PATH
POOL=$POOL
DIGEST=$DIGEST
DECISIONS=$DECISIONS
ADD_CMD=$ADD_CMD
N_DAILY=${SLA_N_DAILY:-10}

$(cat "$REPO/src/agent_prompt.md")"

ADD_DIRS=(--add-dir "$SLA_LIBRARY_DIR")
[[ "$SLA_VAULT_DIR" != "$SLA_DAILY_DIR" ]] && ADD_DIRS+=(--add-dir "$SLA_VAULT_DIR")

echo "[daily_run] invoking $CLAUDE_BIN ..." >> "$LOG"
"$CLAUDE_BIN" -p "$PROMPT" \
  --allowedTools "Read" "Write" "Bash" "WebSearch" "Glob" "Grep" \
  --permission-mode bypassPermissions \
  "${ADD_DIRS[@]}" >> "$LOG" 2>&1
RC=$?
echo "[daily_run] claude exit=$RC" >> "$LOG"

# refresh the dashboard's frontier cache so serve_dashboard.py loads instantly
# (the dashboard reads corpus/state/reviews live; only the frontier feed is cached)
"$PY" -c "import sys; sys.path.insert(0,'$REPO/src'); import paperlib as P; P.frontier_cached(force=True)" >> "$LOG" 2>&1 || true

echo "===== $(date '+%Y-%m-%d %H:%M:%S') daily run end (rc=$RC) =====" >> "$LOG"
exit $RC
