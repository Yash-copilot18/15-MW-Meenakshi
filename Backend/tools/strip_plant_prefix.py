"""Drop the `Meenakshi_` prefix from stored report filenames.

Renames only. Never overwrites, never deletes, never touches file contents.
Re-keys report_index.json so the listing keeps each report's metadata.
Pass --apply to act; without it, it only reports what it would do.
"""
import json, os, sys, hashlib
sys.path.insert(0, os.path.abspath("."))
from app.services import report_store

APPLY = "--apply" in sys.argv
PREFIX = "meenakshi_"

dirs = [report_store.root()] + [
    os.path.join(report_store.root(), n) for n in report_store.EQUIPMENT_FOLDERS
] + list(report_store.legacy_dirs())

renames, collisions, skipped = [], [], []
for d in dirs:
    if not os.path.isdir(d):
        continue
    for name in sorted(os.listdir(d)):
        src = os.path.join(d, name)
        if not os.path.isfile(src) or name.startswith("~$"):
            continue
        if os.path.splitext(name)[1].lower() not in (".xlsx", ".csv"):
            continue
        if not name.lower().startswith(PREFIX):
            skipped.append(name)
            continue
        target = name[len(PREFIX):]
        dst = os.path.join(d, target)
        if os.path.exists(dst):
            collisions.append((src, dst))
            continue
        renames.append((d, name, target))

print(f"{len(renames)} to rename, {len(collisions)} collisions, "
      f"{len(skipped)} already clean")
for src, dst in collisions:
    print("  COLLISION, left alone:", src, "->", os.path.basename(dst))

if not APPLY:
    for d, a, b in renames[:5]:
        print("  would rename:", os.path.join(d, a), "->", b)
    sys.exit(0)

# Hash before, so the rename can be proved content-preserving.
before = {}
for d, a, _ in renames:
    with open(os.path.join(d, a), "rb") as fh:
        before[(d, a)] = hashlib.sha256(fh.read()).hexdigest()

done, failed = [], []
for d, a, b in renames:
    try:
        os.rename(os.path.join(d, a), os.path.join(d, b))   # same dir: atomic
        done.append((d, a, b))
    except OSError as exc:
        failed.append((os.path.join(d, a), str(exc)))

# Prove nothing changed inside.
bad = []
for d, a, b in done:
    with open(os.path.join(d, b), "rb") as fh:
        if hashlib.sha256(fh.read()).hexdigest() != before[(d, a)]:
            bad.append(os.path.join(d, b))

# Re-key the index, keeping any entry whose file was not renamed.
ipath = report_store.index_path()
rekeyed = 0
if os.path.exists(ipath):
    with open(ipath, "r", encoding="utf-8") as fh:
        index = json.load(fh)
    mapping = {a: b for _, a, b in done}
    new = {}
    for k, v in index.items():
        if k in mapping:
            new[mapping[k]] = v
            rekeyed += 1
        else:
            new[k] = v
    tmp = ipath + ".migrate.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(new, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, ipath)

print(f"renamed {len(done)}, failed {len(failed)}, "
      f"contents changed {len(bad)}, index keys moved {rekeyed}")
for p, e in failed:
    print("  FAILED:", p, e)
for p in bad:
    print("  CONTENT CHANGED:", p)
