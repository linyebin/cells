# -*- coding: utf-8 -*-
"""simple/run_simple.py —— 简化模式（与七步执行可切换）。

流程：
1. 根据项目原话生成「项目描述」；没有 finish.json 时一并生成需求；
2. 每一轮：联网检索同类资料 → 生成前期 / 中期 / 后期三份大致数据；
3. 用 finish 的需求逐条判定（满足 / 不满足 / 不确定）；
4. 不满足的做问题分析；带着分析再跑一轮（默认共 2 轮）；
5. 核心需求全部满足后，生成 扩展 / 调优 / 需求相互匹配 三类下一步事项。

产物：``data/<pid>/simple/spec.json``、``round1_data.json``、``round1_judge.json``、
``round1_analyze.json``（第二轮同理）、``next.json``、``run_simple.json|.md``。

用法::

    python data/run_data.py --pid 项目 --mode simple --gpt-api
    python simple/run_simple.py --pid 项目 --rounds 2 [--no-search] [--gpt-api]
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from cellkit import llm                                       # noqa: E402
from simple import compat                                      # noqa: E402

SPEC_FULL_SYSTEM = """你是「项目需求分析器」。根据项目原话，写出项目描述和可验收的需求。
只输出一个 JSON 对象；不要解释、不要 markdown、不要写代码。
核心需求只设 1 条：整体目标型、能兼容大多数场景，不写固定分数 / 帧数 / 步数，
用「尽可能多 / 越多越好」这类表述；
环境规则单独放「环境规则」，不要塞进核心需求。"""

CORE_SYSTEM = """你是「核心需求设定器」。只设定一个核心需求。
只输出一个 JSON 对象；不要解释、不要 markdown、不要写代码。
要求：
1. 只要 1 条核心需求，整体目标型，能兼容大多数场景；
2. 不写固定分数 / 固定帧数 / 固定步数，用「尽可能多」「越多越好」这类表述；
3. 环境规则（吃食物、碰撞、越界、食物生成、帧号等）不要放进核心需求；
4. 达成标准要能用前期 / 中期 / 后期三份理想数据直接判断；
5. 名称、达成标准、失败标准里都不许出现具体数字、分数阈值、帧数、步数；
   失败标准只能写定性条件，例如「整局没有吃到任何食物」「得分长期停滞」。"""

SUB_SYSTEM = """你是「核心需求拆解器」。把一条核心需求拆成正相关分需求和负相关分需求。
只输出一个 JSON 对象；不要解释、不要 markdown、不要写代码。
要求：
1. 正相关 2~4 条：做了会促进核心目标的事；
2. 负相关 2~4 条：发生/做了会削弱核心目标的事；
3. 每条都要有 id / 名称 / 达成标准 / 失败标准，标准要能用前/中/后三份快照判断；
4. 不写具体数量：不要出现「三帧」「一次」「两步」这类数量词，用「总体 / 持续 / 随后」等定性表述；
5. 分需求讲的是对核心目标的影响，不要照抄环境规则本身；
   例如负相关可以写「因提前结束导致总进食量偏低」，而不是「越界规则」。"""

REQ_DATA_SYSTEM = """你是「需求数据检索器」。对给出的每条需求联网搜索公开资料，给出大概的验证数据。
只输出一个 JSON 对象；不要解释、不要 markdown：
{"验证":[{"id":"...","需求":"...","数据":[{"项":"...","前期":"...","中期":"...","后期":"..."}],
"结论":"有公开数据支撑 / 部分支撑 / 无直接数据","依据":["来源"],"说明":"..."}]}
要求：
1. 每条需求只给 2~4 个关键指标，数值用近似值或区间，不用精确；
2. 不要写坐标序列、动作日志；
3. 没有公开数据就写「无直接数据」，并说明用哪些字段可以验证；
4. 结论必须和检索到的数据一致，不要硬凑。"""

EXPAND_SYSTEM = """你是「需求扩展器」。联网检索同类项目的常见功能 / 规则 / 玩法，
列出与项目有关、但与核心需求不是直接关系的扩展需求。
只输出一个 JSON 对象；不要解释、不要 markdown：
{"扩展需求":[{"id":"E1","名称":"...","说明":"...","达成标准":"...",
"失败标准":"...","依据":["来源"]}]}
要求：
1. 3~5 条，覆盖启动、初始化、展示、重开、暂停、最高分记录等外围能力；
2. 不要和核心需求、环境规则重复；
3. 标准用定性表述，不写具体数量（如「三帧」「一次」）；
4. 每条写清它和项目的关系，以及检索到的公共依据。"""

REQ_DATA_2_SYSTEM = """你是「需求数据补充器」。只为缺少量化数据的需求补 2~3 个大概指标。
只输出一个 JSON 对象：
{"验证":[{"id":"...","数据":[{"项":"...","前期":"...","中期":"...","后期":"..."}]}]}
有公开资料就用近似值或区间；没有直接统计时，按公开规则 / 同类实现给出估算区间，
并在项名后标「（估算）」；不要留空，也不要编造来源。
负相关条目优先给：发生频率、终止时的蛇长 / 得分、停滞占比等估算。"""

DATA_SYSTEM = """你是「数据检索器」。只做一件事：联网检索同类项目的实际数据 / 攻略 / 通关状态，
把检索到的「理想数据」直接整理成前期 / 中期 / 后期三份快照。
只输出一个 JSON 对象；不要解释、不要 markdown、不要写代码。
要求：
1. 不要逐帧推演，不要发明复杂过程；优先直接采用检索结果里的典型状态或通关状态；
2. 每份只写需求判定必需的标量字段（最多 8 个）；不要写坐标序列、动作日志、逐帧记录，
   除非某条需求非它不可，才最多给 3 项；
3. 没有检索到的字段可以省略，不要为了凑数虚构项目描述里没有的字段；
4. 三份快照只要体现「前期 / 中期 / 后期」的主要差异即可；
5. 需求涉及方向 / 动作合法性时，只补一个「前一方向」或「最后动作」标量字段即可。"""

JUDGE_SYSTEM = """你是「需求判定器」。只依据给出的前期 / 中期 / 后期三份快照，逐条判断需求是否满足。
只输出一个 JSON 对象；不要解释、不要 markdown。
这些数据是检索来的理想 / 示意数据，不要求动作日志或逐帧细节。
判定口径（重要）：
1. 满足 = 数据里有直接支撑达成标准的字段或状态，且没有反例；
   对「过程一直保持 / 从未发生」类需求，三份快照都符合即可判满足。
2. 不满足 = 数据里出现与达成标准或失败标准矛盾的证据（如该结束时仍显示进行中、数值越界）。
3. 不确定 = 三份数据里完全没有相关字段，无法判断。
4. 不要把「缺少动作序列 / 连续帧」当成不确定，也不要因为无法证明「从未发生」就判不确定。
5. 方向 / 移动类需求：只要三份快照里的方向、位置在合法范围且没有反向 / 越界矛盾，
   或给出了「前一方向 / 最后动作」且合法，就判满足；不要要求动作日志。
每条判定都要写依据（引用具体阶段与字段）。"""

ANALYZE_SYSTEM = """你是「问题分析器」。针对没有满足的需求，分析问题并给出下一轮调整建议。
只输出一个 JSON 对象；不要解释、不要 markdown。
每条不满足需求都要写：原因（数据里缺什么 / 哪里矛盾）、下一轮建议（哪份数据、哪个字段改成什么）。
建议只补充关键字段，不要要求完整的动作日志或逐帧记录。"""

NEXT_SYSTEM = """你是「项目规划器」。项目核心需求已经通过，现在给出下一步事项。
只输出一个 JSON 对象；不要解释、不要 markdown。
分三类：扩展（还能加什么玩法/场景）、调优（指标/基线/目标/验收）、需求相互匹配（需求与数据字段怎么对齐）。"""

_COUNT_RE = re.compile(r"\d|[一二两三四五六七八九十百]+(?:帧|步|次|分|秒|个|条)")


def _dir(pid: str) -> Path:
    d = llm.project_dir(pid) / "simple"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _req_md(got: List[Dict[str, Any]]) -> str:
    """把需求验证数据摊成 markdown。"""
    lines = ["# 需求数据验证", ""]
    for x in got:
        lines.append("## %s %s" % (x.get("id"), x.get("需求") or ""))
        lines.append("结论：%s" % x.get("结论"))
        for d in x.get("数据") or []:
            lines.append("- %s：%s → %s → %s" % (
                d.get("项"), d.get("前期"), d.get("中期"), d.get("后期")))
        if x.get("依据"):
            lines.append("依据：%s" % "；".join(map(str, x["依据"])))
        if x.get("说明"):
            lines.append("说明：%s" % x["说明"])
        lines.append("")
    return "\n".join(lines)


def _record_md(spec: Dict[str, Any]) -> str:
    """把项目描述、核心需求、分需求、环境规则摊成 markdown。"""
    lines = ["# 需求记录", "", "## 项目描述", "",
             str(spec.get("项目描述") or ""), "", "## 总目标", "",
             str(spec.get("总目标") or ""), "", "## 核心需求"]
    for r in spec.get("需求") or []:
        lines += ["- **%s %s**" % (r.get("id"), r.get("名称")),
                  "  - 达成：%s" % (r.get("达成标准") or ""),
                  "  - 失败：%s" % (r.get("失败标准") or "")]
    for k in ("正相关", "负相关"):
        lines += ["", "## %s" % k]
        for r in (spec.get("分需求") or {}).get(k) or []:
            lines += ["- **%s %s**" % (r.get("id"), r.get("名称")),
                      "  - 达成：%s" % (r.get("达成标准") or ""),
                      "  - 失败：%s" % (r.get("失败标准") or "")]
    lines += ["", "## 环境规则"]
    for r in spec.get("环境规则") or []:
        lines.append("- **%s %s**：%s" % (
            r.get("id"), r.get("名称"), r.get("达成标准") or ""))
    lines += ["", "## 扩展需求"]
    for r in spec.get("扩展需求") or []:
        lines += ["- **%s %s**" % (r.get("id"), r.get("名称")),
                  "  - 说明：%s" % (r.get("说明") or ""),
                  "  - 达成：%s" % (r.get("达成标准") or ""),
                  "  - 失败：%s" % (r.get("失败标准") or "")]
    return "\n".join(lines)


def _record(pid: str, *, spec: Optional[Dict[str, Any]] = None,
            req: Optional[Dict[str, Any]] = None) -> None:
    """把需求与验证数据记录到仓库根目录的 ``data_record/<pid>/``。"""
    d = llm.ROOT / "data_record" / pid
    hist = d / "history"
    hist.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S") + "-%03d" % (
        int(time.time() * 1000) % 1000)
    if spec:
        obj = {"at": llm.now(), "pid": pid, **spec}
        llm.write_json(d / "requirements.json", obj)
        llm.write_text(d / "requirements.md", _record_md(obj))
        llm.write_json(hist / ("%s_requirements.json" % ts), obj)
    if req:
        obj = {"at": llm.now(), "pid": pid, **req}
        llm.write_json(d / "req_data.json", obj)
        llm.write_text(d / "req_data.md", _req_md(obj.get("验证") or []))
        llm.write_json(hist / ("%s_req_data.json" % ts), obj)


def _reqs(raw) -> List[Dict[str, str]]:
    """从 finish.json 里取出带 id 的需求。"""
    found: List[Dict[str, Any]] = []

    def walk(v) -> None:
        if isinstance(v, dict):
            if isinstance(v.get("id"), str) and v.get("id").strip():
                found.append(v)
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(raw)
    out, seen = [], set()
    for r in found:
        rid = str(r.get("id")).strip()
        if rid in seen:
            continue
        seen.add(rid)
        out.append({"id": rid,
                    "名称": str(r.get("名称") or ""),
                    "标注": str(r.get("标注") or r.get("类型") or ""),
                    "达成标准": str(r.get("达成标准") or r.get("达成") or ""),
                    "失败标准": str(r.get("失败标准") or r.get("失败") or "")})
    return out


def _norm_reqs(rows, prefix: str = "") -> List[Dict[str, str]]:
    out = []
    for i, r in enumerate(rows or []):
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id") or ("%s%d" % (prefix or "R", i + 1))).strip()
        out.append({"id": rid,
                    "名称": str(r.get("名称") or rid),
                    "标注": str(r.get("标注") or r.get("类型") or prefix or "其它需求"),
                    "达成标准": str(r.get("达成标准") or r.get("达成") or ""),
                    "失败标准": str(r.get("失败标准") or r.get("失败") or "")})
    return out


def _core(reqs) -> List[Dict[str, str]]:
    rows = [r for r in reqs if "核心" in str(r.get("标注") or "")]
    return rows or reqs[:1]


def _spec(pid: str, model: str) -> Dict[str, Any]:
    p = _dir(pid) / "spec.json"
    old = llm.read_json(p) if p.exists() else None
    if isinstance(old, dict) and old.get("项目描述") and old.get("需求"):
        return old

    pj = compat.project(pid)
    conv = compat.condense(pid)
    utt = str(conv.get("项目描述") or pj.get("utterance")
              or pj.get("name") or pid)
    reqs = (list(conv.get("需求") or [])
            + compat.flat_subs(conv.get("分需求"))
            + list(conv.get("其它需求") or []))

    if reqs:
        # cell_speak 五块已经缩写成项目描述 + finish 需求，直接落盘，不再依赖模型
        spec = {"项目描述": utt,
                "总目标": str(conv.get("总目标") or ""),
                "需求": conv.get("需求") or [],
                "分需求": conv.get("分需求") or {},
                "环境规则": conv.get("环境规则") or [],
                "其它需求": conv.get("其它需求") or [],
                "扩展需求": conv.get("扩展需求") or [],
                "生成需求": conv.get("生成需求") or [],
                "需求来源": "cell_speak"}
    else:
        user = ("【项目原话】\n%s\n\n只输出：{\"项目描述\":\"...\",\"总目标\":\"...\","
                "\"核心需求\":[{\"id\":\"C1\",\"名称\":\"...\",\"达成标准\":\"...\","
                "\"失败标准\":\"...\"}],\"其它需求\":[...]}" % utt)

        def _v2(o):
            bad = []
            if len(str(o.get("项目描述") or "")) < 20:
                bad.append("项目描述太短")
            if not _norm_reqs(o.get("核心需求")):
                bad.append("缺核心需求")
            return bad

        obj, _ = llm.ask_json(SPEC_FULL_SYSTEM, user, validate=_v2,
                              model=model, attempts=2, timeout=300,
                              title="简化·项目描述与需求")
        core = _norm_reqs(obj.get("核心需求"), "C")
        other = _norm_reqs(obj.get("其它需求"), "B")
        spec = {"项目描述": str(obj.get("项目描述")), "总目标": str(obj.get("总目标") or ""),
                "需求": core + other, "需求来源": "生成"}
        finish_obj = {"title": pid, "总目标": spec["总目标"], "核心需求": core,
                      "其它需求": other, "需求": core + other}
        llm.save_block(pid, "finish", finish_obj, model=model)

    llm.write_json(p, {"at": llm.now(), **spec})
    return spec


def _refresh_core(pid: str, spec: Dict[str, Any], model: str,
                  info: str = "") -> Dict[str, Any]:
    """只保留一条整体型核心需求；原来的 B/R 规则改记为环境规则。"""
    reqs = spec.get("需求") or []
    rules = list(spec.get("环境规则") or [])
    if not rules:
        fp = llm.block_json(pid, "finish")
        if fp.exists():
            rules = [r for r in _reqs(llm.read_json(fp))
                     if str(r.get("id") or "").startswith(("B", "R"))]
    if not rules:
        rules = [r for r in reqs
                 if str(r.get("id") or "").startswith(("B", "R"))]
    seen = set()
    rules = [r for r in rules
             if not (r.get("id") in seen or seen.add(r.get("id")))]
    user = json.dumps({"项目描述": spec.get("项目描述"),
                       "现有需求": reqs, "已识别环境规则": rules,
                       "新信息": info or ""},
                      ensure_ascii=False, indent=2)
    user += ("\n\n请输出：{\"总目标\":\"...\",\"核心需求\":{\"id\":\"C1\","
             "\"名称\":\"...\",\"达成标准\":\"...\",\"失败标准\":\"...\"}}")

    def _v(o):
        bad = []
        if len(str(o.get("总目标") or "")) < 8:
            bad.append("总目标太短")
        if re.search(r"\d", str(o.get("总目标") or "")):
            bad.append("总目标不能含具体数字")
        raw = o.get("核心需求")
        rows = raw if isinstance(raw, list) else [raw]
        if not _norm_reqs(rows, "C") or not rows[0].get("名称") \
                or not rows[0].get("达成标准"):
            bad.append("核心需求缺名称或达成标准")
        for k in ("名称", "达成标准", "失败标准"):
            if _COUNT_RE.search(str((rows[0] or {}).get(k) or "")):
                bad.append("核心需求不能含具体数量：%s" % k)
        return bad

    obj, _ = llm.ask_json(CORE_SYSTEM, user, validate=_v, model=model,
                          attempts=2, timeout=300, title="简化·核心需求")
    raw = obj.get("核心需求")
    core = _norm_reqs(raw if isinstance(raw, list) else [raw], "C")[0]
    core["标注"] = "核心需求"
    spec = dict(spec)
    spec["总目标"] = str(obj.get("总目标") or spec.get("总目标") or "")
    spec["需求"] = [core]
    spec["环境规则"] = rules
    spec["需求来源"] = "重新生成"
    llm.write_json(_dir(pid) / "spec.json", {"at": llm.now(), **spec})
    llm.write_json(_dir(pid) / "finish.json",
                   {"title": pid, "总目标": spec["总目标"],
                    "核心需求": [core],
                    "环境规则": spec.get("环境规则") or [],
                    "分需求": spec.get("分需求") or {},
                    "扩展需求": spec.get("扩展需求") or [],
                    "需求": [core]})
    _record(pid, spec=spec)
    return spec


def _gen_subreqs(pid: str, spec: Dict[str, Any], model: str,
                 info: str = "") -> Dict[str, Any]:
    """围绕核心需求生成正相关 / 负相关分需求。"""
    core = (spec.get("需求") or [{}])[0]
    user = json.dumps({"项目描述": spec.get("项目描述"),
                       "核心需求": core,
                       "环境规则": spec.get("环境规则") or [],
                       "新信息": info or ""},
                      ensure_ascii=False, indent=2)
    user += ("\n\n请输出：{\"正相关\":[{\"id\":\"C1P1\",\"名称\":\"...\","
             "\"达成标准\":\"...\",\"失败标准\":\"...\"}],\"负相关\":[...]}")

    def _v(o):
        bad = []
        for k in ("正相关", "负相关"):
            rows = o.get(k)
            if not isinstance(rows, list) or len(rows) < 2:
                bad.append("%s 至少两条" % k)
                continue
            for r in rows:
                if not isinstance(r, dict):
                    bad.append("%s 条目不合法" % k)
                    continue
                for f in ("名称", "达成标准", "失败标准"):
                    if not str(r.get(f) or "").strip():
                        bad.append("%s 缺 %s" % (k, f))
                    elif _COUNT_RE.search(str(r.get(f))):
                        bad.append("%s 的 %s 不能含数量" % (k, f))
        return bad

    obj, _ = llm.ask_json(SUB_SYSTEM, user, validate=_v, model=model,
                          attempts=2, timeout=300, title="简化·分需求")
    pos = _norm_reqs(obj.get("正相关"), "C1P")
    neg = _norm_reqs(obj.get("负相关"), "C1N")
    for i, r in enumerate(pos):
        r["id"] = "C1P%d" % (i + 1)
        r["标注"] = "正相关"
    for i, r in enumerate(neg):
        r["id"] = "C1N%d" % (i + 1)
        r["标注"] = "负相关"
    spec = dict(spec)
    spec["分需求"] = {"正相关": pos, "负相关": neg}
    llm.write_json(_dir(pid) / "spec.json", {"at": llm.now(), **spec})
    llm.write_json(_dir(pid) / "finish.json",
                   {"title": pid, "总目标": spec.get("总目标"),
                    "核心需求": [core],
                    "环境规则": spec.get("环境规则") or [],
                    "分需求": spec["分需求"],
                    "扩展需求": spec.get("扩展需求") or [],
                    "需求": [core]})
    _record(pid, spec=spec)
    return spec


def _gen_expand_reqs(pid: str, spec: Dict[str, Any],
                     model: str) -> Dict[str, Any]:
    """联网生成与核心需求不直接相关、但属于本项目的外围扩展需求。"""
    core = (spec.get("需求") or [{}])[0]
    user = json.dumps({"项目描述": spec.get("项目描述"), "核心需求": core,
                       "分需求": spec.get("分需求") or {},
                       "环境规则": spec.get("环境规则") or []},
                      ensure_ascii=False, indent=2)
    user += ("\n\n请输出：{\"扩展需求\":[{\"id\":\"E1\",\"名称\":\"...\","
             "\"说明\":\"...\",\"达成标准\":\"...\",\"失败标准\":\"...\","
             "\"依据\":[...]}]}；例如启动游戏、重开、暂停、显示得分、最高分记录。")

    def _v(o):
        rows = o.get("扩展需求")
        if not isinstance(rows, list) or len(rows) < 3:
            return ["扩展需求至少三条"]
        bad = []
        for r in rows:
            if not isinstance(r, dict):
                bad.append("条目不合法")
                continue
            for f in ("名称", "说明", "达成标准", "失败标准"):
                if not str(r.get(f) or "").strip():
                    bad.append("缺 %s" % f)
                elif _COUNT_RE.search(str(r.get(f))):
                    bad.append("%s 不能含具体数量" % f)
        return bad

    obj, _ = llm.ask_json(EXPAND_SYSTEM, user, validate=_v, model=model,
                          attempts=2, timeout=300, search=True,
                          title="简化·扩展需求")
    rows = []
    for i, r in enumerate(obj.get("扩展需求") or []):
        if not isinstance(r, dict):
            continue
        ev = r.get("依据")
        if isinstance(ev, str):
            ev = [ev]
        rows.append({"id": "E%d" % (i + 1),
                     "名称": str(r.get("名称") or ""),
                     "标注": "扩展需求",
                     "说明": str(r.get("说明") or ""),
                     "达成标准": str(r.get("达成标准") or ""),
                     "失败标准": str(r.get("失败标准") or ""),
                     "依据": [str(x) for x in (ev or [])]})
    spec = dict(spec)
    spec["扩展需求"] = rows
    llm.write_json(_dir(pid) / "spec.json", {"at": llm.now(), **spec})
    llm.write_json(_dir(pid) / "finish.json",
                   {"title": pid, "总目标": spec.get("总目标"),
                    "核心需求": [core],
                    "环境规则": spec.get("环境规则") or [],
                    "分需求": spec.get("分需求") or {},
                    "扩展需求": rows, "需求": [core]})
    _record(pid, spec=spec)
    return spec


def _phase(obj, name: str) -> Dict[str, Any]:
    v = obj.get(name)
    if not isinstance(v, dict):
        return {}
    note = str(v.get("说明") or v.get("描述") or v.get("desc") or "")
    for k in ("数据", "data", "状态", "state", "值", "values"):
        inner = v.get(k)
        if isinstance(inner, dict) and inner:
            inner = {x: y for x, y in inner.items()
                     if x not in ("说明", "描述", "desc")}
            return {"说明": note or str(inner.get("说明") or ""), "数据": inner}
    data = {x: y for x, y in v.items()
            if x not in ("说明", "描述", "desc", "依据")}
    return {"说明": note, "数据": data}


def _gen_data(spec: Dict[str, Any], prev: Dict[str, Any], model: str,
              search: bool) -> Dict[str, Any]:
    user = json.dumps({"项目描述": spec.get("项目描述"),
                       "总目标": spec.get("总目标"),
                       "需求": spec.get("需求"),
                       "环境规则": spec.get("环境规则") or [],
                       "上一轮不满足分析": prev or "（第一轮，无）"},
                      ensure_ascii=False, indent=2)
    user += ("\n\n请先联网检索同类项目（玩法 / 规则 / 通关状态 / 典型数值），"
             "优先直接采用检索结果里的理想数据，不要逐帧推演。输出：\n"
             "{\"前期\":{\"说明\":\"...\",\"数据\":{...}},\"中期\":{...},\"后期\":{...},"
             "\"依据\":[\"检索到的参照\"]}\n"
             "每份最多 8 个标量字段；不要写坐标序列、动作日志、逐帧记录；"
             "方向类需求补一个「前一方向」或「最后动作」即可。")

    def _v(o):
        bad = []
        for ph in ("前期", "中期", "后期"):
            got = _phase(o, ph)
            if not got or not got.get("数据"):
                bad.append("缺 %s 数据" % ph)
        return bad

    obj, _ = llm.ask_json(DATA_SYSTEM, user, validate=_v, model=model,
                          attempts=2, search=search, timeout=300,
                          title="简化·阶段数据")
    return {"前期": _phase(obj, "前期"), "中期": _phase(obj, "中期"),
            "后期": _phase(obj, "后期"), "依据": obj.get("依据") or []}


def _status(s) -> str:
    s = str(s or "")
    if "不满足" in s or "失败" in s or "未达成" in s:
        return "不满足"
    if "满足" in s or "达成" in s or "通过" in s:
        return "满足"
    return "不确定"


def _judge(spec: Dict[str, Any], data: Dict[str, Any], model: str) -> Dict[str, Any]:
    user = json.dumps({"项目描述": spec.get("项目描述"),
                       "需求": spec.get("需求"),
                       "前期": data.get("前期"), "中期": data.get("中期"),
                       "后期": data.get("后期")},
                      ensure_ascii=False, indent=2)
    user += ("\n\n请输出：{\"判定\":[{\"id\":\"C1\",\"名称\":\"...\","
             "\"结论\":\"满足|不满足|不确定\",\"依据\":\"引用阶段与字段\"}]}")

    def _v(o):
        return [] if isinstance(o.get("判定"), list) else ["缺 判定 数组"]

    obj, _ = llm.ask_json(JUDGE_SYSTEM, user, validate=_v, model=model,
                          attempts=2, timeout=300, title="简化·需求判定")
    by_id = {}
    for x in obj.get("判定") or []:
        if isinstance(x, dict) and x.get("id"):
            by_id[str(x.get("id"))] = x
    rows = []
    for r in spec.get("需求") or []:
        x = by_id.get(r["id"], {})
        st = _status(x.get("结论"))
        rows.append({"id": r["id"], "名称": r.get("名称") or "",
                     "标注": r.get("标注") or "",
                     "结论": st, "依据": str(x.get("依据") or "数据里没有对应证据")})
    return {"判定": rows,
            "满足": [r["id"] for r in rows if r["结论"] == "满足"],
            "不满足": [r["id"] for r in rows if r["结论"] != "满足"]}


def _analyze(spec: Dict[str, Any], judge: Dict[str, Any],
             data: Dict[str, Any], model: str) -> Dict[str, Any]:
    unmet = [r for r in judge.get("判定") or [] if r.get("结论") != "满足"]
    if not unmet:
        return {"不满足需求": [], "总结": "全部满足", "调整建议": []}
    user = json.dumps({"项目描述": spec.get("项目描述"),
                       "不满足的需求": unmet,
                       "当前数据": {"前期": data.get("前期"),
                                   "中期": data.get("中期"),
                                   "后期": data.get("后期")}},
                      ensure_ascii=False, indent=2)
    user += ("\n\n请输出：{\"不满足需求\":[{\"id\":\"C1\",\"名称\":\"...\","
             "\"原因\":\"...\",\"下一轮建议\":\"...\"}],\"总结\":\"...\","
             "\"调整建议\":[\"...\"]}")

    def _v(o):
        return [] if isinstance(o.get("不满足需求"), list) else ["缺 不满足需求 数组"]

    obj, _ = llm.ask_json(ANALYZE_SYSTEM, user, validate=_v, model=model,
                          attempts=2, timeout=300, title="简化·问题分析")
    return {"不满足需求": obj.get("不满足需求") or [],
            "总结": str(obj.get("总结") or ""),
            "调整建议": obj.get("调整建议") or []}


def _next_modes(pid: str, spec: Dict[str, Any], data: Dict[str, Any],
                judge: Dict[str, Any], model: str) -> Dict[str, Any]:
    user = json.dumps({"项目描述": spec.get("项目描述"),
                       "需求": spec.get("需求"),
                       "最终数据": {"后期": data.get("后期")},
                       "判定": judge.get("判定")},
                      ensure_ascii=False, indent=2)
    user += ("\n\n请输出：{\"扩展\":[{\"条目\":\"...\",\"原因\":\"...\"}],"
             "\"调优\":[{\"指标\":\"...\",\"基线\":\"...\",\"目标\":\"...\",\"验收\":\"...\"}],"
             "\"需求匹配\":[{\"需求id\":\"...\",\"数据项\":\"...\",\"建议\":\"...\"}]}")

    def _v(o):
        return [] if any(isinstance(o.get(k), list) for k in ("扩展", "调优", "需求匹配")) \
            else ["三类事项都为空"]

    obj, _ = llm.ask_json(NEXT_SYSTEM, user, validate=_v, model=model,
                          attempts=2, timeout=300, title="简化·下一步模式")
    return {"扩展": obj.get("扩展") or [], "调优": obj.get("调优") or [],
            "需求匹配": obj.get("需求匹配") or []}


def _md(pid: str, out: Dict[str, Any]) -> str:
    lines = ["# 简化模式：%s" % pid, "",
             "- 时间：%s" % out.get("at"),
             "- 轮数：%s" % len(out.get("轮次") or []),
             "- 结论：%s" % out.get("结论"),
             "- 项目描述：%s" % out.get("项目描述"), ""]
    for i, rd in enumerate(out.get("轮次") or [], 1):
        lines += ["## 第 %d 轮" % i, ""]
        for ph in ("前期", "中期", "后期"):
            got = (rd.get("数据") or {}).get(ph) or {}
            lines.append("### %s" % ph)
            lines.append(str(got.get("说明") or ""))
            lines.append(json.dumps(got.get("数据") or {}, ensure_ascii=False, indent=2))
            lines.append("")
        lines.append("### 判定")
        for r in (rd.get("判定") or {}).get("判定") or []:
            lines.append("- [%s] %s：%s（%s）" % (r.get("结论"), r.get("id"),
                                             r.get("名称"), r.get("依据")))
        lines.append("")
        an = rd.get("分析") or {}
        if an.get("不满足需求"):
            lines.append("### 问题分析")
            for x in an.get("不满足需求") or []:
                lines.append("- %s %s：%s → %s" % (x.get("id"), x.get("名称"),
                                               x.get("原因"), x.get("下一轮建议")))
            lines.append("")
    nxt = out.get("下一步") or {}
    if nxt:
        lines += ["## 下一步事项", ""]
        for k in ("扩展", "调优", "需求匹配"):
            lines.append("### %s" % k)
            for x in nxt.get(k) or []:
                lines.append("- %s" % json.dumps(x, ensure_ascii=False))
            lines.append("")
    return "\n".join(lines)


def _verify_reqs(pid: str, spec: Dict[str, Any], model: str) -> Dict[str, Any]:
    """逐条需求联网检索大概数据，结果写到 ``simple/req_data.json|md``。"""
    core = spec.get("需求") or []
    subs = spec.get("分需求") or {}
    rows = [{**r, "类型": "核心需求"} for r in core]
    for k in ("正相关", "负相关"):
        rows += [{**r, "类型": k} for r in subs.get(k) or []]
    for r in spec.get("扩展需求") or []:
        rows.append({**r, "类型": "扩展需求"})
    user = json.dumps({"项目描述": spec.get("项目描述"), "需求": rows},
                      ensure_ascii=False, indent=2)

    def _v(o):
        got = o.get("验证")
        if not isinstance(got, list):
            return ["缺少验证数组"]
        ids = {str(x.get("id")) for x in got if isinstance(x, dict)}
        return ["缺 %s" % r["id"] for r in rows if r["id"] not in ids]

    obj, _ = llm.ask_json(REQ_DATA_SYSTEM, user, validate=_v, model=model,
                          attempts=2, timeout=300, search=True,
                          title="简化·需求数据")
    got = [x for x in (obj.get("验证") or []) if isinstance(x, dict)]
    for x in got:
        d = x.get("数据")
        if isinstance(d, dict):
            x["数据"] = [d]
        elif not isinstance(d, list):
            x["数据"] = []
    missing = [x for x in got if not x.get("数据")]
    if missing:
        user2 = json.dumps({"项目描述": spec.get("项目描述"),
                            "条目": [{"id": x.get("id"), "需求": x.get("需求"),
                                      "结论": x.get("结论"),
                                      "说明": x.get("说明")} for x in missing]},
                           ensure_ascii=False, indent=2)
        try:
            def _v2(o):
                rows2 = o.get("验证")
                if not isinstance(rows2, list):
                    return ["缺少验证数组"]
                ids2 = {str(y.get("id")) for y in rows2 if isinstance(y, dict)}
                return ["缺 %s" % x.get("id") for x in missing
                        if str(x.get("id")) not in ids2]
            obj2, _ = llm.ask_json(REQ_DATA_2_SYSTEM, user2, validate=_v2,
                                   model=model,
                                   attempts=2, timeout=300, search=True,
                                   title="简化·需求数据补充")
        except Exception:                                        # noqa: BLE001
            obj2 = {}
        add = {str(x.get("id")): x.get("数据")
               for x in (obj2.get("验证") or []) if isinstance(x, dict)}
        for x in got:
            if not x.get("数据") and add.get(str(x.get("id"))):
                x["数据"] = add[str(x.get("id"))]
    for x in got:
        if x.get("数据"):
            continue
        try:
            one, _ = llm.ask_json(
                REQ_DATA_2_SYSTEM,
                json.dumps({"项目描述": spec.get("项目描述"), "条目": [x]},
                           ensure_ascii=False, indent=2),
                model=model, attempts=2, timeout=180, search=True,
                title="简化·需求数据·%s" % x.get("id"))
            for y in one.get("验证") or []:
                if isinstance(y, dict) and str(y.get("id")) == str(x.get("id")) \
                        and y.get("数据"):
                    x["数据"] = y["数据"]
                    break
        except Exception:                                        # noqa: BLE001
            pass
    for x in got:
        if not x.get("数据"):
            x["数据"] = [{"项": "无公开量化数据", "前期": "—",
                          "中期": "—", "后期": "—"}]
    out = {"at": llm.now(), "验证": got}
    llm.write_json(_dir(pid) / "req_data.json", out)
    llm.write_text(_dir(pid) / "req_data.md", _req_md(got))
    _record(pid, spec=spec, req=out)
    return out


def run(pid: str, *, rounds: int = 2, model: str = llm.QWEN_MODEL,
        search: bool = True, refresh_core: bool = False,
        refresh_subreq: bool = False, expand_reqs: bool = False,
        verify_reqs: bool = False, mode: str = "") -> Dict[str, Any]:
    if mode:
        llm.set_mode(mode)
    llm.use_project(pid.split("/items/")[0])
    spec = _spec(pid, model)
    if refresh_core:
        spec = _refresh_core(pid, spec, model)
    if refresh_subreq:
        spec = _gen_subreqs(pid, spec, model)
    if expand_reqs:
        spec = _gen_expand_reqs(pid, spec, model)
    verify: Dict[str, Any] = {}
    if verify_reqs:
        verify = _verify_reqs(pid, spec, model)
    if verify_reqs and int(rounds) <= 0:
        return {"ok": True, "pid": pid, "模式": "simple", "at": llm.now(),
                "结论": "仅验证需求数据", "需求数据验证": verify,
                "产物": str(_dir(pid) / "req_data.json")}
    reqs = spec.get("需求") or []
    core = _core(reqs)

    history = []
    prev: Dict[str, Any] = {}
    data: Dict[str, Any] = {}
    judge: Dict[str, Any] = {}
    for i in range(1, max(1, int(rounds)) + 1):
        data = _gen_data(spec, prev, model, search)
        judge = _judge(spec, data, model)
        analysis = _analyze(spec, judge, data, model)
        llm.write_json(_dir(pid) / ("round%d_data.json" % i), data)
        llm.write_json(_dir(pid) / ("round%d_judge.json" % i), judge)
        llm.write_json(_dir(pid) / ("round%d_analyze.json" % i), analysis)
        history.append({"轮次": i, "数据": data, "判定": judge,
                        "分析": analysis,
                        "满足": judge.get("满足") or [],
                        "不满足": judge.get("不满足") or []})
        if not judge.get("不满足"):
            break
        prev = analysis

    passed = all(r["id"] in (judge.get("满足") or []) for r in core)
    next_modes = _next_modes(pid, spec, data, judge, model) if passed else {}
    if next_modes:
        llm.write_json(_dir(pid) / "next.json", next_modes)

    out = {"ok": passed, "pid": pid, "模式": "simple", "at": llm.now(),
           "结论": "通过" if passed else "未通过",
           "项目描述": spec.get("项目描述"), "总目标": spec.get("总目标"),
           "需求总数": len(reqs), "核心需求": [r["id"] for r in core],
           "需求满足": judge.get("满足") or [],
           "需求不满足": judge.get("不满足") or [],
           "轮次": history, "下一步": next_modes,
           "需求数据验证": verify,
           "产物": str(_dir(pid) / "run_simple.json")}
    llm.write_json(_dir(pid) / "run_simple.json", out)
    llm.write_text(_dir(pid) / "run_simple.md", _md(pid, out))
    if not (verify_reqs or refresh_core or refresh_subreq or expand_reqs):
        _record(pid, spec=spec)
    return out


def main(argv) -> int:
    pos, opts = llm.parse_args(argv)
    pid = str(opts.get("--pid") or (pos[0] if pos else "")).strip()
    if not pid:
        print("用法: python simple/run_simple.py --pid 项目 [--rounds 2] "
              "[--no-search] [--refresh-core] [--refresh-subreq] [--expand-reqs] "
              "[--verify-reqs [--rounds 0]] [--gpt-api] [--local] "
              "[--llm-mode dsh|gpt_api|local] [--model 模型]")
        return 2
    mode = str(opts.get("--llm-mode") or
               ("local" if "--local" in opts else
                ("gpt_api" if "--gpt-api" in opts else "gpt_api")))
    llm.set_mode(mode)
    r = run(pid, rounds=int(opts.get("--rounds") or 2),
            model=str(opts.get("--model") or llm.QWEN_MODEL),
            search="--no-search" not in opts,
            refresh_core="--refresh-core" in opts,
            refresh_subreq="--refresh-subreq" in opts,
            expand_reqs="--expand-reqs" in opts,
            verify_reqs="--verify-reqs" in opts)
    print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
