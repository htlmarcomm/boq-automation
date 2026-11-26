"""Show how the mapping logic document (mapping_logic.md) was understood.

    python -m scripts.check_logic            # translate if the document changed, then print
    python -m scripts.check_logic --retry    # translate again even if nothing changed

Run from the backend folder. Uses the AI provider configured in backend/.env.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.services.ai_matching import logic_doc  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--retry", action="store_true", help="translate again even if the document is unchanged")
    args = ap.parse_args()

    body = logic_doc.text()
    print(f"Document: {logic_doc.path()}")
    if not body:
        print("It has no statements yet (only comments). Write some below the comment and run this again.")
        return 0
    print(f"{len(body)} characters\n")
    if args.retry:
        logic_doc.cache_path().unlink(missing_ok=True)
        logic_doc._memo.clear()
    mode = get_settings().resolved_ai_mode
    warning = logic_doc.ensure_compiled(mode)
    if warning:
        print("NOT TRANSLATED:", warning)
        print("The AI still reads the full text when it evaluates each line (when an AI provider is on).")
        return 1
    c = logic_doc.compiled()
    print(f"Translated with {c.get('mode')} on {c.get('compiled_at')}: {len(c['rules'])} search rule(s)\n")
    for r in c["rules"]:
        print(f"* {r['name']}  [{r['id']}]")
        print(f"    from your words : {r['source']}")
        print(f"    applies when    : {r['trigger']}" + (f"   (not when: {r['unless']})" if r["unless"] else ""))
        if r["activities"] or r["default_activities"]:
            print(f"    work is         : {', '.join(r['activities'] or r['default_activities'])}")
        if r["queries"]:
            print(f"    searches for    : {'; '.join(r['queries'])}")
        if r["require"]:
            print(f"    record must say : {r['require']}")
        if r["forbid"]:
            print(f"    record must not : {r['forbid']}")
    for title, items in (("Read by the AI only (judgement, not a search rule)", c.get("guidance_only")),
                         ("NOT UNDERSTOOD, please reword", c.get("questions")),
                         ("Rules dropped as unsafe or invalid", c.get("dropped"))):
        if items:
            print(f"\n{title}:")
            for i in items:
                print(f"  - {i}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
