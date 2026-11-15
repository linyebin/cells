# -*- coding: utf-8 -*-
"""simple/req_polarity.py —— 需求极性公共技能。

正相关需求命中 → 执行完成动作；负相关需求命中 → 选择规避动作（换一个动作去做）。

负需求不是「什么都不做」，而是和正需求一样会被触发，触发后从候选动作里
挑一个可行的来规避。例如贪吃蛇一直往左快要撞墙：向左是原来的动作，
规避动作可以是「向下」「掉头」，都不可行时才是「停止」。

规则分两个阶段：
    前置（执行前）：命中 = 换动作。`avoid` 按顺序尝试，第一个返回非 None/False
                   的即为选中的规避动作；可用 `blocks` 指定要让位的正需求。
                   仅当 `hard=True`（如脚本静态检查不通过）时 `放行` 才为 False，
                   表示这类动作根本不允许执行。
    后置（执行后）：命中 = 已经发生违规，记录并让主需求失败。

用法::

    from simple.req_polarity import Rule, Polarity

    pol = Polarity([
        Rule("P1", "吃到食物", "正", hit=lambda v: v["食物"] > 0,
             act=lambda v: go("向左"), why=lambda v: "前方 1 格有食物"),
        Rule("N1", "撞墙", "负", phase="前置",
             hit=lambda v: v["前方"] == "墙",
             avoid=[("向下", lambda v: go("向下") if v["下"] == "空" else None),
                    ("掉头", lambda v: go("掉头"))],
             blocks=["P1"], why=lambda v: "前方是墙"),
        Rule("N2", "撞到自己", "负", phase="后置",
             hit=lambda v: v["撞自身"], why=lambda v: "头部与身体重叠"),
    ])
    r = pol.step(view)      # r["规避"] = 选中的规避动作
    if not r["放行"]:       # 只会在 hard=True 的负需求命中时出现
        ...                 # 这类动作不允许做

各项目只写规则，判定、选动作、拦截、记录都在这一层。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional


def _safe(fn: Optional[Callable], ctx: Any, default: Any = None) -> Any:
    return default if fn is None else fn(ctx)


def _avoid_options(avoid: Any) -> List[tuple]:
    """把 avoid 统一成 [(动作名, 函数)] 列表。"""
    if avoid is None:
        return []
    if callable(avoid):
        return [(getattr(avoid, "__name__", "规避"), avoid)]
    out = []
    for x in avoid:
        if isinstance(x, (tuple, list)) and len(x) == 2 and callable(x[1]):
            out.append((str(x[0]), x[1]))
        elif callable(x):
            out.append((getattr(x, "__name__", "规避"), x))
    return out


class Rule:
    """一条带极性的需求规则。"""

    def __init__(self, rid: str, name: str, polarity: str = "正",
                 phase: str = "后置", hit: Optional[Callable] = None,
                 act: Optional[Callable] = None,
                 avoid: Any = None,
                 why: Optional[Callable] = None,
                 parent: str = "",
                 blocks: Any = (),
                 hard: bool = False) -> None:
        self.id = rid
        self.name = name
        self.polarity = "负" if ("负" in polarity or polarity == "-") else "正"
        self.phase = "前置" if "前" in phase else "后置"
        self.hit = hit
        self.act = act
        self.avoid = _avoid_options(avoid)
        self.why = why
        self.parent = parent
        self.blocks = set(blocks if not isinstance(blocks, str) else [blocks])
        self.hard = bool(hard)          # True：命中即禁止执行，不给规避动作
        self.hits = 0
        self.state = "未触发"
        self.last_why = ""

    def triggered(self, ctx: Any) -> bool:
        return bool(_safe(self.hit, ctx, False))

    def evidence(self, ctx: Any) -> str:
        return str(_safe(self.why, ctx, "") or "")


class Polarity:
    """正/负需求调度器：正相关执行动作，负相关换一个动作来规避。"""

    def __init__(self, rules: List[Rule]) -> None:
        self.rules = list(rules)

    def negatives(self, phase: Optional[str] = None) -> List[Rule]:
        return [r for r in self.rules if r.polarity == "负"
                and (phase is None or r.phase == phase)]

    def precheck(self, ctx: Any) -> List[Dict[str, Any]]:
        """只看前置负需求是否命中（不执行动作），供调用方提前判断。"""
        return [{"id": r.id, "名称": r.name, "依据": r.evidence(ctx),
                 "硬拦截": bool(r.hard)}
                for r in self.negatives("前置") if r.triggered(ctx)]

    def _choose(self, rule: Rule, ctx: Any):
        """按顺序挑一个可行的规避动作；返回 (动作名, 结果) 或 None。"""
        for label, fn in rule.avoid:
            try:
                res = fn(ctx)
            except Exception:                                # noqa: BLE001
                continue
            if res is None or res is False:
                continue
            return label, res
        return None

    def step(self, ctx: Any) -> Dict[str, Any]:
        """完整一拍：先前置负需求选规避动作，再执行正相关动作，再判后置负需求。

        状态语义（也是完成判据）：
            正需求    命中并执行了动作        → 完成
                      被前置负需求换掉        → 让位（未完成）
            前置负需求 命中且选到规避动作      → 完成（已规避）
                      命中但没有可行动作      → 未完成
                      hard 命中               → 拦截（动作整体不执行）
            后置负需求 未发生                  → 守住（视为完成）
                      已经发生                → 失败
        """
        avoided: List[Dict[str, Any]] = []
        hard: List[Dict[str, Any]] = []
        for r in self.negatives("前置"):
            if not r.triggered(ctx):
                if r.state != "拦截":
                    r.state = "守住"
                continue
            r.hits += 1
            r.last_why = r.evidence(ctx)
            if r.hard:
                r.state = "拦截"
                item = {"id": r.id, "名称": r.name, "依据": r.last_why,
                        "动作": "不执行（硬拦截）", "结果": None, "硬拦截": True}
                avoided.append(item)
                hard.append(item)
                continue
            chosen = self._choose(r, ctx)
            r.state = "完成" if chosen else "未完成"
            if chosen:
                r.last_why = "%s｜规避：%s" % (r.last_why, chosen[0])
            avoided.append({"id": r.id, "名称": r.name, "依据": r.last_why,
                            "动作": chosen[0] if chosen else "停止（无可行动作）",
                            "结果": chosen[1] if chosen else None,
                            "硬拦截": False})

        suppress = set()
        for r in self.negatives("前置"):
            if r.state in ("完成", "拦截"):
                suppress.update(r.blocks)

        executed: List[Dict[str, Any]] = []
        if not hard:                        # 硬拦截时不执行任何正相关动作
            for r in self.rules:
                if r.polarity != "正" or not r.triggered(ctx):
                    continue
                if "*" in suppress or r.id in suppress:
                    r.state = "让位（负需求规避）"
                    r.last_why = "被前置负需求换成了规避动作"
                    continue
                r.hits += 1
                r.last_why = r.evidence(ctx)
                result = r.act(ctx) if r.act else None
                r.state = "未完成" if result is False else "完成"
                executed.append({"id": r.id, "名称": r.name,
                                 "依据": r.last_why, "结果": result})

        if hard:
            for r in self.negatives("后置"):
                if r.state != "失败":
                    r.state = "未执行"
            return {"执行": [], "规避": avoided, "违规": [], "放行": False,
                    "负需求": self._neg_states(), "报告": self.report()}

        violated = []
        for r in self.negatives("后置"):
            if r.triggered(ctx):
                r.hits += 1
                r.state = "失败"
                r.last_why = r.evidence(ctx)
                violated.append({"id": r.id, "名称": r.name, "依据": r.last_why})
            elif r.state == "未执行":
                r.state = "守住"
        return {"执行": executed, "规避": avoided, "违规": violated, "放行": True,
                "负需求": self._neg_states(), "报告": self.report()}

    def report(self) -> Dict[str, Any]:
        """汇总每条需求的完成情况：正需求执行完、负需求守住或规避成功即算完成。"""
        rows = []
        for r in self.rules:
            if r.polarity == "正" or r.phase == "前置":
                done = r.state == "完成"
            else:
                done = r.state == "守住"
            rows.append({"id": r.id, "名称": r.name, "极性": r.polarity,
                         "阶段": r.phase, "状态": r.state, "完成": done,
                         "命中": r.hits, "依据": r.last_why})
        n = sum(1 for x in rows if x["完成"])
        return {"需求": rows, "完成数": n, "总数": len(rows),
                "全部完成": n == len(rows)}

    def _neg_states(self) -> List[Dict[str, Any]]:
        out = []
        for r in self.negatives():
            out.append({"id": r.id, "名称": r.name, "状态": r.state,
                        "阶段": r.phase,
                        "拦截": r.state == "拦截",
                        "依据": r.last_why})
        return out


    def state(self) -> Dict[str, Any]:
        return {"规则": [{"id": r.id, "名称": r.name, "极性": r.polarity,
                          "阶段": r.phase, "状态": r.state, "命中": r.hits}
                         for r in self.rules]}
