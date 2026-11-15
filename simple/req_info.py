# -*- coding: utf-8 -*-
"""内部项目信息获取：汇总各内部项目的运行情况、需求完成情况、需求组合情况。

只读 ``data/<项目>`` 下的账本 / 运行时 / 数据记录与进程端口，
把结果写到 ``data/内部项目信息获取/``，供 Web 对话与条形图查看。

采集带退避：记下每个项目的更新时间和内容指纹，
内容没变就跳过重采、下次间隔逐级拉长
（30 秒 → 1 分钟 → 5 分钟 → 30 分钟 → 1 小时 → 1 天）；
一旦发现内容有变化，立即回落到最短间隔。

用法::

    python simple/req_info.py           # 采集并打印报告（按退避跳过未到期的）
    python simple/req_info.py --force   # 忽略到期时间，强制重新核对一遍
"""
from __future__ import annotations

import argparse
import hashlib
import json
import socket
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
PID = "内部项目信息获取"
OUT = DATA / PID
STATE = OUT / "采集状态.json"
CACHE = OUT / "项目信息.json"
#: 无变化时的退避档位（秒）：30s → 1min → 5min → 30min → 1h → 1d
BACKOFF = [30, 60, 300, 1800, 3600, 86400]
_LOCK = threading.Lock()


def _json(p: Path) -> dict:
    try:
        got = json.loads(Path(p).read_text(encoding="utf-8"))
        return got if isinstance(got, dict) else {}
    except Exception:                                          # noqa: BLE001
        return {}


def _text(p: Path) -> str:
    try:
        return Path(p).read_text(encoding="utf-8", errors="replace")
    except Exception:                                          # noqa: BLE001
        return ""


def _mtime(p: Path) -> float:
    try:
        return Path(p).stat().st_mtime
    except Exception:                                          # noqa: BLE001
        return 0.0


def _files(d: Path) -> list:
    """参与指纹与更新时间判断的文件。"""
    return [d / "ledger" / "snake_ledger.json", d / "ledger" / "live_ledger.json",
            d / "runtime.json", d / "data_record.json", d / "tmp" / "llm_chats.jsonl"]


def _mtime_max(d: Path) -> float:
    return max([_mtime(p) for p in _files(d)] + [0.0])


def _port(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            return True
    except OSError:
        return False


def _fmt_wait(sec) -> str:
    sec = max(int(sec or 0), 0)
    if sec < 60:
        return "%d 秒" % sec
    if sec < 3600:
        return "%d 分钟" % round(sec / 60)
    if sec < 86400:
        return "%d 小时" % round(sec / 3600)
    return "%d 天" % round(sec / 86400)


def _st(s) -> str:
    s = str(s or "")
    if "失败" in s or "未完成" in s or "违规" in s:
        return "失败"
    if "完成" in s or "成功" in s or s == "守住" or "通过" in s:
        return "完成"
    if "不可验证" in s or "待验证" in s:
        return "待验证"
    if "执行中" in s or "运行中" in s:
        return "执行中"
    return "未执行"


def _norm(r: dict) -> dict:
    return {"id": str(r.get("id") or r.get("tid") or ""),
            "名称": str(r.get("名称") or r.get("name") or ""),
            "状态": _st(r.get("状态") or r.get("总判定") or r.get("结果")),
            "核心": r.get("核心") if isinstance(r.get("核心"), str) else "",
            "依据": str(r.get("依据") or r.get("结论") or ""),
            "已修正": bool(r.get("已修正"))}


def _load_reqs(d: Path) -> tuple:
    """返回 (需求行, 来源说明, 运行摘要)。"""
    for rel in ("ledger/snake_ledger.json", "ledger/live_ledger.json"):
        obj = _json(d / rel)
        rows = obj.get("requirements") or []
        if rows:
            return ([_norm(r) for r in rows], rel, obj.get("summary") or {})
    rt = _json(d / "runtime.json")
    rows = []
    for r in rt.get("需求") or []:
        rows.append({"id": str(r.get("id") or ""), "名称": str(r.get("名称") or ""),
                     "状态": _st(r.get("状态")), "核心": "", "依据": str(r.get("依据") or "")})
        for i, s in enumerate(r.get("分需求") or [], 1):
            rows.append({"id": "%s·%d" % (r.get("id"), i),
                         "名称": str(s.get("名称") or ""),
                         "状态": _st(s.get("状态")),
                         "核心": str(r.get("id") or ""),
                         "依据": str(s.get("依据") or "")})
    if rows:
        return rows, "runtime.json", {}
    dr = _json(d / "data_record.json")
    rows = dr.get("需求") or dr.get("requirements") or []
    if rows:
        return ([_norm(r) for r in rows], "data_record.json", dr.get("统计") or {})
    return [], "", {}


def _combo(rows: list) -> list:
    """按核心需求归纳组合：核心 → [分需求编号]。"""
    roots = [r for r in rows if not r["核心"] or r["核心"] == r["id"]]
    out = []
    for root in roots:
        kids = [r["id"] for r in rows
                if r is not root and (r["核心"] == root["id"]
                                      or r["id"].startswith(root["id"] + "·"))]
        out.append({"核心": root["id"], "名称": root["名称"],
                    "状态": root["状态"], "分需求": kids})
    return out


def _counts(rows: list) -> dict:
    stat = {"完成": 0, "失败": 0, "执行中": 0, "待验证": 0, "未执行": 0}
    for r in rows:
        stat[r["状态"]] = stat.get(r["状态"], 0) + 1
    return stat


def _project_state(rows: list) -> str:
    st = _counts(rows)
    if not rows:
        return "未执行"
    if st.get("执行中"):
        return "执行中"
    if st.get("失败"):
        return "失败"
    if st.get("待验证") or st.get("未执行"):
        return "待验证"
    return "完成"


def _scan(d: Path):
    """采集单个项目；没需求、没对话、没事项的目录返回 None。"""
    rows, src, summary = _load_reqs(d)
    items = d / "items"
    n_items = len([x for x in items.iterdir() if x.is_dir()]) if items.is_dir() else 0
    n_chat = len([x for x in _text(d / "tmp" / "llm_chats.jsonl").splitlines()
                  if x.strip()])
    if not rows and not n_chat and not n_items:
        return None
    last = _mtime_max(d)
    return {"项目": d.name, "来源": src or "-", "需求": rows,
            "统计": _counts(rows), "状态": _project_state(rows),
            "组合": _combo(rows), "运行摘要": summary,
            "事项数": n_items, "对话轮数": n_chat, "更新时间": last}


def _fingerprint(p: dict) -> str:
    """内容指纹：只算需求/运行/事项/对话，不看文件 mtime。"""
    raw = json.dumps({"需求": p["需求"], "运行摘要": p["运行摘要"],
                      "事项数": p["事项数"], "对话轮数": p["对话轮数"]},
                     ensure_ascii=False, sort_keys=True)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _load_state() -> dict:
    got = _json(STATE)
    if not isinstance(got.get("项目"), dict):
        got = {"项目": {}}
    return got


def collect(write: bool = True, force: bool = False) -> dict:
    """按退避采集一次：到期且内容变化才重采，未变拉长间隔。"""
    with _LOCK:
        return _collect(write, force)


def _collect(write: bool, force: bool) -> dict:
    now = time.time()
    state = _load_state()
    cache = {p["项目"]: p for p in (_json(CACHE).get("项目") or [])
             if isinstance(p, dict) and p.get("项目")}
    projects = []
    fresh, same, wait = [], [], []
    alive = set()
    dirty = False                                          # state 是否有变化
    touched = False                                        # 是否需要重写文件
    for d in DATA.iterdir() if DATA.is_dir() else []:
        if not d.is_dir() or d.name.startswith(("_", ".")) or d.name == PID:
            continue
        name = d.name
        alive.add(name)
        old = state["项目"].get(name)
        tier_old = int((old or {}).get("档位") or 0)
        due = float((old or {}).get("下次时间") or 0)
        mt = _mtime_max(d)
        # 没到点且文件没动：不读内容，直接复用上次结果
        if (old and not force and name in cache and now < due
                and mt <= float(old.get("文件时间") or 0) + 1e-6):
            p = dict(cache[name])
            p["采集"] = {"结果": "未到期跳过", "间隔": BACKOFF[tier_old],
                         "说明": "剩 %s 到点，文件未动（间隔 %s）"
                                 % (_fmt_wait(due - now), _fmt_wait(BACKOFF[tier_old]))}
            wait.append(name)
            projects.append(p)
            continue
        p = _scan(d)
        if p is None:
            state["项目"].pop(name, None)
            dirty = True
            continue
        fp = _fingerprint(p)
        early = bool(old and not force and now < due)      # 未到点，但文件动过
        if old and old.get("指纹") == fp:
            if early:
                # 只动了文件、内容没变：维持原档位与原到期时间
                old["文件时间"] = mt
                old["上次采集"] = now
                dirty = True
                p["采集"] = {"结果": "未到期核对", "间隔": BACKOFF[tier_old],
                             "说明": "文件有改动但内容未变，仍按 %s 采集"
                                     % _fmt_wait(BACKOFF[tier_old])}
                wait.append(name)
            else:
                # 到期核对后内容没变：不重复出数，档位 +1
                tier = min(tier_old + 1, len(BACKOFF) - 1)
                p["采集"] = {"结果": "未变跳过", "间隔": BACKOFF[tier],
                             "说明": "内容未变，间隔升到 %s，下次 +%s"
                                     % (_fmt_wait(BACKOFF[tier]), _fmt_wait(BACKOFF[tier]))}
                state["项目"][name] = {"指纹": fp, "上次采集": now, "档位": tier,
                                      "下次时间": now + BACKOFF[tier], "文件时间": mt,
                                      "状态": p["状态"], "更新时间": p["更新时间"]}
                same.append(name)
            projects.append(p)
            continue
        # 内容有变化（或首次）：回到最短间隔
        p["采集"] = {"结果": "已更新", "间隔": BACKOFF[0],
                     "说明": "内容有变化，间隔回落到 %s，下次 +%s"
                             % (_fmt_wait(BACKOFF[0]), _fmt_wait(BACKOFF[0]))}
        fresh.append(name)
        state["项目"][name] = {"指纹": fp, "上次采集": now, "档位": 0,
                              "下次时间": now + BACKOFF[0], "文件时间": mt,
                              "状态": p["状态"], "更新时间": p["更新时间"]}
        projects.append(p)
    removed = [k for k in state["项目"] if k not in alive]
    for k in removed:
        state["项目"].pop(k, None)
    if removed:
        dirty = True
        touched = True                                     # 项目集合变了，条形图要重写
    projects.sort(key=lambda x: -float(x.get("更新时间") or 0))
    ports = {"web_8090": _port(8090), "snake_8795": _port(8795)}
    now_s = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))

    lines = ["【内部项目信息获取】%s" % now_s,
             "服务：Web 8090 %s ｜ 贪吃蛇真机 8795 %s"
             % ("在线" if ports["web_8090"] else "离线",
                "在线" if ports["snake_8795"] else "离线"),
             "采集：已更新 %d ｜ 未变跳过 %d ｜ 未到期跳过 %d ｜ 间隔 %s"
             % (len(fresh), len(same), len(wait),
                " → ".join(_fmt_wait(x) for x in BACKOFF))]
    main = [p for p in projects if p["需求"]]
    rest = [p for p in projects if not p["需求"]]
    lines.append("有需求数据的项目 %d 个：" % len(main))
    for i, p in enumerate(main, 1):
        st = p["统计"]
        run = p["运行摘要"] or {}
        run_txt = "；".join("%s=%s" % (k, v) for k, v in list(run.items())[:4]) or "-"
        if len(run_txt) > 160:
            run_txt = run_txt[:160] + "…"
        groups = [c for c in p["组合"] if c["分需求"]]
        singles = len(p["组合"]) - len(groups)
        shown = groups[:8]
        combos = "；".join("%s ← %s" % (c["核心"], ",".join(c["分需求"]))
                           for c in shown)
        if len(groups) > len(shown):
            combos += "；…共 %d 个组合" % len(groups)
        if singles:
            combos = (combos + "；" if combos else "") + "其余 %d 条单条" % singles
        c = p.get("采集") or {}
        lines.append("%d) %s ｜ 需求 %d（完成%d/失败%d/执行中%d/待验证%d/未执行%d）"
                     % (i, p["项目"], len(p["需求"]), st["完成"], st["失败"],
                        st["执行中"], st["待验证"], st["未执行"]))
        lines.append("   运行：%s" % run_txt)
        lines.append("   组合：%s" % (combos or "-"))
        lines.append("   采集 %s·%s ｜ 事项 %d ｜ 对话 %d 轮 ｜ 来源 %s"
                     % (c.get("结果") or "-", c.get("说明") or "-",
                        p["事项数"], p["对话轮数"], p["来源"]))
    if rest:
        lines.append("其余 %d 个项目无需求数据：%s"
                     % (len(rest), "、".join(p["项目"] for p in rest)))
    text = "\n".join(lines)
    touched = touched or bool(fresh or same)

    if write:
        OUT.mkdir(parents=True, exist_ok=True)
        # 报告随手写，保证对话里看到的和文件一致
        (OUT / "report.md").write_text(text + "\n", encoding="utf-8")
        if dirty:
            STATE.write_text(json.dumps(
                {"间隔档位": BACKOFF, "更新时间": now_s, "项目": state["项目"]},
                ensure_ascii=False, indent=2), encoding="utf-8")
    if write and touched:
        (OUT / "ledger").mkdir(parents=True, exist_ok=True)
        (OUT / "project.json").write_text(json.dumps(
            {"name": PID, "项目名": PID,
             "utterance": "获取内部项目的运行情况、需求完成情况、需求组合情况"},
            ensure_ascii=False, indent=2), encoding="utf-8")
        (CACHE).write_text(json.dumps(
            {"时间": now_s, "服务": ports, "采集轮次": len(fresh) + len(same),
             "项目": projects}, ensure_ascii=False, indent=2), encoding="utf-8")
        rows = []
        for i, p in enumerate(projects, 1):
            st = p["统计"]
            c = p.get("采集") or {}
            rows.append({
                "id": "P%02d" % i, "名称": p["项目"], "状态": p["状态"],
                "层级": "核心",
                "依据": "需求 %d（完成%d/失败%d/执行中%d/待验证%d）；事项 %d；%s；采集 %s"
                        % (len(p["需求"]), st["完成"], st["失败"], st["执行中"],
                           st["待验证"], p["事项数"], p["来源"],
                           c.get("结果") or "-"),
            })
        (OUT / "ledger" / "snake_ledger.json").write_text(json.dumps(
            {"meta": {"pid": PID, "来源": "内部项目信息获取", "更新": now_s},
             "requirements": rows,
             "summary": {"项目数": len(projects), "时间": now_s, **ports}},
            ensure_ascii=False, indent=2), encoding="utf-8")
        # 有更新的项目才推给项目调配；一次只推一个，由它逐个取
        if fresh:
            try:
                from simple.req_dispatch import enqueue
                for p in projects:
                    if p["项目"] in fresh:
                        enqueue(p["项目"])
            except Exception:                                  # noqa: BLE001
                pass
    return {"text": text, "项目": projects, "服务": ports,
            "采集": {"已更新": fresh, "未变跳过": same, "未到期跳过": wait}}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="忽略退避到期时间，强制核对")
    args = ap.parse_args()
    print(collect(force=args.force)["text"])
