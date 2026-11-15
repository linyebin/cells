# -*- coding: utf-8 -*-
"""simple/compat.py —— cell_speak 兼容层。

cell_speak 的项目由五块组成：``start / action / finish / data / environment``。
cell_requires 只保留两个入口：

* **项目描述** ← ``project.json`` + start / action / data / environment 的摘要与规则；
* **需求** ← ``finish.json`` 的核心需求 / 分需求 / 其它需求。

项目只有其中任意几块也能直接跑 ``create_reqs / execute_reqs / verify_reqs``；
缺少的块按空处理，不会报错。``data.json`` 这类块也可以直接作为执行信息传入。
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

from cellkit import llm

BLOCKS = ("start", "action", "finish", "data", "environment")
_LABEL = {"start": "判断", "action": "操作", "data": "数据",
          "environment": "环境", "finish": "目标与需求"}
_ITEMS = {"start": "判断", "action": "操作", "data": "数据类型",
          "environment": "规则"}
_DESC_LIMIT = 1600
_INFO_LIMIT = 3000


def block(pid: str, name: str) -> Dict[str, Any]:
    """读一块；文件不存在或不是对象时返回空字典。"""
    p = llm.block_json(pid, name)
    obj = llm.read_json(p) if p.exists() else {}
    return obj if isinstance(obj, dict) else {}


def blocks(pid: str) -> Dict[str, Dict[str, Any]]:
    """一次读齐五块；单块缺失时用 ``start_action_finish.json`` 里的同名块补齐。"""
    out = {name: block(pid, name) for name in BLOCKS}
    if all(out.values()):
        return out
    overview = llm.read_json(llm.project_dir(pid) / "start_action_finish.json") or {}
    for name in BLOCKS:
        if not out.get(name) and isinstance(overview.get(name), dict):
            out[name] = overview[name]
    return out


def project(pid: str) -> Dict[str, Any]:
    """读 ``project.json`` 里的项目原话；没有时从总览块兜底。"""
    obj = llm.read_json(llm.project_json(pid)) or {}
    if isinstance(obj, dict) and (obj.get("utterance") or obj.get("name")):
        return obj
    overview = llm.read_json(llm.project_dir(pid) / "start_action_finish.json") or {}
    if isinstance(overview, dict) and overview.get("utterance"):
        return {"utterance": _text(overview.get("utterance")),
                "name": _text(overview.get("title") or overview.get("utterance"))}
    return obj if isinstance(obj, dict) else {}


# ---------------------------------------------------------------- 文本压缩
def _text(v: Any) -> str:
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, (list, tuple)):
        return "；".join(t for t in (_text(x) for x in v) if t)
    return ""


def _unique(parts: List[str]) -> List[str]:
    out, seen = [], set()
    for p in parts:
        p = str(p or "").strip()
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _names(rows: Any, key: str = "名称", limit: int = 8) -> List[str]:
    out = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict):
            s = _text(r.get(key))
        else:
            s = _text(r)
        if s:
            out.append(s)
        if len(out) >= limit:
            break
    return out


def _rows_text(rows: Any, limit: int = 6) -> str:
    """把数据行压成 ``a=1, b=2``，只取前面几行，避免整块 JSON 进入上下文。"""
    out = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict):
            pairs = ["%s=%s" % (k, _text(v)) for k, v in r.items()
                     if not str(k).startswith("_") and _text(v)]
            if pairs:
                out.append("，".join(pairs))
        else:
            s = _text(r)
            if s:
                out.append(s)
        if len(out) >= limit:
            break
    return "；".join(out)


# ---------------------------------------------------------------- 项目描述
def description(pid: str, bl: Dict[str, Dict[str, Any]] = None) -> str:
    """把五块缩写成一段项目描述：原话 + 各块摘要 + 关键项。"""
    bl = bl or blocks(pid)
    pj = project(pid)
    parts: List[str] = []
    utt = _text(pj.get("utterance") or pj.get("name"))
    if utt:
        parts.append(utt)
    for name in ("start", "action", "data", "environment"):
        obj = bl.get(name) or {}
        summary = _text(obj.get("summary"))
        items = obj.get(_ITEMS[name])
        if name == "data":
            names = _names(items, "名称", 12)
        elif name == "environment":
            names = _names(items, "名称", 10)
        else:
            names = _names(items, "名称", 8)
        if summary:
            parts.append("%s：%s" % (_LABEL[name], summary))
        if names:
            parts.append("%s项：%s" % (_LABEL[name], "、".join(names)))
        if name == "data":
            sample = _rows_text(obj.get("初始数据") or obj.get("阶段数据")
                                or obj.get("结束数据"), 3)
            if sample:
                parts.append("数据样例：%s" % sample)
    env = bl.get("environment") or {}
    rules = _names(env.get("规则"), "名称", 8)
    if rules:
        parts.append("环境规则：%s" % "；".join(rules))
    text = "；".join(_unique(parts))
    return text[:_DESC_LIMIT] + ("…" if len(text) > _DESC_LIMIT else "")


# ---------------------------------------------------------------- 需求归一
def _norm(rows: Any, sign: str = "") -> List[Dict[str, Any]]:
    if isinstance(rows, dict):
        rows = [rows]
    out, seen = [], set()
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, str):
            r = {"名称": r}
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id") or "").strip()
        if not rid or rid in seen:
            continue
        seen.add(rid)
        tag = _text(r.get("标注") or r.get("类型") or sign)
        out.append({
            "id": rid,
            "名称": _text(r.get("名称")) or rid,
            "说明": _text(r.get("说明")),
            "标注": tag,
            "相关性": _text(r.get("相关性") or sign),
            "达成标准": _text(r.get("达成标准") or r.get("达成")),
            "失败标准": _text(r.get("失败标准") or r.get("失败")),
            "上级需求": _text(r.get("上级需求") or ""),
        })
    return out


def requirements(fin: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """从 finish.json 拆出核心 / 分需求 / 其它需求，全部按 id 去重。"""
    fin = fin or {}
    core = _norm(fin.get("核心需求"))
    if not core:
        core = [r for r in _norm(fin.get("需求")) if "核心" in r["标注"]][:1]

    subs_raw = fin.get("分需求")
    if isinstance(subs_raw, dict):
        subs: List[Dict[str, Any]] = []
        for sign in ("正相关", "负相关"):
            subs += _norm(subs_raw.get(sign), sign)
    else:
        subs = _norm(subs_raw)

    goals = _norm(fin.get("分目标"))
    if not core and goals:
        core, goals = goals[:1], goals[1:]
    subs += goals

    used = {r["id"] for r in core} | {r["id"] for r in subs}
    others: List[Dict[str, Any]] = []
    for r in _norm(fin.get("其它需求")) + _norm(fin.get("需求")):
        if r["id"] not in used:
            used.add(r["id"])
            others.append(r)
    # 只有分需求、没有核心时，用第一条分需求兜底做核心，避免整池无核心
    if not core and subs:
        core, subs = subs[:1], subs[1:]
    return {"核心": core, "分需求": subs, "其它": others}


def _grouped(subs: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """分需求按正 / 负相关分组，兼容 run_simple 的字典结构。"""
    out: Dict[str, List[Dict[str, Any]]] = {"正相关": [], "负相关": []}
    for r in subs:
        sign = str(r.get("相关性") or r.get("标注") or "正相关")
        out["负相关" if "负" in sign else "正相关"].append(r)
    return out


def flat_subs(subs: Any) -> List[Dict[str, Any]]:
    """把分需求的列表 / 字典统一摊平。"""
    if isinstance(subs, dict):
        out = []
        for rows in subs.values():
            out += list(rows or [])
        return out
    return list(subs or [])


# ---------------------------------------------------------------- 对外入口
def condense(pid: str) -> Dict[str, Any]:
    """把 cell_speak 项目缩写成 cell_requires 的 spec 结构。"""
    bl = blocks(pid)
    fin = bl.get("finish") or {}
    pj = project(pid)
    reqs = requirements(fin)
    if not reqs["核心"] and not reqs["分需求"] and not reqs["其它"]:
        # 已经迁移到 cell_requires 的项目，直接用已落盘的 spec
        old = llm.read_json(llm.project_dir(pid) / "simple" / "spec.json")
        if isinstance(old, dict) and old.get("需求"):
            return old
    desc = description(pid, bl)
    if not desc:
        desc = _text(fin.get("summary") or fin.get("总目标")
                     or pj.get("utterance") or pj.get("name"))
    return {
        "项目描述": desc,
        "总目标": _text(fin.get("总目标") or fin.get("summary")),
        "需求": reqs["核心"],
        "分需求": _grouped(reqs["分需求"]),
        "其它需求": reqs["其它"],
        "环境规则": _norm(fin.get("环境规则")),
        "扩展需求": _norm(fin.get("扩展需求")),
        "生成需求": _norm(fin.get("生成需求")),
        "需求来源": "cell_speak",
    }


def is_blocks(info: Any) -> bool:
    """判断一条信息是不是 cell_speak 的块（五块中任意一块即可）。"""
    return isinstance(info, dict) and any(k in info for k in BLOCKS)


def info_text(info: Any) -> str:
    """把 cell_speak 的块压成执行信息；普通文本 / 字典仍走原逻辑。"""
    if not is_blocks(info):
        if isinstance(info, dict):
            return _text(info.get("日志") or info.get("信息") or info.get("text")) \
                or json.dumps(info, ensure_ascii=False)
        return str(info)
    parts: List[str] = []
    for name in ("start", "action", "data", "environment", "finish"):
        obj = info.get(name)
        if not isinstance(obj, dict):
            continue
        summary = _text(obj.get("summary"))
        if summary:
            parts.append("%s：%s" % (_LABEL[name], summary))
        items = obj.get(_ITEMS.get(name, ""))
        names = _names(items, "名称", 8)
        if names:
            parts.append("%s项：%s" % (_LABEL[name], "、".join(names)))
        if name == "data":
            for key in ("初始数据", "阶段数据", "结束数据"):
                rows = _rows_text(obj.get(key), 4)
                if rows:
                    parts.append("%s：%s" % (key, rows))
        if name == "environment":
            rules = _names(obj.get("规则"), "名称", 10)
            if rules:
                parts.append("环境规则：%s" % "；".join(rules))
        if name == "finish":
            core = _names(obj.get("核心需求"), "名称", 6)
            if core:
                parts.append("核心需求：%s" % "、".join(core))
    text = "；".join(_unique(parts)) or json.dumps(info, ensure_ascii=False)
    return text[:_INFO_LIMIT] + ("…" if len(text) > _INFO_LIMIT else "")
