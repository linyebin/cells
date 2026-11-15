# -*- coding: utf-8 -*-
"""项目的「待执行」信箱：项目调配往 data.json 里塞新消息，项目自己消费。

约定（按需求定的规则）：
* 消息写在 ``data/<pid>/data.json`` 的 ``待执行`` 里；
* 项目执行时先看有没有 ``待执行``，有就逐条执行；
* 执行完把这条从 ``待执行`` 删掉，并追加到 ``已执行``（标注执行过、结果、时间）。

用法::

    python simple/data_inbox.py 贪吃蛇              # 看待执行/已执行
    python simple/data_inbox.py 贪吃蛇 --push "验证贪吃蛇，是否能吃到食物"
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
KEEP = 30                      # 已执行最多保留多少条


def _path(pid: str) -> Path:
    return DATA / pid / "data.json"


def _load(pid: str) -> dict:
    p = _path(pid)
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(got, dict):
            got.setdefault("待执行", [])
            return got
    except Exception:                                          # noqa: BLE001
        pass
    return {"_meta": {"pid": pid}, "待执行": []}


def _save(pid: str, obj: dict) -> None:
    p = _path(pid)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def pending(pid: str) -> list:
    return [r for r in (_load(pid).get("待执行") or []) if isinstance(r, dict)]


def push(pid: str, msg: str, 来源: str = "项目调配") -> dict:
    """塞一条新消息；同样的消息还没执行就不重复塞。"""
    obj = _load(pid)
    rows = obj.setdefault("待执行", [])
    for r in rows:
        if isinstance(r, dict) and r.get("消息") == msg:
            return r
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    it = {"id": "Q%s%03d" % (time.strftime("%H%M%S"), len(rows) + 1),
          "消息": msg, "来源": 来源, "状态": "待执行", "时间": now}
    rows.append(it)
    _save(pid, obj)
    return it


def done(pid: str, item_id: str, 结果: str = "") -> dict:
    """执行完：从待执行删除，写进已执行（标注执行过）。"""
    obj = _load(pid)
    rows = [r for r in (obj.get("待执行") or []) if isinstance(r, dict)]
    hit = next((r for r in rows if r.get("id") == item_id), None)
    obj["待执行"] = [r for r in rows if r.get("id") != item_id]
    if hit is None:
        return {}
    hit = dict(hit)
    hit["状态"] = "已执行"
    hit["完成时间"] = time.strftime("%Y-%m-%d %H:%M:%S")
    hit["结果"] = 结果[:500]
    done_rows = [r for r in (obj.get("已执行") or []) if isinstance(r, dict)]
    done_rows.append(hit)
    obj["已执行"] = done_rows[-KEEP:]
    _save(pid, obj)
    return hit


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("pid")
    ap.add_argument("--push", default="", help="往待执行里塞一条消息")
    a = ap.parse_args()
    if a.push:
        print("已塞入：", json.dumps(push(a.pid, a.push), ensure_ascii=False))
    obj = _load(a.pid)
    print("待执行 %d 条：" % len(obj.get("待执行") or []))
    for r in obj.get("待执行") or []:
        print("  ", r.get("id"), r.get("消息"))
    rows = obj.get("已执行") or []
    print("已执行 %d 条（最近 5 条）：" % len(rows))
    for r in rows[-5:]:
        print("  ", r.get("id"), r.get("消息"), "->", r.get("结果", "")[:60])
