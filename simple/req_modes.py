# -*- coding: utf-8 -*-
"""simple/req_modes.py —— 需求执行模式 + 需求创建模式 的公共编排。

**执行模式（ExecutionMode）**
    拿已验证的需求模板，按信息筛出「未执行需求」，执行并判定完成：
    - 筛选：模板的 scan(view) 命中对象、且当前没有对应的未关闭实例；
    - 判定：Pool 负责匹配、判完成 / 失败；
    - 完成后不锁死：对象再次出现，由新建实例承接（见 req_instances）。

**创建模式（CreationMode）**
    执行模式推进不了（没有未执行需求 / 被阻塞），或需求之间相互作用产生新需求时，
    创建候选需求 → 校验 → 通过后转成模板，交给执行模式继续筛选：
    - 校验默认三条：能挂到主需求或已验证需求上、不与已有需求重名、有可验证的达成标准；
    - 通过的候选立刻注册为模板，同一拍之后的执行模式就能选中它。

**Runtime** 把两种模式串成一条公共链路，项目侧只需提供三个回调：

    Runtime(
        main={"id": "C1", "名称": "吃到更多食物"},
        templates=[...],                      # 已验证模板（req_instances.Template）
        propose=lambda view, ctx: [...],      # 执行模式未到达 / 交互时，创建候选
        build_template=lambda cand: Template(...),   # 候选通过后如何变成模板
    ).step(t, view)

这样任何项目（贪吃蛇、植物大战僵尸、其它游戏/业务流程）都只写适配层，
执行筛选、完成判定、创建校验、模板转正与状态记录都在这里。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from simple.req_instances import Pool, Template


class ExecutionMode:
    """执行模式：模板 → 实例，筛选未执行需求并按信息判定完成。"""

    def __init__(self, templates: List[Template]):
        self.pool = Pool(templates)

    def step(self, t: float, view: Dict[str, Any]) -> List[Dict[str, Any]]:
        return self.pool.step(t, view)

    def pending(self, view: Dict[str, Any]) -> List[Dict[str, Any]]:
        """当前信息命中、但还没有未关闭实例的模板 = 待执行需求。"""
        out = []
        for tpl in self.pool.templates.values():
            obs = list(tpl.scan(view) or [])
            if not obs:
                continue
            opens = self.pool.open(tpl.tid)
            free = [o for o in obs
                    if not any(tpl.match(o, i) for i in opens)]
            if free:
                out.append({"tid": tpl.tid, "名称": tpl.名称, "对象": free})
        return out

    def register(self, tpl: Template) -> None:
        self.pool.register(tpl)


class CreationMode:
    """创建模式：候选需求 → 校验 → 通过后转模板。"""

    def __init__(self, main_id: str, verified: set,
                 build_template: Callable[[Dict[str, Any]], Optional[Template]],
                 verify: Optional[Callable[[Dict[str, Any], set, set], Any]] = None):
        self.main_id = main_id
        self.verified = verified          # 已验证需求 id 集合（含主需求）
        self.build_template = build_template
        self.verify = verify or self.default_verify
        self.log: List[Dict[str, Any]] = []

    # 默认校验：挂得上主需求 / 已验证需求、不重名、有可验证标准
    def default_verify(self, cand: Dict[str, Any], verified: set, names: set):
        name = str(cand.get("名称") or "").strip()
        parent = str(cand.get("父") or cand.get("上级需求") or "").strip()
        standard = str(cand.get("达成标准") or "").strip()
        if not name or not standard:
            return False, "缺少名称或达成标准，无法用信息验证"
        if parent not in verified:
            return False, "上级 %s 不是主需求或已验证需求" % (parent or "空")
        if name in names:
            return False, "与已有需求重名"
        return True, "挂载 %s，标准可验证" % parent

    def run(self, t: float, view: Dict[str, Any], ctx: Dict[str, Any],
            propose: Callable[[Dict[str, Any], Dict[str, Any]], Any],
            existing: ExecutionMode) -> List[Template]:
        names = {t.名称 for t in existing.pool.templates.values()}
        added: List[Template] = []
        for cand in (propose(view, ctx) or []):
            if isinstance(cand, str):
                cand = {"名称": cand}
            ok, why = self.verify(cand, self.verified, names)
            self.log.append({"t": round(float(t), 2), "候选": cand.get("名称"),
                             "结论": "通过" if ok else "驳回", "依据": why})
            if not ok:
                continue
            tpl = self.build_template(cand)
            if tpl is None:
                self.log[-1].update({"结论": "驳回", "依据": "适配层无法构造模板"})
                continue
            existing.register(tpl)
            names.add(tpl.名称)
            self.verified.add(tpl.tid)
            added.append(tpl)
        return added


class Runtime:
    """两种模式的公共串联：执行 → 未执行需求筛选 → 创建/校验/转模板。"""

    def __init__(self, main: Dict[str, Any], templates: List[Template],
                 propose: Optional[Callable[[Dict[str, Any], Dict[str, Any]], Any]] = None,
                 build_template: Optional[Callable[[Dict[str, Any]], Optional[Template]]] = None,
                 verify: Optional[Callable[[Dict[str, Any], set, set], Any]] = None,
                 main_judge: Optional[Callable[[Dict[str, Any]], Optional[str]]] = None,
                 pid: str = "", description: str = "",
                 capabilities: Optional[List[str]] = None):
        self.main = main
        self.pid = pid
        self.description = description
        self.capabilities = list(capabilities or [])
        self.matters: List[Dict[str, Any]] = []
        self.exec_mode = ExecutionMode(templates)
        self.creation = CreationMode(main["id"], {main["id"]}, build_template or (lambda c: None),
                                     verify)
        self.propose = propose
        self.build_template = build_template
        self.main_judge = main_judge
        self.main_state = "执行中"
        self.events: List[Dict[str, Any]] = []
        self.created: List[Dict[str, Any]] = []

    # ---------------- 事项验证（隔离，不影响正式项目） ----------------
    def verify_matter(self, candidate: Dict[str, Any], episodes: List[Any],
                      build_template: Optional[Callable[[Dict[str, Any]],
                                                        Optional[Template]]] = None,
                      expect: str = "触发并完成") -> Dict[str, Any]:
        """为新需求单开一个事项：继承项目描述/能力，核心需求是新需求；
        在隔离的运行态里回放信息验证，通过才保留为模板，正式项目实例不受影响。"""
        build = build_template or self.build_template
        tpl = build(candidate) if build else None
        rec: Dict[str, Any] = {
            "项目": self.pid, "项目描述": self.description,
            "能力": self.capabilities, "核心需求": candidate.get("名称"),
            "候选": candidate, "期望": expect, "状态": "验证中",
            "保留为模板": False, "轨迹": [],
        }
        if tpl is None:
            rec.update({"状态": "驳回",
                        "依据": candidate.get("_驳回") or "无法构造事项核心需求模板"})
            self.matters.append(rec)
            return rec
        # 隔离事项：复制模板清单，实例从零开始，不碰正式项目的实例
        trial = ExecutionMode(list(self.exec_mode.pool.templates.values()) + [tpl])
        for i, ep in enumerate(episodes):
            t, view = ep if isinstance(ep, (tuple, list)) else (float(i + 1), ep)
            ev = trial.step(t, view)
            rec["轨迹"].append({"t": t, "事件": [e["类型"] + ":" + e["需求"] for e in ev]})
        insts = trial.pool.of(tpl.tid)
        done = [i for i in insts if i["状态"] == "完成"]
        if expect == "不触发":
            ok = not insts
            why = "隔离运行中未误触发" if ok else "不该触发却生成 %d 个实例" % len(insts)
        elif expect == "触发":
            ok = bool(insts)
            why = "隔离运行中成功触发 %d 次" % len(insts) if ok else "信息中没有触发该需求"
        else:
            ok = bool(insts) and len(done) == len(insts)
            why = ("隔离运行中触发 %d 次、全部判完成" % len(insts) if ok
                   else "触发 %d 次但只完成 %d 次" % (len(insts), len(done)))
        if tpl.名称 in {t.名称 for t in self.exec_mode.pool.templates.values()}:
            ok, why = False, "与正式项目已有需求重名"
        rec.update({"状态": "通过" if ok else "驳回", "依据": why,
                    "实例": [{"id": i["id"], "状态": i["状态"]} for i in insts],
                    "保留为模板": ok})
        if ok:
            self.exec_mode.register(tpl)
            self.creation.verified.add(tpl.tid)
        self.matters.append(rec)
        return rec

    def step(self, t: float, view: Dict[str, Any],
             due: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        # 1) 执行模式：筛选未执行需求 → 执行 → 按信息判完成
        before = {id(i) for i in self.exec_mode.pool.instances()}
        events = self.exec_mode.step(t, view)
        selected = [i for i in self.exec_mode.pool.instances() if id(i) not in before]
        pending = self.exec_mode.pending(view)
        idle = not pending and not any(
            i["状态"] in ("未执行", "执行中") for i in self.exec_mode.pool.instances())
        # 2) 创建模式：执行模式未到达（没有任何在跑的需求），或交互需求到期（due）
        ctx = {"main": self.main, "主需求状态": self.main_state,
               "未执行需求": pending, "实例数": len(self.exec_mode.pool.instances())}
        cands: List[Dict[str, Any]] = []
        if idle and self.propose:
            got = self.propose(view, ctx) or []
            cands += [got] if isinstance(got, dict) else list(got)
        if due:
            cands += list(due)
        before_log = len(self.creation.log)
        if cands:
            for tpl in self.creation.run(t, view, ctx, lambda v, c: cands, self.exec_mode):
                events.append({"t": round(float(t), 2), "类型": "新增模板",
                               "id": tpl.tid, "需求": tpl.名称,
                               "说明": "创建模式验证通过，转模板供执行模式筛选"})
        # 3) 主需求判定
        if self.main_judge:
            st = self.main_judge(view)
            if st:
                self.main_state = st
        self.events.extend(events)
        log = self.creation.log[before_log:]
        self.created.extend(log)
        return {"t": round(float(t), 2), "event": events, "执行需求": [i["名称"] for i in selected],
                "未执行需求": pending, "主需求": self.main_state, "创建日志": log}

    def state(self) -> Dict[str, Any]:
        return {
            "主需求": {"id": self.main["id"], "名称": self.main.get("名称"),
                       "状态": self.main_state},
            "模板": [{"tid": t.tid, "名称": t.名称, "层级": t.kind,
                      "父": t.parent} for t in self.exec_mode.pool.templates.values()],
            "实例": self.exec_mode.pool.instances(),
            "创建日志": self.creation.log,
            "事项": self.matters,
        }
