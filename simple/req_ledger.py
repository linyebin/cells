# -*- coding: utf-8 -*-
"""simple/req_ledger.py —— 每秒一拍的「动态需求账本」（植物大战僵尸实机）。

信息每来一拍（真机约每秒 2 拍，账本按秒归档），就做四件事：

1. 读当前场面：阳光、向日葵、攻击植物、存活僵尸（行/列/像素坐标）。
2. 静态需求按场面数值推进：
       C0 赢得游戏        —— 核心需求，整局持续，WIN 完成 / LOSE 失败
       S1 积累阳光        —— 阳光首次 ≥ 目标
       S2 种植向日葵      —— 场上向日葵数 ≥ 配额
       S3 提前部署防御    —— 5 行各行至少 1 株攻击植物
3. 僵尸按「个体」生成实例需求：新出现一只 → 生成一条「消灭僵尸#k」未执行需求；
   该只僵尸从场面消失 → 该需求完成；破防 / 整局失败 → 失败。
4. 记录本拍的控制需求（真机策略选中的需求）与动作，形成 需求→动作→结果 的链路。

用法::

    # 回放一局真机日志（离线，按拍推进）
    python simple/req_ledger.py --run E:/code/cell_create/runs_real/demand_run_1107_210118.json

    # 跟随正在跑的真机（每 1 秒读一次 live_status.json，直到整局结束）
    python simple/req_ledger.py --live --interval 1.0
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from cellkit import llm                                        # noqa: E402
from simple.req_instances import Pool, Template                # noqa: E402

# ---------------------------------------------------------------- 口径
SUN_TARGET = 100            # 积累阳光：阳光总量首次达到多少算够（够再种一株向日葵）
SUNFLOWER_QUOTA = 3         # 种植向日葵：开局经济要几株（5 行里先铺 3 行）
SHOOTER_LANES = 5           # 提前部署防御：几行要有攻击植物
ZOMBIE_GONE_SEC = 1.0       # 僵尸连续多久没被观测到 → 认定已被消灭
ZOMBIE_SAME_ROW_DX = 110    # 同一只僵尸相邻两拍的横向像素漂移上限

_SHOOTER_KINDS = ("oPeashooter", "oRepeater", "oSnowPea", "oThreepeater",
                  "oLilyPad", "oFumeShroom")
_SUN_KINDS = ("oSunFlower", "oTwinSunflower")


def _dir(pid: str) -> Path:
    return _ROOT / "data" / pid


def _same_zombie(obs: Dict[str, Any], inst: Dict[str, Any]) -> bool:
    """同一只僵尸：同一行，且只允许向左推进或小幅抖动。"""
    prev = inst.get("观测") or {}
    if int(obs.get("row") or 0) != int(prev.get("row") or 0):
        return False
    try:
        dx = float(obs.get("cx") or 0) - float(prev.get("cx") or 0)
    except (TypeError, ValueError):
        return False
    return -ZOMBIE_SAME_ROW_DX <= dx <= 30


def _plants_by_row(view: Dict[str, Any]) -> Dict[int, int]:
    return {int(k): int(v) for k, v in (view.get("shooters_by_row") or {}).items()}


# ---------------------------------------------------------------- 账本
class Ledger:
    """动态需求账本：一拍调用一次 ``tick``。"""

    def __init__(self, pid: str = "植物大战僵尸",
                 sun_target: int = SUN_TARGET,
                 sunflower_quota: int = SUNFLOWER_QUOTA,
                 shooter_lanes: int = SHOOTER_LANES):
        self.pid = pid
        self.sun_target = int(sun_target)
        self.sunflower_quota = int(sunflower_quota)
        self.shooter_lanes = int(shooter_lanes)
        self.reqs: Dict[str, Dict[str, Any]] = {}
        self.timeline: List[Dict[str, Any]] = []
        self.events: List[Dict[str, Any]] = []
        self.first_zombie_t: Optional[float] = None
        self.t: float = 0.0
        self._lost = False
        # 静态需求：开局即从信息里匹配出来（核心 + 3 条正相关）
        self._add("C0", "赢得游戏", "核心需求", "整局 verdict=WIN（清空全部僵尸/通关）",
                  goal="WIN")
        self._add("S1", "积累阳光（第1轮）", "分需求",
                  "阳光 ≥ %d；被花到 %d 以下后自动生成下一轮新需求"
                  % (self.sun_target, self.sun_target), goal=self.sun_target)
        self._add("S2", "种植向日葵", "分需求", "场上向日葵数 ≥ %d 株" % self.sunflower_quota,
                  goal=self.sunflower_quota)
        self._add("S3", "提前部署防御", "分需求",
                  "5 行每行至少 1 株攻击植物（在第 3 只僵尸进场前）", goal=self.shooter_lanes)
        # 模板池：模板只定规则，实例按信息反复生成（完成过的对象再次出现 → 新建实例）
        self.pool = Pool([
            Template(
                tid="sun", 名称="积累阳光", kind="分需求", prefix="A", start=2,
                grace=0.0, parent="S1",
                scan=self._sun_scan,
                match=lambda obs, inst: True,
                describe=lambda obs, n: (
                    "积累阳光（第%d轮）" % n,
                    "阳光 ≥ %d（上一轮被花到 %s）" % (self.sun_target, obs.get("sun"))),
                progress=lambda inst, obs, view: round(
                    min(1.0, float(obs["sun"]) / self.sun_target), 3),
                update=lambda inst, obs, view: inst.update(
                    {"依据": "阳光=%s / 目标=%d" % (obs["sun"], self.sun_target)}),
                missing=self._sun_missing),
            Template(
                tid="zombie", 名称="消灭僵尸", kind="生成需求", prefix="K", start=1,
                grace=ZOMBIE_GONE_SEC,
                scan=lambda view: list(view.get("zombies") or []),
                match=_same_zombie,
                distance=lambda obs, inst: abs(
                    float(obs.get("cx") or 0)
                    - float((inst.get("观测") or {}).get("cx") or 0)),
                describe=lambda obs, n: (
                    "消灭僵尸#%02d（第%d行）" % (n, obs.get("row", 0)),
                    "入场于第%d行第%d列；从场面消失（被消灭）即完成"
                    % (obs.get("row", 0), obs.get("col", 0))),
                update=self._zombie_update,
                missing=self._zombie_missing),
        ])

    # ---------------- 模板回调 ----------------
    def _sun_scan(self, view: Dict[str, Any]) -> List[Dict[str, Any]]:
        """第 1 轮由 S1 承担；S1 完成后，阳光再被花到目标以下才开新一轮。"""
        sun = view.get("sun")
        if self.reqs["S1"]["状态"] != "完成" or not isinstance(sun, (int, float)):
            return []
        return [{"sun": sun}] if sun < self.sun_target else []

    def _sun_missing(self, inst: Dict[str, Any], view: Dict[str, Any]):
        sun = view.get("sun")
        if isinstance(sun, (int, float)) and sun >= self.sun_target:
            return ("完成", "阳光=%s ≥ 目标 %d" % (sun, self.sun_target))
        return None

    @staticmethod
    def _zombie_update(inst: Dict[str, Any], obs: Dict[str, Any],
                       view: Dict[str, Any]) -> None:
        if _plants_by_row(view).get(int(obs.get("row") or 0), 0) >= 1:
            if inst["状态"] == "未执行":
                inst["状态"] = "执行中"
                inst["依据"] = "第%d行已有攻击植物" % int(obs.get("row") or 0)

    def _zombie_missing(self, inst: Dict[str, Any], view: Dict[str, Any]):
        o = inst.get("观测") or {}
        row, col = int(o.get("row") or 0), int(o.get("col") or 0)
        if self._lost and col <= 1:
            return ("失败", "整局失败时该僵尸仍推进到第 %d 列（破防）" % col)
        if col <= 1:
            return ("完成", "最后位置 第%d行第%d列，触发小推车" % (row, col))
        return ("完成", "最后位置 第%d行第%d列，已从场面消失（被消灭）" % (row, col))

    # ---------------- 需求登记 ----------------
    def _add(self, rid: str, name: str, kind: str, standard: str,
             goal: Any = None, parent: str = "") -> Dict[str, Any]:
        r = {"id": rid, "名称": name, "层级": kind, "达成标准": standard,
             "目标": goal, "状态": "未执行", "进度": 0.0, "依据": "",
             "创建时间": round(self.t, 2),
             "完成时间": None, "失败时间": None, "父": parent}
        self.reqs[rid] = r
        return r

    def _done(self, r: Dict[str, Any], why: str) -> None:
        if r["状态"] in ("完成", "失败"):
            return
        r["状态"] = "完成"
        r["完成时间"] = round(self.t, 2)
        r["进度"] = 1.0
        r["依据"] = why
        self.events.append({"t": round(self.t, 2), "类型": "完成",
                            "id": r["id"], "需求": r["名称"], "说明": why})

    def _fail(self, r: Dict[str, Any], why: str) -> None:
        if r["状态"] in ("完成", "失败"):
            return
        r["状态"] = "失败"
        r["失败时间"] = round(self.t, 2)
        r["依据"] = why
        self.events.append({"t": round(self.t, 2), "类型": "失败",
                            "id": r["id"], "需求": r["名称"], "说明": why})

    def _all(self) -> Dict[str, Dict[str, Any]]:
        out = dict(self.reqs)
        for i in self.pool.instances():
            out[i["id"]] = i
        return out

    # ---------------- 一拍 ----------------
    def tick(self, t: float, view: Dict[str, Any],
             action: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """推进一拍。view = 场面信息；action = 本拍实际执行的动作。"""
        self.t = round(float(t or 0), 2)
        sun = view.get("sun")
        sunflowers = int(view.get("sunflowers") or 0)
        shooters = int(view.get("shooters") or 0)
        by_row = {int(k): int(v) for k, v in (view.get("shooters_by_row") or {}).items()}
        lanes = sum(1 for r in range(1, SHOOTER_LANES + 1) if by_row.get(r, 0) >= 1)
        zombies = list(view.get("zombies") or [])
        verdict = str(view.get("verdict") or "").upper()
        status = str(view.get("status") or "running")
        self._lost = verdict.startswith("LOSE") or status == "defeat" or bool(
            view.get("defense_breached"))

        c0 = self.reqs["C0"]
        c0["状态"] = "执行中"
        c0["进度"] = 0.0
        if verdict.startswith("WIN"):
            self._done(c0, "整局 verdict=WIN")
        elif verdict.startswith("LOSE") or status == "defeat":
            self._fail(c0, "整局 verdict=%s" % (verdict or status))

        # 积累阳光第 1 轮由 S1 承担；之后由模板池按「阳光被花到目标以下」反复生成新实例
        s1 = self.reqs["S1"]
        if s1["状态"] != "完成":
            s1["状态"] = "执行中"
            s1["进度"] = 0.0 if not isinstance(sun, (int, float)) else \
                round(min(1.0, float(sun) / self.sun_target), 3)
            s1["依据"] = "阳光=%s / 目标=%d（第1轮）" % (sun, self.sun_target)
            if isinstance(sun, (int, float)) and sun >= self.sun_target:
                self._done(s1, "第1轮：阳光=%s ≥ 目标 %d" % (sun, self.sun_target))
        # 模板池：一次部署实例化（消灭僵尸按位置认身份；阳光按低于目标反复开轮）
        self.events.extend(self.pool.step(self.t, view))

        s2 = self.reqs["S2"]
        if s2["状态"] != "完成":
            s2["状态"] = "执行中"
            s2["进度"] = round(min(1.0, sunflowers / float(self.sunflower_quota)), 3)
            s2["依据"] = "向日葵=%d / 配额=%d" % (sunflowers, self.sunflower_quota)
            if sunflowers >= self.sunflower_quota:
                self._done(s2, "向日葵=%d ≥ 配额 %d" % (sunflowers, self.sunflower_quota))

        s3 = self.reqs["S3"]
        if s3["状态"] != "完成":
            s3["状态"] = "执行中"
            s3["进度"] = round(lanes / float(self.shooter_lanes), 3)
            s3["依据"] = "已覆盖 %d/%d 行（%s）" % (
                lanes, self.shooter_lanes,
                ",".join("第%d行" % r for r in range(1, SHOOTER_LANES + 1)
                         if by_row.get(r, 0) >= 1) or "无")
            if lanes >= self.shooter_lanes:
                late = ""
                if self.first_zombie_t is not None and self.t > self.first_zombie_t:
                    late = "；晚于首只僵尸(t=%.2fs)，属补充部署而非提前" % self.first_zombie_t
                self._done(s3, "5 行均已部署攻击植物%s" % late)

        if zombies and self.first_zombie_t is None:
            self.first_zombie_t = self.t
        # 终局清空：胜利那一拍场上已经没僵尸了，剩下没等到 1 秒确认的实例直接判完成
        if verdict.startswith("WIN") or status == "win":
            self.events.extend(self.pool.close_all(
                self.t, "zombie", "完成", "终局清空（该僵尸已不在场上）"))

        rec = {
            "t": self.t,
            "sun": sun,
            "向日葵": sunflowers,
            "攻击植物": shooters,
            "覆盖行": lanes,
            "存活僵尸": [{"id": i["id"], "行": (i.get("观测") or {}).get("row"),
                          "列": (i.get("观测") or {}).get("col")}
                         for i in self.pool.open("zombie")],
            "需求": {rid: {"状态": r["状态"], "进度": r["进度"]}
                     for rid, r in self._all().items()
                     if rid in ("C0", "S1", "S2", "S3") or r["状态"] not in ("完成", "失败")
                     or (r.get("完成时间") or r.get("失败时间") or 0) >= self.t - 3},
            "执行需求": (action or {}).get("需求") or "",
            "动作": (action or {}).get("动作") or "wait",
            "动作说明": (action or {}).get("说明") or "",
            "verdict": verdict or status,
        }
        self.timeline.append(rec)
        return rec

    # ---------------- 产物 ----------------
    def summary(self) -> Dict[str, Any]:
        static = [r for rid, r in self.reqs.items() if rid in ("C0", "S1", "S2", "S3")]
        zombie_reqs = self.pool.of("zombie")
        sun_reqs = [self.reqs["S1"]] + self.pool.of("sun")
        done = [r for r in zombie_reqs if r["状态"] == "完成"]
        fails = [r for r in zombie_reqs if r["状态"] == "失败"]
        lat = [round((r["完成时间"] - r["创建时间"]), 2)
               for r in done if r["完成时间"] is not None]
        return {
            "拍数": len(self.timeline),
            "时间跨度": [self.timeline[0]["t"], self.timeline[-1]["t"]] if self.timeline else [],
            "静态需求": [{"id": r["id"], "名称": r["名称"], "状态": r["状态"],
                          "完成时间": r["完成时间"], "依据": r["依据"]} for r in static],
            "积累阳光轮次": {"总轮数": len(sun_reqs),
                              "完成": sum(1 for r in sun_reqs if r["状态"] == "完成"),
                              "进行中": sum(1 for r in sun_reqs if r["状态"] == "执行中"),
                              "明细": [{"id": r["id"], "名称": r["名称"],
                                        "状态": r["状态"], "完成时间": r["完成时间"]}
                                       for r in sun_reqs]},
            "僵尸实例需求": {"总数": len(zombie_reqs), "完成": len(done),
                              "失败": len(fails), "未结束": len(zombie_reqs) - len(done) - len(fails)},
            "实例平均完成耗时": (round(sum(lat) / len(lat), 2) if lat else None),
            "首只僵尸出现": self.first_zombie_t,
        }

    def result(self, source: str = "") -> Dict[str, Any]:
        return {
            "meta": {"pid": self.pid, "at": llm.now(), "来源": source,
                     "口径": {"阳光目标": self.sun_target,
                              "向日葵配额": self.sunflower_quota,
                              "防御行数": self.shooter_lanes}},
            "requirements": list(self.reqs.values()) + self.pool.instances(),
            "events": self.events,
            "timeline": self.timeline,
            "summary": self.summary(),
        }

    def save(self, path: Optional[Path] = None) -> Path:
        p = Path(path) if path else (_dir(self.pid) / "ledger" / "realtime_ledger.json")
        llm.write_json(p, self.result(getattr(self, "source", "")))
        return p


# ---------------------------------------------------------------- 回放
def _plants_from_round(prev: Dict[tuple, str], rnd: Dict[str, Any]) -> Dict[tuple, str]:
    """维护 {(行,列): 植物英文名}：本拍观测到的存活格子 + 本拍新种下的。"""
    alive = {(int(p["row"]), int(p["col"]))
             for p in ((rnd.get("state") or {}).get("plants") or [])
             if isinstance(p, dict) and p.get("row") and p.get("col")}
    cur = {k: v for k, v in prev.items() if k in alive}
    if str(rnd.get("action")) == "plant" and rnd.get("ename"):
        try:
            k = (int(rnd.get("row")), int(rnd.get("col")))
            if k[0] and k[1]:
                cur[k] = str(rnd.get("ename"))
        except Exception:                                       # noqa: BLE001
            pass
    return cur


def _view_from_round(rnd: Dict[str, Any], plants: Dict[tuple, str],
                     verdict: str = "") -> Dict[str, Any]:
    state = rnd.get("state") or {}
    sun = rnd.get("sun")
    if not isinstance(sun, (int, float)):
        sun = (state.get("sun") or {}).get("value")
    sunflowers = sum(1 for v in plants.values() if v in _SUN_KINDS)
    shooters = sum(1 for v in plants.values() if v in _SHOOTER_KINDS)
    by_row: Dict[int, int] = {}
    for (row, _c), v in plants.items():
        if v in _SHOOTER_KINDS:
            by_row[row] = by_row.get(row, 0) + 1
    return {"sun": sun, "sunflowers": sunflowers, "shooters": shooters,
            "shooters_by_row": by_row,
            "zombies": state.get("zombies") or [],
            "verdict": verdict, "status": "running"}


def replay(path: str, pid: str = "植物大战僵尸", save: Optional[str] = None) -> Dict[str, Any]:
    """回放一局真机日志：逐拍推进账本。"""
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    rounds = doc.get("rounds") or []
    verdict = str(doc.get("verdict") or "")
    led = Ledger(pid=pid)
    led.source = path
    plants: Dict[tuple, str] = {}
    for i, rnd in enumerate(rounds):
        last = i == len(rounds) - 1
        plants = _plants_from_round(plants, rnd)
        view = _view_from_round(rnd, plants, verdict if last else "")
        src = str(rnd.get("source") or "")
        action = {"需求": src.split(":", 1)[1] if ":" in src else src,
                  "动作": str(rnd.get("action") or "wait"),
                  "说明": str(rnd.get("desc") or "")[:120]}
        led.tick(rnd.get("t") or 0, view, action)
    out = led.result(path)
    p = led.save(save)
    out["file"] = str(p)
    return out


# ---------------------------------------------------------------- 实机跟随
def live(status_path: str, interval: float = 1.0, pid: str = "植物大战僵尸",
         save: Optional[str] = None, max_idle: float = 30.0,
         stop_after: float = 0.0) -> Dict[str, Any]:
    """每 ``interval`` 秒读一次 live_status.json，直到整局结束。"""
    led = Ledger(pid=pid)
    led.source = status_path
    sp = Path(status_path)
    seen_tick = None
    idle_since = None
    t0 = time.time()
    start_wall = t0
    while True:
        try:
            st = llm.read_json(sp)
            mtime = sp.stat().st_mtime
        except Exception:                                       # noqa: BLE001
            st, mtime = {}, 0.0
        # 上一局残留：文件比跟随起点还旧 → 直接跳过，别把上一局的终局当本局开局
        if st and mtime + 1.0 >= start_wall and st.get("tick") != seen_tick:
            seen_tick = st.get("tick")
            idle_since = None
            scene = st.get("scene") or {}
            cur = st.get("current") or {}
            act = cur.get("action") or {}
            verdict = ""
            status = str(scene.get("status") or st.get("status") or "running")
            top = str(st.get("verdict") or "").upper()
            if top.startswith("WIN") or status in ("win", "victory", "cleared"):
                verdict = "WIN"
            elif top.startswith("LOSE") or status in ("defeat", "lose", "lost"):
                verdict = "LOSE"
            view = {
                "sun": scene.get("sun"),
                "sunflowers": scene.get("sunflowers") or 0,
                "shooters": scene.get("shooters") or 0,
                "shooters_by_row": scene.get("shooters_by_row") or {},
                "zombies": scene.get("zombies") or [],
                "verdict": verdict, "status": status,
                "defense_breached": bool(scene.get("defense_breached")),
            }
            # 时间轴只许前进：终局那一拍游戏会把 t 归零，不能让它把账本拨回去
            tt = st.get("t") if isinstance(st.get("t"), (int, float)) else None
            tt = tt if (tt or 0) > (led.t or 0) else led.t + float(interval)
            led.tick(tt, view,
                     {"需求": cur.get("requirement") or "",
                      "动作": act.get("kind") or "wait",
                      "说明": act.get("desc") or ""})
            led.save(save)
            if status != "running" or verdict:
                break
        else:
            idle_since = idle_since or time.time()
            if time.time() - idle_since > max_idle:
                break
        if stop_after and time.time() - t0 > stop_after:
            break
        time.sleep(max(0.1, float(interval)))
    out = led.result(status_path)
    p = led.save(save)
    out["file"] = str(p)
    return out


# ---------------------------------------------------------------- 文本报告
def report_text(out: Dict[str, Any], every_s: int = 1, max_rows: int = 40) -> str:
    s = out.get("summary") or {}
    L = ["=" * 78, "动态需求账本 · 每秒一拍   来源=%s" % out["meta"].get("来源", ""),
         "拍数 %s  时间 %s" % (s.get("拍数"), s.get("时间跨度")), "=" * 78, "",
         "【静态需求（开局匹配 → 按信息判完成）】"]
    for r in s.get("静态需求") or []:
        t = "-" if r["完成时间"] is None else "%.2fs" % r["完成时间"]
        L.append("  %-4s %-8s %-4s 完成@%-8s %s" % (r["id"], r["名称"], r["状态"], t,
                                                   r["依据"]))
    z = s.get("僵尸实例需求") or {}
    sr = s.get("积累阳光轮次") or {}
    L += ["", "【积累阳光轮次（花光了就开新一轮，不是永久完成）】",
          "  共 %s 轮 | 完成 %s 轮 | 进行中 %s 轮"
          % (sr.get("总轮数"), sr.get("完成"), sr.get("进行中"))]
    L += ["", "【僵尸实例需求（出现即生成 → 消失即完成）】",
          "  总数 %s | 完成 %s | 失败 %s | 未结束 %s | 平均完成耗时 %s s"
          % (z.get("总数"), z.get("完成"), z.get("失败"), z.get("未结束"),
             s.get("实例平均完成耗时")),
          "  首只僵尸出现 @ %ss" % s.get("首只僵尸出现"), ""]
    ev = out.get("events") or []
    L.append("【关键事件】")
    for e in ev[:60]:
        L.append("  t=%-7.2f %-2s %-20s %s" % (e["t"], e["类型"], e["需求"],
                                              str(e.get("说明") or "")[:56]))
    if len(ev) > 60:
        L.append("  ... 其余 %d 条见 JSON" % (len(ev) - 60))
    L += ["", "【按拍时间线（节选，完整见 JSON）】",
          "   t      阳光  向日葵 攻击  存活僵尸                     执行需求            动作"]
    rows = out.get("timeline") or []
    step = max(1, int(round(len(rows) / float(max_rows)))) if rows else 1
    for r in rows[::step]:
        zs = ",".join("%s(第%d行c%d)" % (x["id"], x["行"], x["列"]) for x in r["存活僵尸"]) or "-"
        L.append("  %-7.2f %-5s %-5s %-4s %-27s %-18s %s"
                 % (r["t"], r["sun"], r["向日葵"], r["攻击植物"], zs[:27],
                    str(r["执行需求"])[:18], r["动作"]))
    L.append("")
    return "\n".join(L)


# ---------------------------------------------------------------- CLI
def main() -> int:
    ap = argparse.ArgumentParser(description="动态需求账本（每秒一拍）")
    ap.add_argument("--run", help="回放一局真机日志 JSON")
    ap.add_argument("--live", action="store_true", help="跟随 live_status.json")
    ap.add_argument("--status", default=("E:/code/cell_create/zhiwujiangshi_cell/"
                                         "real_bridge/live_status.json"))
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--save", default=None)
    ap.add_argument("--pid", default="植物大战僵尸")
    a = ap.parse_args()
    if a.run:
        out = replay(a.run, pid=a.pid, save=a.save)
    elif a.live:
        out = live(a.status, interval=a.interval, pid=a.pid, save=a.save)
    else:
        ap.print_help()
        return 0
    print(report_text(out))
    print("→", out.get("file"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
