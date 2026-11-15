# -*- coding: utf-8 -*-
"""内部调配项目：模块扩展 / 需求调优 / 赚钱 / 现实验证。

不再是写死的逻辑：每个内部项目把自己的适用条件和要生成的需求放在
``data/项目调配/内部项目.json`` 里，由本程序读配置、按项目信息选一个最合适的，
再把它的需求模板变成目标项目的分需求（各起事项验证）。

用法::

    python simple/req_internal.py --project 贪吃蛇          # 自动匹配
    python simple/req_internal.py --project 贪吃蛇 --internal 赚钱
    python simple/req_internal.py --list                    # 只看配置和当前匹配
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from simple import req_retry                                     # noqa: E402

CFG = ROOT / "data" / "项目调配" / "内部项目.json"
CACHE = ROOT / "data" / "内部项目信息获取" / "项目信息.json"

DEFAULT = {"内部项目": [
    {"名称": "模块扩展", "优先级": 8, "每次生成": 1,
     "说明": "核心功能稳定后，扩展关卡/外观/内容类型",
     "适用": {"完成率不低于": 0.8},
     "需求": [
         {"id": "X1", "名称": "关卡扩展：支持多关卡/关卡切换",
          "探测": ["level", "levels", "stage"],
          "缺失": "真机 state 只有 level_complete，没有 level/levels 字段"},
         {"id": "X2", "名称": "蛇身颜色可配置", "探测": ["color", "body_color", "palette"],
          "缺失": "真机 state 没有 color/body_color 字段"},
         {"id": "X3", "名称": "食物类型增多（多种食物、分值不同）",
          "探测": ["food_type", "food_types", "foods"],
          "缺失": "真机 state 只有单一 food 坐标，没有食物类型字段"}]},
    {"名称": "需求调优", "优先级": 9, "每次生成": 1,
     "说明": "有失败/卡住的需求，分析原因并优化做法",
     "适用": {"失败或待验证": 1},
     "需求": [
         {"id": "O1", "名称": "失败需求调优：按失败依据生成更优做法",
          "验证": "事项内分析失败依据 → 产出新做法 → 重新验证"},
         {"id": "O2", "名称": "卡住需求调优：执行中长时间无进展的拆小",
          "验证": "事项内拆分需求 → 小步验证 → 合并"}]},
    {"名称": "现实验证", "优先级": 6, "每次生成": 1,
     "说明": "把模拟/Mock 结论升级为真实环境验证",
     "适用": {"待验证": 1},
     "需求": [
         {"id": "V1", "名称": "模拟结论升级为真实环境验证",
          "验证": "事项内用真实依赖复跑同一需求，比对结论"}]},
    {"名称": "赚钱", "优先级": 4, "每次生成": 1,
     "说明": "把已完成能力转成内容/变现素材",
     "适用": {"完成率不低于": 0.6},
     "需求": [
         {"id": "M1", "名称": "把通关过程产出为可发布素材（视频/战绩）",
          "验证": "事项内产出素材文件并核对时长/得分"},
         {"id": "M2", "名称": "把玩法包装成可分享的挑战（分数挑战）",
          "验证": "事项内生成挑战页并验证链接可访问"}]},
]}


def _cfg() -> dict:
    if not CFG.exists():
        CFG.parent.mkdir(parents=True, exist_ok=True)
        CFG.write_text(json.dumps(DEFAULT, ensure_ascii=False, indent=2), encoding="utf-8")
        return DEFAULT
    try:
        got = json.loads(CFG.read_text(encoding="utf-8"))
        return got if isinstance(got.get("内部项目"), list) else DEFAULT
    except Exception:                                          # noqa: BLE001
        return DEFAULT


def _project(project: str) -> dict:
    try:
        obj = json.loads(CACHE.read_text(encoding="utf-8"))
        for p in obj.get("项目") or []:
            if p.get("项目") == project:
                return p
    except Exception:                                          # noqa: BLE001
        pass
    return {}


def score(p: dict) -> list:
    """按配置里的「适用」条件给每个内部项目打分，返回从高到低。"""
    st = p.get("统计") or {}
    total = max(1, sum(int(st.get(k) or 0) for k in ("完成", "失败", "执行中", "待验证", "未执行")))
    rate = float(st.get("完成") or 0) / total
    bad = int(st.get("失败") or 0) + int(st.get("待验证") or 0)
    out = []
    for it in _cfg()["内部项目"]:
        cond = it.get("适用") or {}
        s, why = 0, []
        if "完成率不低于" in cond and rate >= float(cond["完成率不低于"]):
            s += 3
            why.append("完成率 %d%% ≥ %d%%" % (rate * 100, cond["完成率不低于"] * 100))
        if cond.get("失败或待验证") and bad >= int(cond["失败或待验证"]):
            s += 4
            why.append("失败+待验证 %d 条" % bad)
        if cond.get("待验证") and int(st.get("待验证") or 0) >= int(cond["待验证"]):
            s += 2
            why.append("待验证 %d 条" % int(st.get("待验证") or 0))
        out.append({"名称": it["名称"], "分": s,
                    "优先级": int(it.get("优先级") or 0),
                    "依据": "；".join(why) or "条件不满足",
                    "说明": it.get("说明") or ""})
    return sorted(out, key=lambda x: (-x["分"], -x["优先级"]))


def _state(url: str) -> dict:
    try:
        with urllib.request.urlopen(url + "/api/state", timeout=5) as r:
            obj = json.loads(r.read().decode("utf-8"))
        return obj.get("state") or obj
    except Exception:                                          # noqa: BLE001
        return {}


def _span(sec: int) -> str:
    sec = int(sec or 0)
    if sec >= 86400:
        return "%d 天" % round(sec / 86400)
    if sec >= 3600:
        return "%d 小时" % round(sec / 3600)
    return "%d 分钟" % max(1, round(sec / 60))


def _goal(obj: dict) -> tuple:
    """按采集到的历史成绩定本次目标：基线 + 8，必须超过基线；无基线用 10。"""
    best = (obj.get("meta") or {}).get("最好成绩") or {}
    base = int(best.get("得分") or (obj.get("summary") or {}).get("得分") or 0)
    return (base + 8 if base > 0 else 10), base


def run(project: str = "贪吃蛇", internal: str = "",
        url: str = "http://127.0.0.1:8795", days: int = 0,
        count: int = 0, minutes: int = 0) -> dict:
    p = _project(project)
    ranked = score(p) if p else []
    pick = internal or (ranked[0]["名称"] if ranked and ranked[0]["分"] > 0 else "")
    if not pick:
        return {"ok": False, "error": "没有合适的内部项目（先采集一次项目信息）", "排序": ranked}
    it = next((x for x in _cfg()["内部项目"] if x["名称"] == pick), None)
    if not it:
        return {"ok": False, "error": "内部项目不存在：%s" % pick}
    ledger = ROOT / "data" / project / "ledger" / "snake_ledger.json"
    obj = json.loads(ledger.read_text(encoding="utf-8")) if ledger.exists() else {
        "meta": {"pid": project}, "requirements": [], "summary": {}}
    rows = obj.setdefault("requirements", [])
    have = {str(r.get("id")) for r in rows}
    goal, base = _goal(obj)
    st = _state(url)
    added = []
    todo_defs = [d for d in it.get("需求") or [] if d["id"] not in have]
    limit = max(1, count or int(it.get("每次生成") or 1))
    batch = todo_defs[:limit]
    for d in batch:
        rid = d["id"]
        sec = int(days * 86400) if days else int(minutes * 60) if minutes else 0
        span = ("%s后" % _span(sec)) if sec else "从 5 分钟档起逐档拉长"
        item = ROOT / "data" / project / "items" / ("%s_%s" % (rid, d["名称"].split("：")[0]))
        item.mkdir(parents=True, exist_ok=True)
        (item / "project.json").write_text(json.dumps({
            "name": d["名称"], "项目名": d["名称"],
            "utterance": "内部项目「%s」：%s" % (pick, d.get("验证") or d["名称"]),
            "阶段": "事项验证中"}, ensure_ascii=False, indent=2), encoding="utf-8")
        hit = [k for k in d.get("探测") or [] if k in st]
        if d.get("探测"):
            if hit:
                status, basis = "完成", "真机 state 已支持字段 %s" % ",".join(hit)
            else:
                status = "待验证"
                basis = "当前真机不支持：%s；转待验证，%s可再试" % (d.get("缺失"), span)
                req_retry.block(project, rid, sec, d.get("缺失") or "",
                                "验证%s：%s %s" % (project, rid, d["名称"]))
        else:
            status, basis = "待验证", "%s；待执行后验证（%s）" % (d.get("验证"), span)
            req_retry.block(project, rid, sec, d.get("验证") or "",
                            "验证%s：%s %s" % (project, rid, d["名称"]))
        params = None
        if "调优" in pick:                 # 调优类带目标：必须超过历史基线
            params = {"目标": goal, "基线": base}
            basis += "；本次目标 %d 颗（基线 %d + 8，须超过基线）" % (goal, base)
        rows.append({"id": rid, "名称": d["名称"], "状态": status, "层级": "分需求",
                     "核心": "C1", "依据": basis, "内部项目": pick,
                     "参数": params,
                     "创建时间": time.time(), "完成时间": None})
        (item / "结果.json").write_text(json.dumps({
            "状态": status, "依据": basis, "内部项目": pick,
            "时间": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        if status == "完成":
            (item / "finish.json").write_text(json.dumps({
                "状态": "通过", "合并": "已写入主账本"}, ensure_ascii=False), encoding="utf-8")
            shutil.rmtree(item, ignore_errors=True)
        added.append({"id": rid, "名称": d["名称"], "状态": status, "依据": basis})
    obj.setdefault("summary", {})["内部调配"] = pick
    tmp = ledger.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(ledger)
    return {"ok": True, "项目": project, "选中": pick,
            "优先级": next((x["优先级"] for x in ranked if x["名称"] == pick), 0),
            "依据": next((x["依据"] for x in ranked if x["名称"] == pick), "指定"),
            "排序": ranked, "新增": added,
            "未生成": len(todo_defs) - len(batch)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default="贪吃蛇")
    ap.add_argument("--internal", default="", help="指定内部项目；留空自动匹配")
    ap.add_argument("--url", default="http://127.0.0.1:8795")
    ap.add_argument("--days", type=int, default=0, help="强制冷却天数（默认按配置档位）")
    ap.add_argument("--minutes", type=int, default=0, help="强制冷却分钟")
    ap.add_argument("--count", type=int, default=0, help="本批生成几个（默认取配置每次生成）")
    ap.add_argument("--list", action="store_true", help="只列出配置和匹配排序")
    a = ap.parse_args()
    if a.list:
        p = _project(a.project)
        print("内部项目：", ", ".join(
            "%s(优先级%d)" % (x["名称"], int(x.get("优先级") or 0))
            for x in _cfg()["内部项目"]))
        for x in score(p) if p else []:
            print("  %-6s %2d 分 ｜ 优先级 %d ｜ %s ｜ %s"
                  % (x["名称"], x["分"], x["优先级"], x["依据"], x["说明"]))
        raise SystemExit(0)
    r = run(a.project, a.internal, a.url, a.days, a.count, a.minutes)
    if not r.get("ok"):
        print(r)
        raise SystemExit(1)
    print("【内部调配】%s ← %s（优先级 %d；依据：%s）"
          % (r["项目"], r["选中"], r["优先级"], r["依据"]))
    for x in r["新增"]:
        print("  %s %s ｜ %s ｜ %s" % (x["id"], x["名称"], x["状态"], x["依据"]))
    if r["未生成"]:
        print("  本批 1 个；「%s」还有 %d 个模板未生成，下次再出"
              % (r["选中"], r["未生成"]))
