#!/usr/bin/env python3
"""One-time setup for science_library_agent.

Creates config.json, the library directory + one folder per subject, the review
surface (Obsidian folder or <library>/_daily), and an OS-appropriate scheduler
file (launchd on macOS, a cron line on Linux). Optionally seeds the initial corpus.

Examples
--------
# minimal: library in ~/science_library, reviews under _daily, seed 300 papers
python3 scripts/setup.py --library-dir ~/science_library --seed

# with Obsidian: write/read review notes in a vault folder
python3 scripts/setup.py --library-dir ~/science_library \
    --vault-dir "~/Documents/MyVault/Paper Agent" \
    --vault-reviews-relpath "Paper Agent/Reviews" --seed

# re-run safely to update config / regenerate the scheduler file (idempotent)
"""
import argparse, json, os, shutil, stat, sys, subprocess
from datetime import datetime

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def exp(p):
    return os.path.abspath(os.path.expanduser(os.path.expandvars(p))) if p else p


def main():
    ap = argparse.ArgumentParser(formatter_class=argparse.RawDescriptionHelpFormatter,
                                 description=__doc__)
    ap.add_argument("--library-dir", default="~/science_library",
                    help="where the corpus (one folder per subject), state, and logs live")
    ap.add_argument("--subjects", default=None,
                    help="path to your subjects.json (default: repo subjects.json, "
                         "seeded from subjects.example.json if absent)")
    ap.add_argument("--vault-dir", default="",
                    help="optional Obsidian folder for review notes; omit to use <library>/_daily")
    ap.add_argument("--vault-reviews-relpath", default="",
                    help="Reviews folder path relative to the VAULT ROOT (for the Bases filter)")
    ap.add_argument("--python-bin", default=sys.executable,
                    help="python3 the scheduled job should use")
    ap.add_argument("--claude-bin", default="", help="absolute path to the Claude Code CLI (optional)")
    ap.add_argument("--label", default="com.sciencelibrary.agent", help="launchd label")
    ap.add_argument("--hour", type=int, default=7)
    ap.add_argument("--minute", type=int, default=30)
    ap.add_argument("--n-daily", type=int, default=10)
    ap.add_argument("--seed", action="store_true", help="build the initial corpus now")
    ap.add_argument("--target-total", type=int, default=300, help="initial corpus size when --seed")
    args = ap.parse_args()

    library = exp(args.library_dir)
    subjects_path = exp(args.subjects) if args.subjects else os.path.join(REPO, "subjects.json")
    vault = exp(args.vault_dir) if args.vault_dir else ""

    # 1) subjects.json -------------------------------------------------------
    if not os.path.exists(subjects_path):
        shutil.copy(os.path.join(REPO, "subjects.example.json"), subjects_path)
        print(f"[setup] created {subjects_path} from subjects.example.json — EDIT IT for your fields.")
    with open(subjects_path) as f:
        subjects = json.load(f)["subjects"]

    # 2) config.json ---------------------------------------------------------
    cfg = {
        "library_dir": args.library_dir,
        "subjects_path": subjects_path,
        "vault_agent_dir": args.vault_dir,
        "vault_reviews_relpath": args.vault_reviews_relpath,
        "python_bin": args.python_bin,
        "claude_bin": args.claude_bin,
        "n_daily": args.n_daily,
        "per_subject": 8,
        "per_source": 40,
    }
    cfg_path = os.path.join(REPO, "config.json")
    with open(cfg_path, "w") as f:
        json.dump(cfg, f, indent=2)
    print(f"[setup] wrote {cfg_path}")

    # 3) library + subject folders ------------------------------------------
    os.makedirs(os.path.join(library, ".state"), exist_ok=True)
    os.makedirs(os.path.join(library, "_daily", "log"), exist_ok=True)
    for name in subjects:
        os.makedirs(os.path.join(library, name), exist_ok=True)
    print(f"[setup] library ready at {library} with {len(subjects)} subject folders")

    # 4) review surface ------------------------------------------------------
    review_root = vault or os.path.join(library, "_daily")
    reviews_dir = os.path.join(review_root, "Reviews")
    os.makedirs(reviews_dir, exist_ok=True)
    _write_once(os.path.join(review_root, "Reviews.md"), REVIEWS_MD)
    if vault:
        os.makedirs(os.path.join(review_root, "_templates"), exist_ok=True)
        shutil.copy(os.path.join(REPO, "docs", "templates", "Paper Note.md"),
                    os.path.join(review_root, "_templates", "Paper Note.md"))
        relpath = args.vault_reviews_relpath or "Reviews"
        _write_once(os.path.join(review_root, "Paper Agent.base"), _base_file(relpath))
        print(f"[setup] Obsidian review folder ready at {review_root}")
    else:
        print(f"[setup] reviews will live at {review_root} (no Obsidian)")

    # 5) scheduler -----------------------------------------------------------
    daily = os.path.join(REPO, "scripts", "daily_run.sh")
    os.chmod(daily, os.stat(daily).st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    gen = os.path.join(REPO, "scripts", "generated")
    os.makedirs(gen, exist_ok=True)
    if sys.platform == "darwin":
        plist = os.path.join(gen, f"{args.label}.plist")
        with open(plist, "w") as f:
            f.write(_plist(args.label, daily, library, args.hour, args.minute))
        print("\n[setup] macOS scheduler written. To enable the daily run:")
        print(f"  cp '{plist}' ~/Library/LaunchAgents/")
        print(f"  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/{args.label}.plist")
        print(f"  launchctl kickstart gui/$(id -u)/{args.label}   # run once now (optional)")
    else:
        print("\n[setup] Linux: add this cron line (crontab -e) for a daily run:")
        print(f"  {args.minute} {args.hour} * * *  {daily} >> {library}/_daily/log/cron.log 2>&1")

    # 6) optional seed -------------------------------------------------------
    if args.seed:
        print(f"\n[setup] seeding initial corpus (~{args.target_total} papers)...")
        env = dict(os.environ, SLA_CONFIG=cfg_path)
        subprocess.run([args.python_bin, os.path.join(REPO, "src", "build_corpus.py"),
                        "--target-total", str(args.target_total)], env=env, check=False)

    print("\n[setup] done. Test a full cycle with:  scripts/daily_run.sh")


def _write_once(path, content):
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(content)


def _base_file(relpath):
    return f"""filters:
  and:
    - file.inFolder("{relpath}")
properties:
  note.status:
    displayName: Status
  note.verdict:
    displayName: Verdict
  note.subject:
    displayName: Subject
  note.class:
    displayName: Class
views:
  - type: table
    name: All paper notes
    order:
      - file.name
      - status
      - verdict
      - subject
      - class
    sort:
      - property: date_recommended
        direction: DESC
  - type: table
    name: To read
    filters:
      and:
        - note.status == "to-read"
    order:
      - file.name
      - subject
      - class
"""


def _plist(label, daily, library, hour, minute):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>{label}</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>{daily}</string>
    </array>
    <key>StartCalendarInterval</key>
    <dict><key>Hour</key><integer>{hour}</integer><key>Minute</key><integer>{minute}</integer></dict>
    <key>StandardOutPath</key><string>{library}/_daily/log/launchd.out.log</string>
    <key>StandardErrorPath</key><string>{library}/_daily/log/launchd.err.log</string>
    <key>EnvironmentVariables</key>
    <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
    <key>RunAtLoad</key><false/>
    <key>ProcessType</key><string>Background</string>
</dict>
</plist>
"""


REVIEWS_MD = """# Reviews — quick jots

Two ways to give the agent feedback (it reads **both**):

1. **A note per paper** (preferred) → put it in the **`Reviews/`** folder.
   The agent auto-creates a stub for each daily recommendation; fill in
   `## My Review` and set `status` + `verdict`. For papers you found yourself,
   make a new note here (use `_templates/Paper Note.md`, or just write freely —
   a plain prose note works; it gets enriched into a proper record automatically).

2. **Quick one-liners** → append below, newest first.

Signals: verdict + your prose tune the 5-criteria scoring; **More/Less like this**
shift topic weighting; `status: couldnt-obtain` makes the next recommendation a
replacement.

---

<!-- Quick jots below, newest first. -->
"""


if __name__ == "__main__":
    main()
