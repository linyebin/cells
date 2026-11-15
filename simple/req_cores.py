# -*- coding: utf-8 -*-
"""多核心（多角色）需求评估：一个项目有 N 个独立核心，逐核心判断改动是否符合其利益。

用法::

    python simple/req_cores.py --pid 投维宝 --change "平台展示维修者的电话"
    python simple/req_cores.py --pid 投维宝 --simulate
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Core:
    """一个角色 = 一条独立核心需求。"""

    def __init__(self, d: dict):
        self.d = d
        self.id = d.get("id") or ""
        self.name = d.get("名称") or ""
        self.role = d.get("角色") or ""
        self.gains = d.get("利益") or []
        self.costs = d.get("成本") or []
        self.rules = d.get("规则") or []
        self.subs = d.get("分需求") or []
        self.fix = d.get("缓解") or []

    def judge(self, text: str):
        """先看显式规则，再退回利益/成本关键词。返回 (状态, 原因, 依据, 建议)。"""
        for r in self.rules:
            yes = r.get("若") or []
            no = r.get("且不含") or []
            if any(k in text for k in yes) and not any(k in text for k in no):
                return (r.get("状态") or "中性",
                        r.get("原因") or ("命中：" + "、".join(yes)), "",
                        r.get("建议") or [])
        g = [k for k in self.gains if k in text]
        c = [k for k in self.costs if k in text]
        if g and not c:
            return "受益", "命中利益：" + "、".join(g), "", []
        if c and not g:
            return "受损", "命中成本：" + "、".join(c), "", []
        if g and c:
            return "有得有失", "同时命中利益与成本", "", []
        return "中性", "与核心利益无直接冲突", "", []


class MultiCore:
    """一个项目的多条核心需求，按顺序逐一过一遍。"""

    def __init__(self, data: dict):
        self.pid = data.get("pid") or ""
        self.desc = data.get("项目描述") or ""
        self.cores = [Core(c) for c in data.get("核心") or []]
        self.trigger = data.get("触发词") or []

    @classmethod
    def load(cls, path):
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def evaluate(self, change: str) -> dict:
        # “收1元/付费”这类说法统一归一成“收费”，让规则能命中
        text = change
        if re.search(r"收[费1-9]|付费|计费", change):
            text = change + " 收费"
        rows = []
        for c in self.cores:
            st, why, basis, adv = c.judge(text)
            rows.append({"id": c.id, "角色": c.role, "核心需求": c.name,
                         "状态": st, "原因": why, "依据": basis,
                         "建议": (adv or c.fix) if st in ("受损", "有得有失") else []})
        bad = [r for r in rows if r["状态"] in ("受损", "有得有失")]
        advice = []
        for r in bad:
            advice += r["建议"]
        return {"改动": change,
                "结论": "三方可接受" if not bad else "需要调整",
                "核心": rows, "建议": list(dict.fromkeys(advice))}

    def simulate(self) -> list:
        """每个核心的分需求：有证据即通过，没有则待验证。"""
        out = []
        for c in self.cores:
            subs = []
            for s in c.subs:
                ev = s.get("证据") or ""
                subs.append({"id": s.get("id"), "名称": s.get("名称"),
                             "判据": s.get("判据"), "证据": ev,
                             "状态": "通过" if ev else "待验证"})
            out.append({"id": c.id, "角色": c.role, "核心需求": c.name,
                        "分需求": subs})
        return out

    def report(self, change: str) -> str:
        r = self.evaluate(change)
        L = ["【改动评估】%s" % change,
             "结论：%s" % r["结论"], ""]
        for i, c in enumerate(r["核心"], 1):
            L.append("%d. %s｜%s" % (i, c["角色"], c["核心需求"]))
            L.append("   判定：%s（%s）" % (c["状态"], c["原因"]))
            for s in c["建议"]:
                L.append("   建议：%s" % s)
        L.append("")
        L.append("【分需求与模拟验证】")
        for row in self.simulate():
            ok = sum(1 for s in row["分需求"] if s["状态"] == "通过")
            L.append("%s %s：%d/%d 通过" % (row["id"], row["角色"], ok,
                                           len(row["分需求"])))
            for s in row["分需求"]:
                L.append("   %s %s｜%s｜%s" % (s["id"], s["名称"], s["状态"],
                                               s["证据"] or s["判据"] or ""))
        return "\n".join(L)


def main(argv) -> int:
    ap = argparse.ArgumentParser(description="多核心需求评估")
    ap.add_argument("--pid", required=True)
    ap.add_argument("--change", default="")
    ap.add_argument("--simulate", action="store_true")
    a = ap.parse_args(argv)
    path = ROOT / "data" / a.pid / "cores.json"
    if not path.is_file():
        print("缺少 %s" % path)
        return 1
    mc = MultiCore.load(path)
    if a.simulate or not a.change:
        print("\n".join("%s %s：%d 条分需求" % (c.id, c.role, len(c.subs))
                        for c in mc.cores))
        return 0
    print(mc.report(a.change))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
