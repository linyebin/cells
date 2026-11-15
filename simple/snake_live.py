# -*- coding: utf-8 -*-
"""贪吃蛇实机执行：读 8795 真机状态 → 选方向 → 真走真转 → 判需求完成 → 写账本。

需求来自信息，不写死动作结果：
* 食物一出现就生成一条“吃掉食物(x,y)”的未完成需求，吃到后按得分变化判完成；
* 负需求“避免撞墙 / 避免咬到自己”默认守住（绿），真的撞上才判失败（红）。

用法::

    python simple/snake_live.py                 # 吃到 10 个
    python simple/snake_live.py --target 20
    python simple/snake_live.py --url http://127.0.0.1:8795
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "贪吃蛇4" / "ledger" / "snake_ledger.json"
GRID = 20
DIRS = {"上": (-1, 0), "下": (1, 0), "左": (0, -1), "右": (0, 1)}
OP = {"上": "up", "下": "down", "左": "left", "右": "right"}


def _get(url: str, retry: int = 2) -> dict:
    for i in range(retry + 1):
        try:
            with urllib.request.urlopen(url + "/api/state", timeout=5) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:                                      # noqa: BLE001
            if i >= retry:
                raise
            time.sleep(0.3)


def _post(url: str, body: dict, retry: int = 2) -> dict:
    req = urllib.request.Request(url + "/api/control", method="POST",
                                 data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    for i in range(retry + 1):
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:                                      # noqa: BLE001
            if i >= retry:
                raise
            time.sleep(0.3)


def _cell(p) -> tuple:
    return int(p[0]), int(p[1])


def _free(st: dict) -> set:
    blocked = {_cell(p) for p in st.get("body") or []}
    blocked |= {_cell(p) for p in st.get("walls") or []}
    return blocked


def _flood(start, blocked: set) -> int:
    if not (1 <= start[0] <= GRID and 1 <= start[1] <= GRID) or start in blocked:
        return 0
    seen = {start}
    q = deque([start])
    while q:
        x, y = q.popleft()
        for dx, dy in DIRS.values():
            n = (x + dx, y + dy)
            if not (1 <= n[0] <= GRID and 1 <= n[1] <= GRID):
                continue
            if n in blocked or n in seen:
                continue
            seen.add(n)
            q.append(n)
    return len(seen)


def choose(st: dict) -> str:
    """BFS 找蛇头到食物的最短路；走不通就选可达空间最大的安全方向。"""
    head = _cell(st["head"])
    food = _cell(st["food"])
    body = [_cell(p) for p in st.get("body") or []]
    blocked = set(body[:-1]) | {_cell(p) for p in st.get("walls") or []}
    prev = {head: None}
    q = deque([head])
    while q:
        cur = q.popleft()
        if cur == food:
            path = []
            while prev[cur] is not None:
                path.append(cur)
                cur = prev[cur]
            nxt = path[-1]
            dx, dy = nxt[0] - head[0], nxt[1] - head[1]
            for name, d in DIRS.items():
                if d == (dx, dy):
                    return name
        for dx, dy in DIRS.values():
            n = (cur[0] + dx, cur[1] + dy)
            if not (1 <= n[0] <= GRID and 1 <= n[1] <= GRID):
                continue
            if n in blocked or n in prev:
                continue
            prev[n] = cur
            q.append(n)
    # 无路：选空间最大的方向
    best, best_area = "", -1
    for name, (dx, dy) in DIRS.items():
        n = (head[0] + dx, head[1] + dy)
        area = _flood(n, blocked)
        if area > best_area:
            best, best_area = name, area
    return best or "右"


class Ledger:
    def __init__(self, target: int, pending: dict | None = None):
        self.target = target
        self.frame = 0
        self.score = 0
        self.events: list = []
        self.reqs: dict = {
            "C1": {"id": "C1", "名称": "持续控制蛇吃食物，得分越高越好",
                   "状态": "执行中", "依据": "", "创建时间": 0.0, "完成时间": None},
            "G1": {"id": "G1", "名称": "持续吃到食物，得分增长",
                   "状态": "执行中", "依据": "", "创建时间": 0.0, "完成时间": None},
            "G3": {"id": "G3", "名称": "避免墙面碰撞", "状态": "守住",
                   "依据": "未发生", "层级": "负需求", "创建时间": 0.0, "完成时间": None},
            "G4": {"id": "G4", "名称": "避免自身碰撞", "状态": "守住",
                   "依据": "未发生", "层级": "负需求", "创建时间": 0.0, "完成时间": None},
        }
        # 对话里改了目标：先落一条未执行需求，跑起来后由真机结果判完成/失败
        self.pending_id = ""
        if pending:
            self.pending_id = str(pending.get("id") or "T%d" % target)
            self.reqs[self.pending_id] = {
                "id": self.pending_id,
                "名称": pending.get("名称") or "吃到 %d 颗食物" % target,
                "状态": "执行中", "层级": "分需求", "核心": "C1",
                "参数": {"目标": target},
                "依据": "对话输入目标 %d，真机执行中" % target,
                "创建时间": 0.0, "完成时间": None,
            }
        self.open_id = ""
        self.seq = 0
        self.food_done = 0
        self.food_frames: list = []
        self.created: list = []
        self.dead = ""

    def food(self, food, frame: int) -> None:
        key = "(%d,%d)" % (food[0], food[1])
        if self.open_id and self.reqs[self.open_id]["目标"] == key:
            return
        if self.open_id:
            self.reqs[self.open_id]["状态"] = "失败"
            self.reqs[self.open_id]["依据"] = "食物未吃到就消失"
            self.open_id = ""
        self.seq += 1
        fid = "F%02d" % self.seq
        self.created.append(fid)
        self.reqs[fid] = {"id": fid, "名称": "吃掉食物(%d,%d)" % food,
                          "状态": "执行中", "依据": "信息中出现食物",
                          "目标": key, "创建帧": frame, "创建时间": float(frame),
                          "完成时间": None}
        self.open_id = fid

    def scored(self, score: int, frame: int) -> None:
        if score <= self.score:
            return
        if self.open_id:
            r = self.reqs[self.open_id]
            r["状态"] = "完成"
            r["依据"] = "得分 %d → %d（食物已被吃掉）" % (self.score, score)
            r["完成时间"] = float(frame)
            self.food_frames.append(frame - int(r.get("创建帧") or frame))
            self.open_id = ""
        self.score = score
        self.food_done += 1
        self.events.append({"帧": frame, "事件": "得分 +1", "依据": "当前得分 %d" % score})

    def die(self, reason: str, frame: int) -> None:
        self.dead = reason
        if reason == "wall":
            self.reqs["G3"]["状态"] = "失败"
            self.reqs["G3"]["依据"] = "撞墙（%s）" % reason
        elif reason in ("self", "body"):
            self.reqs["G4"]["状态"] = "失败"
            self.reqs["G4"]["依据"] = "咬到自己（%s）" % reason
        self.reqs["C1"]["状态"] = "失败"
        self.reqs["C1"]["依据"] = "蛇死亡：%s" % reason
        r = self.reqs.get("G1")
        if r:
            r["状态"] = "失败"
            r["依据"] = "得分停在 %d：%s" % (self.score, reason)
            r["完成时间"] = float(frame)
        # 死亡时还没吃到的那颗食物，也要收尾，否则会一直挂在「执行中」
        r = self.reqs.get(self.open_id) if self.open_id else None
        if r and r.get("状态") == "执行中":
            r["状态"] = "失败"
            r["依据"] = "蛇死亡前未吃到：%s" % reason
            r["完成时间"] = float(frame)
        if self.pending_id:
            r = self.reqs[self.pending_id]
            r["状态"] = "失败"
            r["依据"] = "蛇死亡：%s，得分 %d < 目标 %d" % (reason, self.score, self.target)
            r["完成时间"] = float(frame)
        self.events.append({"帧": frame, "事件": "失败", "依据": "死亡原因 %s" % reason})

    def finish(self, frame: int, length: int) -> None:
        for rid in ("C1", "G1"):
            r = self.reqs[rid]
            r["状态"] = "完成"
            r["依据"] = "得分 %d ≥ 目标 %d" % (self.score, self.target)
            r["完成时间"] = float(frame)
        if self.pending_id:
            r = self.reqs[self.pending_id]
            r["状态"] = "完成"
            r["依据"] = "真实得分 %d ≥ 目标 %d" % (self.score, self.target)
            r["完成时间"] = float(frame)
        self.events.append({"帧": frame, "事件": "通关", "依据": "得分 %d" % self.score})

    def dump(self, status: str, length: int = 0) -> dict:
        order = ["C1"] + ([self.pending_id] if self.pending_id else []) + \
                ["G1", "G3", "G4"]
        reqs = [self.reqs[k] for k in order] + \
               [self.reqs[k] for k in self.created]
        summary = {
            "帧数": self.frame, "最终得分": self.score, "蛇身长度": length,
            "结果": status, "结束原因": self.dead,
            "食物实例": {"生成": len(self.created), "完成": self.food_done,
                         "进行中": len(self.created) - self.food_done
                         - sum(1 for k in self.created if self.reqs[k]["状态"] == "失败"),
                         "平均用时帧": round(sum(self.food_frames) / len(self.food_frames), 2)
                         if self.food_frames else 0},
            "得分增长": {"加分次数": self.food_done},
            "一致性": {"完成数==最终得分": self.food_done == self.score,
                       "id无重复": len({r["id"] for r in reqs}) == len(reqs)},
            "静态需求": [{"id": k, "名称": self.reqs[k]["名称"],
                          "状态": self.reqs[k]["状态"],
                          "依据": self.reqs[k]["依据"]} for k in ("C1", "G1", "G3", "G4")],
        }
        return {"meta": {"pid": "贪吃蛇4", "目标": self.target,
                         "来源": "8795 真机", "更新": time.strftime("%Y-%m-%d %H:%M:%S")},
                "requirements": reqs, "events": self.events[-80:],
                "timeline": self.events[-80:], "summary": summary}


def _keep_internal(obj: dict) -> dict:
    """整局重写账本时，保留内部项目（模块扩展/需求调优/赚钱）生成的需求行。"""
    try:
        old = json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:                                          # noqa: BLE001
        return obj
    keep = [r for r in old.get("requirements") or [] if r.get("内部项目")]
    if not keep:
        return obj
    rows = obj.setdefault("requirements", [])
    have = {r.get("id") for r in rows}
    rows.extend(r for r in keep if r.get("id") not in have)
    return obj


def save(obj: dict) -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(_keep_internal(obj), ensure_ascii=False, indent=2),
                   encoding="utf-8")
    for i in range(6):
        try:
            os.replace(tmp, OUT)
            return
        except PermissionError:                                # 账本被读/写占用，重试
            time.sleep(0.2 * (i + 1))
    os.replace(tmp, OUT)


def run(url: str, target: int, interval: float, pending: dict | None = None) -> dict:
    st = _post(url, {"op": "reset"}).get("state") or {}
    led = Ledger(target, pending)
    print("开局：蛇头 %s｜食物 %s｜目标 %d" % (st.get("head"), st.get("food"), target))
    while True:
        # 先判定收尾，再登记新食物：避免通关/死亡那一拍多出一条永远“执行中”的食物需求
        if not st.get("alive", True) or st.get("over"):
            led.die(str(st.get("dead_reason") or "unknown"), led.frame)
            break
        if st.get("score", 0) >= target:
            led.finish(led.frame, int(st.get("len") or 0))
            break
        food = _cell(st["food"])
        led.food(food, led.frame)
        d = choose(st)
        got = _post(url, {"op": "turn", "dir": OP[d]})
        st = got.get("state") or {}
        led.frame += 1
        led.scored(int(st.get("score") or 0), led.frame)
        if led.frame % 3 == 0:
            save(led.dump("运行中", int(st.get("len") or 0)))
            print("帧 %d｜得分 %d｜蛇长 %s｜食物 %s｜方向 %s"
                  % (led.frame, led.score, st.get("len"), st.get("food"), d), flush=True)
        time.sleep(interval)
    status = "通关" if led.score >= target else "失败"
    out = led.dump(status, int(st.get("len") or 0))
    save(out)
    return out


def main(argv) -> int:
    global OUT
    ap = argparse.ArgumentParser(description="贪吃蛇实机需求执行")
    ap.add_argument("--url", default="http://127.0.0.1:8795")
    ap.add_argument("--target", type=int, default=10)
    ap.add_argument("--interval", type=float, default=0.35)
    ap.add_argument("--out", default=str(OUT), help="需求账本输出路径")
    ap.add_argument("--pending-id", default="", help="对话改动生成的需求编号")
    ap.add_argument("--pending-name", default="", help="对话改动生成的需求名称")
    a = ap.parse_args(argv)
    OUT = Path(a.out)
    pending = ({"id": a.pending_id, "名称": a.pending_name}
               if a.pending_id else None)
    try:
        out = run(a.url, a.target, a.interval, pending)
    except Exception as e:                                     # noqa: BLE001
        msg = "%s: %s" % (type(e).__name__, e)
        print("执行失败：%s" % msg, flush=True)
        # 驱动挂了也要把账本收尾，避免条形图一直停在「运行中」
        try:
            if OUT.exists():
                obj = json.loads(OUT.read_text(encoding="utf-8"))
                sm = obj.setdefault("summary", {})
                sm["结果"] = "中断"
                sm["结束原因"] = msg
                for r in obj.get("requirements") or []:
                    if r.get("状态") in ("执行中", "未执行"):
                        r["状态"] = "失败"
                        r["依据"] = "驱动中断：%s" % msg
                OUT.write_text(json.dumps(obj, ensure_ascii=False, indent=2),
                               encoding="utf-8")
        except Exception:                                      # noqa: BLE001
            pass
        return 1
    s = out["summary"]
    print("结束：%s｜得分 %d｜帧 %d｜食物实例 生成 %d/完成 %d"
          % (s["结果"], s["最终得分"], s["帧数"],
             s["食物实例"]["生成"], s["食物实例"]["完成"]))
    for r in out["requirements"][:4]:
        print("  %s %s %s｜%s" % (r["id"], r["名称"], r["状态"], r.get("依据") or ""))
    return 0 if s["结果"] == "通关" else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
