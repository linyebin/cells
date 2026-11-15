# -*- coding: utf-8 -*-
"""simple/dual_loop.py —— 双通道需求闭环：执行通道 E + 创建通道 C。

每条信息进来后，两个通道并行工作：

**执行通道（E）**
    E1 需求匹配：核心需求默认执行；正相关分需求默认执行；
       负相关 / 其它需求 / 扩展需求 / 生成需求，由信息命中才执行。
    E2 执行判定：按需求的达成标准 / 失败标准判定完成或未完成。
    E3 需求尝试：未完成的需求启动尝试；超过尝试上限记为失败，转创建通道。

**创建通道（C）**
    C1 主需求创建分需求；
    C2 内部调配需求（角色 / 资源 / 状态之间的调配）；
    C3 交互需求（角色 / 模块之间交互产生）；
    C4 执行并验证：校验新需求是否符合主需求或已验证的分需求，通过后入池。

状态机：候选 → 已验证 → 激活 → 执行中 → 完成 / 未完成 → 尝试中 → 失败（转创建）。
判定按需求自身的达成标准，负相关需求的达成标准本身就是负面事件，出现即判满足。

用法::

    python simple/dual_loop.py --pid 投维宝 --info data/投维宝/simple/info1.txt
    python simple/dual_loop.py --pid 投维宝 --info a.txt --info b.txt

也可以从代码里调：``from simple import dual_loop``。
"""
from __future__ import annotations

import argparse
import json
import re
import socket
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from cellkit import llm                                        # noqa: E402
from simple import compat, run_simple                          # noqa: E402

INFO_SYSTEM = """你是「双通道·信息判定器」。给一条新信息（实机日志 / 数据 / 观察记录）
和一组需求，逐条判断这条信息能证明哪些需求达成、哪些没有达成。

规则：
1. 只判这条信息里有证据的需求；信息没提到的记「无证据」，不要猜；
2. 不能因为「没看到失败」就判满足，必须有明确字段或数值支撑；
3. 按需求自己的达成标准判，不要用「订单整体成功 / 失败」代替具体需求；
4. 负相关需求先按达成标准判：达成标准写的是正面状态（如「移动后未碰撞」）时，
   出现名称里的负面事件（碰撞 / 结束）判「不满足」；达成标准写的是负面状态
   （如「订单超时仍停滞」）时，出现该事件判「满足」；名称与标准冲突时以标准为准；
5. 依据里引用信息中的具体字段 / 数值；
6. 只输出最终结论，不要写推理过程、不要 markdown：
{"判定":[{"id":"B1","结论":"满足|不满足|无证据","依据":"引用字段"}]}"""

ATTEMPT_SYSTEM = """你是「需求尝试器」。对未完成的需求，各给一次具体、可执行的尝试方案。
只输出一个 JSON 对象，不要解释、不要 markdown：
{"尝试":[{"id":"B1","方案":"下一步具体做什么","验证点":"做完后看哪个字段能证明"}]}
要求：方案要能直接落地；不要改需求的达成标准；不要写代码。"""

CREATE_SYSTEM = """你是「需求创建器」。当前执行无法推进（执行失败 / 新信息 / 首次创建），
需要围绕主需求创建新需求。只输出一个 JSON 对象，不要解释、不要 markdown：
{"创建":[{"类型":"分需求|内部调配|交互需求|核心需求","上级需求":"C1",
"相关性":"正相关|负相关","名称":"...","说明":"...","达成标准":"...","失败标准":"...",
"依据":"来自哪条信息"}]}

要求：
1. 分需求：把主需求拆成更细、能被信息验证的子需求；
2. 内部调配：系统内部角色 / 资源 / 状态之间的调配（改派、升级、库存、排班、审核等）；
3. 交互需求：两个角色 / 模块交互产生（通知、确认、验收、对账、售后等）；
4. 3~6 条；必须和主需求直接相关；不要重复已有需求；分需求不能只是复述核心需求名称，
   要写成能单独用信息验证的行为或结果；新项目至少 2 条正相关、2 条负相关；"""

VERIFY_SYSTEM = """你是「新需求校验器」。判断新需求是否符合主需求，或是否符合已有的已验证分需求。
只输出一个 JSON 对象，不要解释、不要 markdown：
{"验证":[{"id":"G1","结论":"符合|不符合","关联":"C1 或 B1","依据":"..."}]}
要求：符合 = 新需求确实服务于主需求且不与已有需求重复 / 冲突；
不符合 = 偏题、重复、与已有需求冲突，或根本无法用信息验证。"""


LEVEL_NAMES = {0: "核心需求", 1: "分需求", 2: "其它需求", 3: "扩展需求"}
DONE = ("完成",)
BLOCKED = ("失败",)

#: 负相关需求的事件词：需求名里出现左边的概念，信息里出现右边任一同义词，才算触发。
#: 不能只靠「得分 / 食物 / 失败」这类泛词，否则通关日志也会误触发负需求。
_NEG_EVENTS = {
    "碰撞": ("碰撞", "撞", "相撞"),
    "越界": ("越界", "出界", "边界"),
    "反向": ("反向", "掉头", "逆行"),
    "停滞": ("停滞", "未吃到", "没吃到", "没有吃到", "连续0", "一直0"),
    "超时": ("超时",),
    "异常": ("异常", "报错", "错误"),
    "投诉": ("投诉",),
    "返修": ("返修",),
    "纠纷": ("纠纷",),
    "取消": ("取消",),
    "拒绝": ("拒绝", "拒单"),
    "卡住": ("卡住", "卡死"),
    "缺失": ("缺失", "缺少"),
    "错配": ("错配",),
    "不一致": ("不一致",),
    "无法": ("无法",),
}
#: 各需求都会共用的泛词，不参与命中判断
_GENERIC = {"订单", "投放", "下单", "平台", "接单", "需求", "项目", "用户", "信息"}
_SEP = re.compile(r"[^\u4e00-\u9fa5A-Za-z0-9]+")
#: 碰撞/越界前的预警词：出现这些词时只算「快发生」，不算已经发生
_RISK_PRE = ("即将", "快要", "马上", "将要", "快", "避免", "防止",
             "不要", "不会", "未", "没有", "可能")
#: 日志里的「检查={...}」只是字段名，不能当成事件证据（如 C3_不越界=false）
_CHECK_BLOCK = re.compile(r"(?:检查|check|status)\s*=\s*\{[^}]*\}", re.I)
_FOOD_RE = re.compile(r"食物(?:坐标|位置)?\s*[=:：]\s*\(?\s*(-?\d+)\s*[,，]\s*(-?\d+)\s*\)?")
_HEAD_RE = re.compile(r"蛇头(?:坐标|位置)?\s*[=:：]\s*\(?\s*(-?\d+)\s*[,，]\s*(-?\d+)\s*\)?")
_SCORE_RE = re.compile(r"得分\s*[=:：]\s*(-?\d+)")


# ---------------------------------------------------------------- 基础工具
def _dir(pid: str) -> Path:
    return run_simple._dir(pid)


def _sign(r: Dict[str, Any]) -> str:
    """判断需求是正相关还是负相关。"""
    s = str(r.get("相关性") or r.get("标注") or "")
    if "负" in s:
        return "负相关"
    if "正" in s:
        return "正相关"
    return ""


def _is_template(r: Dict[str, Any]) -> bool:
    """食物类正需求、碰撞类负需求是模板：真正执行的是具体实例。"""
    name = str(r.get("名称") or "")
    if _sign(r) == "负相关":
        return "碰撞" in name or "越界" in name
    return "食物" in name and ("吃" in name or "得分" in name)


def _grams(text: Any) -> set:
    """中文按二元组切词，英文 / 数字整词，用于信息和需求的重合度。"""
    out = set()
    for seg in _SEP.split(str(text or "")):
        if not seg:
            continue
        if len(seg) <= 2:
            out.add(seg.lower())
            continue
        for i in range(len(seg) - 1):
            out.add(seg[i:i + 2].lower())
    return out


def _info_text(info: Any) -> str:
    """把信息摊成可读文本（结构化信息只取要点，避免把 JSON 塞进需求名）。"""
    if isinstance(info, dict):
        # cell_speak 的块（start / action / data / environment / finish）先压缩
        if compat.is_blocks(info):
            return compat.info_text(info)
        st = _explicit(info)
        raw = str(info.get("日志") or info.get("信息") or info.get("text") or "")
        if st:
            brief = "；".join("%s=%s" % (k, run_simple._status(v.get("结论")))
                             for k, v in st.items())
            return "；".join(x for x in (raw, brief) if x)
        return raw or json.dumps(info, ensure_ascii=False)
    return str(info)


def _neg_terms(r: Dict[str, Any]) -> List[str]:
    """从负需求名里取「导致」前的原因词，作为动态触发词。"""
    name = str(r.get("名称") or "")
    head = re.split(r"导致", name)[0]
    head = re.sub(r"^(发生|执行|出现|造成)", "", head.strip())
    out = []
    for p in re.split(r"[或和与/、]", head):
        p = p.strip("的了 ")
        if len(p) >= 2:
            out.append(p)
    return out


def _actual(text: str, word: str) -> bool:
    """词出现在「即将 / 快 / 避免」等预警语境里时，不算已经发生。"""
    start = 0
    while True:
        i = text.find(word, start)
        if i < 0:
            return False
        pre = text[max(0, i - 4):i]
        if not any(k in pre for k in _RISK_PRE):
            return True
        start = i + len(word)


def _neg_hit(text: str, r: Dict[str, Any]) -> List[str]:
    """负相关需求只在「负面事件真的出现」时触发。"""
    t = _CHECK_BLOCK.sub(" ", str(text or ""))
    name = str(r.get("名称") or "")
    # 墙面碰撞 / 自身碰撞要区分，否则任意「撞」都会同时命中两条需求
    qual = None
    if "墙" in name:
        qual = ("墙", "边界", "越界")
    elif any(k in name for k in ("自身", "自己", "身体")):
        qual = ("自身", "自己", "身体")
    if qual and not any(q in t for q in qual):
        return []
    hits: List[str] = []
    for key, words in _NEG_EVENTS.items():
        if key in name:
            hits.extend(w for w in words if _actual(t, w))
    for term in _neg_terms(r):
        if term and _actual(t, term):
            hits.append(term)
    # 「未吃到」和「未吃到食物」只留更具体的那个，避免依据重复
    out: List[str] = []
    for w in sorted(set(hits), key=len, reverse=True):
        if not any(w in x for x in out):
            out.append(w)
    return sorted(out)


def _hit(info: Any, req: Dict[str, Any]) -> List[str]:
    """信息是否命中需求；命中返回共用的词，未命中返回空列表。"""
    # 检查块里只是字段名（C3_不越界 / C2_不撞自身），不能当成事件证据
    text = _CHECK_BLOCK.sub(" ", _info_text(info))
    a = _grams(text)
    common = (a & _grams(req.get("名称"))) - _GENERIC
    if _sign(req) == "负相关":
        words = _neg_hit(text, req)
        if not words:
            return []
        return words
    need = 2 if len(text) >= 15 else 1
    if len(common) >= need:
        return sorted(common)[:5]
    return []


def _llm_alive() -> bool:
    """本地模型端点探活，避免端点没起时每个调用都等到超时。"""
    base = llm.active_base()
    u = urlparse(str(base or ""))
    host, port = u.hostname or "127.0.0.1", u.port or 80
    try:
        with socket.create_connection((host, port), timeout=1.5):
            return True
    except Exception:                                           # noqa: BLE001
        return False


def _explicit(info: Any) -> Dict[str, Dict[str, str]]:
    """结构化信息里直接给出的判定：{"需求状态":{"B1":"满足"}}。"""
    if not isinstance(info, dict):
        return {}
    for k in ("需求状态", "判定", "req_status", "status"):
        v = info.get(k)
        if isinstance(v, dict):
            return {str(a): {"结论": str(b), "依据": "信息显式给出"}
                    for a, b in v.items()}
        if isinstance(v, list):
            out = {}
            for x in v:
                if isinstance(x, dict) and x.get("id"):
                    out[str(x["id"])] = {
                        "结论": str(x.get("结论") or x.get("状态") or ""),
                        "依据": str(x.get("依据") or "信息显式给出")}
            return out
    return {}


# ---------------------------------------------------------------- 需求池
def _spec_local(pid: str) -> Dict[str, Any]:
    """优先读已落盘的 spec；否则把 cell_speak 五块缩写成 spec（不依赖模型）。"""
    p = _dir(pid) / "spec.json"
    old = llm.read_json(p) if p.exists() else {}
    if isinstance(old, dict) and old.get("项目描述") and old.get("需求"):
        return old
    conv = compat.condense(pid)
    return {
        "项目描述": str(conv.get("项目描述") or ""),
        "总目标": str(conv.get("总目标") or ""),
        "需求": conv.get("需求") or [],
        "分需求": conv.get("分需求") or [],
        "环境规则": conv.get("环境规则") or [],
        "其它需求": conv.get("其它需求") or [],
        "扩展需求": conv.get("扩展需求") or [],
        "生成需求": conv.get("生成需求") or [],
        "需求来源": str(conv.get("需求来源") or "cell_speak"),
    }


def _save_spec(pid: str, spec: Dict[str, Any]) -> Path:
    spec = dict(spec)
    spec.setdefault("生成需求", [])
    return llm.write_json(_dir(pid) / "spec.json", {"at": llm.now(), **spec})


def _pool(spec: Dict[str, Any]) -> List[Dict[str, Any]]:
    """核心 / 分需求 / 其它需求 / 扩展需求 / 生成需求合成一张带层级的表。"""
    rows: List[Dict[str, Any]] = []
    seen = set()

    def add(r: Any, level: int, source: str, sign: str = "",
            parent: str = "") -> None:
        if not isinstance(r, dict):
            return
        rid = str(r.get("id") or "").strip()
        if not rid or rid in seen:
            return
        seen.add(rid)
        rows.append({
            "id": rid,
            "名称": str(r.get("名称") or rid),
            "说明": str(r.get("说明") or ""),
            "标注": str(r.get("标注") or ""),
            "相关性": sign or _sign(r),
            "达成标准": str(r.get("达成标准") or r.get("达成") or ""),
            "失败标准": str(r.get("失败标准") or r.get("失败") or ""),
            "层级": level,
            "层级名": (str(r.get("标注")) if source == "生成需求" and r.get("标注")
                     else LEVEL_NAMES[level]),
            "来源": source,
            "父": parent or str(r.get("上级需求") or ""),
        })

    base = [r for r in spec.get("需求") or [] if isinstance(r, dict)]
    cores = [r for r in base if "核心" in str(r.get("标注") or "")] or base[:1]
    for i, r in enumerate(cores):
        # 核心只留 1 条；其余原核心降为分需求，继续参与筛选
        add(r, 0 if i == 0 else 1,
            "核心需求" if i == 0 else "分需求",
            "" if i == 0 else "正相关")
    for r in base:
        if any(r is c for c in cores):
            continue
        add(r, 2, "其它需求")
    subs = spec.get("分需求")
    if isinstance(subs, dict):
        for k in ("正相关", "负相关"):
            for r in subs.get(k) or []:
                add(r, 1, "分需求", k)
    elif isinstance(subs, list):
        for r in subs:
            add(r, 1, "分需求", _sign(r) if isinstance(r, dict) else "")
    for r in spec.get("环境规则") or []:
        add(r, 2, "环境规则")
    for r in spec.get("其它需求") or []:
        add(r, 2, "其它需求")
    for r in spec.get("扩展需求") or []:
        add(r, 3, "扩展需求")
    for r in spec.get("生成需求") or []:
        tag = str((r or {}).get("标注") or "")
        lv = 1 if "分需求" in tag else (2 if ("调配" in tag or "交互" in tag) else 3)
        add(r, lv, "生成需求", _sign(r), str((r or {}).get("上级需求") or ""))
    for r in rows:
        # 生成需求是具体结论，不再当模板；模板只来自 finish.json 的原始需求
        r["实例化"] = bool(r["层级"] != 0 and r["来源"] != "生成需求"
                        and _is_template(r))
    return rows


# ---------------------------------------------------------------- 状态机
def _blank() -> Dict[str, Any]:
    return {"状态": "候选", "尝试": 0, "满足": 0, "不满足": 0, "有证据": 0,
            "完成度": 0.0, "依据": "", "尝试方案": "", "转创建": False,
            "命中": 0, "无证据": 0, "创建序号": 0, "最近命中": 0,
            "验证": "未验证", "验证方式": "", "验证依据": "", "验证序号": 0}


def _load(pid: str, pool: List[Dict[str, Any]]) -> Tuple[Dict[str, Dict[str, Any]], int]:
    obj = llm.read_json(_dir(pid) / "dual_state.json") or {}
    old = obj.get("需求") if isinstance(obj.get("需求"), dict) else {}
    states: Dict[str, Dict[str, Any]] = {}
    for r in pool:
        st = _blank()
        st.update({k: v for k, v in (old.get(r["id"]) or {}).items()
                   if k in st})
        states[r["id"]] = st
    # 生成需求补记创建序号，给「连续未命中」筛选留出观察期
    for r in pool:
        if r.get("来源") == "生成需求" and not states[r["id"]].get("创建序号"):
            states[r["id"]]["创建序号"] = int(obj.get("序号") or 0) or 1
    return states, int(obj.get("序号") or 0)


def _save(pid: str, states: Dict[str, Dict[str, Any]], seq: int) -> None:
    llm.write_json(_dir(pid) / "dual_state.json",
                   {"at": llm.now(), "序号": seq, "需求": states})


# ---------------------------------------------------------------- E1 匹配
def _match(pool: List[Dict[str, Any]], states: Dict[str, Dict[str, Any]],
           info: Any) -> List[Dict[str, Any]]:
    """核心默认；正相关默认；负相关 / 其它 / 扩展 / 生成由信息命中。"""
    explicit = _explicit(info)
    out = []
    for r in pool:
        st = states[r["id"]]
        # 核心是持续目标，已完成也继续参与；其它需求完成后不再重复匹配
        if st["状态"] in DONE and r["层级"] != 0:
            continue
        why = ""
        if r["id"] in explicit:
            why = "信息显式给出"
        elif r["层级"] == 0:
            why = "核心需求默认执行"
        elif r["层级"] == 1 and r["相关性"] != "负相关":
            why = "正相关默认执行"
        else:
            words = _hit(info, r)
            if words:
                why = "信息命中：%s" % "、".join(words)
        if not why:
            continue
        x = dict(r)
        x["匹配依据"] = why
        st["命中"] += 1
        if st["状态"] == "候选":
            st["状态"] = "激活"
        out.append(x)
    out.sort(key=lambda x: (x["层级"], 0 if x["相关性"] != "负相关" else 1, x["id"]))
    return out


# ---------------------------------------------------------------- E2 判定
def _judge_rows(rows: List[Dict[str, Any]], info: Any, model: str,
                use_llm: bool, summary: str = "") -> Dict[str, Dict[str, str]]:
    """判一条信息；返回 id → {结论, 依据}。"""
    got = _explicit(info)
    if got:
        return {r["id"]: got[r["id"]] for r in rows if r["id"] in got}
    if not use_llm or not _llm_alive():
        return {}
    user = json.dumps({
        "前面执行总结": summary,
        "信息": info,
        "需求": [{k: r[k] for k in ("id", "名称", "达成标准", "失败标准", "相关性")}
                 for r in rows],
    }, ensure_ascii=False, indent=2)
    user += ("\n\n请逐条给出判定；信息没有证据的需求填「无证据」。"
             "前面的执行总结只作背景，当前判定仍只依据当前信息的证据。")

    def _v(o) -> List[str]:
        return [] if isinstance(o.get("判定"), list) else ["缺 判定 数组"]

    try:
        obj, _ = llm.ask_json(INFO_SYSTEM, user, validate=_v, model=model,
                              attempts=1, timeout=300, title="双通道·信息判定")
    except Exception:                                           # noqa: BLE001
        return {}
    out: Dict[str, Dict[str, str]] = {}
    for x in obj.get("判定") or []:
        if not isinstance(x, dict) or not x.get("id"):
            continue
        st = run_simple._status(x.get("结论"))
        out[str(x["id"])] = {
            "结论": "满足" if st == "满足" else ("不满足" if st == "不满足" else "无证据"),
            "依据": str(x.get("依据") or "")}
    return out


def _apply(states: Dict[str, Dict[str, Any]], rows: List[Dict[str, Any]],
           got: Dict[str, Dict[str, str]], seq: int = 0
           ) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """把判定结果落到状态机；返回（已完成, 未完成）。"""
    done, todo = [], []
    for r in rows:
        st = states[r["id"]]
        if r.get("实例化"):
            st["状态"] = "模板"
            st["依据"] = "由需求实例承载，例如吃掉食物(x,y)"
            st["验证"] = "未验证"
            st["验证方式"] = "由实例承载"
            continue
        x = got.get(r["id"])
        if not x or x.get("结论") == "无证据":
            st["无证据"] += 1
            continue
        st["有证据"] += 1
        st["验证"] = "已验证"
        st["验证方式"] = "实机信息"
        st["验证依据"] = str(x.get("依据") or "")
        st["验证序号"] = seq
        if x["结论"] == "满足":
            st["满足"] += 1
            st["尝试"] = 0
            st["转创建"] = False
            if r["层级"] == 0:
                # 核心是「越多越好」的持续目标，不落成已完成
                st["状态"] = "激活"
            else:
                st["状态"] = "完成"
        else:
            st["不满足"] += 1
            if _sign(r) == "负相关":
                # 负面事件真的出现，说明这条负相关需求和核心目标确实反向
                st["验证依据"] = "负面事件出现：%s" % (x.get("依据") or "")
            if r["层级"] == 0:
                st["状态"] = "激活"
            else:
                st["状态"] = "未完成"
        st["完成度"] = round(st["满足"] / max(1, st["有证据"]), 3)
        st["依据"] = x.get("依据") or ""
        if r["层级"] == 0:
            continue
        (done if x["结论"] == "满足" else todo).append(
            {"id": r["id"], "名称": r["名称"], "结论": x["结论"],
             "达成标准": r["达成标准"], "依据": st["依据"]})
    return done, todo


# ---------------------------------------------------------------- E3 尝试
def _attempt_plans(todo: List[Dict[str, Any]], info: Any, model: str,
                   use_llm: bool, summary: str = "") -> Dict[str, Dict[str, str]]:
    if not todo or not use_llm or not _llm_alive():
        return {}
    user = json.dumps({"前面执行总结": summary, "信息": info,
                       "未完成需求": [{k: r.get(k) for k in ("id", "名称", "达成标准", "失败标准")}
                                  for r in todo]}, ensure_ascii=False, indent=2)
    user += "\n\n请逐条给一次尝试方案；可参考前面的执行总结，避免重复无效做法。"
    try:
        obj, _ = llm.ask_json(ATTEMPT_SYSTEM, user, model=model, attempts=1,
                              timeout=300, title="双通道·需求尝试")
    except Exception:                                           # noqa: BLE001
        return {}
    out = {}
    for x in obj.get("尝试") or []:
        if isinstance(x, dict) and x.get("id"):
            out[str(x["id"])] = {"方案": str(x.get("方案") or ""),
                                 "验证点": str(x.get("验证点") or "")}
    return out


def _attempt(states: Dict[str, Dict[str, Any]], todo: List[Dict[str, Any]],
             info: Any, model: str, use_llm: bool,
             max_attempts: int, summary: str = "") -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """未完成需求启动尝试；超限记失败并转创建。"""
    plans = _attempt_plans(todo, info, model, use_llm, summary)
    tried, failed = [], []
    for r in todo:
        st = states[r["id"]]
        st["尝试"] += 1
        p = plans.get(r["id"]) or {"方案": "补充信息后重新执行：%s" % r["名称"],
                                   "验证点": r["达成标准"] or "看该需求对应字段"}
        st["尝试方案"] = "%s（验证点：%s）" % (p["方案"], p["验证点"])
        if st["尝试"] > max_attempts:
            st["状态"] = "失败"
            st["转创建"] = True
            failed.append({"id": r["id"], "名称": r["名称"],
                           "尝试次数": st["尝试"]})
        else:
            st["状态"] = "尝试中"
        tried.append({"id": r["id"], "名称": r["名称"], "尝试次数": st["尝试"],
                      "状态": st["状态"], "方案": st["尝试方案"]})
    return tried, failed


# ---------------------------------------------------------------- C 通道
def _new_project_rows(info: Any) -> List[Dict[str, Any]]:
    """新项目：先立核心，再围绕核心生成正相关 / 负相关需求（规则兜底）。

    分需求不能复述核心名称，要写成能被后续信息单独验证的行为或结果。
    """
    raw = _info_text(info).replace("\n", " ").strip()
    txt = re.sub(r"^[^：:]{1,14}[：:]\s*", "", raw)[:60] or "新项目"
    base = {"类型": "分需求", "上级需求": "C1", "依据": "首次创建（新项目）"}

    def row(sign: str, name: str, desc: str, ok: str, bad: str) -> Dict[str, Any]:
        return dict(base, **{"相关性": sign, "名称": name, "说明": desc,
                             "达成标准": ok, "失败标准": bad})

    rows = [{
        "类型": "核心需求",
        "相关性": "正相关",
        "名称": "项目核心目标：%s" % txt,
        "说明": "项目开始时还没有需求，由首条信息建立核心需求。",
        "达成标准": "后续信息持续证明「%s」在推进。" % txt,
        "失败标准": "后续信息长期与目标无关，或没有任何进展。",
        "依据": "首次创建（新项目）",
    }]
    t = raw
    if any(k in t for k in ("贪吃蛇", "蛇", "食物", "得分")):
        rows += [
            row("正相关", "持续吃到食物，得分稳步增长",
                "围绕核心目标，把进食和得分增长拆成可验证需求。",
                "后续信息中食物被吃掉，得分增加。",
                "得分长期不增长，或连续多条信息没有吃到食物。"),
            row("正相关", "保持移动方向正确，减少无效移动",
                "让移动持续靠近食物，避免来回摆动。",
                "后续信息中蛇头与食物的距离缩短。",
                "蛇头反复远离食物或原地打转。"),
            row("负相关", "避免墙面碰撞",
                "把撞墙作为负相关事件单独监控。",
                "后续信息中前方不是墙，且没有发生撞墙。",
                "信息中出现撞墙或游戏结束。"),
            row("负相关", "避免自身碰撞",
                "把撞到自身作为负相关事件单独监控。",
                "后续信息中前方不是身体，且没有发生自撞。",
                "信息中出现撞到自身。"),
        ]
    elif any(k in t for k in ("订单", "投放", "接单", "客户")):
        rows += [
            row("正相关", "持续完成订单，保持产出",
                "把订单完成情况拆成可验证需求。",
                "后续信息中订单被正常处理或完成。",
                "订单长期没有进展或积压。"),
            row("正相关", "缩短订单处理时间",
                "关注处理效率，避免订单等待。",
                "后续信息中处理时长下降。",
                "处理时长持续上升。"),
            row("负相关", "避免订单超时",
                "把超时作为负相关事件单独监控。",
                "后续信息中没有出现超时或长时间停滞。",
                "信息中出现订单超时。"),
            row("负相关", "避免订单异常",
                "把异常 / 报错作为负相关事件单独监控。",
                "后续信息中没有出现异常或错误。",
                "信息中出现异常、报错或失败。"),
        ]
    elif any(k in t for k in ("成本", "费用", "预算")):
        rows += [
            row("正相关", "持续控制成本在预算内",
                "把成本控制拆成可验证需求。",
                "后续信息中成本没有超过预算。",
                "成本持续超过预算。"),
            row("正相关", "保持成本数据可见",
                "关注成本记录是否完整。",
                "后续信息中成本数据完整可查。",
                "成本数据缺失或无法核对。"),
            row("负相关", "避免成本超支",
                "把超支作为负相关事件单独监控。",
                "后续信息中没有出现超支。",
                "信息中出现成本超支。"),
            row("负相关", "避免成本异常",
                "把异常费用作为负相关事件单独监控。",
                "后续信息中没有异常费用。",
                "信息中出现异常费用或报错。"),
        ]
    else:
        rows += [
            row("正相关", "持续推进核心目标并保持可见进展",
                "把核心目标拆成能单独观察的推进结果。",
                "后续信息中能看到与核心目标一致的新结果。",
                "连续多条信息没有推进迹象。"),
            row("正相关", "保持关键指标持续改善",
                "关注核心指标的变化趋势。",
                "后续信息中关键指标向好的方向变化。",
                "关键指标长期不变或变差。"),
            row("负相关", "避免核心指标停滞",
                "把停滞作为负相关事件单独监控。",
                "后续信息中核心指标保持变化。",
                "信息中出现停滞或长期没有进展。"),
            row("负相关", "避免执行异常",
                "把执行异常作为负相关事件单独监控。",
                "后续信息中没有报错、异常或中断。",
                "信息中出现执行异常或报错。"),
        ]
    return rows


def _create_reqs(pid: str, spec: Dict[str, Any], pool: List[Dict[str, Any]],
                 states: Dict[str, Dict[str, Any]], info: Any,
                 failed: List[Dict[str, Any]], model: str,
                 use_llm: bool,
                 focus: Optional[Dict[str, Any]] = None,
                 kind: str = "") -> List[Dict[str, Any]]:
    """C1–C3：主需求 → 分需求 / 内部调配 / 交互需求。

    focus：执行中确认未完成的需求实例；创建通道围绕它分析并生成分需求。
    kind：创建场景（新项目 / 执行错误 / 需求相互作用），决定兜底生成方式。
    """
    core = [r for r in pool if r["层级"] == 0]
    if use_llm and _llm_alive():
        user = json.dumps({
            "项目描述": spec.get("项目描述"),
            "主需求": [{k: r.get(k) for k in ("id", "名称", "达成标准", "失败标准")}
                     for r in core],
            "已验证分需求": [{k: r.get(k) for k in ("id", "名称", "达成标准")}
                        for r in pool if r["层级"] == 1
                        and states[r["id"]]["有证据"] > 0],
            "已有需求": [r["名称"] for r in pool],
            "执行失败": failed,
            "待分析需求实例": focus or {},
            "创建场景": kind,
            "新信息": info,
        }, ensure_ascii=False, indent=2)
        if not core:
            user += ("\n\n当前项目还没有核心需求。请先创建 1 条核心需求，"
                     "再围绕它生成至少 2 条正相关、2 条负相关分需求；"
                     "分需求名称不能复述核心需求，要写成能单独验证的行为或结果。")
        if focus:
            user += ("\n\n执行通道已确认需求实例 %s（%s）未完成，请针对它分析并生成 1~3 条"
                     "可被后续信息验证的分需求。" % (focus.get("id"), focus.get("名称")))
        if kind == "执行错误":
            user += "\n\n本次是执行错误场景：请生成修复该错误的可验证分需求。"
        elif kind == "需求相互作用":
            user += ("\n\n本次是需求相互作用场景：请生成内部调配或交互需求，"
                     "协调多个需求之间的作用关系。")
        user += "\n\n请输出创建需求。"
        try:
            obj, _ = llm.ask_json(CREATE_SYSTEM, user, model=model, attempts=1,
                                  timeout=300, title="双通道·需求创建")
            rows = [r for r in obj.get("创建") or [] if isinstance(r, dict)]
        except Exception:                                       # noqa: BLE001
            rows = []
    else:
        rows = []

    if not rows:
        raw = _info_text(info).replace("\n", " ").strip()
        txt = re.sub(r"^[^：:]{1,14}[：:]\s*", "", raw)[:60]
        if focus:
            name = str(focus.get("名称") or "")
            rows = [{
                "类型": "分需求",
                "相关性": "正相关",
                "上级需求": str(focus.get("模板") or (core[0]["id"] if core else "")),
                "名称": "推进：%s" % name,
                "说明": "需求实例 %s 已确认未完成，拆成可验证的推进分需求。" % focus.get("id"),
                "达成标准": "后续信息能证明「%s」完成。" % name,
                "失败标准": "连续多条信息仍未推进「%s」。" % name,
                "依据": "未完成实例 %s" % focus.get("id"),
            }]
        elif not core:
            # 新项目：核心 + 围绕核心的正相关 / 负相关需求
            rows = _new_project_rows(info)
        elif kind == "执行错误":
            rows = [{
                "类型": "分需求",
                "相关性": "正相关",
                "上级需求": core[0]["id"],
                "名称": "修复执行错误：%s" % (txt or "执行错误"),
                "说明": "执行通道检测到执行错误，创建修复分需求。",
                "达成标准": "后续信息中该错误不再出现，目标动作正常完成。",
                "失败标准": "同一执行错误连续出现。",
                "依据": "执行错误：%s" % (txt or "未知错误"),
            }]
        elif kind == "需求相互作用":
            rows = [{
                "类型": "内部调配",
                "相关性": "正相关",
                "上级需求": core[0]["id"],
                "名称": "协调需求作用：%s" % (txt or "需求相互作用"),
                "说明": "需求之间出现相互作用，创建内部调配需求协调彼此影响。",
                "达成标准": "后续信息中相关需求的作用不再冲突，联动结果符合核心目标。",
                "失败标准": "冲突或相互干扰持续出现。",
                "依据": "需求相互作用：%s" % (txt or "相互作用"),
            }]
        else:
            rows = [{
                "类型": "分需求",
                "相关性": "正相关",
                "上级需求": core[0]["id"],
                "名称": "信息待落实：%s" % (txt or "新信息"),
                "说明": "由信息直接生成，需在后续信息中验证是否达成。",
                "达成标准": "信息所述目标在订单 / 执行记录中有对应结果。",
                "失败标准": "信息所述目标未体现，或同类问题反复出现。",
                "依据": "规则生成（模型未启用）",
            }]

    core_id = core[0]["id"] if core else "C1"
    used = {str(r.get("id")) for r in pool}
    n = max([int(x[1:]) for x in used if re.fullmatch(r"G\d+", x)] or [0])
    out, idx = [], 0
    for r in rows:
        idx += 1
        typ = str(r.get("类型") or "分需求")
        if "核心" in typ and not core:
            rid, level, tag = "C1", 0, "核心需求"
        else:
            n += 1
            rid = "G%d" % n
            level = 1 if "分需求" in typ else (2 if ("调配" in typ or "交互" in typ) else 3)
            tag = typ
        out.append({
            "id": rid,
            "名称": str(r.get("名称") or "生成需求 %d" % idx),
            "说明": str(r.get("说明") or ""),
            "标注": tag,
            "相关性": str(r.get("相关性") or ("正相关" if level == 0 else "")),
            "上级需求": "" if level == 0 else str(r.get("上级需求") or core_id),
            "达成标准": str(r.get("达成标准") or ""),
            "失败标准": str(r.get("失败标准") or ""),
            "依据": str(r.get("依据") or ""),
            "层级": level,
            "层级名": tag or LEVEL_NAMES[level],
            "来源": "生成需求",
        })
    return out


def _verify_new(pid: str, spec: Dict[str, Any], pool: List[Dict[str, Any]],
                states: Dict[str, Dict[str, Any]], news: List[Dict[str, Any]],
                model: str, use_llm: bool) -> Tuple[List[Dict[str, Any]],
                                                   List[Dict[str, Any]]]:
    """C4：验证新需求是否符合主需求 / 已验证分需求。"""
    if not news:
        return [], []
    if use_llm and _llm_alive():
        user = json.dumps({
            "主需求": [{k: r.get(k) for k in ("id", "名称", "达成标准")}
                     for r in pool if r["层级"] == 0],
            "已验证需求": [{k: r.get(k) for k in ("id", "名称", "达成标准")}
                        for r in pool if states[r["id"]]["有证据"] > 0],
            "新需求": news,
        }, ensure_ascii=False, indent=2)
        user += "\n\n请逐条校验。"
        try:
            obj, _ = llm.ask_json(VERIFY_SYSTEM, user, model=model, attempts=1,
                                  timeout=300, title="双通道·新需求校验")
            got = {str(x.get("id")): x for x in obj.get("验证") or []
                   if isinstance(x, dict)}
        except Exception:                                       # noqa: BLE001
            got = {}
    else:
        got = {}
    ok, bad = [], []
    for r in news:
        x = got.get(r["id"]) or {}
        verdict = "符合" if (not x or "不符合" not in str(x.get("结论"))) else "不符合"
        row = dict(r)
        row["校验结论"] = verdict
        row["校验关联"] = str(x.get("关联") or "")
        row["校验依据"] = str(x.get("依据") or ("模型未启用，按主需求直接入池"))
        (ok if verdict == "符合" else bad).append(row)
    return ok, bad


# ---------------------------------------------------------------- 主流程
def _coord(v: Any) -> str:
    if isinstance(v, (list, tuple)) and len(v) >= 2:
        return "%s,%s" % (v[0], v[1])
    if isinstance(v, str):
        m = re.match(r"^\s*\(?\s*(-?\d+)\s*[,，]\s*(-?\d+)\s*\)?\s*$", v)
        if m:
            return "%s,%s" % m.groups()
    return ""


def _entities(info: Any) -> Dict[str, Any]:
    """从信息里取食物、蛇头、得分；没有的字段不写。"""
    text = _CHECK_BLOCK.sub(" ", _info_text(info))
    cur: Dict[str, Any] = {}
    m = _FOOD_RE.search(text)
    if m:
        cur["食物"] = "%s,%s" % m.groups()
    m = _HEAD_RE.search(text)
    if m:
        cur["蛇头"] = "%s,%s" % m.groups()
    m = _SCORE_RE.search(text)
    if m:
        cur["得分"] = int(m.group(1))
    if isinstance(info, dict):
        for k in ("食物", "食物坐标", "food"):
            if k in info:
                c = _coord(info[k])
                if c:
                    cur["食物"] = c
        for k in ("蛇头", "蛇头坐标", "head"):
            if k in info:
                c = _coord(info[k])
                if c:
                    cur["蛇头"] = c
        for k in ("得分", "score"):
            if k in info:
                try:
                    cur["得分"] = int(info[k])
                except (TypeError, ValueError):
                    pass
    return cur


def _risks(info: Any) -> Tuple[Dict[str, str], bool]:
    """识别「快撞墙 / 快撞自己」；返回 {危险: 预警|发生} 和是否有空间字段。"""
    text = _CHECK_BLOCK.sub(" ", _info_text(info))
    out: Dict[str, str] = {}

    def put(typ: str, level: str) -> None:
        if out.get(typ) != "发生":
            out[typ] = level

    spatial = bool(re.search(
        r"(?:前方|下一步|正前方|离墙|距墙|距离墙壁|距离身体|离身体|危险)", text))
    if re.search(r"(?:前方|下一步|正前方)[^，。；\n]{0,10}(?:墙|墙壁|墙面)", text):
        put("撞墙", "预警")
    m = re.search(r"(?:离墙|距墙|距离墙壁|到墙距离)\s*[=:：]\s*(\d+)", text)
    if m and int(m.group(1)) <= 1:
        put("撞墙", "预警")
    if any(k in text for k in ("即将撞墙", "快撞墙", "马上撞墙",
                               "快要碰到墙壁", "快碰到墙", "即将碰到墙")):
        put("撞墙", "预警")
    if re.search(r"(?:前方|下一步|正前方)[^，。；\n]{0,10}(?:身体|自身)", text):
        put("撞自身", "预警")
    m = re.search(r"(?:距离身体|离身体|到身体距离)\s*[=:：]\s*(\d+)", text)
    if m and int(m.group(1)) <= 1:
        put("撞自身", "预警")
    if any(k in text for k in ("即将撞到自己", "快撞到自己", "马上撞到自己",
                               "快要碰到自己", "即将撞自身", "快撞自身")):
        put("撞自身", "预警")

    if "失败" in text and "撞墙" in text:
        put("撞墙", "发生")
    if "失败" in text and any(k in text for k in ("撞自身", "自撞", "撞到自己")):
        put("撞自身", "发生")
    return out, spatial


def _inst_id(rows: List[Dict[str, Any]], tpl: str) -> str:
    nums = []
    for x in rows:
        if str(x.get("模板")) == tpl:
            m = re.search(r"-(\d+)$", str(x.get("id") or ""))
            if m:
                nums.append(int(m.group(1)))
    return "%s-%d" % (tpl, (max(nums) if nums else 0) + 1)


def _inst_update(pid: str, seq: int, info: Any) -> Dict[str, Any]:
    """用前后两条信息维护需求实例：新食物生成未完成需求，吃到后判完成。"""
    path = _dir(pid) / "instances.json"
    old = llm.read_json(path) if path.exists() else {}
    obj = old if isinstance(old, dict) else {}
    rows = obj.get("实例") if isinstance(obj.get("实例"), list) else []
    prev = obj.get("上一条") if isinstance(obj.get("上一条"), dict) else {}
    cur = _entities(info)
    text = _CHECK_BLOCK.sub(" ", _info_text(info))
    new: List[Dict[str, Any]] = []
    done: List[Dict[str, Any]] = []
    failed: List[Dict[str, Any]] = []
    score_up = (cur.get("得分") is not None and prev.get("得分") is not None
                and cur["得分"] > prev["得分"])
    over = ("失败" in text and "未失败" not in text) or "游戏结束" in text
    risks, spatial = _risks(info)
    used = False
    for x in rows:
        if x.get("状态") != "未完成" or x.get("危险"):
            continue
        target = str(x.get("目标") or "")
        if score_up and not used:
            x["状态"] = "完成"
            x["依据"] = "得分 %s→%s，食物%s已被吃掉" % (
                prev.get("得分"), cur.get("得分"), target)
            x["更新序号"] = seq
            done.append(x)
            used = True
            continue
        if cur.get("蛇头") and cur["蛇头"] == target:
            x["状态"] = "完成"
            x["依据"] = "蛇头到达食物%s" % target
            x["更新序号"] = seq
            done.append(x)
            continue
        if cur.get("食物") == target:
            x["依据"] = "食物仍在%s，尚未吃到" % target
        elif cur.get("食物"):
            x["依据"] = "食物已从%s变为%s，等待得分确认" % (target, cur["食物"])
        else:
            x["依据"] = "当前信息没有食物坐标"
        x["更新序号"] = seq
        x["尝试"] = int(x.get("尝试") or 0) + 1

    # 危险实例：预警时保持未完成，远离后完成，真发生则失败
    for x in rows:
        if x.get("状态") != "未完成" or not x.get("危险"):
            continue
        typ = x["危险"]
        level = risks.get(typ)
        if level == "发生":
            x["状态"] = "失败"
            x["依据"] = "危险已经发生：%s" % typ
            failed.append(x)
        elif level == "预警":
            x["依据"] = "危险仍在：%s" % typ
            x["尝试"] = int(x.get("尝试") or 0) + 1
        elif spatial:
            x["状态"] = "完成"
            x["依据"] = "已远离%s" % typ
            done.append(x)
        else:
            x["依据"] = "当前信息没有空间字段，保持未完成"
        x["更新序号"] = seq

    if over and not score_up:
        for x in rows:
            if x.get("状态") == "未完成":
                x["状态"] = "失败"
                x["依据"] = ("本局结束，危险未解除" if x.get("危险")
                            else "本局结束，目标%s未完成" % x.get("目标"))
                x["更新序号"] = seq
                failed.append(x)

    food = cur.get("食物")
    if food:
        open_targets = {str(x.get("目标")) for x in rows if x.get("状态") == "未完成"}
        seen = any(str(x.get("目标")) == food for x in rows)
        if food not in open_targets and (prev.get("食物") != food or not seen):
            inst = {"id": _inst_id(rows, "B1"), "模板": "B1",
                    "名称": "吃掉食物(%s)" % food, "目标": food,
                    "状态": "未完成", "创建序号": seq, "更新序号": seq,
                    "尝试": 0, "已分析": False,
                    "依据": "信息出现食物%s，生成未完成需求" % food}
            rows.append(inst)
            new.append(inst)

    # 新危险：预警生成未完成负需求，已经发生则生成失败记录
    for typ, level in risks.items():
        if any(x.get("危险") == typ and x.get("状态") == "未完成" for x in rows):
            continue
        if any(x.get("危险") == typ and x.get("更新序号") == seq for x in rows):
            continue
        st = "未完成" if level == "预警" else "失败"
        inst = {"id": _inst_id(rows, "B4"), "模板": "B4", "类型": "负相关",
                "危险": typ,
                "名称": "不要撞到%s" % ("墙" if typ == "撞墙" else "自己"),
                "状态": st, "创建序号": seq, "更新序号": seq, "尝试": 0,
                "依据": ("检测到危险：%s" % typ) if st == "未完成"
                        else ("已经发生：%s" % typ)}
        rows.append(inst)
        (new if st == "未完成" else failed).append(inst)

    obj["实例"] = rows
    obj["上一条"] = cur
    obj["_meta"] = {"pid": pid, "updated_at": llm.now()}
    llm.write_json(path, obj)
    open_rows = [x for x in rows if x.get("状态") == "未完成"]
    open_rows.sort(key=lambda x: (0 if x.get("危险") else 1,
                                  int(x.get("创建序号") or 0)))
    nxt = None
    if open_rows:
        x = open_rows[0]
        nxt = {"id": x["id"], "名称": x["名称"], "层级名": "需求实例",
               "状态": x["状态"], "依据": x.get("依据") or ""}
    pending = [x for x in open_rows
               if not x.get("已分析") and not x.get("危险")][:1]
    return {"新生成": new, "已完成": done, "失败": failed,
            "未完成": open_rows, "待分析": pending, "下一步": nxt,
            "上一条": prev, "当前": cur}


def _inst_mark(pid: str, ids: List[str]) -> None:
    """把已经送入创建通道分析的需求实例标记掉，避免每条信息重复触发。"""
    if not ids:
        return
    path = _dir(pid) / "instances.json"
    obj = llm.read_json(path) if path.exists() else {}
    if not isinstance(obj, dict):
        return
    rows = obj.get("实例") if isinstance(obj.get("实例"), list) else []
    want = {str(x) for x in ids}
    for x in rows:
        if str(x.get("id")) in want:
            x["已分析"] = True
    llm.write_json(path, obj)


def _names_of(obj: Any, out: List[str]) -> None:
    """递归收集需求 JSON 里的名称。"""
    if isinstance(obj, dict):
        if obj.get("名称"):
            out.append(str(obj["名称"]))
        for v in obj.values():
            _names_of(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _names_of(v, out)


def _cross_project(pid: str, names: List[str]) -> List[Dict[str, Any]]:
    """执行完成后，和其它项目已创建的需求做名称匹配。"""
    want = set()
    for n in names:
        if n:
            want |= (_grams(n) - _GENERIC)
    if not want:
        return []
    root = _dir(pid).parent.parent
    out: List[Dict[str, Any]] = []
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        if not d.is_dir() or d.name == pid or d.name.startswith(("_", ".")):
            continue
        cand: List[str] = []
        for f in ("finish.json", "simple/spec.json"):
            p = d / f
            if p.exists():
                _names_of(llm.read_json(p), cand)
        seen = set()
        for c in cand:
            if c in seen:
                continue
            seen.add(c)
            common = want & (_grams(c) - _GENERIC)
            if len(common) >= 2:
                out.append({"项目": d.name, "需求": c,
                            "重合": "、".join(sorted(common)[:4])})
                if len(out) >= 8:
                    return out
    return out


def _brief(out: Dict[str, Any]) -> str:
    """一条信息的执行结果压成一行，作为后续信息的背景。"""
    e = out.get("执行通道") or {}

    def ids(k: str) -> str:
        return "、".join(str(x.get("id")) for x in e.get(k) or []) or "无"

    nxt = out.get("下一步") or {}
    core = out.get("核心") or {}
    inst = out.get("需求实例") or {}
    inst_txt = "实例新%d/完%d/未%d；" % (
        len(inst.get("新生成") or []), len(inst.get("已完成") or []),
        len(inst.get("未完成") or []))
    brief_info = _CHECK_BLOCK.sub(" ", str(out.get("信息") or "")).strip()
    brief_info = brief_info.rstrip("，,；; ")
    cal = out.get("核心校准") or {}
    cal_txt = ("；核心校准 %s/%s" % ("一致" if cal.get("一致") else "不一致",
                                   cal.get("方向") or "")) if cal else ""
    rm = (out.get("筛选") or {}).get("移除") or []
    rm_txt = ("；筛选移除 %d" % len(rm)) if rm else ""
    return ("第%s条 %s：核心%s=%s；%s完成 %s；未完成 %s；失败 %s；下一步 %s%s%s" % (
        out.get("序号"), brief_info[:50],
        core.get("id") or "", core.get("判定") or "无证据", inst_txt,
        ids("已完成"), ids("未完成"), ids("失败"), nxt.get("id") or "无",
        cal_txt, rm_txt))


def _merge_summary(prev: str, out: Dict[str, Any]) -> str:
    """保留最近几条总结，长度有上限，避免后续提示词越滚越大。"""
    s = (str(prev or "").strip() + "\n" + _brief(out)).strip()
    return "\n".join(s.splitlines()[-8:])[-900:]


def _rank_subs(pool: List[Dict[str, Any]],
               states: Dict[str, Dict[str, Any]],
               matched: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """分需求排序：同时看与核心的相关度、完成度、信息命中和紧迫度。"""
    core = next((r for r in pool if r["层级"] == 0), {})
    core_grams = _grams("".join(str(core.get(k) or "")
                                for k in ("名称", "说明", "达成标准")))
    hit = {r["id"]: r for r in matched}
    rows = []
    for r in pool:
        if r["层级"] != 1 or r.get("实例化"):
            continue
        st = states[r["id"]]
        if st["状态"] in DONE + BLOCKED:
            continue
        rel = len(_grams(r["名称"] + r["说明"]) & core_grams)
        info_hit = 1 if (r["id"] in hit and
                         str(hit[r["id"]].get("匹配依据", "")).startswith("信息")) else 0
        urgent = 1 if st["状态"] in ("未完成", "尝试中", "失败") else 0
        score = round(0.35 * min(1.0, rel / 6.0)
                      + 0.35 * float(st["完成度"])
                      + 0.2 * info_hit + 0.1 * urgent, 3)
        rows.append({"id": r["id"], "名称": r["名称"], "相关性": r["相关性"],
                     "状态": st["状态"], "完成度": st["完成度"],
                     "核心相关词": rel, "信息命中": bool(info_hit),
                     "优先分": score})
    rows.sort(key=lambda x: (-x["优先分"], -x["完成度"], x["id"]))
    return rows


def _related(info: Any, pool: List[Dict[str, Any]]) -> bool:
    """信息和任一需求（含已完成/核心）有共同实词，就算被消化过。"""
    text = _CHECK_BLOCK.sub(" ", _info_text(info))
    g = _grams(text)
    for r in pool:
        if (g & (_grams(r["名称"]) | _grams(r.get("说明")))) - _GENERIC:
            return True
    return False


_ERR_WORDS = ("执行错误", "执行失败", "动作失败", "运行错误", "报错", "异常", "失败")
_ERR_NEG = ("未失败", "没有失败", "不会失败", "避免失败", "失败标准")
_INTER_STRONG = ("相互作用", "冲突", "互斥")
_INTER_WEAK = ("调配", "拦截", "闸口", "联动", "协调")


def _exec_error(info: Any) -> str:
    """信息里是否明确出现执行错误 / 动作失败。"""
    t = _CHECK_BLOCK.sub(" ", _info_text(info))
    for w in _ERR_WORDS:
        start = 0
        while True:
            i = t.find(w, start)
            if i < 0:
                break
            pre = t[max(0, i - 4):i]
            if not any(k in pre for k in _ERR_NEG):
                return w
            start = i + len(w)
    return ""


def _interaction(info: Any) -> str:
    """识别需求之间的相互作用：冲突 / 互斥，或多个调配类线索。"""
    t = _CHECK_BLOCK.sub(" ", _info_text(info))
    strong = [w for w in _INTER_STRONG if w in t]
    weak = [w for w in _INTER_WEAK if w in t]
    if not strong and len(weak) < 2:
        return ""
    return "、".join((strong + weak)[:4])


_CORE_NEG = ("避免", "防止", "不要", "减少", "降低", "杜绝", "不出现", "控制风险")


def _calibrate_core(spec: Dict[str, Any],
                    pool: List[Dict[str, Any]]) -> Dict[str, Any]:
    """校验核心需求与项目描述是否一致，并判定核心是正相关还是负相关。"""
    core = next((r for r in pool if r["层级"] == 0), None)
    if not core:
        return {}
    desc = str(spec.get("项目描述") or spec.get("总目标") or "")
    name = str(core.get("名称") or "")
    text = " ".join([name, str(core.get("说明") or ""),
                    str(core.get("达成标准") or "")])
    direction = "负相关" if any(w in text for w in _CORE_NEG) else "正相关"
    desc_dir = "负相关" if any(w in desc for w in _CORE_NEG) else "正相关"
    overlap = sorted((_grams(name) & _grams(desc)) - _GENERIC)
    if not desc:
        consistent, reason = True, "项目描述为空，跳过一致性比对"
    elif overlap:
        consistent = direction == desc_dir
        reason = "与描述重合：%s" % "、".join(overlap[:5])
        if not consistent:
            reason += "；核心方向=%s，描述方向=%s" % (direction, desc_dir)
    else:
        consistent = direction == desc_dir
        reason = "核心与描述没有共同实词"
        if not consistent:
            reason += "；核心方向=%s，描述方向=%s" % (direction, desc_dir)
    return {"核心": core["id"], "名称": name, "方向": direction,
            "描述方向": desc_dir, "一致": consistent, "依据": reason,
            "重合词": overlap[:6]}


def _sim(a: Any, b: Any) -> float:
    """需求名称相似度：用共同二元组占较短一方的比例。"""
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / min(len(ga), len(gb))


_SCENARIO_EVENTS = {
    "碰撞": "场景模拟：已经发生碰撞，游戏结束",
    "越界": "场景模拟：已经越界，游戏结束",
    "反向": "场景模拟：已经反向掉头",
    "停滞": "场景模拟：核心指标停滞，没有进展",
    "超时": "场景模拟：订单已经超时",
    "异常": "场景模拟：执行报错，出现异常",
    "投诉": "场景模拟：出现投诉",
    "返修": "场景模拟：出现返修",
    "纠纷": "场景模拟：出现纠纷",
    "取消": "场景模拟：订单被取消",
    "拒绝": "场景模拟：请求被拒绝",
    "卡住": "场景模拟：流程卡住",
    "缺失": "场景模拟：数据缺失",
    "错配": "场景模拟：数据错配",
    "不一致": "场景模拟：数据不一致",
    "无法": "场景模拟：无法继续执行",
}


def _scenario(r: Dict[str, Any]) -> str:
    """为负相关需求生成一个可验证的模拟场景。"""
    name = str(r.get("名称") or "")
    if "墙" in name:
        return "场景模拟：蛇头前方=墙，已经撞墙，游戏结束"
    if any(k in name for k in ("自身", "自己", "身体")):
        return "场景模拟：蛇头前方=身体，已经撞到自身，游戏结束"
    if "越界" in name or "边界" in name:
        return "场景模拟：蛇头位于边界，已经越界，游戏结束"
    for key, text in _SCENARIO_EVENTS.items():
        if key in name:
            return text
    return ""


_POS_OK = ("成功", "恢复", "正常", "未撞", "没有撞", "前方=空", "游戏继续",
           "通过", "不再冲突", "已协调", "已修复", "不再报错", "完成")


def _pos_scenario(r: Dict[str, Any]) -> Tuple[str, str]:
    """为执行错误 / 相互作用产生的正需求生成「修复 / 协调」验证场景。"""
    name = str(r.get("名称") or "")
    if "执行错误" in name or "修复" in name:
        return ("场景模拟：执行错误已修复，移动动作成功，蛇头前方=空，"
                "游戏继续，得分增长", "修复")
    if any(k in name for k in ("协调需求作用", "相互作用", "冲突", "调配")):
        return ("场景模拟：相关需求已协调，成本监控与项目调配不再冲突，"
                "调配请求通过成本闸口", "协调")
    return ("", "")


def _verify_generated(pool: List[Dict[str, Any]],
                      states: Dict[str, Dict[str, Any]],
                      seq: int) -> List[Dict[str, Any]]:
    """用特定场景验证生成需求：

    * 负相关：负面事件出现 ⇒ 确认和核心目标反向；
    * 执行错误：修复后动作成功 ⇒ 确认该修复需求可验证；
    * 相互作用：协调后不再冲突 ⇒ 确认该调配需求可验证。
    """
    out: List[Dict[str, Any]] = []
    for r in pool:
        if r.get("来源") != "生成需求" or r["层级"] == 0:
            continue
        st = states[r["id"]]
        if st.get("验证") == "已验证":
            continue
        if _sign(r) == "负相关":
            sc, kind = _scenario(r), "负相关"
            words = _neg_hit(sc, r) if sc else []
        else:
            sc, kind = _pos_scenario(r)
            words = [k for k in _POS_OK if sc and k in sc] if sc else []
        if not sc or not words:
            continue
        st["验证"] = "已验证"
        st["验证方式"] = "模拟场景（%s）" % kind
        st["验证依据"] = sc
        st["验证序号"] = seq
        out.append({"id": r["id"], "名称": r["名称"], "类型": kind,
                    "场景": sc, "命中": words})
    return out


def _prune(pid: str, spec: Dict[str, Any], pool: List[Dict[str, Any]],
           states: Dict[str, Dict[str, Any]], seq: int) -> List[Dict[str, Any]]:
    """淘汰验证失败的生成需求：重复、过于相似、缺少达成标准。"""
    gens = spec.get("生成需求") or []
    if not gens:
        return []
    key = lambda r: re.sub(r"\s+", "", str((r or {}).get("名称") or ""))
    seen: Dict[str, str] = {}
    refs: List[Tuple[str, str]] = []
    for r in pool:
        if r.get("来源") != "生成需求":
            if key(r):
                seen.setdefault(key(r), r["id"])
            refs.append((r["id"], str(r.get("名称") or "")))
    keep: List[Dict[str, Any]] = []
    removed: List[Dict[str, Any]] = []
    for r in gens:
        rid = str(r.get("id") or "")
        st = states.get(rid) or {}
        k = key(r)
        reason = ""
        if not str(r.get("达成标准") or "").strip():
            reason = "缺少达成标准，无法验证"
        elif k and k in seen:
            reason = "与 %s 重复，相关性不足" % seen[k]
        else:
            sim, who = max([(_sim(r.get("名称"), x), xid) for xid, x in refs] or [(0, "")])
            if sim >= 0.6:
                reason = "与 %s 过于相似（%.0f%%），相关性不足" % (who, sim * 100)
        if reason:
            removed.append({"id": rid, "名称": r.get("名称"), "原因": reason,
                            "序号": seq})
            if st:
                st["验证"] = "验证失败"
            states.pop(rid, None)
        else:
            keep.append(r)
            if k:
                seen.setdefault(k, rid)
            refs.append((rid, str(r.get("名称") or "")))
    if removed:
        spec["生成需求"] = keep
        spec.setdefault("淘汰需求", []).extend(removed)
        _save_spec(pid, spec)
    return removed


def step(pid: str, info: Any, *, model: str = "", max_attempts: int = 2,
         use_llm: bool = True, create: bool = False,
         save: bool = True, mode: str = "",
         summary: str = "") -> Dict[str, Any]:
    """一条信息跑一遍双通道闭环。``mode``：dsh / gpt_api / local。

    ``summary`` 是前面几条信息的执行总结，只作判定与尝试的背景。
    """
    pid = str(pid)
    if mode:
        llm.set_mode(mode)
    model = str(model or llm.QWEN_MODEL)
    llm.use_project(pid)
    spec = _spec_local(pid)
    pool = _pool(spec)
    initial_pool = list(pool)
    states, seq = _load(pid, pool)
    core_check = _calibrate_core(spec, pool)
    for r in pool:
        if r.get("实例化"):
            states[r["id"]]["状态"] = "模板"
    seq += 1

    # 执行通道
    matched = _match(pool, states, info)
    got = _judge_rows(matched, info, model, use_llm, summary)
    done, todo = _apply(states, matched, got, seq)
    tried, failed = _attempt(states, todo, info, model, use_llm, max_attempts,
                             summary=summary)
    # 需求实例：新食物生成未完成需求，吃到后根据前后信息判完成
    inst = _inst_update(pid, seq, info)

    # 创建通道触发条件
    reasons = []
    focus = (inst.get("待分析") or [None])[0]
    err = _exec_error(info)
    inter = _interaction(info)
    if create:
        reasons.append("显式要求创建")
    if failed:
        reasons.append("执行尝试失败：%s" % "、".join(x["id"] for x in failed))
    if err:
        reasons.append("执行错误：%s" % err)
    if inter:
        reasons.append("需求相互作用：%s" % inter)
    if focus:
        reasons.append("需求实例确认未完成：%s %s" % (focus.get("id"),
                                                   focus.get("名称")))
    optional = [r for r in pool if r["层级"] > 0]
    hits = [r for r in matched if str(r["匹配依据"]).startswith("信息")]
    # 有证据的判定、信息命中，或和任一需求（含已完成）相关，都算「信息被消化」
    evidenced = [x for x in got.values() if x.get("结论") != "无证据"]
    absorbed = (bool(hits) or bool(evidenced) or _related(info, pool)
                or bool(inst["新生成"]) or bool(inst["已完成"]))
    if not pool:
        reasons.append("首次创建：还没有需求")
    elif not optional and not any(states[r["id"]]["状态"] in DONE for r in pool):
        reasons.append("首次创建：只有核心需求")
    elif not absorbed and len(_info_text(info)) >= 10 \
            and len(spec.get("生成需求") or []) < 8:
        reasons.append("新信息未命中任何由信息触发的需求")

    news: List[Dict[str, Any]] = []
    accepted: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    verified: List[Dict[str, Any]] = []
    kind = ("新项目" if not initial_pool else
            ("需求实例" if focus else
             ("执行错误" if err else
              ("需求相互作用" if inter else ""))))
    if reasons:
        news = _create_reqs(pid, spec, pool, states, info, failed, model, use_llm,
                            focus=focus, kind=kind)
        accepted, rejected = _verify_new(pid, spec, pool, states, news,
                                         model, use_llm)
        if accepted:
            spec.setdefault("生成需求", [])
            old_ids = {str(r.get("id")) for r in spec["生成需求"]}
            for r in accepted:
                if r["id"] in old_ids:
                    continue
                row = {k: r[k] for k in ("id", "名称", "说明", "标注", "相关性",
                                         "上级需求", "达成标准", "失败标准", "依据")}
                if r.get("层级") == 0 or "核心" in str(r.get("标注") or ""):
                    # 新项目首次创建：核心需求落到「需求」，下一轮才能继续拆解
                    if not spec.get("需求"):
                        spec["需求"] = [row]
                        if not spec.get("项目描述"):
                            spec["项目描述"] = _info_text(info)[:120]
                else:
                    spec["生成需求"].append(row)
            _save_spec(pid, spec)
            pool = _pool(spec)
            for r in pool:
                states.setdefault(r["id"], _blank())
            for r in accepted:
                st = states.get(r["id"])
                if st:
                    # 新核心创建后直接激活；分需求先记为已验证，等信息判定
                    st["状态"] = "激活" if r.get("层级") == 0 else "已验证"
                    st["依据"] = r["校验依据"]
                    st["创建序号"] = seq
            verified = accepted
        if focus:
            _inst_mark(pid, [str(focus.get("id"))])

    # 负相关 / 执行错误 / 相互作用：用特定模拟场景验证
    simulated = _verify_generated(pool, states, seq)
    # 根据执行情况筛掉验证失败（重复 / 过于相似 / 缺标准）的生成需求
    removed = _prune(pid, spec, pool, states, seq)
    if removed:
        pool = _pool(spec)
        for r in pool:
            states.setdefault(r["id"], _blank())
    # 创建 / 筛选后重新校准核心（新项目首条信息在这一步才建出核心）
    core_check = _calibrate_core(spec, pool) or core_check
    if core_check:
        cst = states.get(str(core_check.get("核心")))
        if cst:
            cst["验证"] = "已验证" if core_check.get("一致") else "未验证"
            cst["验证方式"] = "描述比对"
            cst["验证依据"] = core_check.get("依据") or ""
            cst["验证序号"] = seq
        changed = False
        for r in spec.get("需求") or []:
            if str(r.get("id")) == core_check.get("核心") \
                    and r.get("相关性") != core_check.get("方向"):
                r["相关性"] = core_check["方向"]
                changed = True
        if changed:
            _save_spec(pid, spec)
            pool = _pool(spec)

    cross = _cross_project(pid, [str(x.get("名称") or "")
                                 for x in (inst.get("已完成") or [])])
    _save(pid, states, seq)
    rows = [{"id": r["id"], "名称": r["名称"], "层级名": r["层级名"],
             "相关性": r["相关性"], "来源": r["来源"],
             "实例化": r.get("实例化"),
             "状态": states[r["id"]]["状态"], "尝试": states[r["id"]]["尝试"],
             "完成度": states[r["id"]]["完成度"], "依据": states[r["id"]]["依据"],
             "验证": states[r["id"]].get("验证") or "未验证",
             "验证方式": states[r["id"]].get("验证方式") or "",
             "验证依据": states[r["id"]].get("验证依据") or ""}
            for r in pool]
    core_row = next((r for r in pool if r["层级"] == 0), None)
    core_out = None
    if core_row:
        cst, cgot = states[core_row["id"]], got.get(core_row["id"]) or {}
        core_out = {"id": core_row["id"], "名称": core_row["名称"],
                    "达成标准": core_row["达成标准"],
                    "状态": cst["状态"], "完成度": cst["完成度"],
                    "验证": cst.get("验证") or "未验证",
                    "验证方式": cst.get("验证方式") or "",
                    "判定": cgot.get("结论") or "无证据",
                    "依据": cgot.get("依据") or ""}
    out = {
        "ok": True, "序号": seq, "信息": str(info)[:300],
        "执行通道": {
            "匹配": [{"id": r["id"], "名称": r["名称"], "依据": r["匹配依据"]}
                   for r in matched],
            "判定": [{"id": r["id"], **got[r["id"]]} for r in matched
                   if r["id"] in got],
            "已完成": done, "未完成": todo, "尝试": tried, "失败": failed,
        },
        "创建通道": {
            "触发": bool(reasons), "原因": reasons,
            "场景": kind,
            "初始建立": ([{"id": r["id"], "名称": r["名称"], "层级名": r["层级名"]}
                       for r in initial_pool] if seq == 1 else []),
            "待分析": [{"id": x.get("id"), "名称": x.get("名称"),
                      "模板": x.get("模板"), "状态": x.get("状态"),
                      "依据": x.get("依据")}
                     for x in inst.get("待分析") or []],
            "新需求": news,
            "通过": [{k: r[k] for k in ("id", "名称", "校验结论", "校验关联", "校验依据")}
                   for r in accepted],
            "淘汰": [{k: r[k] for k in ("id", "名称", "校验结论", "校验依据")}
                   for r in rejected],
            "跨项目": cross,
        },
        "需求": rows,
        "核心": core_out,
        "核心校准": core_check,
        "模拟验证": simulated,
        "筛选": {"移除": removed,
                 "未验证": [{"id": r["id"], "名称": r["名称"],
                           "场景": _scenario(r) if _sign(r) == "负相关" else ""}
                          for r in pool if r.get("来源") == "生成需求"
                          and (states[r["id"]].get("验证") or "未验证") != "已验证"],
                 "生成需求数": len([r for r in pool if r.get("来源") == "生成需求"]),
                 "需求总数": len(pool)},
        "分需求排序": _rank_subs(pool, states, matched),
        "需求实例": inst,
        "下一步": inst.get("下一步") or _next(pool, states),
    }
    out["总结"] = _merge_summary(summary, out)
    if save:
        llm.write_json(_dir(pid) / "dual_step.json", {"at": llm.now(), **out})
    return out


def _next(pool: List[Dict[str, Any]],
          states: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    cand = []
    for r in pool:
        st = states[r["id"]]
        if st["状态"] in DONE + BLOCKED or r["层级"] == 0:
            continue
        if r.get("实例化"):
            continue
        # 负需求只有被信息触发过（不再是候选）才进入下一步
        if r["相关性"] == "负相关" and st["状态"] in ("候选", "已验证"):
            continue
        cand.append((r["层级"], -st["完成度"], r["id"], r, st))
    if not cand:
        return None
    cand.sort(key=lambda x: (x[0], x[1], x[2]))
    _, _, _, r, st = cand[0]
    return {"id": r["id"], "名称": r["名称"], "层级名": r["层级名"],
            "状态": st["状态"], "完成度": st["完成度"], "依据": st["依据"]}


def verify(pid: str, *, seq: int = 0) -> Dict[str, Any]:
    """公共场景验证：负相关 / 执行错误 / 相互作用产生的生成需求。"""
    spec = _spec_local(pid)
    pool = _pool(spec)
    states, cur = _load(pid, pool)
    n = seq or cur
    sim = _verify_generated(pool, states, n)
    _save(pid, states, n)
    return {"序号": n, "模拟验证": sim,
            "已验证": [r["id"] for r in pool
                     if states[r["id"]].get("验证") == "已验证"],
            "未验证": [{"id": r["id"], "名称": r["名称"],
                       "场景": _scenario(r) if _sign(r) == "负相关" else ""}
                      for r in pool if r.get("来源") == "生成需求"
                      and states[r["id"]].get("验证") != "已验证"]}


def run(pid: str, infos: List[Any], *, model: str = "", max_attempts: int = 2,
        use_llm: bool = True, create: bool = False,
        mode: str = "") -> Dict[str, Any]:
    """信息一条条进来，每条都跑执行通道 + 创建通道。"""
    pid = str(pid)
    if mode:
        llm.set_mode(mode)
    steps: List[Dict[str, Any]] = []
    prev = ""
    for i, info in enumerate(infos or [], 1):
        r = step(pid, info, model=model, max_attempts=max_attempts,
                 use_llm=use_llm, create=(create and i == 1), save=False,
                 summary=prev)
        r["序号"] = i
        steps.append(r)
        prev = r.get("总结") or _merge_summary(prev, r)
    spec = _spec_local(pid)
    pool = _pool(spec)
    states, _ = _load(pid, pool)
    final = [{"id": r["id"], "名称": r["名称"], "层级名": r["层级名"],
              "相关性": r["相关性"], "来源": r["来源"],
              "状态": states[r["id"]]["状态"], "尝试": states[r["id"]]["尝试"],
              "完成度": states[r["id"]]["完成度"], "依据": states[r["id"]]["依据"],
              "验证": states[r["id"]].get("验证") or "未验证",
              "验证方式": states[r["id"]].get("验证方式") or "",
              "验证依据": states[r["id"]].get("验证依据") or ""}
             for r in pool]
    out = {"ok": True, "信息数": len(steps), "逐条": steps,
           "需求": final, "下一步": steps[-1]["下一步"] if steps else None,
           "生成需求": spec.get("生成需求") or []}
    llm.write_json(_dir(pid) / "dual_loop.json", {"at": llm.now(), "pid": pid, **out})
    if steps:
        llm.write_json(_dir(pid) / "dual_step.json",
                       {"at": llm.now(), **steps[-1]})
    llm.write_text(_dir(pid) / "dual_loop.md", _md(pid, steps, final))
    out["文件"] = str(_dir(pid) / "dual_loop.json")
    return out


def _md(pid: str, steps: List[Dict[str, Any]],
        final: List[Dict[str, Any]]) -> str:
    lines = ["# 双通道需求闭环：%s" % pid, ""]
    for st in steps:
        e, c = st.get("执行通道") or {}, st.get("创建通道") or {}
        core = st.get("核心") or {}
        rank = st.get("分需求排序") or []
        inst = st.get("需求实例") or {}
        lines += ["## 第 %d 条信息" % st.get("序号", 0), "",
                  "- 核心：%s %s" % (core.get("id"), core.get("名称")),
                  "- 匹配：%s" % ("、".join(
                      "%s %s（%s）" % (x["id"], x["名称"], x["依据"])
                      for x in e.get("匹配") or []) or "无"),
                  "- 分需求优先级：%s" % ("、".join(
                      "%s %.2f（%s）" % (x["id"], x["优先分"], x["状态"])
                      for x in rank[:5]) or "无"),
                  "- 需求实例：新 %s；完成 %s；未完成 %s" % (
                      "、".join(x["id"] for x in inst.get("新生成") or []) or "无",
                      "、".join(x["id"] for x in inst.get("已完成") or []) or "无",
                      "、".join(x["id"] for x in inst.get("未完成") or []) or "无"),
                  "- 已完成：%s" % ("、".join(
                      "%s %s" % (x["id"], x["结论"]) for x in e.get("已完成") or []) or "无"),
                  "- 未完成：%s" % ("、".join(
                      "%s %s" % (x["id"], x["结论"]) for x in e.get("未完成") or []) or "无"),
                  "- 尝试：%s" % ("、".join(
                      "%s（第 %d 次，%s）" % (x["id"], x["尝试次数"], x["状态"])
                      for x in e.get("尝试") or []) or "无"),
                  "- 失败转创建：%s" % ("、".join(
                      x["id"] for x in e.get("失败") or []) or "无"),
                  "- 创建触发：%s" % ("是，" + "；".join(c.get("原因") or [])
                                     if c.get("触发") else "否")]
        if c.get("触发"):
            lines.append("- 新需求：%s" % ("、".join(
                "%s %s（%s）" % (x["id"], x["名称"], x.get("校验结论") or "待校验")
                for x in c.get("新需求") or []) or "无"))
        lines.append("")
    lines += ["## 最终状态", "",
              "| id | 需求 | 层级 | 相关性 | 来源 | 状态 | 尝试 | 完成度 | 依据 |",
              "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in final:
        lines.append("| %s | %s | %s | %s | %s | %s | %d | %d%% | %s |" % (
            r["id"], r["名称"], r["层级名"], r["相关性"] or "-", r["来源"],
            r["状态"], r["尝试"], int(r["完成度"] * 100), r["依据"] or ""))
    return "\n".join(lines)


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description="双通道需求闭环（执行 + 创建）")
    ap.add_argument("--pid", required=True)
    ap.add_argument("--info", action="append", default=[],
                    help="一条一条信息；可重复，按顺序处理")
    ap.add_argument("--model", default="")
    ap.add_argument("--mode", default="",
                    choices=["", "dsh", "gpt_api", "local"],
                    help="模型通道：local=本地 Ollama，gpt_api=线上 Qwen，dsh=DSH 会话")
    ap.add_argument("--max-attempts", type=int, default=2)
    ap.add_argument("--no-llm", action="store_true",
                    help="不调模型，只用信息里的显式判定 / 规则兜底")
    ap.add_argument("--create", action="store_true", help="第一条信息强制走创建通道")
    a = ap.parse_args(argv)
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
    out = run(a.pid, infos, model=a.model, max_attempts=a.max_attempts,
              use_llm=not a.no_llm, create=a.create, mode=a.mode)
    print(json.dumps({"ok": out.get("ok"), "信息数": out.get("信息数"),
                      "模式": llm.LLM_MODE, "端点": llm.active_base(),
                      "下一步": out.get("下一步"),
                      "生成需求": [r.get("id") for r in out.get("生成需求") or []],
                      "文件": out.get("文件")}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
