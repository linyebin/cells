# -*- coding: utf-8 -*-
"""simple/req_instances.py —— 模板 → 实例 的公共需求池。

一条「模板需求」可以反复产生「实例需求」：只要信息里再次出现对应对象，
即使上一轮实例已经完成，也会**新建一条实例**，而不是复用旧结论。

模板只定义规则，实例承载某一次具体目标，例如：

    模板：消灭僵尸 / 积累阳光
    实例：消灭僵尸#01（第2行）、积累阳光（第3轮）

用法::

    from simple.req_instances import Pool, Template

    pool = Pool([
        Template(
            tid="zombie", 名称="消灭僵尸", prefix="K", start=1, grace=1.0,
            scan=lambda view: view.get("zombies") or [],          # 当前有哪些对象
            match=lambda obs, inst: obs["row"] == inst["观测"]["row"]
                                    and abs(obs["cx"] - inst["观测"]["cx"]) <= 110,
            describe=lambda obs, n: ("消灭僵尸#%02d（第%d行）" % (n, obs["row"]),
                                     "入场于第%d行第%d列" % (obs["row"], obs["col"])),
            missing=lambda inst, view: ("完成", "该对象已从场面消失"),
        ),
    ])
    events = pool.step(t=12.94, view={"zombies": [...]})

    # 同一只僵尸在第 80 秒再次出现（上一实例已关闭）→ 生成新实例
    pool.step(t=80.0, view={"zombies": [...]})
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional


class Template:
    """一条模板需求的定义。"""

    def __init__(self, tid: str, 名称: str,
                 scan: Callable[[Dict[str, Any]], List[Dict[str, Any]]],
                 describe: Callable[[Dict[str, Any], int], Any],
                 match: Optional[Callable[[Dict[str, Any], Dict[str, Any]], bool]] = None,
                 judge: Optional[Callable[[Dict[str, Any], Dict[str, Any],
                                           Dict[str, Any]], Optional[str]]] = None,
                 missing: Optional[Callable[[Dict[str, Any], Dict[str, Any]],
                                            Optional[Any]]] = None,
                 progress: Optional[Callable[[Dict[str, Any], Dict[str, Any],
                                              Dict[str, Any]], Optional[float]]] = None,
                 update: Optional[Callable[[Dict[str, Any], Dict[str, Any],
                                            Dict[str, Any]], None]] = None,
                 distance: Optional[Callable[[Dict[str, Any], Dict[str, Any]], float]] = None,
                 initial_state: str = "执行中",
                 kind: str = "生成需求", prefix: str = "I", start: int = 1,
                 grace: float = 1.0, parent: str = ""):
        self.tid = tid
        self.名称 = 名称
        self.scan = scan
        self.describe = describe
        self.match = match or (lambda obs, inst: obs.get("key") ==
                               (inst.get("观测") or {}).get("key"))
        self.judge = judge
        self.missing = missing
        self.progress = progress
        self.update = update
        self.distance = distance
        self.initial_state = initial_state
        self.kind = kind
        self.prefix = prefix
        self.start = int(start)
        self.grace = float(grace)
        self.parent = parent


class Pool:
    """按模板维护实例：匹配 → 判定 → 消失关闭 → 再次出现就新建。"""

    def __init__(self, templates: List[Template]):
        self.templates = {t.tid: t for t in templates}
        self.inst: List[Dict[str, Any]] = []
        self._seq = {t.tid: t.start - 1 for t in templates}

    # ---------------- 查询 ----------------
    def open(self, tid: str) -> List[Dict[str, Any]]:
        return [i for i in self.inst
                if i["模板"] == tid and i["状态"] in ("未执行", "执行中")]

    def of(self, tid: str) -> List[Dict[str, Any]]:
        return [i for i in self.inst if i["模板"] == tid]

    def instances(self) -> List[Dict[str, Any]]:
        return list(self.inst)

    def register(self, tpl: Template) -> None:
        """运行期新增模板（创建模式验证通过后转正）→ 下一拍即可参与筛选。"""
        self.templates[tpl.tid] = tpl
        self._seq.setdefault(tpl.tid, tpl.start - 1)

    # ---------------- 一拍 ----------------
    def step(self, t: float, view: Dict[str, Any]) -> List[Dict[str, Any]]:
        events: List[Dict[str, Any]] = []
        for tpl in self.templates.values():
            obs = list(tpl.scan(view) or [])
            opens = sorted(self.open(tpl.tid), key=lambda x: x["创建时间"])
            # 1) 观测匹配到已有实例：更新位置 / 状态 / 判定
            for inst in opens:
                cands = [(tpl.distance(o, inst) if tpl.distance else 0.0, j)
                         for j, o in enumerate(obs) if tpl.match(o, inst)]
                if not cands:
                    continue
                o = obs.pop(min(cands)[1])
                inst["观测"] = o
                inst["last_t"] = t
                if tpl.update:
                    tpl.update(inst, o, view)
                if tpl.progress:
                    inst["进度"] = tpl.progress(inst, o, view)
                why = tpl.judge(inst, o, view) if tpl.judge else None
                if why:
                    events.append(self._close(t, inst, why, why))
            # 2) 连续 grace 秒没再观测到 → 关闭（默认完成）
            for inst in self.open(tpl.tid):
                if t - inst.get("last_t", t) < tpl.grace:
                    continue
                res = tpl.missing(inst, view) if tpl.missing else ("完成", "已从场面消失")
                if res:
                    state, why = (res if isinstance(res, tuple) else ("完成", str(res)))
                    events.append(self._close(t, inst, state, why))
            # 3) 没匹配到实例的观测 → 新建实例（完成过的模板对象再次出现也新建）
            for o in obs:
                inst = self._create(t, tpl, o)
                events.append({"t": round(float(t), 2), "类型": "新增",
                               "id": inst["id"], "需求": inst["名称"],
                               "说明": inst["达成标准"]})
                if tpl.update:
                    tpl.update(inst, o, view)
                if tpl.progress:
                    inst["进度"] = tpl.progress(inst, o, view)
                why = tpl.judge(inst, o, view) if tpl.judge else None
                if why:
                    events.append(self._close(t, inst, why, why))
        return events

    def close_all(self, t: float, tid: str, state: str, why: str) -> List[Dict[str, Any]]:
        return [self._close(t, i, state, why) for i in self.open(tid)]

    # ---------------- 内部 ----------------
    def _create(self, t: float, tpl: Template, obs: Dict[str, Any]) -> Dict[str, Any]:
        self._seq[tpl.tid] += 1
        n = self._seq[tpl.tid]
        name, standard = tpl.describe(obs, n)
        inst = {
            "id": "%s%02d" % (tpl.prefix, n),
            "模板": tpl.tid,
            "名称": name,
            "层级": tpl.kind,
            "达成标准": standard,
            "父": tpl.parent,
            "状态": tpl.initial_state,
            "进度": 0.0,
            "依据": "信息中出现对应对象",
            "创建时间": round(float(t), 2),
            "完成时间": None,
            "失败时间": None,
            "观测": obs,
            "last_t": float(t),
        }
        self.inst.append(inst)
        return inst

    def _close(self, t: float, inst: Dict[str, Any], state: str, why: str) -> Dict[str, Any]:
        if inst["状态"] in ("完成", "失败"):
            return {"t": round(float(t), 2), "类型": state, "id": inst["id"],
                    "需求": inst["名称"], "说明": why}
        inst["状态"] = "完成" if state == "完成" else "失败"
        inst["依据"] = why
        if state == "完成":
            inst["完成时间"] = round(float(t), 2)
        else:
            inst["失败时间"] = round(float(t), 2)
        return {"t": round(float(t), 2), "类型": inst["状态"],
                "id": inst["id"], "需求": inst["名称"], "说明": why}
