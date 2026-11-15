# -*- coding: utf-8 -*-
"""req_items_twb —— 投维宝：一个需求一个新事项（新对话框）依次验证。

每个需求在 ``data/投维宝需求测试探索/items/<编号_名称>/`` 下建一个事项：
``project.json``（本需求 + 相关需求）、``finish.json``（执行结果）、``说明.md``、
``tmp/llm_chats.jsonl``（一轮对话，网页左栏即多出一条对话）。

判定仍来自运行时闭环的真实信息（``req_live_twb``）：HTTP 响应、页面、
数据文件；不编造结论。

用法::

    python -m simple.req_items_twb                 # 52 条依次各建一个事项
    python -m simple.req_items_twb --only K02      # 只建一条
    python -m simple.req_items_twb --dry           # 只看会建哪些，不落盘
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from simple import req_explore_twb as ex                           # noqa: E402
from simple import req_live_twb as live                            # noqa: E402

PID = ex.PID
DATA = ex.DATA
SEQ = {rid: n for n, (rid, _) in enumerate(ex.STAGES)}


def _slug(rid: str, name: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', "", str(name or ""))
    return "%s_%s" % (rid, s[:14]) if s else str(rid)


def _related(all_inst: list, it: dict) -> list:
    """相关需求：同核心的分需求 + 同阶段的需求。"""
    out, seen = [], {it["id"]}
    for x in all_inst:
        if x["id"] in seen:
            continue
        same_core = it.get("核心") and x.get("核心") == it["核心"]
        same_stage = it.get("阶段") and x.get("阶段") == it["阶段"]
        if same_core or same_stage:
            seen.add(x["id"])
            out.append(x)
    return out[:8]


def _reply(it: dict, rel: list) -> str:
    lines = ["【本需求】%s %s" % (it["id"], it["名称"]),
             "判据：%s" % it["判据"],
             "判断点：%s" % (it["判断点"] or "—"),
             "结果：%s ｜ %s" % (it["状态"], it["依据"] or "—"),
             "",
             "【正/负样本】",
             "  正样本：%s" % (it.get("正例") or "—"),
             "  负样本：%s" % (it.get("负例") or "—")]
    subs = _subs(it)
    if subs:
        lines += ["", "【分需求（正/负）】"]
        for s in subs:
            lines.append("  %s[%s] %s ｜ %s ｜ %s" % (
                s["类别"], s.get("执行方式") or "真实", s["名称"], s["状态"], s["实际"]))
            if s.get("环境"):
                lines.append("    环境：%s" % s["环境"])
    if rel:
        lines += ["", "【相关需求】"]
        for x in rel:
            lines.append("  %s %s ｜ %s" % (x["id"], x["名称"], x["状态"]))
    if it.get("实测接口"):
        lines += ["", "【实测接口】" + "、".join(it["实测接口"][:6])]
    return "\n".join(lines)


def _subs(it: dict) -> list:
    """需求的分需求：优先用探针生成的明细，否则退回已有正/负样本。"""
    subs = it.get("分需求") or []
    if subs:
        return subs
    pos = it.get("正例") or ""
    neg = it.get("负例") or ""
    return [{"名称": "正样本：正常路径", "类别": "正", "执行方式": "真实",
             "环境": "本地服务，真实 HTTP",
             "操作": "见实测接口",
             "期望": it.get("判据") or "", "实际": pos or "无实测", "状态": pos or "待验证"},
            {"名称": "负样本：异常路径", "类别": "负", "执行方式": "真实",
             "环境": "本地服务，真实 HTTP",
             "操作": "见实测接口",
             "期望": "应被拒绝", "实际": neg or "无实测",
             "状态": "完成" if neg == "失败" else ("待验证" if not neg else "失败")}]


def build(it: dict, rel: list, seq: int) -> dict:
    name = _slug(it["id"], it["名称"])
    d = DATA / PID / "items" / name
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    subs = _subs(it)
    pj = {"源项目": PID, "目标项目": "投维宝", "name": "%s %s" % (it["id"], it["名称"]),
          "序号": seq, "需求": {"id": it["id"], "名称": it["名称"], "来源": it["来源"],
                                "核心": it["核心"], "阶段": it["阶段"], "判据": it["判据"],
                                "判断点": it["判断点"], "状态": it["状态"],
                                "依据": it["依据"]},
          "分需求": subs,
          "相关": [x["id"] for x in rel]}
    fin = {"需求": [pj["需求"]],
           "分需求": subs,
           "相关需求": [{"id": x["id"], "名称": x["名称"], "状态": x["状态"],
                         "依据": x["依据"]} for x in rel],
           "执行数据": {"正样本": it.get("正例"), "负样本": it.get("负例"),
                        "实测接口": it.get("实测接口") or [],
                        "模拟": it.get("模拟"), "真实": it.get("真实")}}
    md = _reply(it, rel)
    d.mkdir(parents=True, exist_ok=True)
    (d / "project.json").write_text(json.dumps(pj, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "finish.json").write_text(json.dumps(fin, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "说明.md").write_text(md + "\n", encoding="utf-8")
    chat = d / "tmp" / "llm_chats.jsonl"
    chat.parent.mkdir(parents=True, exist_ok=True)
    with chat.open("w", encoding="utf-8") as f:
        f.write(json.dumps({"at": now, "模式": "run", "模型": "live_twb（真实数据判定）",
                            "来源": "item", "系统": "", "提问": "验证 %s %s" % (it["id"], it["名称"]),
                            "回复": md, "usage": {}}, ensure_ascii=False) + "\n")
    return {"id": it["id"], "dir": str(d), "状态": it["状态"]}


def run(only: str = "", dry: bool = False) -> dict:
    res = live.run("全部", only)
    inst = sorted(res["data"]["需求"], key=lambda x: SEQ.get(x["id"], 999))
    made = []
    for n, it in enumerate(inst, 1):
        rel = _related(inst, it)
        if not dry:
            made.append(build(it, rel, n))
    lines = ["=" * 72,
             "逐条事项验证 ｜ %s" % time.strftime("%Y-%m-%d %H:%M:%S"),
             "需求 %d 条 ｜ 每条一个事项（左栏对话）｜ 判定来自运行时真实信息" % len(inst),
             "=" * 72]
    for n, it in enumerate(inst, 1):
        lines.append("  %2d. %s %-16s %s" % (n, it["id"], it["名称"], it["状态"]))
    if dry:
        lines.append("\n（--dry：只列清单，未落盘）")
    else:
        lines.append("\n事项目录：%s" % (DATA / PID / "items"))
    return {"text": "\n".join(lines), "items": made, "count": len(inst)}


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:                                            # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="投维宝逐条需求事项验证")
    ap.add_argument("--only", default="", help="只建指定编号，例如 K02")
    ap.add_argument("--dry", action="store_true", help="只列清单不落盘")
    a = ap.parse_args(argv)
    print(run(a.only, a.dry)["text"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
