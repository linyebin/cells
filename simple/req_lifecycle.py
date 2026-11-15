# -*- coding: utf-8 -*-
"""按核心需求从开始到结束的分阶段模拟：本角色需求 + 另外两个核心的配合。

用法::

    python simple/req_lifecycle.py --pid 投维宝
    python simple/req_lifecycle.py --pid 投维宝 --role 下单者
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ROLE_KEYS = {
    "下单者": ("下单", "客户", "用户", "C2"),
    "维修者": ("维修", "接单", "师傅", "C1"),
    "平台": ("平台", "运营", "C3"),
}


class Lifecycle:
    def __init__(self, data: dict):
        self.pid = data.get("pid") or ""
        self.flows = data.get("流程") or []

    @classmethod
    def load(cls, path):
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def pick(self, msg: str = "") -> list:
        for role, keys in ROLE_KEYS.items():
            if any(k in msg for k in keys):
                got = [f for f in self.flows if role in str(f.get("角色"))]
                if got:
                    return got
        return self.flows

    def simulate(self) -> list:
        """逐阶段模拟：有证据、需求非空、另外两个角色都有配合，才算通过。"""
        roles = {str(f.get("角色")) for f in self.flows}
        out = []
        for f in self.flows:
            me = str(f.get("角色"))
            need = {r for r in roles if r != me}
            rows = []
            for s in f.get("阶段") or []:
                gap = []
                if not (s.get("需求") or []):
                    gap.append("缺本角色需求")
                coop = s.get("传导") or s.get("配合") or {}
                miss = [r for r in need if not any(
                    (r == k or r in k or k in r) and bool(v) for k, v in coop.items())]
                if miss:
                    gap.append("缺配合：" + "、".join(miss))
                if not s.get("证据"):
                    gap.append("缺模拟证据")
                rows.append({"阶段": s.get("名称"),
                             "状态": "通过" if not gap else "待验证",
                             "缺口": gap, "证据": s.get("证据") or "",
                             "传导": s.get("传导") or {}})
            ok = sum(1 for r in rows if r["状态"] == "通过")
            out.append({"核心": f.get("核心"), "角色": me,
                        "名称": f.get("名称"), "通过": ok, "总数": len(rows),
                        "阶段": rows})
        return out

    def report_sim(self) -> str:
        L = []
        for f in self.simulate():
            L.append("【%s %s】%s：%d/%d 通过"
                     % (f["核心"], f["角色"], f["名称"], f["通过"], f["总数"]))
            for i, r in enumerate(f["阶段"], 1):
                tail = r["证据"] or "；".join(r["缺口"])
                ch = r.get("传导") or {}
                if ch:
                    tail += "｜传导 " + "、".join("%s %d 条" % (k, len(v) if isinstance(v, list) else 1)
                                                for k, v in ch.items())
                L.append(" %d. %s｜%s｜%s" % (i, r["阶段"], r["状态"], tail))
            L.append("")
        return "\n".join(L).strip()

    def report(self, msg: str = "") -> str:
        out = []
        for f in self.pick(msg):
            stages = f.get("阶段") or []
            out.append("【%s %s】%s（%d 阶段）"
                       % (f.get("核心"), f.get("角色"), f.get("名称"), len(stages)))
            for i, s in enumerate(stages, 1):
                out.append(" %d. %s" % (i, s.get("名称")))
                out.append("    需求：%s" % "；".join(s.get("需求") or []))
                coop = s.get("配合") or {}
                if coop:
                    out.append("    配合：%s" % "；".join(
                        "%s—%s" % (k, v) for k, v in coop.items()))
                ch = s.get("传导") or {}
                if ch:
                    out.append("    传导：%s" % "；".join(
                        "%s—%s" % (k, "、".join(v) if isinstance(v, list) else v)
                        for k, v in ch.items()))
                if s.get("证据"):
                    out.append("    模拟证据：%s" % s["证据"])
            out.append("")
        return "\n".join(out).strip()


def main(argv) -> int:
    ap = argparse.ArgumentParser(description="核心需求分阶段模拟")
    ap.add_argument("--pid", required=True)
    ap.add_argument("--role", default="")
    ap.add_argument("--simulate", action="store_true")
    a = ap.parse_args(argv)
    path = ROOT / "data" / a.pid / "lifecycle.json"
    if not path.is_file():
        print("缺少 %s" % path)
        return 1
    lc = Lifecycle.load(path)
    print(lc.report_sim() if a.simulate else lc.report(a.role))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
