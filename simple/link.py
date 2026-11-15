# -*- coding: utf-8 -*-
"""simple/link.py —— 项目衔接。

内部项目「项目衔接」的执行器：读取各项目介绍，判断哪两个项目衔接可能有利，
生成新的衔接需求（含正相关 / 负相关分需求）和少量数据说明。

用法::

    python simple/link.py --src jev --dst 虚拟贪吃蛇3 --gpt-api
    python simple/link.py --auto --gpt-api

结果写到 ``data_record/项目衔接/<源>__<目标>/link.json|md``。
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
from simple.interact import _actions, _load_spec, _req_rows    # noqa: E402

SYSTEM = """你是「项目衔接评估器」。读取候选项目的介绍和需求，判断哪两个项目衔接可能有利，
并生成一条新的衔接需求、正相关 / 负相关分需求，以及 1~2 条数据说明。
可以用网上资料，也可以按项目属性推断；不要求精确。
只输出一个 JSON 对象；不要解释、不要 markdown：
{"选择":{"源项目":"...","目标项目":"...","理由":"..."},
"核心需求":{"id":"L1","名称":"<源项目> 对 <目标项目> 有提升","达成标准":"...","失败标准":"..."},
"正相关":[{"id":"L1P1","名称":"...","达成标准":"...","失败标准":"..."}],
"负相关":[{"id":"L1N1","名称":"...","达成标准":"...","失败标准":"..."}],
"数据":[{"指标":"...","改造前":"...","改造后":"...","幅度":"...","依据":"..."}],
"总体结论":"...","风险":["..."],"依据":["..."]}
要求：
1. 不能随机配对，必须说明「源项目的什么能力，正好补目标项目的什么需要」；
2. **核心需求的名称必须是「源项目 对 目标项目 有提升」**，达成/失败标准要能判断这种提升是否发生；
3. 正相关 / 负相关是这条核心需求的分需求，各 2~3 条；
4. 数据只给 1~2 条，不要堆砌；没有实测就标「估算」或「按属性推断」；
5. 需求 id 只能来自候选项目；
6. 不能把开放生成任务当成衔接收益点；
7. 内部调控项目只可作为「源」评估具体项目，不能作为目标；如赚钱项目可作为源，植物大战僵尸等项目作为目标；
8. 自动配对时只从未执行过的配对里选，不要重复；避免两个同类游戏互相硬配，优先让具备可复用能力的项目作为源。"""

#: 内部管理类项目：不参与衔接
META = {"项目衔接", "项目调配", "需求调优",
        "输入信息管理", "项目信息收取", "成本监控"}
META_KEYS = ("调配", "调控", "调优", "信息管理", "信息收取")
#: 只可作为源、不可作为目标的项目
SOURCE_ONLY = {"赚钱项目"}
LEDGER = llm.ROOT / "data_record" / "项目衔接" / "ledger.json"


def _pair_key(src: str, dst: str) -> str:
    return "%s__%s" % (src, dst)


def _done_pairs() -> Dict[str, Any]:
    """已执行配对台账；首次从已有 link.json 里补录，避免重复执行。"""
    rows: List[Dict[str, Any]] = []
    if LEDGER.exists():
        rows = (llm.read_json(LEDGER) or {}).get("已执行") or []
    seen = {_pair_key(r.get("源"), r.get("目标")) for r in rows}
    base = llm.ROOT / "data_record" / "项目衔接"
    for p in base.glob("*/link.json") if base.is_dir() else []:
        o = llm.read_json(p) or {}
        sel = o.get("选择") or {}
        key = _pair_key(sel.get("源项目"), sel.get("目标项目"))
        if sel.get("源项目") and sel.get("目标项目") and key not in seen:
            rows.append({"源": sel.get("源项目"), "目标": sel.get("目标项目"),
                         "核心": (o.get("核心需求") or {}).get("名称") or "",
                         "事项": o.get("事项") or "", "at": o.get("at") or ""})
            seen.add(key)
    return {"at": llm.now(), "已执行": rows}


def _mark_done(src: str, dst: str, core: str, item: str) -> None:
    obj = _done_pairs()
    key = _pair_key(src, dst)
    if key not in {_pair_key(r.get("源"), r.get("目标")) for r in obj["已执行"]}:
        obj["已执行"].append({"源": src, "目标": dst, "核心": core,
                              "事项": item, "at": llm.now()})
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    llm.write_json(LEDGER, obj)


def _projects() -> List[Dict[str, Any]]:
    rows = []
    base = llm.ROOT / "data"
    for d in sorted(base.iterdir()) if base.is_dir() else []:
        if not d.is_dir() or d.name in META or any(k in d.name for k in META_KEYS):
            continue
        spec = _load_spec(d.name)
        proj = (llm.read_json(d / "project.json") or {}) if (d / "project.json").exists() else {}
        desc = spec.get("项目描述") or proj.get("utterance") or ""
        if not desc:
            continue
        reqs = _req_rows(spec) if spec else []
        core = ((spec.get("需求") or [{}])[0].get("名称") or "") if spec else ""
        if not reqs:
            fin = (llm.read_json(d / "finish.json") or {}) if (d / "finish.json").exists() else {}
            for r in fin.get("核心需求") or []:
                if isinstance(r, dict) and r.get("id"):
                    reqs.append({k: r.get(k) for k in ("id", "名称", "达成标准", "失败标准")})
            core = ((fin.get("核心需求") or [{}])[0].get("名称") or "") if fin else ""
        rows.append((str(proj.get("updated_at") or ""),
                     {"项目": d.name, "角色": "仅源" if d.name in SOURCE_ONLY else "源/目标",
                      "描述": desc, "核心需求": core, "需求": reqs}))
    # 最近更新的项目优先，最多给 10 个，避免提示过长
    rows.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in rows[:10]]


def _md(o: Dict[str, Any]) -> str:
    sel = o.get("选择") or {}
    lines = ["# 项目衔接：%s → %s" % (sel.get("源项目"), sel.get("目标项目")), "",
             "## 选择理由", "", str(sel.get("理由") or ""), "",
             "## 核心需求", ""]
    core = o.get("核心需求") or {}
    lines.append("- **%s %s**：达成 %s；失败 %s" % (
        core.get("id"), core.get("名称"), core.get("达成标准"), core.get("失败标准")))
    lines += ["", "## 正相关", ""]
    for r in o.get("正相关") or []:
        lines.append("- **%s %s**：%s" % (r.get("id"), r.get("名称"), r.get("达成标准")))
    lines += ["", "## 负相关", ""]
    for r in o.get("负相关") or []:
        lines.append("- **%s %s**：%s" % (r.get("id"), r.get("名称"), r.get("失败标准")))
    lines += ["", "## 数据", "", "| 指标 | 改造前 | 改造后 | 幅度 | 依据 |",
              "| --- | --- | --- | --- | --- |"]
    for m in o.get("数据") or []:
        lines.append("| %s | %s | %s | %s | %s |" % (
            m.get("指标"), m.get("改造前"), m.get("改造后"), m.get("幅度"), m.get("依据")))
    lines += ["", "## 结论", "", str(o.get("总体结论") or ""), "", "## 风险"]
    for x in o.get("风险") or []:
        lines.append("- %s" % x)
    lines += ["", "## 依据"]
    for x in o.get("依据") or []:
        lines.append("- %s" % x)
    return "\n".join(lines)


def _save_item(out: Dict[str, Any]) -> str:
    """把一次衔接落成一个「事项」：项目说明 + finish.json + 说明.md。"""
    sel = out.get("选择") or {}
    src, dst = sel.get("源项目"), sel.get("目标项目")
    d = llm.ROOT / "data" / "项目衔接" / "items" / ("%s__%s" % (src, dst))
    d.mkdir(parents=True, exist_ok=True)
    now = llm.now()
    core = out.get("核心需求") or {}
    spec = _load_spec("项目衔接")
    project = {"pid": "%s__%s" % (src, dst), "parent": "项目衔接",
               "type": "衔接事项", "源项目": src, "目标项目": dst,
               "name": "%s 对 %s 的提升事项" % (src, dst),
               "utterance": str(sel.get("理由") or ""),
               "说明": str(out.get("总体结论") or ""),
               "created_at": now, "updated_at": now}
    finish = {"title": project["name"], "类型": "衔接事项",
              "总目标": "验证 %s 对 %s 是否有提升，并给出可判定的衔接需求与数据。" % (src, dst),
              "核心需求": [core] if core else [],
              "分需求": {"正相关": out.get("正相关") or [],
                         "负相关": out.get("负相关") or []},
              "环境规则": spec.get("环境规则") or [],
              "参考数据": out.get("数据") or [],
              "说明": str(out.get("总体结论") or ""),
              "风险": out.get("风险") or [],
              "依据": out.get("依据") or []}
    llm.write_json(d / "project.json", project)
    llm.write_json(d / "finish.json", finish)
    llm.write_text(d / "说明.md", _md(out))
    return str(d.relative_to(llm.ROOT))


def link(src: str = "", dst: str = "", *, model: Optional[str] = None,
         search: bool = True, auto: bool = False,
         force: bool = False) -> Dict[str, Any]:
    """判断项目衔接并生成衔接需求；给了 src/dst 就只评估这一对。

    已执行过的配对默认跳过；``force=True`` 才重跑。
    """
    model = str(model or llm.QWEN_MODEL)
    cands = _projects()
    if not cands:
        return {"ok": False, "error": "没有可用的项目描述"}
    names = {c["项目"] for c in cands}
    if src and src not in names:
        return {"ok": False, "error": "源项目缺少 simple/spec.json：%s" % src}
    if dst and dst not in names:
        return {"ok": False, "error": "目标项目缺少 simple/spec.json：%s" % dst}
    if src and not dst:
        return {"ok": False, "error": "给了源项目但没给目标项目"}
    if dst and not src:
        return {"ok": False, "error": "给了目标项目但没给源项目"}
    if not src and not dst and not auto:
        return {"ok": False, "error": "请指定源/目标项目，或使用 --auto"}
    ledger = _done_pairs()
    done = {_pair_key(r.get("源"), r.get("目标")): r
            for r in ledger.get("已执行") or []}
    if src and dst and not force and _pair_key(src, dst) in done:
        rec = done[_pair_key(src, dst)]
        return {"ok": True, "跳过": True,
                "原因": "该衔接已执行过，未重复执行",
                "记录": rec, "文件": str(llm.ROOT / "data_record" / "项目衔接" / _pair_key(src, dst) / "link.json")}
    if dst and dst in SOURCE_ONLY:
        return {"ok": False, "error": "内部调控项目只能作为源，不能作为目标：%s" % dst}
    pairs = [{"源": a, "目标": b} for a in sorted(names)
             for b in sorted(n for n in names if n not in SOURCE_ONLY)
             if a != b and _pair_key(a, b) not in done]
    if auto and not (src and dst) and not pairs:
        return {"ok": True, "跳过": True, "原因": "候选池内的配对都已执行过",
                "已执行": len(done)}
    allowed = {(p["源"], p["目标"]) for p in pairs} if auto and not (src and dst) else {(src, dst)}
    llm.use_project("项目衔接")
    user = json.dumps({"候选项目": cands,
                       "已执行": sorted(done),
                       "可选配对": pairs if auto and not (src and dst) else [],
                       "指定": {"源项目": src, "目标项目": dst,
                                "说明": "指定了就只评估这一对；没指定就从未执行配对里选一对最有利的"}},
                      ensure_ascii=False, indent=2)

    def _canon(name: str) -> str:
        n = str(name or "").strip()
        if n in names:
            return n
        for x in names:
            if x.lower() == n.lower():
                return x
        for x in names:
            if n and n in x:
                return x
        for x in names:
            if x and x in n:
                return x
        return ""

    def _v(o):
        bad = []
        sel = o.get("选择") if isinstance(o, dict) else None
        if not isinstance(sel, dict) or not sel.get("源项目") or not sel.get("目标项目"):
            return ["选择缺源项目/目标项目"]
        sel["源项目"] = _canon(sel.get("源项目"))
        sel["目标项目"] = _canon(sel.get("目标项目"))
        if not sel.get("源项目") or not sel.get("目标项目"):
            bad.append("选择不在候选项目里")
        if src and dst and (sel.get("源项目") != src or sel.get("目标项目") != dst):
            bad.append("选择与指定项目不一致")
        if auto and not (src and dst):
            key = (sel.get("源项目"), sel.get("目标项目"))
            if _pair_key(*key) in done:
                bad.append("不能重复执行已记录的配对")
            elif key not in allowed:
                bad.append("选择不在未执行配对里")
        if not sel.get("理由"):
            bad.append("选择缺理由")
        core = o.get("核心需求")
        if not isinstance(core, dict) or not core.get("名称"):
            bad.append("核心需求不能为空")
        else:
            sn, dn = str(sel.get("源项目")), str(sel.get("目标项目"))
            core["id"] = core.get("id") or "L1"
            core["名称"] = "%s 对 %s 有提升" % (sn, dn)
            if not core.get("达成标准") or not core.get("失败标准"):
                bad.append("核心需求缺达成/失败标准")
        for k in ("正相关", "负相关"):
            rows = o.get(k)
            if not isinstance(rows, list) or len(rows) < 2:
                bad.append("%s至少 2 条" % k)
        data = o.get("数据")
        if not isinstance(data, list) or not (1 <= len(data) <= 2):
            bad.append("数据只给 1~2 条")
        return bad

    obj, _ = llm.ask_json(SYSTEM, user, validate=_v, model=model,
                          attempts=2, timeout=300, search=search,
                          title="项目衔接")
    sel = obj.get("选择") or {}
    out = {"ok": True, "at": llm.now(), "选择": sel,
           "核心需求": obj.get("核心需求") or {},
           "正相关": obj.get("正相关") or [],
           "负相关": obj.get("负相关") or [],
           "数据": obj.get("数据") or [],
           "总体结论": obj.get("总体结论") or "",
           "风险": obj.get("风险") or [], "依据": obj.get("依据") or []}
    d = llm.ROOT / "data_record" / "项目衔接" / (
        "%s__%s" % (sel.get("源项目"), sel.get("目标项目")))
    hist = d / "history"
    hist.mkdir(parents=True, exist_ok=True)
    out["事项"] = _save_item(out)
    _mark_done(sel.get("源项目"), sel.get("目标项目"),
               (out.get("核心需求") or {}).get("名称") or "", out["事项"])
    llm.write_json(d / "link.json", out)
    llm.write_text(d / "link.md", _md(out))
    llm.write_json(hist / ("%s.json" % time.strftime("%Y%m%d-%H%M%S")), out)
    return out


def main(argv) -> int:
    pos, opts = llm.parse_args(argv)
    src = str(opts.get("--src") or "")
    dst = str(opts.get("--dst") or "")
    if "--gpt-api" in opts:
        llm.set_mode("gpt_api")
    elif opts.get("--llm-mode"):
        llm.set_mode(str(opts["--llm-mode"]))
    force = "--force" in opts
    limit = max(1, int(opts.get("--limit") or 1))
    if "--auto" in opts and not src and not dst and limit > 1:
        rows = []
        for _ in range(limit):
            r = link("", "", model=opts.get("--model") or llm.QWEN_MODEL,
                     search="--no-search" not in opts, auto=True, force=force)
            rows.append(r)
            if r.get("跳过"):
                break
        r = {"ok": all(x.get("ok") for x in rows),
             "执行数": sum(1 for x in rows if not x.get("跳过")),
             "批量": rows}
    else:
        r = link(src, dst, model=opts.get("--model") or llm.QWEN_MODEL,
                 search="--no-search" not in opts, auto="--auto" in opts,
                 force=force)
    print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
