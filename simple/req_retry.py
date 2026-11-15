# -*- coding: utf-8 -*-
"""需求的失败重试与待验证冷却。

规则（按需求定的）：
* 同一条需求连续失败 3 次 → 标为「待验证」，不再反复派发；
* 待验证有启动间隔，默认 1 天，可单独设置（秒）；
* 检测到新方法（派发消息变了）→ 视为优化，重置尝试次数，立即放行；
* 需求完成 → 清空记录。

状态文件：data/项目调配/重试记录.json
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
FILE = DATA / "项目调配" / "重试记录.json"
LIMIT = 3
COOLDOWN = 86400
#: 待验证冷却档位：5 分钟 → 10 分钟 → 30 分钟 → 1 小时 → 1 天
TIERS = (300, 600, 1800, 3600, 86400)
TRIED = ("执行中", "修正", "补验证")


def _next_tier(rec: dict) -> int:
    """取当前档位的时间，并把档位往后推一格（到顶就停在 1 天）。"""
    i = min(int(rec.get("档位") or 0), len(TIERS) - 1)
    rec["档位"] = min(i + 1, len(TIERS) - 1)
    return TIERS[i]


def _load() -> dict:
    try:
        got = json.loads(FILE.read_text(encoding="utf-8"))
        return got if isinstance(got, dict) else {}
    except Exception:                                          # noqa: BLE001
        return {}


def _save(obj: dict) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(FILE)


def _rec(project: str, rid: str, obj: dict | None = None) -> dict:
    obj = obj if obj is not None else _load()
    return ((obj.setdefault("项目", {}).setdefault(project, {})).get(rid) or {})


def _norm(project: str, rid: str) -> dict:
    obj = _load()
    rec = obj.setdefault("项目", {}).setdefault(project, {}).setdefault(
        rid, {"尝试": 0, "状态": "尝试中"})
    return rec


def _fmt(ts: float) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(ts))


def check(project: str, rid: str, 方法: str = "") -> dict:
    """要不要再试这条需求。返回 {放行, 原因}。"""
    rec = _rec(project, rid)
    if not rec:
        return {"放行": True, "原因": "首次尝试"}
    if rec.get("状态") == "待验证":
        if 方法 and 方法 != rec.get("最后方法"):
            return {"放行": True, "重置": True,
                    "原因": "检测到新方法，重置尝试次数（原 %d 次）" % rec.get("尝试", 0)}
        nxt = float(rec.get("下次可试") or 0)
        if time.time() >= nxt:
            return {"放行": True, "原因": "已到可再试时间（间隔 %s）"
                    % _span(rec.get("间隔秒") or COOLDOWN)}
        return {"放行": False,
                "原因": "已尝试 %d 次仍失败，转待验证；下次 %s 再试（间隔 %s）"
                        % (rec.get("尝试", 0), _fmt(nxt),
                           _span(rec.get("间隔秒") or COOLDOWN))}
    n = int(rec.get("尝试") or 0)
    if n >= LIMIT:
        return {"放行": False, "原因": "已尝试 %d 次，转待验证" % n}
    return {"放行": True, "原因": "第 %d 次尝试" % (n + 1)}


def _span(sec: int) -> str:
    sec = int(sec or 0)
    if sec >= 86400:
        return "%d 天" % round(sec / 86400)
    if sec >= 3600:
        return "%d 小时" % round(sec / 3600)
    return "%d 分钟" % max(1, round(sec / 60))


def record_attempt(project: str, rid: str, 方法: str = "") -> dict:
    """记一次尝试；到上限转待验证并设置下次可试时间。"""
    obj = _load()
    rec = obj.setdefault("项目", {}).setdefault(project, {}).setdefault(
        rid, {"尝试": 0, "状态": "尝试中", "间隔秒": COOLDOWN})
    if rec.get("状态") == "待验证" and 方法 and 方法 != rec.get("最后方法"):
        rec["尝试"] = 0
        rec["状态"] = "尝试中"
    rec["尝试"] = int(rec.get("尝试") or 0) + 1
    rec["最后方法"] = 方法
    rec["最后时间"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if rec["尝试"] >= int(rec.get("次数上限") or LIMIT):
        rec["状态"] = "待验证"
        rec["间隔秒"] = _next_tier(rec)
        rec["下次可试"] = time.time() + rec["间隔秒"]
    _save(obj)
    return rec


def ok(project: str, rid: str) -> None:
    obj = _load()
    if (obj.get("项目", {}).get(project) or {}).pop(rid, None) is not None:
        _save(obj)


def set_interval(project: str, rid: str, sec: int) -> dict:
    obj = _load()
    rec = obj.setdefault("项目", {}).setdefault(project, {}).setdefault(
        rid, {"尝试": 0, "状态": "尝试中"})
    rec["间隔秒"] = int(sec)
    if rec.get("状态") == "待验证":
        rec["下次可试"] = time.time() + int(sec)
    _save(obj)
    return rec


def reset(project: str, rid: str) -> None:
    ok(project, rid)


def block(project: str, rid: str, sec: int, why: str, 方法: str = "") -> dict:
    """直接把需求挂成待验证（真机当前不支持等），并设好下次可试时间。"""
    obj = _load()
    rec = obj.setdefault("项目", {}).setdefault(project, {}).setdefault(
        rid, {"尝试": 0})
    if not sec:
        sec = _next_tier(rec)
    rec.update({"状态": "待验证", "尝试": max(3, int(rec.get("尝试") or 0)),
                "间隔秒": int(sec), "下次可试": time.time() + int(sec),
                "最后方法": 方法 or why,
                "最后时间": time.strftime("%Y-%m-%d %H:%M:%S")})
    _save(obj)
    return rec


def reconcile(project: str, rows: list) -> list:
    """用最新需求状态对齐记录：完成清空；到上限的失败需求写回「待验证」。"""
    out = []
    for r in rows or []:
        rid = str(r.get("id") or "")
        if not rid:
            continue
        if r.get("状态") == "完成":
            ok(project, rid)
        elif r.get("状态") == "失败":
            rec = _rec(project, rid)
            if rec.get("状态") == "待验证":
                why = ("连续 %d 次失败，转待验证；最早 %s 再试（间隔 %s），"
                       "有新方法可立即重试" % (rec.get("尝试", 0),
                                       _fmt(float(rec.get("下次可试") or 0)),
                                       _span(rec.get("间隔秒") or COOLDOWN)))
                out.append(_mark_ledger(project, rid, why))
    return [x for x in out if x]


def _ledger_files(project: str) -> list:
    base = DATA / project / "ledger"
    return [p for p in (base / "snake_ledger.json", base / "live_ledger.json")
            if p.exists()]


def _mark_ledger(project: str, rid: str, why: str) -> str:
    for p in _ledger_files(project):
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            hit = False
            for r in obj.get("requirements") or []:
                if str(r.get("id")) == rid and r.get("状态") != "待验证":
                    r["状态"] = "待验证"
                    r["依据"] = why
                    hit = True
            if hit:
                p.write_text(json.dumps(obj, ensure_ascii=False, indent=2),
                             encoding="utf-8")
                return "%s 的 %s 已标注待验证" % (project, rid)
        except Exception:                                      # noqa: BLE001
            continue
    return ""


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--req", default="", help="需求 id；留空列出全部")
    ap.add_argument("--interval", type=int, default=0, help="设置待验证启动间隔（秒）")
    ap.add_argument("--reset", action="store_true", help="清空该需求的尝试记录")
    a = ap.parse_args()
    if a.req and a.reset:
        reset(a.project, a.req)
        print("已清空", a.project, a.req)
    if a.req and a.interval:
        rec = set_interval(a.project, a.req, a.interval)
        print("已设置间隔：", json.dumps(rec, ensure_ascii=False))
    rows = (_load().get("项目", {}).get(a.project) or {})
    for rid, rec in rows.items():
        print(rid, "|", rec.get("状态"), "| 尝试", rec.get("尝试"),
              "| 间隔", _span(rec.get("间隔秒") or COOLDOWN),
              "| 下次", _fmt(float(rec.get("下次可试") or 0)) if rec.get("下次可试") else "-")
