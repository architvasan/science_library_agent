#!/usr/bin/env python3
"""Print the resolved config as shell `export` lines, so daily_run.sh has a single
source of truth (paperlib) for every path. Usage:  eval "$(python3 config_env.py)" """
import os, shlex
import paperlib as P


def sh(k, v):
    print(f"export {k}={shlex.quote(str(v))}")


cfg = P._CFG
sh("SLA_PYTHON", P.PYTHON_BIN)
sh("SLA_LIBRARY_DIR", P.LIBRARY_DIR)
sh("SLA_STATE_PATH", P.STATE_PATH)
sh("SLA_DAILY_DIR", P.DAILY_DIR)
sh("SLA_LOG_DIR", os.path.join(P.DAILY_DIR, "log"))
sh("SLA_VAULT_DIR", P.VAULT_AGENT_DIR)
sh("SLA_REVIEWS_DIR", P.VAULT_REVIEWS_DIR)
sh("SLA_CONFIG", P.CONFIG_PATH)
sh("SLA_REPO", P.REPO_ROOT)
sh("SLA_CLAUDE_BIN", cfg.get("claude_bin", ""))
sh("SLA_N_DAILY", cfg.get("n_daily", 10))
sh("SLA_PER_SUBJECT", cfg.get("per_subject", 8))
sh("SLA_PER_SOURCE", cfg.get("per_source", 40))
