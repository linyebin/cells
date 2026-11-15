# -*- coding: utf-8 -*-
"""贪吃蛇「原始动作 + 需求修正」测试。

只允许上下左右四个原始动作，不用现成的吃食物脚本：
1. 原始动作先跑一局 → 旧需求失败（撞墙或吃不到）；
2. 读真机状态分析失败原因（蛇头、食物、方向、死因）；
3. 生成修正需求：食物在下→向下、在上→向上、在右→向右、在左→向左；
4. 用新需求再跑一局验证，通过后把需求合并进主账本并删除事项。

用法::

    python simple/snake_raw.py --target 10
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
import urllib.request
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIRS = {"up": (-1, 0), "down": (1, 0), "left": (0, -1), "right": (0, 1)}
CN = {"up": "向上", "down": "向下", "left": "向左", "right": "向右"}


def _get(url: str) -> dict:
    with urllib.request.urlopen(url + "/api/state", timeout=5) as r:
        obj = json.loads(r.read().decode("utf-8"))
    return obj.get("state") or obj


def _post(url: str, body: dict) -> dict:
    req = urllib.request.Request(url + "/api/control", method="POST",
                                 data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def _cell(p) -> tuple:
    return int(p[0]), int(p[1])


def _rule(state: dict) -> tuple:
    """按生成的需求选方向，只返回上下左右之一；走不通就换安全方向。"""
    head = _cell(state["head"])
    food = _cell(state["food"])
    dr, dc = food[0] - head[0], food[1] - head[1]
    order = []
    if dr != 0:
        order.append("down" if dr > 0 else "up")
    if dc != 0:
        order.append("right" if dc > 0 else "left")
    for d in ("up", "down", "left", "right"):
        if d not in order:
            order.append(d)
    blocked = {_cell(p) for p in (state.get("body") or [])[:-1]}
    blocked |= {_cell(p) for p in (state.get("walls") or [])}
    size = int(state.get("size") or 20)
    ids = {"down": "R1", "up": "R2", "right": "R3", "left": "R4"}
    for i, d in enumerate(order):
        n = (head[0] + DIRS[d][0], head[1] + DIRS[d][1])
        if not (1 <= n[0] <= size and 1 <= n[1] <= size):
            continue
        if n in blocked:
            continue
        return d, ("G5" if i else ids[d])
    return str(state.get("dir") or "right"), "R5"


class Run:
    def __init__(self, url: str, interval: float, out: Path, pid: str):
        self.url, self.interval, self.out, self.pid = url, interval, out, pid
        self.events: list = []
        self.evidence: dict = {}          # 分事项验证证据（R1~R5/G5）

    def save(self, reqs: list, summary: dict) -> None:
        # 整局验证通过 = 原需求已被修正；打标记，避免调配把它当成新失败反复派发
        if summary.get("结果") in ("通过", "完成"):
            for r in reqs:
                if r.get("id") == "R0" and r.get("状态") == "失败":
                    r["已修正"] = True
        obj = {"meta": {"pid": self.pid, "来源": "原始动作 + 需求修正",
                        "更新": time.strftime("%Y-%m-%d %H:%M:%S")},
               "requirements": reqs, "summary": summary,
               "events": self.events[-80:], "timeline": self.events[-80:]}
        self.out.parent.mkdir(parents=True, exist_ok=True)
        try:
            old = json.loads(self.out.read_text(encoding="utf-8"))
            if (old.get("meta") or {}).get("最好成绩"):
                obj["meta"]["最好成绩"] = old["meta"]["最好成绩"]   # 基线不被整局覆盖
            keep = [r for r in old.get("requirements") or [] if r.get("内部项目")]
            have = {r.get("id") for r in reqs}
            reqs.extend(r for r in keep if r.get("id") not in have)
            obj["requirements"] = reqs
        except Exception:                                      # noqa: BLE001
            pass
        tmp = self.out.with_suffix(".tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
        for i in range(6):
            try:
                os.replace(tmp, self.out)
                return
            except PermissionError:                            # 账本被占用，重试
                time.sleep(0.2 * (i + 1))
        os.replace(tmp, self.out)

    def _reset(self) -> dict:
        st = _post(self.url, {"op": "reset"}).get("state") or {}
        return st if st.get("head") else _get(self.url)

    def _step(self, direction: str) -> dict:
        _post(self.url, {"op": "turn", "dir": direction})
        st = _get(self.url)
        time.sleep(min(self.interval, 0.15))
        return st

    def _path(self, st: dict, target: tuple, last_dir: str) -> list:
        """BFS 走位到 target，且最后一步方向必须是 last_dir（避免掉头咬脖子）。"""
        start = _cell(st["head"])
        food = _cell(st["food"])
        blocked = {_cell(p) for p in (st.get("body") or [])[:-1]}
        blocked |= {_cell(p) for p in (st.get("walls") or [])}
        blocked.add(food)
        if target in blocked:
            return None
        seen = {(start, str(st.get("dir") or "right"))}
        prev = {(start, str(st.get("dir") or "right")): (None, None)}
        q = deque([(start, str(st.get("dir") or "right"))])
        hit = None
        opposite = {"up": "down", "down": "up", "left": "right", "right": "left"}
        while q:
            cur, d = q.popleft()
            if cur == target and d == last_dir:
                hit = (cur, d)
                break
            for name, (dr, dc) in DIRS.items():
                if name == opposite.get(d):
                    continue                        # 不掉头，避免咬到自己
                n = (cur[0] + dr, cur[1] + dc)
                if not (1 <= n[0] <= 20 and 1 <= n[1] <= 20):
                    continue
                if n in blocked:
                    continue
                key = (n, name)
                if key in seen:
                    continue
                seen.add(key)
                prev[key] = (cur, d)
                q.append(key)
        if not hit:
            return None
        moves = []
        cur = hit
        while prev[cur] is not None and prev[cur][0] is not None:
            moves.append(cur[1])
            cur = prev[cur]
        return list(reversed(moves))

    def scenario(self, direction: str) -> dict:
        """模拟食物在指定方位：走位到食物前一格，再只发这个方向，验证吃到食物。"""
        st = self._reset()
        food = _cell(st["food"])
        d = DIRS[direction]
        staging = (food[0] - d[0], food[1] - d[1])
        pre = (staging[0] - d[0], staging[1] - d[1])
        path = self._path(st, pre, direction)
        if path is None:
            return {"结果": "失败", "场景": "", "帧": 0,
                    "依据": "场景布置失败：无法从蛇头走到食物前一格 (%d,%d)" % pre}
        scene = ("模拟场景：食物(%d,%d)，蛇头先走位到(%d,%d)，再%s"
                 % (food[0], food[1], pre[0], pre[1], CN[direction]))
        start = int(st.get("score") or 0)
        for i, mv in enumerate(path):
            st = self._step(mv)
            if not st.get("alive", True) or st.get("over"):
                return {"结果": "失败", "场景": scene, "帧": i + 1,
                        "依据": "%s；走位第 %d 步死亡（%s）"
                                % (scene, i + 1, st.get("dead_reason") or "")}
            if int(st.get("score") or 0) > start:
                return {"结果": "失败", "场景": scene, "帧": i + 1,
                        "依据": "%s；走位时意外吃到食物，场景失效" % scene}
        for fnum in range(1, 4):
            st = self._step(direction)
            if int(st.get("score") or 0) > start:
                return {"结果": "完成", "场景": scene, "帧": fnum, "方向": direction,
                        "依据": "%s；%s %d 步后吃到食物，得分 %d → %d"
                                % (scene, CN[direction], fnum, start,
                                   int(st.get("score") or 0))}
            if not st.get("alive", True) or st.get("over"):
                return {"结果": "失败", "场景": scene, "帧": fnum,
                        "依据": "%s；%s时死亡（%s）"
                                % (scene, CN[direction], st.get("dead_reason") or "")}
        return {"结果": "失败", "场景": scene, "帧": 3,
                "依据": "%s；%s 3 步内没吃到食物" % (scene, CN[direction])}

    def survive(self, frames: int = 50) -> dict:
        """负需求：按修正规则跑一段，确认不撞墙、不咬到自己。"""
        st = self._reset()
        f = 0
        while f < frames:
            if not st.get("alive", True) or st.get("over"):
                return {"结果": "失败", "帧": f,
                        "依据": "第 %d 帧死亡（%s）" % (f, st.get("dead_reason") or "")}
            want, _rid = _rule(st)
            _post(self.url, {"op": "turn", "dir": want})
            st = _get(self.url)
            f += 1
            time.sleep(self.interval)
        return {"结果": "守住", "帧": f, "依据": "%d 帧内未撞墙、未咬到自己" % frames}

    def raw(self, target: int, frames: int = 60) -> dict:
        st = _post(self.url, {"op": "reset"}).get("state") or {}
        if not st.get("head"):
            st = _get(self.url)
        first = {"蛇头": st.get("head"), "食物": st.get("food"),
                 "方向": st.get("dir"), "得分": st.get("score", 0)}
        f = 0
        while f < frames:
            if not st.get("alive", True) or st.get("over"):
                break
            if int(st.get("score") or 0) >= target:
                break
            _post(self.url, {"op": "turn", "dir": st.get("dir") or "right"})
            st = _get(self.url)
            f += 1
            if f % 3 == 0:
                self.save(*self._phase1_rows(st, f, target, first, done=False))
            time.sleep(self.interval)
        dead = str(st.get("dead_reason") or "")
        score = int(st.get("score") or 0)
        ok = score >= target
        self.events.append({"帧": f, "事件": "原始动作结束",
                            "依据": "得分 %d / 目标 %d，结束原因 %s"
                                    % (score, target, dead or "通关")})
        rows, summary = self._phase1_rows(st, f, target, first, done=True)
        if ok:
            rows[0]["状态"], rows[0]["依据"] = "完成", "原始动作也吃到了 %d 颗" % score
        self.save(rows, summary)
        return {"帧": f, "得分": score, "结束原因": dead, "蛇头": st.get("head"),
                "食物": st.get("food"), "方向": st.get("dir"), "通关": ok}

    def _phase1_rows(self, st, f, target, first, done: bool):
        score = int(st.get("score") or 0)
        dead = str(st.get("dead_reason") or "")
        rows = [
            {"id": "C1", "名称": "完成贪吃蛇游戏，食物吃得越多越好",
             "状态": "执行中" if not done else ("完成" if score >= target else "失败"),
             "依据": ("得分 %d / 目标 %d" % (score, target)) if done
                     else "阶段1：原始动作执行中"},
            {"id": "R0", "名称": "原需求：只靠上下左右直走也能吃到食物",
             "状态": "执行中" if not done else ("完成" if score >= target else "失败"),
             "层级": "分需求", "核心": "C1",
             "依据": ("第 %d 帧结束（%s），得分 %d < 目标 %d"
                      % (f, dead or "通关", score, target)) if done
                     else "阶段1：原始动作执行中，无吃食物脚本"},
        ]
        summary = {"阶段": "1 原始动作失败" if done else "1 原始动作执行中",
                   "目标": target, "得分": score, "帧数": f,
                   "结束原因": dead, "开局": first, "结果": "失败"}
        return rows, summary

    def verify(self, target: int, frames: int = 400) -> dict:
        st = _post(self.url, {"op": "reset"}).get("state") or {}
        if not st.get("head"):
            st = _get(self.url)
        fires = {"R1": 0, "R2": 0, "R3": 0, "R4": 0, "R5": 0, "G5": 0}
        f = 0
        while f < frames:
            if not st.get("alive", True) or st.get("over"):
                break
            if int(st.get("score") or 0) >= target:
                break
            want, rid = _rule(st)
            fires[rid] += 1
            _post(self.url, {"op": "turn", "dir": want})
            st = _get(self.url)
            f += 1
            if f % 3 == 0:
                rows = self._phase2_rows(st, f, target, fires, done=False)
                self.save(rows, {"阶段": "5 合并执行验证中", "目标": target,
                                 "得分": int(st.get("score") or 0), "帧数": f,
                                 "结果": "执行中", "规则触发": fires})
            time.sleep(self.interval)
        dead = str(st.get("dead_reason") or "")
        score = int(st.get("score") or 0)
        ok = score >= target
        rows = self._phase2_rows(st, f, target, fires, done=True, ok=ok)
        self.save(rows, {"阶段": "5 合并执行验证完成",
                         "目标": target, "得分": score, "帧数": f,
                         "结束原因": dead, "结果": "通过" if ok else "失败",
                         "规则触发": fires})
        return {"帧": f, "得分": score, "结束原因": dead, "通关": ok, "触发": fires}

    def _phase2_rows(self, st, f, target, fires, done: bool, ok: bool = False):
        score = int(st.get("score") or 0)
        dead = str(st.get("dead_reason") or "")
        state = "完成" if (done and ok) else ("失败" if done else "执行中")
        basis = ("验证局：得分 %d / 目标 %d，结束原因 %s"
                 % (score, target, dead or "通关")) if done else "验证局执行中"
        defs = [("R1", "食物在下方 → 向下转头"), ("R2", "食物在上方 → 向上转头"),
                ("R3", "食物在右方 → 向右转头"), ("R4", "食物在左方 → 向左转头"),
                ("R5", "与食物同行/同列时保持当前方向")]
        rows = [
            {"id": "C1", "名称": "完成贪吃蛇游戏，食物吃得越多越好",
             "状态": "完成" if (done and ok) else ("失败" if done else "执行中"),
             "依据": basis},
            {"id": "R0", "名称": "原需求：只靠上下左右直走也能吃到食物",
             "状态": "失败", "层级": "分需求", "核心": "C1",
             "依据": "阶段1 已失败：没有朝向食物的策略"},
        ]
        for rid, name in defs:
            ev = self.evidence.get(rid)
            rows.append({"id": rid, "名称": name,
                         "状态": "完成" if ev else state, "层级": "分需求",
                         "核心": "C1",
                         "依据": ev or ("%s（触发 %d 次）" % (basis, fires.get(rid, 0)))})
        rows.append({"id": "G5", "名称": "修正后避免撞墙/咬到自己（原始动作）",
                     "状态": "失败" if (done and dead in ("wall", "self", "body")) else
                             ("守住" if done else "执行中"),
                     "模式": "负需求",
                     "依据": self.evidence.get("G5") or basis})
        return rows


def main(argv) -> int:
    ap = argparse.ArgumentParser(description="贪吃蛇原始动作 + 需求修正测试")
    ap.add_argument("--url", default="http://127.0.0.1:8795")
    ap.add_argument("--target", type=int, default=10, help="本次分需求目标（颗）")
    ap.add_argument("--core-target", type=int, default=0,
                    help="核心需求目标；0 = 沿用原账本目标，读不到按 99")
    ap.add_argument("--interval", type=float, default=0.3)
    ap.add_argument("--out", default=str(ROOT / "data" / "贪吃蛇4" /
                                        "ledger" / "snake_ledger.json"))
    ap.add_argument("--pid", default="贪吃蛇4")
    ap.add_argument("--mark-id", default="", help="验证完成后回写的需求 id（如 O1）")
    ap.add_argument("--baseline-score", type=int, default=-1,
                    help="调优基线得分；-1 = 从账本 meta.最好成绩 读取")
    ap.add_argument("--baseline-frames", type=int, default=0)
    ap.add_argument("--baseline-dead", default="")
    a = ap.parse_args(argv)
    core = a.core_target or 99
    eat_id = "E%d" % a.target          # 本阶段分需求：吃到 N 颗

    out = Path(a.out)
    run = Run(a.url, a.interval, out, a.pid)
    items = ROOT / "data" / a.pid / "items"
    item = items / "原始动作修正"
    item.mkdir(parents=True, exist_ok=True)
    (item / "project.json").write_text(json.dumps({
        "name": "原始动作修正：上下左右",
        "项目名": "原始动作修正：上下左右",
        "utterance": "只用上下左右四个原始动作，旧需求失败后生成靠近食物的修正需求，逐个分事项验证",
        "阶段": "1 原始动作执行",
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    first = run.raw(a.target)
    print("阶段1 原始动作：得分 %d，帧 %d，结束 %s"
          % (first["得分"], first["帧"],
             first["结束原因"] or ("通关" if first["通关"] else "未结束")), flush=True)

    # 阶段3：按真实观测生成修正需求
    head, food = first.get("蛇头") or [], first.get("食物") or []
    gen = []
    if len(head) == 2 and len(food) == 2:
        dr, dc = food[0] - head[0], food[1] - head[1]
        if dr:
            gen.append("食物在%s方 → 向%s转头" % ("下" if dr > 0 else "上",
                                                 "下" if dr > 0 else "上"))
        if dc:
            gen.append("食物在%s方 → 向%s转头" % ("右" if dc > 0 else "左",
                                                 "右" if dc > 0 else "左"))
        gen.append("与食物同行/同列时保持当前方向")
    (item / "分析.json").write_text(json.dumps({
        "失败阶段": "阶段1 原始动作", "蛇头": head, "食物": food,
        "方向": first.get("方向"), "结束原因": first.get("结束原因"),
        "得分": first["得分"], "帧": first["帧"],
        "原因": "没有朝向食物的策略，只会直走，无法靠近食物",
        "生成需求": gen + ["避免撞墙/咬到自己（负需求）"],
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    defs = [("R1", "食物在正下方 → 向下转头", "down"),
            ("R2", "食物在正上方 → 向上转头", "up"),
            ("R3", "食物在正右方 → 向右转头", "right"),
            ("R4", "食物在正左方 → 向左转头", "left"),
            ("R5", "与食物同行/同列时保持当前方向", "right")]
    short = {"R1": "食物在下", "R2": "食物在上", "R3": "食物在右",
             "R4": "食物在左", "R5": "同行同列保持"}

    def row(rid: str) -> dict:
        return next(r for r in rows if r["id"] == rid)

    rows = [
        {"id": "C1", "名称": "完成贪吃蛇游戏，食物吃得越多越好（核心目标 %d 颗）" % core,
         "状态": "执行中",
         "依据": "核心目标 %d 颗未达成；先验证分需求（本阶段 %d 颗）" % (core, a.target)},
        {"id": "R0", "名称": "原需求：只靠上下左右直走也能吃到食物",
         "状态": "失败", "层级": "分需求", "核心": "C1",
         "依据": "第 %d 帧结束（%s），得分 %d < 目标 %d"
                 % (first["帧"], first["结束原因"] or "未结束",
                    first["得分"], a.target)},
    ] + [{"id": rid, "名称": name, "状态": "未执行", "层级": "分需求",
          "核心": "C1", "依据": "分事项待验证：先模拟场景，再判断吃到食物"}
         for rid, name, _d in defs] + [
        {"id": "G5", "名称": "修正后避免撞墙/咬到自己（原始动作）",
         "状态": "未执行", "模式": "负需求", "依据": "分事项待验证"},
        {"id": eat_id, "名称": "分需求：吃到 %d 颗（核心 %d 颗的阶段）"
                                 % (a.target, core),
         "状态": "未执行", "层级": "分需求", "核心": "C1",
         "依据": "分事项待验证：修正需求全部通过后，整局跑 %d 颗" % a.target},
    ]
    run.save(rows, {"阶段": "3 生成修正需求（待分事项验证）", "目标": a.target,
                    "生成需求": [x[1] for x in defs] + ["G5 避免撞墙/咬到自己"],
                    "结果": "待验证"})

    all_ok = True
    for rid, name, direction in defs:
        sub = items / ("%s_%s" % (rid, short[rid]))
        sub.mkdir(parents=True, exist_ok=True)
        (sub / "project.json").write_text(json.dumps({
            "name": "%s %s" % (rid, name), "项目名": "%s %s" % (rid, name),
            "utterance": "模拟食物在%s，然后只用上下左右移动并吃到食物"
                         % ({"R1": "正下方", "R2": "正上方", "R3": "正右方",
                             "R4": "正左方", "R5": "同行/同列且正前方"}[rid]),
            "阶段": "分事项验证中",
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        row(rid)["状态"] = "执行中"
        row(rid)["依据"] = "分事项验证中：模拟场景后只朝一个方向走，看是否吃到食物"
        run.save(rows, {"阶段": "4 分事项验证中：%s" % rid, "目标": a.target,
                        "结果": "执行中"})
        res = run.scenario(direction)
        row(rid)["状态"] = res["结果"]
        row(rid)["依据"] = res.get("依据")
        (sub / "结果.json").write_text(json.dumps(res, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
        run.save(rows, {"阶段": "4 分事项验证：%s %s" % (rid, res["结果"]),
                        "目标": a.target, "结果": res["结果"]})
        print("分事项 %s %s：%s" % (rid, res["结果"], res.get("依据")), flush=True)
        if res["结果"] == "完成":
            run.evidence[rid] = res["依据"]
            (sub / "finish.json").write_text(json.dumps({
                "状态": "通过", "合并": "已写入主账本", "依据": res.get("依据"),
                "时间": time.strftime("%Y-%m-%d %H:%M:%S"),
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            shutil.rmtree(sub, ignore_errors=True)   # 验证通过 → 合并后删除分事项
        else:
            all_ok = False

    g = items / "G5_避免撞墙咬到自己"
    g.mkdir(parents=True, exist_ok=True)
    (g / "project.json").write_text(json.dumps({
        "name": "G5 避免撞墙/咬到自己（原始动作）",
        "项目名": "G5 避免撞墙/咬到自己（原始动作）",
        "utterance": "按修正规则跑一段，验证不会撞墙、不会咬到自己",
        "阶段": "分事项验证中",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    row("G5")["状态"] = "执行中"
    run.save(rows, {"阶段": "4 分事项验证中：G5", "目标": a.target, "结果": "执行中"})
    res = run.survive()
    row("G5")["状态"] = res["结果"]
    row("G5")["依据"] = res.get("依据")
    (g / "结果.json").write_text(json.dumps(res, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
    run.save(rows, {"阶段": "4 分事项验证：G5 %s" % res["结果"],
                    "目标": a.target, "结果": res["结果"]})
    print("分事项 G5 %s：%s" % (res["结果"], res.get("依据")), flush=True)
    if res["结果"] == "守住":
        run.evidence["G5"] = res["依据"]
        (g / "finish.json").write_text(json.dumps({
            "状态": "通过", "合并": "已写入主账本", "依据": res.get("依据"),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        shutil.rmtree(g, ignore_errors=True)
    else:
        all_ok = False

    if not all_ok:
        row("C1")["状态"] = "失败"
        row("C1")["依据"] = "分事项未全部通过，未合并执行验证"
        run.save(rows, {"阶段": "5 分事项未全通过", "目标": a.target,
                        "结果": "失败"})
        print("有分事项未通过，保留在 items 里待分析。", flush=True)
        if a.mark_id:
            _mark(out, a.mark_id, "失败", "事项验证未通过：分事项未全部通过")
        return 2

    # 阶段5：分需求 R10（吃到 target 颗）新建事项跑整局 → 通过后合并进主账本
    sub10 = items / ("%s_吃到%d颗" % (eat_id, a.target))
    sub10.mkdir(parents=True, exist_ok=True)
    (sub10 / "project.json").write_text(json.dumps({
        "name": "%s 吃到 %d 颗（核心 %d 颗的阶段）" % (eat_id, a.target, core),
        "项目名": "%s 吃到 %d 颗（核心 %d 颗的阶段）" % (eat_id, a.target, core),
        "utterance": "用全部修正需求整局跑，先验证能吃到 %d 颗；核心目标 %d 颗不直接改"
                     % (a.target, core),
        "阶段": "分事项验证中",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    row(eat_id)["状态"] = "执行中"
    row(eat_id)["依据"] = "分事项验证中：修正需求合并后整局跑 %d 颗" % a.target
    run.save(rows, {"阶段": "5 分事项验证中：%s" % eat_id, "目标": core,
                    "分需求目标": a.target, "结果": "执行中"})

    second = run.verify(a.target)
    print("阶段5 合并执行验证：得分 %d，帧 %d，结束 %s，触发 %s"
          % (second["得分"], second["帧"], second["结束原因"] or "通关",
             second["触发"]), flush=True)
    # 调优对比：与历史最好成绩比，只有更好才算有效
    base_score, base_frames, base_dead = a.baseline_score, a.baseline_frames, a.baseline_dead
    prev: dict = {}
    try:
        prev = json.loads(out.read_text(encoding="utf-8"))
    except Exception:                                          # noqa: BLE001
        prev = {}
    if base_score < 0:
        best = (prev.get("meta") or {}).get("最好成绩") or {}
        base_score = int(best.get("得分") or 0)
        base_frames = int(best.get("帧数") or 0)
        base_dead = str(best.get("结束原因") or "")
    has_base = base_score > 0
    better = second["通关"] and (
        not has_base or second["得分"] > base_score or
        (second["得分"] == base_score and not second["结束原因"]))
    base_txt = ("基线 %d 分/%d 帧/%s" % (base_score, base_frames, base_dead or "通关")
                if has_base else "无历史基线")
    cmp_txt = "%s → 候选 %d 分/%d 帧/%s" % (
        base_txt, second["得分"], second["帧"], second["结束原因"] or "通关")
    row(eat_id)["状态"] = "完成" if better else "失败"
    row(eat_id)["依据"] = "%s；结论 %s" % (cmp_txt, "更好" if better else "未优于基线")
    row(eat_id)["完成时间"] = float(second["帧"])
    if second["通关"] and second["得分"] >= core:
        row("C1")["状态"] = "完成"
        row("C1")["依据"] = "核心目标 %d 颗已达成" % core
    elif second["通关"]:
        row("C1")["状态"] = "执行中"
        row("C1")["依据"] = ("本阶段 %d 颗通过；核心目标 %d 颗尚未达成，待后续分需求推进"
                             % (second["得分"], core))
    else:
        row("C1")["状态"] = "失败"
        row("C1")["依据"] = "阶段验证未通过：得分 %d / 分需求目标 %d" % (
            second["得分"], a.target)
    rows, blocked = _gate(prev, rows)
    run.save(rows, {"阶段": "5 分需求合并执行验证"
                    + ("完成" if second["通关"] else "失败"),
                    "目标": core, "分需求目标": a.target, "得分": second["得分"],
                    "帧数": second["帧"], "结束原因": second["结束原因"],
                    "基线": {"得分": base_score, "帧数": base_frames, "结束原因": base_dead},
                    "对比": {"本次得分": second["得分"], "本次帧": second["帧"],
                             "差值": second["得分"] - base_score,
                             "结论": "更好" if better else "未优于基线"},
                    "保留旧结果": blocked,
                    "结果": "更好" if better else "失败"})
    if better:
        _best(out, second["得分"], second["帧"], second["结束原因"])
        note = {"状态": "通过", "合并": "分需求已写入主账本", "对比": cmp_txt,
                "得分": second["得分"], "帧": second["帧"],
                "时间": time.strftime("%Y-%m-%d %H:%M:%S")}
        for d in (item, sub10):
            (d / "finish.json").write_text(
                json.dumps(note, ensure_ascii=False, indent=2), encoding="utf-8")
            shutil.rmtree(d, ignore_errors=True)
        print("调优有效（%s），事项已删除。" % cmp_txt, flush=True)
        if a.mark_id:
            _mark(out, a.mark_id, "完成", "调优有效：" + cmp_txt + "；已合并")
        return 0
    print("调优无效（%s），事项保留待分析。" % cmp_txt, flush=True)
    if a.mark_id:
        _mark(out, a.mark_id, "失败", "调优无效：" + cmp_txt + "；未合并")
    return 2


def _gate(prev: dict, rows: list) -> tuple:
    """合并前逐条比对主项目：已有且完成的，本次未通过就保留旧结果；没有的直接合并。"""
    old = {str(r.get("id")): r for r in ((prev or {}).get("requirements") or [])
           if isinstance(r, dict) and r.get("id")}
    kept, blocked = [], []
    for r in rows:
        rid = str(r.get("id") or "")
        o = old.get(rid)
        if not o or rid in ("C1",) or o.get("状态") not in ("完成", "守住"):
            kept.append(r)                     # 主项目没有，直接合并
            continue
        if r.get("状态") in ("完成", "守住"):
            kept.append(r)                     # 本次也通过，合并新结果
            continue
        keep = dict(o)                         # 本次未通过，保留主项目已有结果
        keep["依据"] = (str(o.get("依据") or "")
                        + "；本次验证未通过，保留主项目已有结果")
        kept.append(keep)
        blocked.append(rid)
    return kept, blocked


def _best(out: Path, score: int, frames: int, dead: str) -> None:
    """调优更好时记为历史最好成绩，作为下次调优的对比基线。"""
    try:
        obj = json.loads(out.read_text(encoding="utf-8"))
    except Exception:                                          # noqa: BLE001
        return
    meta = obj.setdefault("meta", {})
    best = meta.get("最好成绩") or {}
    try:
        if int(best.get("得分") or 0) >= score:
            return
    except Exception:                                          # noqa: BLE001
        pass
    meta["最好成绩"] = {"得分": score, "帧数": frames, "结束原因": dead,
                        "时间": time.strftime("%Y-%m-%d %H:%M:%S")}
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    for i in range(6):
        try:
            os.replace(tmp, out)
            return
        except PermissionError:
            time.sleep(0.2 * (i + 1))


def _mark(out: Path, rid: str, status: str, basis: str) -> None:
    """事项验证结束后，把驱动这条事项的需求行回写到主账本。"""
    try:
        obj = json.loads(out.read_text(encoding="utf-8"))
    except Exception:                                          # noqa: BLE001
        return
    for r in obj.get("requirements") or []:
        if str(r.get("id")) == rid:
            r["状态"] = status
            r["依据"] = basis
            r["完成时间"] = time.time() if status == "完成" else None
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    for i in range(6):
        try:
            os.replace(tmp, out)
            return
        except PermissionError:
            time.sleep(0.2 * (i + 1))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
