# -*- coding: utf-8 -*-
"""req_live_snake —— 贪吃蛇需求测试探索的运行时分层。

把 data_record.json 里已有的「正/负样本 × 模拟/实际」执行项
转成运行时分需求（一一配对），落 runtime.json，供事项对话与条形图使用。

    python -m simple.req_live_snake --mode 全部
    python -m simple.req_live_snake --only K05
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATA = ROOT / "data"
PID = "贪吃蛇需求测试探索"


def _rec(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        return {}


def _first(lst) -> dict:
    return (lst or [{}])[0] if isinstance(lst, list) else {}


def _case(sample: dict, way: str, kind: str, r: dict) -> dict:
    """从正/负样本的 模拟执行/实际执行 取一条分需求。"""
    e = _first((sample or {}).get(way))
    state = str(e.get("状态") or "待验证")
    if state not in ("完成", "失败", "待验证", "不可验证"):
        state = "待验证"
    name = str(e.get("参数") or e.get("验证方法") or "")[:40]
    if not name or name in ("正例", "负例", "正实际执行", "负实际执行"):
        base = str(r.get("描述") or r.get("名称") or "")[:40]
        name = ("正例：" + base) if kind == "正" else ("负例：未达成「" + base + "」")
    return {"名称": name, "类别": kind, "执行方式": "模拟" if way == "模拟执行" else "真实",
            "环境": ("源码静态（未起服务）" if way == "模拟执行" else "真机运行，真实 HTTP/进程"),
            "操作": str(e.get("参数") or ""), "期望": r.get("判据") or "",
            "实际": str(e.get("依据") or "—"), "判断点": str(e.get("判断点") or ""),
            "状态": state}


def build(only: str = "", internal: bool = False) -> dict:
    raw = _rec(DATA / PID / "data_record.json")
    rows_all = [x for x in (raw.get("需求") or []) if isinstance(x, dict)]
    internal_rows = [x for x in (_rec(DATA / PID / "internal_requirements.json").get("需求") or [])
                     if isinstance(x, dict)]
    pending = [x.get("id") for x in rows_all if (x.get("总判定") or "") != "通过"]
    if internal:
        if pending:
            raise SystemExit("本项目还有 %d 条需求未完成（%s），内部需求暂不执行"
                             % (len(pending), ",".join(pending)))
        rows_all = rows_all + internal_rows
    keep = {x.strip() for x in only.split(",") if x.strip()}
    rows, nodes = [], []
    for r in rows_all:
        if keep and r.get("id") not in keep:
            continue
        verdict = str(r.get("总判定") or "待验证")
        st = {"通过": "完成", "未通过": "失败", "不可验证": "不可验证"}.get(verdict, "待验证")
        subs = [_case(r.get("正样本"), "模拟执行", "正", r),
                _case(r.get("正样本"), "实际执行", "正", r),
                _case(r.get("负样本"), "模拟执行", "负", r),
                _case(r.get("负样本"), "实际执行", "负", r)]
        row = {"id": r.get("id"), "名称": r.get("名称"), "来源": r.get("来源") or r.get("模式") or "",
               "核心": r.get("核心") or "", "判据": r.get("判据") or "", "状态": st,
               "依据": (r.get("真实验证") or {}).get("依据") or (r.get("模拟验证") or {}).get("依据") or "",
               "分需求": subs}
        rows.append(row)
        prev = None
        for i, x in enumerate(subs):
            uid = "%s·%s·%s" % (r.get("id"), x["类别"], x["执行方式"])
            nodes.append({"uuid": uid, "需求": r.get("id"), "分需求": x["名称"],
                          "类别": x["类别"], "执行方式": x["执行方式"], "状态": x["状态"],
                          "prev": prev, "at": time.strftime("%Y-%m-%d %H:%M:%S")})
            prev = uid
    old = _rec(DATA / PID / "runtime.json")
    if keep and old.get("需求"):
        by = {x.get("id"): x for x in old["需求"]}
        for x in rows:
            by[x["id"]] = x
        rows = [by[k] for k in sorted(by)]
    stat = {"需求": len(rows),
            "完成": sum(1 for x in rows if x["状态"] == "完成"),
            "失败": sum(1 for x in rows if x["状态"] == "失败"),
            "待验证": sum(1 for x in rows if x["状态"] == "待验证"),
            "分需求": sum(len(x["分需求"]) for x in rows)}
    out = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "pid": PID,
           "信息": {"来源文件": "data_record.json", "目标项目": raw.get("目标项目") or "",
                    "内部需求": {"条数": len(internal_rows), "已启动": bool(internal),
                                 "未完成": pending}},
           "统计": stat, "需求": rows, "链路": nodes}
    (DATA / PID).mkdir(parents=True, exist_ok=True)
    (DATA / PID / "runtime.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def run_text(res: dict) -> str:
    s = res.get("统计") or {}
    return "需求 %d 条 ｜ 完成 %d ｜ 失败 %d ｜ 待验证 %d ｜ 分需求 %d 条" % (
        s.get("需求", 0), s.get("完成", 0), s.get("失败", 0), s.get("待验证", 0), s.get("分需求", 0))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="全部")
    ap.add_argument("--only", default="")
    ap.add_argument("--internal", action="store_true", help="本项目需求全部通过后才允许执行内部需求")
    a = ap.parse_args(argv)
    res = build(a.only, a.internal)
    print(run_text(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
