# -*- coding: utf-8 -*-
"""simple/info_loop.py —— 简化模式的两个方法：需求获取 + 需求判断。

**需求获取** ``get_reqs(pid, info)``
* 没有主需求 → 根据项目 / 新信息生成核心需求；
* 已有主需求 → 根据新信息补充分需求（正相关 / 负相关）。

**需求判断** ``judge(pid, info)``
* 信息进来后，先筛出这条信息能判的需求（其余记无证据）；
* 汇总累计状态，回答「哪些已经好了」；
* 没好的里面，按「离核心越近 + 越接近完成」筛出最近要执行的需求。

用法::

    python simple/info_loop.py --pid 虚拟贪吃蛇3 --info data/贪吃蛇/real_exec/stdout.txt
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from cellkit import llm                                        # noqa: E402
from simple import run_simple                                  # noqa: E402

INFO_SYSTEM = """你是「信息驱动的需求判定器」。给一条新信息（实机日志 / 数据 / 观察记录）
和一组需求，逐条判断这条信息能证明哪些需求达成、哪些没有达成。

规则：
1. 只判这条信息里有证据的需求；信息没提到的记「无证据」，不要猜；
2. 不能因为「没看到失败」就判满足，必须有明确字段或数值支撑；
3. 「游戏结束 / 场景结果=失败 / 通关」都不是需求本身的证据；必须按该需求自己的达成标准判。
   例：「保持蛇身完整」只看蛇长是否低于初始值或被截断，不看游戏是否结束；
4. 「发生X导致Y」这类规则，只有信息里同时出现 X 和 Y 才判满足；
   信息里「没发生 X」不能判满足，只能判「无证据」；
5. 单次得分 0 不足以判「得分停滞」，要看是否有持续得分能力或多次信息对比；
6. 依据里引用信息中的具体字段 / 数值；
7. 只输出最终结论，不要写推理过程、不要自我更正、不要 markdown：
{"判定":[{"id":"C1","结论":"满足|不满足|无证据","依据":"引用字段"}]}"""


def _pool(spec: Dict[str, Any]) -> List[Dict[str, Any]]:
    """核心 + 分需求 + 环境规则 + 扩展需求，合成一张带层级的表。"""
    rows: List[Dict[str, Any]] = []
    seen = set()

    def add(r: Any, level: int) -> None:
        if not isinstance(r, dict):
            return
        rid = str(r.get("id") or "").strip()
        if not rid or rid in seen:
            return
        seen.add(rid)
        rows.append({"id": rid, "名称": str(r.get("名称") or rid),
                     "标注": str(r.get("标注") or ""),
                     "达成标准": str(r.get("达成标准") or r.get("达成") or ""),
                     "失败标准": str(r.get("失败标准") or r.get("失败") or ""),
                     "层级": level,
                     "层级名": ("核心需求", "分需求", "环境规则", "扩展需求")[level]})

    for r in spec.get("需求") or []:
        add(r, 0)
    subs = spec.get("分需求") or {}
    for k in ("正相关", "负相关"):
        for r in subs.get(k) or []:
            add(r, 1)
    for r in spec.get("环境规则") or []:
        add(r, 2)
    for r in spec.get("扩展需求") or []:
        add(r, 3)
    return rows


# ---------------------------------------------------------------- 需求获取
def get_reqs(pid: str, info: str = "", *, model: str = "") -> Dict[str, Any]:
    """没有主需求 → 生成核心需求；已有主需求 → 按信息生成分需求。"""
    model = str(model or llm.QWEN_MODEL)
    llm.use_project(pid)
    spec = run_simple._spec(pid, model)
    if not (spec.get("需求") or []):
        spec = run_simple._refresh_core(pid, spec, model, info=info)
        kind = "核心需求"
    else:
        spec = run_simple._gen_subreqs(pid, spec, model, info=info)
        kind = "分需求"
    pool = _pool(spec)
    d = run_simple._dir(pid)
    llm.write_json(d / "req_pool.json",
                   {"at": llm.now(), "pid": pid, "类型": kind, "需求": pool})
    return {"ok": True, "类型": kind, "需求": pool,
            "项目描述": spec.get("项目描述") or "",
            "文件": str(d / "req_pool.json")}


# ---------------------------------------------------------------- 需求判断
def _load_state(pid: str,
                pool: List[Dict[str, Any]]) -> Tuple[Dict[str, Dict[str, Any]], int]:
    p = run_simple._dir(pid) / "req_state.json"
    obj = llm.read_json(p) or {}
    rows = obj.get("需求") if isinstance(obj.get("需求"), dict) else {}
    states: Dict[str, Dict[str, Any]] = {}
    for r in pool:
        s = rows.get(r["id"]) or {}
        states[r["id"]] = {"满足": int(s.get("满足") or 0),
                           "不满足": int(s.get("不满足") or 0),
                           "有证据": int(s.get("有证据") or 0),
                           "状态": str(s.get("状态") or "无证据"),
                           "完成度": float(s.get("完成度") or 0),
                           "依据": str(s.get("依据") or "")}
    return states, int(obj.get("序号") or 0)


def _save_state(pid: str, states: Dict[str, Dict[str, Any]], seq: int) -> None:
    llm.write_json(run_simple._dir(pid) / "req_state.json",
                   {"at": llm.now(), "序号": seq, "需求": states})


def _judge_info(pool: List[Dict[str, Any]], info: Any, idx: int,
                model: str) -> Dict[str, Dict[str, str]]:
    """判一条信息；返回 id → {结论, 依据}。"""
    user = json.dumps({
        "信息编号": idx,
        "信息": info,
        "需求": [{k: r[k] for k in ("id", "名称", "达成标准", "失败标准")}
                 for r in pool],
    }, ensure_ascii=False, indent=2)
    user += "\n\n请逐条给出判定；信息没有证据的需求填「无证据」。"

    def _v(o) -> List[str]:
        return [] if isinstance(o.get("判定"), list) else ["缺 判定 数组"]

    obj, _ = llm.ask_json(INFO_SYSTEM, user, validate=_v, model=model,
                          attempts=2, timeout=300, title="简化·信息判定")
    out: Dict[str, Dict[str, str]] = {}
    for x in obj.get("判定") or []:
        if not isinstance(x, dict) or not x.get("id"):
            continue
        st = run_simple._status(x.get("结论"))
        out[str(x.get("id"))] = {
            "结论": "满足" if st == "满足" else ("不满足" if st == "不满足" else "无证据"),
            "依据": str(x.get("依据") or "")}
    return out


def _state(st: Dict[str, int]) -> str:
    if not st["有证据"]:
        return "无证据"
    if st["满足"] == st["有证据"]:
        return "已满足"
    if st["不满足"] == st["有证据"]:
        return "未满足"
    return "部分满足"


def _next(pool: List[Dict[str, Any]],
          states: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """离核心越近越优先；同层内完成度越高越优先；核心本身不作为动作。"""
    cand = []
    for r in pool:
        s = states[r["id"]]
        if s["状态"] == "已满足" or r["层级"] == 0:
            continue
        cand.append((r["层级"], -s["完成度"], r["id"], r))
    if not cand:
        return None
    cand.sort(key=lambda x: (x[0], x[1], x[2]))
    r = cand[0][3]
    s = states[r["id"]]
    return {"id": r["id"], "名称": r["名称"], "层级名": r["层级名"],
            "状态": s["状态"], "完成度": s["完成度"], "依据": s["依据"]}


def _row(r: Dict[str, Any], s: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": r["id"], "名称": r["名称"], "层级名": r["层级名"],
            "状态": s["状态"], "完成度": s["完成度"], "依据": s["依据"]}


def judge(pid: str, info: Any, *, model: str = "",
          save: bool = True) -> Dict[str, Any]:
    """信息进来后：筛需求 → 判定 → 哪些已完成 → 最近该执行哪条。"""
    model = str(model or llm.QWEN_MODEL)
    spec = run_simple._spec(pid, model)
    pool = _pool(spec)
    if not pool:
        return {"ok": False, "error": "还没有需求，请先调用 get_reqs"}
    states, seq = _load_state(pid, pool)
    seq += 1
    got = _judge_info(pool, info, seq, model)
    changed = []
    for r in pool:
        x = got.get(r["id"]) or {}
        st = states[r["id"]]
        if x.get("结论") == "满足":
            st["满足"] += 1
            st["有证据"] += 1
        elif x.get("结论") == "不满足":
            st["不满足"] += 1
            st["有证据"] += 1
        else:
            continue
        old = st["状态"]
        st["状态"] = _state(st)
        st["完成度"] = round(st["满足"] / st["有证据"], 3)
        st["依据"] = x.get("依据") or ""
        if old != st["状态"]:
            changed.append({"id": r["id"], "从": old, "到": st["状态"],
                            "依据": st["依据"]})
    _save_state(pid, states, seq)
    done = [_row(r, states[r["id"]]) for r in pool
            if states[r["id"]]["状态"] == "已满足"]
    todo = [_row(r, states[r["id"]]) for r in pool
            if states[r["id"]]["状态"] in ("未满足", "部分满足")]
    none = [_row(r, states[r["id"]]) for r in pool
            if states[r["id"]]["状态"] == "无证据"]
    out = {"ok": True, "序号": seq, "已完成": done, "未完成": todo,
           "无证据": none, "变化": changed, "下一步": _next(pool, states)}
    if save:
        d = run_simple._dir(pid)
        llm.write_json(d / "req_judge.json", {"at": llm.now(), **out})
        llm.write_text(d / "req_judge.md", _judge_md(pid, out))
    return out


def _judge_md(pid: str, o: Dict[str, Any]) -> str:
    lines = ["# 需求判断：%s（第 %d 条信息）" % (pid, o.get("序号") or 0), "",
             "## 已完成（%d）" % len(o.get("已完成") or []), ""]
    for r in o.get("已完成") or []:
        lines.append("- **%s %s**：%s" % (r["id"], r["名称"], r["依据"]))
    lines += ["", "## 未完成（%d）" % len(o.get("未完成") or []), ""]
    for r in o.get("未完成") or []:
        lines.append("- **%s %s**：%s，完成度 %d%%（%s）" % (
            r["id"], r["名称"], r["状态"], int(r["完成度"] * 100), r["依据"]))
    lines += ["", "## 无证据（%d）" % len(o.get("无证据") or []), ""]
    for r in o.get("无证据") or []:
        lines.append("- **%s %s**" % (r["id"], r["名称"]))
    nxt = o.get("下一步")
    lines += ["", "## 接下来该做", ""]
    if nxt:
        lines.append("**%s %s**（%s，%s，完成度 %d%%）" % (
            nxt["id"], nxt["名称"], nxt["层级名"], nxt["状态"],
            int(nxt["完成度"] * 100)))
    else:
        lines.append("没有未完成需求")
    return "\n".join(lines)


# ---------------------------------------------------------------- 串起来
def run(pid: str, infos: List[Any], *, model: str = "") -> Dict[str, Any]:
    """先做需求获取，再让信息一条条进来做需求判断。"""
    got = get_reqs(pid, model=model)
    if not got.get("ok"):
        return got
    steps: List[Dict[str, Any]] = []
    for i, info in enumerate(infos, 1):
        j = judge(pid, info, model=model, save=False)
        if not j.get("ok"):
            return j
        j["序号"] = i
        j["来源"] = info if isinstance(info, str) else ""
        steps.append(j)
    pool = _pool(run_simple._spec(pid, str(model or llm.QWEN_MODEL)))
    states, _ = _load_state(pid, pool)
    final = [_row(r, states[r["id"]]) for r in pool]
    d = run_simple._dir(pid)
    llm.write_json(d / "info_loop.json",
                   {"at": llm.now(), "pid": pid, "信息数": len(infos),
                    "需求类型": got.get("类型"), "需求": final, "逐条": steps})
    llm.write_text(d / "info_loop.md", _md(pid, got.get("类型"), steps, final))
    return {"ok": True, "信息数": len(infos), "需求类型": got.get("类型"),
            "需求": final, "逐条": steps,
            "下一步": steps[-1].get("下一步") if steps else None,
            "文件": str(d / "info_loop.json")}


def _md(pid: str, kind: str, steps: List[Dict[str, Any]],
        final: List[Dict[str, Any]]) -> str:
    lines = ["# 信息驱动需求循环：%s" % pid, "", "- 需求获取：%s" % kind, ""]
    for st in steps:
        lines += ["## 第 %d 条信息" % st["序号"], ""]
        if st.get("来源"):
            lines.append("- 来源：%s" % st["来源"])
        lines.append("- 已完成 %d / 未完成 %d / 无证据 %d" % (
            len(st.get("已完成") or []), len(st.get("未完成") or []),
            len(st.get("无证据") or [])))
        for c in st.get("变化") or []:
            lines.append("- %s：%s → %s（%s）" % (
                c["id"], c["从"], c["到"], c.get("依据") or ""))
        nxt = st.get("下一步")
        lines.append("- 接下来该做：**%s**" % (
            "%s %s（%s，完成度 %d%%）" % (nxt["id"], nxt["名称"], nxt["状态"],
                                          int(nxt["完成度"] * 100))
            if nxt else "没有未完成需求"))
        lines.append("")
    lines += ["## 最终状态", "",
              "| id | 需求 | 类型 | 状态 | 完成度 | 证据 |",
              "| --- | --- | --- | --- | --- | --- |"]
    for r in final:
        lines.append("| %s | %s | %s | %s | %d%% | %s |" % (
            r["id"], r["名称"], r["层级名"], r["状态"],
            int(r["完成度"] * 100), r["依据"] or ""))
    return "\n".join(lines)


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description="需求获取 + 需求判断")
    ap.add_argument("--pid", required=True)
    ap.add_argument("--info", action="append", default=[],
                    help="一条一条信息；可重复，按顺序处理")
    ap.add_argument("--reqs", action="store_true",
                    help="只做需求获取，不做判断")
    ap.add_argument("--model", default="")
    a = ap.parse_args(argv)
    if a.reqs:
        out = get_reqs(a.pid, model=a.model)
        print(json.dumps({"ok": out.get("ok"), "类型": out.get("类型"),
                          "需求": [r["id"] for r in out.get("需求") or []],
                          "文件": out.get("文件")}, ensure_ascii=False, indent=2))
        return 0
    infos: List[Any] = []
    for p in a.info:
        f = Path(p)
        if not f.exists():
            continue
        txt = f.read_text(encoding="utf-8")
        try:
            infos.append(json.loads(txt))
        except Exception:                                       # noqa: BLE001
            infos.extend([ln.strip() for ln in txt.splitlines() if ln.strip()])
    if not infos:
        print("没有可处理的信息")
        return 2
    out = run(a.pid, infos, model=a.model)
    print(json.dumps({"ok": out.get("ok"), "需求类型": out.get("需求类型"),
                      "信息数": len(infos), "下一步": out.get("下一步"),
                      "文件": out.get("文件")}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
