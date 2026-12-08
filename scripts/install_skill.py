#!/usr/bin/env python3
"""Install the /phone-a-paper skill into your Claude Code skills directory.

Copies skills/phone-a-paper/ to ~/.claude/skills/phone-a-paper/ (override with --dest) and
rewrites SKILL.md so the `$SLA_ROOT` placeholders become this checkout's absolute path — so the
skill (and its engine, src/literature_dive.py) runs from any working directory with no manual
editing.

By default the engine reads config.json at the repo root (created by scripts/setup.py). Pass
--config PATH to point at a config elsewhere; it is injected as SLA_CONFIG into the skill's
engine commands.

Idempotent — re-run after `git pull` to update. An existing install is backed up to SKILL.md.bak
unless you pass --force. Pure stdlib.

Examples
--------
  python3 scripts/install_skill.py                     # -> ~/.claude/skills/phone-a-paper/
  python3 scripts/install_skill.py --config ~/my/config.json
  python3 scripts/install_skill.py --dest ./.claude/skills   # project-scoped skill
"""
import argparse
import os
import shutil
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(REPO_ROOT, "skills", "phone-a-paper")
ENGINE = os.path.join(REPO_ROOT, "src", "literature_dive.py")
INVOKE = 'python3 "$SLA_ROOT/src/literature_dive.py"'


def main():
    ap = argparse.ArgumentParser(
        description="Install the /phone-a-paper skill with this repo's paths baked in.")
    ap.add_argument("--dest", default=os.path.expanduser("~/.claude/skills"),
                    help="skills directory to install into (default: ~/.claude/skills)")
    ap.add_argument("--config", default="",
                    help="path to a config.json elsewhere (injected as SLA_CONFIG); "
                         "default is <repo>/config.json")
    ap.add_argument("--force", action="store_true",
                    help="overwrite an existing install without backing it up")
    args = ap.parse_args()

    src_skill = os.path.join(SRC_DIR, "SKILL.md")
    if not os.path.exists(src_skill):
        sys.exit(f"[error] skill source not found: {src_skill}")
    if not os.path.exists(ENGINE):
        sys.exit(f"[error] engine not found: {ENGINE} (is this a full checkout?)")

    cfg = (os.path.abspath(os.path.expanduser(args.config)) if args.config
           else os.path.join(REPO_ROOT, "config.json"))
    if not os.path.exists(cfg):
        print(f"[warn] no config at {cfg} — run scripts/setup.py first, or the skill "
              f"won't find a library.", file=sys.stderr)

    text = open(src_skill, encoding="utf-8").read()
    # Inject SLA_CONFIG into the engine invocations only when a non-default config is given.
    if args.config:
        text = text.replace(INVOKE, f'SLA_CONFIG="{cfg}" python3 "{ENGINE}"')
    text = text.replace("$SLA_ROOT", REPO_ROOT)
    # Drop the manual "Installing this skill" section — it's installed now.
    marker = "\n## Installing this skill"
    if marker in text:
        text = text[:text.index(marker)].rstrip() + "\n"

    destdir = os.path.join(os.path.expanduser(args.dest), "phone-a-paper")
    dest_skill = os.path.join(destdir, "SKILL.md")
    if os.path.exists(dest_skill) and not args.force:
        bak = dest_skill + ".bak"
        shutil.copy2(dest_skill, bak)
        print(f"[backup]    existing skill -> {bak}")

    os.makedirs(destdir, exist_ok=True)
    for name in os.listdir(SRC_DIR):                 # copy any sibling files too (future-proof)
        if name == "SKILL.md":
            continue
        s = os.path.join(SRC_DIR, name)
        if os.path.isfile(s):
            shutil.copy2(s, os.path.join(destdir, name))
    with open(dest_skill, "w", encoding="utf-8") as f:
        f.write(text)

    print(f"[installed] {dest_skill}")
    print(f"[engine]    {ENGINE}")
    print(f"[config]    {cfg}" + ("" if os.path.exists(cfg) else "  (missing — run setup.py)"))
    print("\nDone. Start a new Claude Code session, then run:  /phone-a-paper <concept>")


if __name__ == "__main__":
    main()
