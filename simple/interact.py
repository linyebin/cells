# -*- coding: utf-8 -*-
"""simple/interact.py —— 项目相互作用。

给一个「源项目」和一个「目标项目」，判断源项目的能力能否用在目标项目上，
给出大概的提升数据、改造方式和源项目需求的满足情况。

用法::

    python simple/interact.py --src jev --dst 虚拟贪吃蛇3 --gpt-api

结果写到 ``data_record/interactions/<源>__<目标>/result.json|md``。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from cellkit import llm                                        # noqa: E402

SYSTEM = """你是「项目交叉评估器」。判断源项目的能力能否用在目标项目上，并给出大概的量化提升。
可以用网上资料，也可以按源项目的属性推断；不要求精确。
只输出一个 JSON 对象；不要解释、不要 markdown：
{"适用点":[{"能力":"...","用法":"...","改造点":["..."],
"提升":[{"指标":"...","改造前":"...","改造后":"...","幅度":"...","依据":"..."}],
"置信度":"高/中/低"}],
"需求满足":[{"id":"C1","结论":"满足/部分满足/不满足","说明":"..."}],
"总体结论":"...","风险":["..."],"依据":["来源或推断口径"]}
要求：
1. 提升用近似值或区间，没有实测就标「估算」；
2. 需求 id 只能来自源项目给出的需求；
3. 不能把开放生成任务当成适用点；
4. 改造点要写清具体怎么接、改哪一层；
5. 没有公开依据时，在依据里写「按属性推断」，不要编造链接。
6. **适用点至少 1 条**；目标项目是游戏/模拟时，至少给出「用源模型做动作选择或风险评分」的适用点。"""


def _actions(pid: str) -> List[Dict[str, Any]]:
    p = llm.project_dir(pid) / "action.json"
    obj = (llm.read_json(p) or {}) if p.exists() else {}
    rows = obj.get("操作") or obj.get("动作") or obj.get("actions") or []
    out = []
    for a in rows if isinstance(rows, list) else []:
        if isinstance(a, dict):
            out.append({k: a.get(k) for k in ("id", "名称", "做什么", "影响")
                        if a.get(k)})
    return out[:10]


def _load_spec(pid: str) -> Dict[str, Any]:
    p = llm.project_dir(pid) / "simple" / "spec.json"
    return (llm.read_json(p) or {}) if p.exists() else {}


def _req_rows(spec: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = [{**r, "类型": "核心需求"} for r in spec.get("需求") or []]
    for k in ("正相关", "负相关"):
        rows += [{**r, "类型": k}
                 for r in (spec.get("分需求") or {}).get(k) or []]
    rows += [{**r, "类型": "扩展需求"} for r in spec.get("扩展需求") or []]
    return rows


def _md(out: Dict[str, Any]) -> str:
    lines = ["# 项目相互作用：%s → %s" % (out.get("源项目"), out.get("目标项目")), ""]
    lines += ["## 总体结论", "", str(out.get("总体结论") or ""), ""]
    for p in out.get("适用点") or []:
        lines += ["## %s" % p.get("能力"), "",
                  "- 用法：%s" % p.get("用法"),
                  "- 置信度：%s" % p.get("置信度")]
        for x in p.get("改造点") or []:
            lines.append("- 改造：%s" % x)
        lines.append("")
        lines.append("| 指标 | 改造前 | 改造后 | 幅度 | 依据 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for m in p.get("提升") or []:
            lines.append("| %s | %s | %s | %s | %s |" % (
                m.get("指标"), m.get("改造前"), m.get("改造后"),
                m.get("幅度"), m.get("依据")))
        lines.append("")
    lines += ["## 需求满足", ""]
    for r in out.get("需求满足") or []:
        lines.append("- **%s %s**：%s" % (
            r.get("id"), r.get("结论"), r.get("说明") or ""))
    lines += ["", "## 风险"]
    for x in out.get("风险") or []:
        lines.append("- %s" % x)
    lines += ["", "## 依据"]
    for x in out.get("依据") or []:
        lines.append("- %s" % x)
    return "\n".join(lines)


def interact(src: str, dst: str, *, model: Optional[str] = None,
             search: bool = True) -> Dict[str, Any]:
    """评估 ``src`` 项目能力用到 ``dst`` 项目上的提升。"""
    model = str(model or llm.QWEN_MODEL)
    llm.use_project(str(src))
    src_spec, dst_spec = _load_spec(str(src)), _load_spec(str(dst))
    if not src_spec or not dst_spec:
        return {"ok": False, "error": "缺少 simple/spec.json：%s" % (
            "源" if not src_spec else "目标")}
    user = json.dumps({"源项目": {"名称": src, "描述": src_spec.get("项目描述"),
                                  "总目标": src_spec.get("总目标"),
                                  "需求": _req_rows(src_spec)},
                       "目标项目": {"名称": dst, "描述": dst_spec.get("项目描述"),
                                    "总目标": dst_spec.get("总目标"),
                                    "环境规则": dst_spec.get("环境规则") or [],
                                    "可用动作": _actions(str(dst))}},
                      ensure_ascii=False, indent=2)

    def _v(o):
        bad = []
        if isinstance(o, dict) and not o.get("适用点"):
            for k in ("适用场景", "应用点", "场景", "适用"):
                if o.get(k):
                    o["适用点"] = o[k]
                    break
        if isinstance(o.get("适用点") if isinstance(o, dict) else None, dict):
            o["适用点"] = [o["适用点"]]
        pts = o.get("适用点") if isinstance(o, dict) else None
        if isinstance(pts, list):
            for p in pts:
                if isinstance(p, dict) and not p.get("提升"):
                    for k in ("提升数据", "收益", "量化提升"):
                        if p.get(k):
                            p["提升"] = p[k]
                            break
        if not isinstance(pts, list) or not pts:
            return ["适用点不能为空"]
        for p in pts:
            if not isinstance(p, dict):
                bad.append("适用点不合法")
                continue
            if not p.get("能力") or not p.get("用法"):
                bad.append("适用点缺能力/用法")
            if not isinstance(p.get("提升"), list) or not p.get("提升"):
                bad.append("%s 缺提升数据" % p.get("能力"))
        ids = {str(r.get("id")) for r in _req_rows(src_spec)}
        for r in o.get("需求满足") or []:
            if isinstance(r, dict) and r.get("id") not in ids:
                bad.append("未知需求 id：%s" % r.get("id"))
        return bad

    obj, _ = llm.ask_json(SYSTEM, user, validate=_v, model=model,
                          attempts=2, timeout=300, search=search,
                          title="相互作用·%s→%s" % (src, dst))
    out = {"ok": True, "at": llm.now(), "源项目": src, "目标项目": dst,
           "适用点": obj.get("适用点") or [],
           "需求满足": obj.get("需求满足") or [],
           "总体结论": obj.get("总体结论") or "",
           "风险": obj.get("风险") or [], "依据": obj.get("依据") or []}
    d = llm.ROOT / "data_record" / "interactions" / ("%s__%s" % (src, dst))
    hist = d / "history"
    hist.mkdir(parents=True, exist_ok=True)
    llm.write_json(d / "result.json", out)
    llm.write_text(d / "result.md", _md(out))
    ts = time.strftime("%Y%m%d-%H%M%S")
    llm.write_json(hist / ("%s.json" % ts), out)
    return out


def main(argv) -> int:
    pos, opts = llm.parse_args(argv)
    src = str(opts.get("--src") or (pos[0] if pos else ""))
    dst = str(opts.get("--dst") or (pos[1] if len(pos) > 1 else ""))
    if not src or not dst:
        print("用法: python simple/interact.py --src 源项目 --dst 目标项目 "
              "[--gpt-api] [--llm-mode dsh|gpt_api] [--model 模型]")
        return 2
    if "--gpt-api" in opts:
        llm.set_mode("gpt_api")
    elif opts.get("--llm-mode"):
        llm.set_mode(str(opts["--llm-mode"]))
    r = interact(src, dst, model=opts.get("--model") or llm.QWEN_MODEL,
                 search="--no-search" not in opts)
    print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
