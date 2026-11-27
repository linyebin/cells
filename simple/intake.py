# -*- coding: utf-8 -*-
"""对话入口：把一句需求接到现有项目或项目工厂，并立即跑一次心跳。

用法::

    python simple/intake.py "玩贪吃蛇游戏"
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from simple import project_factory                             # noqa: E402
from simple import req_heartbeat as hb                          # noqa: E402

DATA = ROOT / "data"


def _load(p: Path) -> dict:
    try:
        got = json.loads(Path(p).read_text(encoding="utf-8-sig"))
        return got if isinstance(got, dict) else {}
    except Exception:                                          # noqa: BLE001
        return {}


def existing(text: str) -> str:
    """按项目名、能力关键词和可执行性打分，优先选能真正承接的项目。"""
    best, top = "", 0
    for d in sorted(DATA.iterdir()):
        if not (d / "project.json").exists() or d.name == "项目调配":
            continue
        p = _load(d / "project.json")
        caps = [str(x) for x in (p.get("能力") or [])]
        s = 3 if d.name in text else 0
        s += 2 * sum(1 for c in caps if c and c in text)
        if p.get("心跳任务"):
            s += 1
        if p.get("名称"):
            s += 1
        if s > top:
            best, top = d.name, s
    return best


def intake(text: str, run: bool = True) -> dict:
    name = existing(text)
    action = "复用现成项目"
    if not name:
        name = project_factory.ensure_game(text)
        action = "新建项目"
    if not name:
        return {"输入": text, "结果": "没有现成项目，工厂也暂不支持该能力"}
    out = {"输入": text, "项目": name, "动作": action}
    if run:
        r = hb.tick(name, act=True, execute=True, llm_on=False)
        out.update({"状态": r.get("状态"),
                    "最近动作": r.get("最近动作"),
                    "间隔秒": r.get("间隔秒")})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("text", nargs="+")
    ap.add_argument("--no-run", action="store_true")
    a = ap.parse_args()
    got = intake(" ".join(a.text), run=not a.no_run)
    print(json.dumps(got, ensure_ascii=False, indent=2))
    return 0 if got.get("项目") else 1


if __name__ == "__main__":
    raise SystemExit(main())
