# -*- coding: utf-8 -*-
"""req_items_snake —— 贪吃蛇需求测试探索：每个需求、每条分需求各开一个事项对话。

    python -m simple.req_items_snake
    python -m simple.req_items_snake --only K05
    python -m simple.req_items_snake --dry
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATA = ROOT / "data"
PID = "贪吃蛇需求测试探索"


def _slug(text: str, limit: int = 30) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', "", str(text or "")).strip(".")
    return (s[:limit] or "item")


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def build(only: str = "", dry: bool = False) -> dict:
    try:
        rt = json.loads((DATA / PID / "runtime.json").read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        rt = {}
    keep = {x.strip() for x in only.split(",") if x.strip()}
    alive = set()
    for r in rt.get("需求") or []:
        alive.add(str(r.get("id")))
    made, skipped, removed = [], 0, 0
    if not dry:
        for d in (DATA / PID / "items").glob("*"):
            if not d.is_dir():
                continue
            if d.name.split("_")[0] not in alive:
                shutil.rmtree(d, ignore_errors=True)
                removed += 1
    for r in rt.get("需求") or []:
        if keep and r.get("id") not in keep:
            continue
        base = {"项目名": "%s %s" % (r.get("id"), r.get("名称")),
                "kind": "item", "pid": PID, "需求": r, "相关": []}
        made.append(("main", r.get("id"), r.get("名称"), base))
    if dry:
        return {"made": len(made), "items": [m[2] for m in made], "skipped": 0}
    for kind, rid, label, pj in made:
        name = "%s_%s" % (rid, _slug(label))
        d = DATA / PID / "items" / name
        if d.exists():
            skipped += 1
        _write(d / "project.json", pj)
        _write(d / "finish.json", {"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                   "需求": pj.get("需求"),
                                   "分需求": pj.get("分需求") or (pj.get("需求") or {}).get("分需求"),
                                   "状态": (pj.get("分需求") or {}).get("状态") or
                                           (pj.get("需求") or {}).get("状态")})
        (d / "tmp").mkdir(parents=True, exist_ok=True)
    return {"made": len(made) - skipped, "skipped": skipped, "removed": removed, "items": []}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args(argv)
    res = build(a.only, a.dry)
    print(("清单 %d 个事项：\n  " % res["made"] + "\n  ".join(res["items"])) if a.dry
          else "事项 %d 个（已存在跳过 %d，清理内部需求事项 %d）"
               % (res["made"], res["skipped"], res.get("removed", 0)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
