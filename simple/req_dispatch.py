# -*- coding: utf-8 -*-
"""项目调配：接收「内部项目信息获取」推来的单个项目信息，匹配需求并决定跑不跑。

约束（按需求定的规则）：
* 一次只处理一个项目：信息获取把「有更新」的项目放进队列，这里每次只取一个，
  避免一次灌太多导致匹配混乱；
* 派发前先看负载：当前有没有需求在跑、CPU/内存是否吃得消，再决定执行/排队/等待；
* 默认只做「匹配 + 决策 + 记录」，加 ``--execute`` 才真的去跑内部项目。

用法::

    python simple/req_dispatch.py --project 贪吃蛇   # 直接拿一个项目信息来匹配
    python simple/req_dispatch.py --next             # 从队列里取一个
    python simple/req_dispatch.py                    # 看队列和上次决策
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from simple import req_retry                                     # noqa: E402
DATA = ROOT / "data"
PID = "项目调配"
OUT = DATA / PID
INBOX = OUT / "收件箱"
QUEUE = OUT / "派发队列.json"
LOG = OUT / "派发记录.jsonl"
STATE = OUT / "调配状态.json"
CACHE = DATA / "内部项目信息获取" / "项目信息.json"

CPU_MAX = 70.0          # CPU 超过这个百分比就等一等
MEM_MAX = 85.0          # 内存超过这个百分比就等一等
RUN_WINDOW = 90.0       # 账本 90 秒内有更新，才把「执行中」当真在跑（驱动每 3 帧写盘）

#: 每种需求状态对应的执行方式
ACTION = {
    "失败": ("修正", "读失败依据 → 生成修正需求 → 分事项验证 → 合并执行验证"),
    "待验证": ("补验证", "补真实/模拟验证，Mock 依赖的项保持待验证"),
    "未执行": ("执行", "生成未执行需求 → 选动作 → 执行 → finish_check"),
    "执行中": ("观察", "保持执行，等待回写"),
    "完成": ("跳过", ""),
}


def _json(p: Path) -> dict:
    try:
        got = json.loads(Path(p).read_text(encoding="utf-8"))
        return got if isinstance(got, dict) else {}
    except Exception:                                          # noqa: BLE001
        return {}


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _port(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def load() -> dict:
    """当前机器负载。"""
    try:
        import psutil
        return {"cpu": round(psutil.cpu_percent(interval=0.3), 1),
                "内存": round(psutil.virtual_memory().percent, 1)}
    except Exception:                                          # noqa: BLE001
        return {"cpu": None, "内存": None}


def _alive(p: dict) -> bool:
    """真在跑：账本近期有更新，且运行摘要写着运行中；没有摘要就只看更新时间。"""
    if time.time() - float(p.get("更新时间") or 0) > RUN_WINDOW:
        return False
    word = str((p.get("运行摘要") or {}).get("结果") or "")
    return (word in ("运行中", "执行中")) if word else True


def running() -> dict:
    """当前是否有需求在跑：账本近期更新过、运行摘要=运行中、且状态=执行中。"""
    names, n = [], 0
    for p in _json(CACHE).get("项目") or []:
        if not isinstance(p, dict) or not _alive(p):
            continue
        busy = [r for r in p.get("需求") or [] if r.get("状态") == "执行中"]
        if busy:
            names.append(p.get("项目") or "?")
            n += len(busy)
    return {"在跑需求": n, "项目": names, "贪吃蛇8795": _port(8795)}


def match(p: dict) -> list:
    """把每条需求匹配成「动作 + 怎么做」，并套用失败重试/待验证冷却。"""
    project = p.get("项目") or ""
    rows = []
    for r in p.get("需求") or []:
        act, how = ACTION.get(r.get("状态") or "", ("跳过", ""))
        rid = str(r.get("id") or "")
        if act == "修正" and r.get("已修正"):
            act, how = "跳过", "已修正并通过整局验证，不再重复派发"
        elif act in ("修正", "补验证", "执行") and rid:
            msg = _compose(p, [{"id": rid, "名称": r.get("名称"), "动作": act}])
            chk = req_retry.check(project, rid, msg)
            if not chk["放行"]:
                act, how = "跳过", chk["原因"]
            elif chk.get("重置"):
                how = "%s；%s" % (chk["原因"], how)
        rows.append({"id": rid, "名称": r.get("名称"),
                     "状态": r.get("状态"), "动作": act, "做法": how,
                     "依据": r.get("依据") or ""})
    return rows


def entry(project: str) -> str:
    """内部项目的执行入口。"""
    if project in ("贪吃蛇", "贪吃蛇4"):
        return "python simple/snake_live.py（8795 真机）"
    return "在该项目对话里发运行指令"


def decide(p: dict, todo: list, run: dict, ld: dict) -> dict:
    st = p.get("统计") or {}
    total = len(p.get("需求") or [])
    # 「执行中」只有账本还在持续写盘才算真在跑；核心需求长期执行中（比如 99 颗没达成）不阻塞其它需求
    fresh = _alive(p)
    busy = st.get("执行中", 0) if fresh else 0
    if busy and todo:
        return {"结论": "排队等待",
                "原因": "%d 条仍在执行中，先等回写再派发新的 %d 条" % (busy, len(todo))}
    if busy:
        return {"结论": "保持执行",
                "原因": "%d 条执行中，等待回写，不重复派发" % busy}
    if not todo:
        pend = st.get("待验证", 0)
        if pend:
            return {"结论": "无需执行",
                    "原因": "%d 条待验证：等冷却到期或有新方法再试" % pend}
        if st.get("失败", 0):
            return {"结论": "无需执行",
                    "原因": "完成 %d/%d；失败 %d 条已修正或已转待验证，不重复派发"
                            % (st.get("完成", 0), total, st["失败"])}
        if st.get("执行中", 0):
            return {"结论": "无需执行",
                    "原因": "完成 %d/%d；%d 条执行中但账本已停止更新（挂起），无待处理需求"
                            % (st.get("完成", 0), total, st["执行中"])}
        return {"结论": "无需执行",
                "原因": "需求全部完成（%d/%d）" % (st.get("完成", 0), total)}
    if run.get("在跑需求"):
        return {"结论": "排队等待",
                "原因": "当前 %d 条需求在跑（%s），先不叠加"
                        % (run["在跑需求"], "、".join(run.get("项目") or []))}
    cpu, mem = ld.get("cpu"), ld.get("内存")
    if (cpu or 0) >= CPU_MAX or (mem or 0) >= MEM_MAX:
        return {"结论": "等待",
                "原因": "负载偏高（CPU %s%% / 内存 %s%%）" % (cpu, mem)}
    return {"结论": "派发执行",
            "原因": "负载正常（CPU %s%% / 内存 %s%%），需处理 %d 条"
                    % (cpu, mem, len(todo)),
            "执行入口": entry(p.get("项目") or "")}


def _text(rec: dict) -> str:
    st = rec["统计"]
    ld, run = rec["负载"], rec["在跑"]
    lines = ["【项目调配】%s" % rec["时间"],
             "收到项目：%s（采集：%s）" % (rec["项目"], rec["采集"] or "手动推送"),
             "负载：CPU %s%% ｜ 内存 %s%% ｜ 在跑需求 %d ｜ 8795 %s"
             % (ld.get("cpu"), ld.get("内存"), run.get("在跑需求", 0),
                "在线" if run.get("贪吃蛇8795") else "离线"),
             "匹配：需求 %d 条 → 完成 %d ｜ 失败 %d ｜ 待验证 %d ｜ 未执行 %d ｜ 执行中 %d"
             % (len(rec["匹配"]), st.get("完成", 0), st.get("失败", 0),
                st.get("待验证", 0), st.get("未执行", 0), st.get("执行中", 0))]
    todo = [a for a in rec["匹配"] if a["动作"] not in ("跳过", "观察")]
    word = str((rec.get("运行摘要") or {}).get("结果") or "")
    fresh = (time.time() - float(rec.get("更新时间") or 0)) <= RUN_WINDOW
    if word:
        fresh = fresh and word in ("运行中", "执行中")
    running_rows = [a for a in rec["匹配"] if a["动作"] == "观察"]
    busy, hung = (running_rows, []) if fresh else ([], running_rows)
    if todo:
        lines.append("  需处理 %d 条：" % len(todo))
        for a in todo[:10]:
            lines.append("    %s %s（%s）→ %s：%s"
                         % (a["id"], a["名称"], a["状态"], a["动作"], a["做法"]))
        if len(todo) > 10:
            lines.append("    …共 %d 条" % len(todo))
    elif busy:
        lines.append("  在跑 %d 条（等待回写，不重复派发）：" % len(busy))
        for a in busy[:10]:
            lines.append("    %s %s" % (a["id"], a["名称"]))
        if len(busy) > 10:
            lines.append("    …共 %d 条" % len(busy))
    elif hung:
        lines.append("  挂起 %d 条执行中（账本已停止更新，不计为在跑）：" % len(hung))
        for a in hung[:10]:
            lines.append("    %s %s" % (a["id"], a["名称"]))
        if len(hung) > 10:
            lines.append("    …共 %d 条" % len(hung))
    else:
        pend = st.get("待验证", 0)
        lines.append("  需处理 0 条（%s）" % (
            "%d 条待验证冷却中" % pend if pend else "全部完成，负需求都已守住"))
    for m in rec.get("待验证标注") or []:
        lines.append("  重试：%s" % m)
    d = rec["决策"]
    lines.append("决策：%s —— %s" % (d["结论"], d["原因"]))
    if d.get("执行入口"):
        lines.append("  执行入口：%s" % d["执行入口"])
    sent = rec.get("派发")
    if sent:
        lines.append("  已写入 %s 的 data.json 待执行：%s" % (sent["项目"], sent["消息"]))
        lines.append("  触发项目执行：%s" % ("成功" if sent.get("触发")
                                         else "失败 " + str(sent.get("回复"))[:200]))
    elif rec.get("将发"):
        lines.append("  将写入 data.json 待执行：%s" % rec["将发"])
        lines.append("  执行：仅决策（加 --execute 才写入并触发项目执行）")
    else:
        lines.append("  执行：无需下发（决策不是「派发执行」）")
    return "\n".join(lines)


def _web(pid: str, msg: str, timeout: float = 120) -> dict:
    body = json.dumps({"pid": pid, "message": msg}).encode("utf-8")
    req = urllib.request.Request("http://127.0.0.1:8090/api/chat", data=body,
                                 method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace") or "{}")


def say(project: str, msg: str) -> dict:
    """把一句话写进项目的 data.json「待执行」，再触发该项目执行。

    项目侧会先检查 data.json 有没有新消息，有就逐条执行，
    执行完标注「已执行」并从待执行里删除。
    """
    from simple.data_inbox import push
    item = push(project, msg)
    try:
        got = _web(project, "检查待执行")
        ok, reply = True, str(got.get("reply") or "")
    except Exception as e:                                     # noqa: BLE001
        ok, reply = False, "%s: %s" % (type(e).__name__, e)
    return {"项目": project, "消息": msg, "待执行id": item.get("id"),
            "触发": ok, "回复": reply}


def _compose(p: dict, todo: list) -> str:
    """把待处理需求拼成给目标项目的一句执行消息（最多 3 条）。

    动作词决定目标项目怎么处理：修正 → 走需求修正链路；执行 → 起执行；
    验证/补验证 → 补验证。
    """
    name = p.get("项目") or ""
    head = {"修正": "修正", "执行": "执行", "补验证": "验证"}.get(
        todo[0].get("动作") if todo else "", "验证")
    body = "；".join("%s %s" % (a.get("id"), a.get("名称")) for a in todo[:3])
    return "%s%s：%s" % (head, name, body)


def dispatch(p: dict, execute: bool = False) -> dict:
    """一个项目的匹配 + 决策 + 落盘。"""
    ld, run = load(), running()
    project = p.get("项目") or ""
    marked = req_retry.reconcile(project, p.get("需求") or [])
    acts = match(p)
    todo = [a for a in acts if a["动作"] not in ("跳过", "观察")]
    dec = decide(p, todo, run, ld)
    now = _now()
    preview = _compose(p, todo) if dec["结论"] == "派发执行" and todo else ""
    sent = None
    if execute and preview:
        sent = say(project, preview)
        if sent.get("触发"):
            for a in todo[:3]:
                req_retry.record_attempt(
                    project, str(a.get("id")),
                    _compose(p, [a]))
    rec = {"时间": now, "项目": project or "-",
           "采集": (p.get("采集") or {}).get("结果") or "",
           "统计": p.get("统计") or {}, "运行摘要": p.get("运行摘要") or {},
           "匹配": acts, "负载": ld, "在跑": run, "决策": dec, "将发": preview,
           "待验证标注": marked,
           "更新时间": p.get("更新时间") or 0,
           "执行": bool(sent and sent.get("触发")), "派发": sent}
    rec["文本"] = _text(rec)
    INBOX.mkdir(parents=True, exist_ok=True)
    f = INBOX / ("%s_%s.json" % (time.strftime("%Y%m%d_%H%M%S"), rec["项目"]))
    f.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    with LOG.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps({k: rec[k] for k in ("时间", "项目", "决策", "执行")},
                            ensure_ascii=False) + "\n")
    STATE.write_text(json.dumps(
        {"上次项目": rec["项目"], "上次时间": now, "上次决策": dec,
         "上次记录": str(f.relative_to(ROOT))}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    rec["记录"] = str(f)
    return rec


def _queue() -> dict:
    got = _json(QUEUE)
    names = [str(x) for x in got.get("项目") or [] if str(x)]
    return {"项目": names}


def _save_queue(q: dict) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    QUEUE.write_text(json.dumps(q, ensure_ascii=False, indent=2), encoding="utf-8")


def enqueue(project: str) -> dict:
    """信息获取发现内容有更新 → 只把项目名放进队列，不一次灌全部数据。"""
    q = _queue()
    if project not in q["项目"]:
        q["项目"].append(project)
        _save_queue(q)
    return q


def payload(project: str):
    for p in _json(CACHE).get("项目") or []:
        if isinstance(p, dict) and p.get("项目") == project:
            return p
    return None


def next_one(execute: bool = False):
    """一次只取一个项目。"""
    q = _queue()
    if not q["项目"]:
        return None
    name = q["项目"].pop(0)
    _save_queue(q)
    p = payload(name)
    if not p:
        return None
    return dispatch(p, execute=execute)


SEEN = OUT / "外部信息已消费.json"


def consume_external(project: str = "", execute: bool = True) -> list:
    """把「外部信息获取」收件箱里未消费的条目转给对应项目的 data.json。"""
    seen = []
    if SEEN.is_file():
        try:
            seen = [str(x) for x in (json.loads(SEEN.read_text(encoding="utf-8")) or [])]
        except Exception:                                      # noqa: BLE001
            seen = []
    out = []
    for f in sorted(INBOX.glob("外部信息_*.json")):
        if str(f) in seen:
            continue
        obj = _json(f)
        pid = str(obj.get("项目") or "")
        if not pid or (project and pid != project):
            continue
        msg = "验证%s（外部信息）：%s" % (pid, obj.get("建议需求") or "按外部资料验证")
        got = say(pid, msg) if execute else {"项目": pid, "消息": msg}
        seen.append(str(f))
        out.append({"文件": f.name, "项目": pid, "消息": msg,
                    "触发": bool(got.get("触发")),
                    "回复": str(got.get("回复") or "")[:2000]})
    OUT.mkdir(parents=True, exist_ok=True)
    SEEN.write_text(json.dumps(seen, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default="", help="直接指定项目名")
    ap.add_argument("--consume-external", action="store_true",
                    help="把外部信息收件箱转给对应项目 data.json 并触发")
    ap.add_argument("--next", action="store_true", help="从队列里取一个")
    ap.add_argument("--execute", action="store_true", help="决策为派发时写入 data.json 并触发执行")
    ap.add_argument("--say", default="", help="直接把一句话写进该项目 data.json 并触发执行")
    a = ap.parse_args()
    if a.consume_external:
        rows = consume_external(a.project, execute=True)
        for r in rows:
            print("→ %s 的 data.json：%s" % (r["项目"], r["消息"]))
            print("  触发：%s" % ("成功" if r["触发"] else "失败"))
            print(r["回复"])
        if not rows:
            print("外部信息收件箱没有待消费条目")
        raise SystemExit(0)
    if a.project and a.say:
        r = say(a.project, a.say)
        print("已写入 %s 的 data.json[[%s]]：%s" % (r["项目"], r["待执行id"], r["消息"]))
        print("触发项目执行：%s" % ("成功" if r["触发"] else "失败"))
        print(r["回复"][-3000:])
    elif a.project:
        got = payload(a.project)
        print(dispatch(got, execute=a.execute)["文本"] if got
              else "没有这个项目的信息：%s" % a.project)
    elif a.next:
        r = next_one(execute=a.execute)
        print(r["文本"] if r else "队列为空")
    else:
        print("队列：", json.dumps(_queue(), ensure_ascii=False))
        s = _json(STATE)
        print("上次：", json.dumps(s.get("上次决策") or {}, ensure_ascii=False))
