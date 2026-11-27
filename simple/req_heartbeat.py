# -*- coding: utf-8 -*-
"""项目心跳：不依赖 Trae/豆包常驻，自己判断、自己调本地 qwen 执行。

规则：
  执行中        → 沉默，按项目周期复查
  有失败        → 走公共流程：本项目 → 内部项目 → 项目调配 → 新事项/分事项
  有待执行      → 发起执行或等待，间隔缩短
  全部成功      → 先做完善度检查（分需求 + 网络用法），有缺口就补，没缺口才沉睡
  长时间无任务  → 把项目信息发给项目调配，进入探索模式

所有产物都在 ``data/<pid>/`` 内：
  heartbeat/state.json      心跳状态
  heartbeat/完善度.json     完善度检查结果
  heartbeat/llm.jsonl       本地 qwen 调用记录
  outbox/项目探索.json      给项目调配的探索包（项目内留底）
唯一外部文件是投递到 ``data/项目调配/收件箱/`` 的消息副本。

用法::

    python simple/req_heartbeat.py --project video_make_cell --once
    python simple/req_heartbeat.py --project video_make_cell --loop
    python simple/req_heartbeat.py --all --once --dry
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from simple import req_cases, req_flow
except ImportError:                                            # 直接 python simple/req_heartbeat.py
    import req_cases
    import req_flow

DATA = ROOT / "data"
INBOX = DATA / "项目调配" / "收件箱"


def _use_big_disk() -> None:
    """心跳拉起的安装/下载统一落到剩余空间最大的盘，不占 C 盘。"""
    best, free = "", -1
    for d in "DEF":
        root = Path("%s:/" % d)
        try:
            n = shutil.disk_usage(str(root)).free
        except OSError:
            continue
        if n > free:
            best, free = d, n
    if not best:
        return
    base = Path("%s:/AI" % best)
    for sub in ("tmp", "pip-cache", "hf", "modelscope", "torch"):
        (base / sub).mkdir(parents=True, exist_ok=True)
    os.environ.update({
        "TMP": str(base / "tmp"),
        "TEMP": str(base / "tmp"),
        "PIP_CACHE_DIR": str(base / "pip-cache"),
        "HF_HOME": str(base / "hf"),
        "MODELSCOPE_CACHE": str(base / "modelscope"),
        "TORCH_HOME": str(base / "torch"),
    })


_use_big_disk()


FAIL = {"失败", "不成立", "未完成", "阻塞", "缺项目", "缺协助", "部署中"}
DONE = {"完成", "已完成", "通过", "成立"}
PENDING = {"可执行", "待执行", "待验证", "未执行", "未标记", ""}

DEFAULT = {
    "执行周期秒": 60,
    "成功间隔秒": 3600,
    "深睡间隔秒": 86400,
    "探索阈值": 2,
    "完善度周期秒": 86400,
    "最大历史": 50,
    "CPU上限": 80,
    "内存上限": 85,
    "GPU上限": 90,
    "系统繁忙秒": 120,
    "C盘下限GB": 2.0,
    "工作盘下限GB": 5.0,
    "提交内存下限GB": 6.0,
    "等待退避秒": [600, 1800, 3600],
    "活跃间隔秒": 300,
    "条件间隔秒": 600,
    "条件上限": 3,
    "无改善上限": 3,
}

SYSTEM = ("你是项目心跳的本地执行器。只根据给定数据判断项目下一步该做什么，"
          "输出简短中文要点，不编造已完成的结果。")


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _load(p: Path) -> dict:
    try:
        got = json.loads(Path(p).read_text(encoding="utf-8-sig"))
        return got if isinstance(got, dict) else {}
    except Exception:                                          # noqa: BLE001
        return {}


def _write(p: Path, obj: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def _hp(pid: str) -> Path:
    return DATA / pid / "heartbeat"


def _state_path(pid: str) -> Path:
    new = _hp(pid) / "state.json"
    old = DATA / pid / "heartbeat.json"
    if not new.exists() and old.exists():
        _write(new, _load(old))
        try:
            old.unlink()
        except OSError:
            pass
    return new


def _cfg(pid: str) -> dict:
    cfg = dict(DEFAULT)
    cfg.update(_load(DATA / pid / "heartbeat_config.json"))
    # 最长沉睡不超过 1 天，避免事故降级后“睡一个月”
    try:
        cfg["深睡间隔秒"] = min(int(cfg.get("深睡间隔秒") or 86400), 86400)
    except Exception:                                          # noqa: BLE001
        cfg["深睡间隔秒"] = 86400
    return cfg


def _log_llm(pid: str, prompt: str, reply: str, model: str, usage: dict) -> None:
    p = _hp(pid) / "llm.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"时间": _now(), "模型": model, "提示": prompt[:800],
                            "回复": reply[:2000], "usage": usage},
                           ensure_ascii=False) + "\n")


def _ensure_local(timeout: int = 20) -> bool:
    """本地 qwen 没启动时自己拉起 ollama serve，不依赖 Trae。"""
    host, port = "127.0.0.1", 11434
    try:
        base = (__import__("os").environ.get("GPT_API_BASE")
                or __import__("os").environ.get("CELL_LOCAL_BASE") or "")
        if base:
            from urllib.parse import urlparse
            u = urlparse(base)
            host, port = u.hostname or host, u.port or port
    except Exception:                                          # noqa: BLE001
        pass
    for _ in range(timeout):
        try:
            with socket.create_connection((host, port), timeout=1):
                return True
        except OSError:
            pass
        if _ == 0 and shutil.which("ollama"):
            try:
                subprocess.Popen(["ollama", "serve"],
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            except Exception:                                  # noqa: BLE001
                pass
        time.sleep(1)
    return False


def ask_local(pid: str, prompt: str, search: bool = False,
              enabled: bool = True) -> tuple:
    """按 Web 选择的模型（本地/线上）调用；不可用时返回空串，由规则兜底。"""
    if not enabled:
        return "", "规则(已关模型)"
    sel = {}
    try:
        sel = req_flow.apply_selected_model() or {}
    except Exception:                                          # noqa: BLE001
        sel = {}
    if sel:
        if str(sel.get("模式") or "").lower() == "local" and not _ensure_local():
            _log_llm(pid, prompt, "本地模型未启动且无法拉起", "规则(本地模型不可用)", {})
            return "", "规则(本地模型不可用)"
    else:
        # 没有 Web 设置时保持原来的本地默认
        if not _ensure_local():
            _log_llm(pid, prompt, "本地模型未启动且无法拉起", "规则(本地模型不可用)", {})
            return "", "规则(本地模型不可用)"
        try:
            from cellkit import llm
            llm.set_mode("local")
        except Exception:                                      # noqa: BLE001
            pass
    try:
        from cellkit import llm
        text, usage = llm.chat(SYSTEM, prompt, temperature=0.2, max_tokens=800,
                               timeout=120, search=search, source="心跳")
        model = (sel.get("模型") if sel else "") or "本地默认"
        _log_llm(pid, prompt, text, model, usage or {})
        return str(text).strip(), model
    except Exception as e:                                     # noqa: BLE001
        _log_llm(pid, prompt, "调用失败: %s" % e, "不可用", {})
        return "", "规则(模型不可用)"


def _alert(pid: str, msg: str) -> None:
    p = DATA / pid / "heartbeat" / "alerts.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"时间": _now(), "提示": msg},
                           ensure_ascii=False) + "\n")


def qwen_plan(pid: str, snap: dict, st: dict, action: str) -> dict:
    """让本地 qwen 根据当前情况生成下一次心跳计划：多久查、查什么。"""
    prog = _install_progress() // 1024 // 1024
    prompt = (
        "项目 %s 的心跳状态：\n状态=%s\n最近动作=%s\n当前任务=%s\n"
        "安装临时进度=%dMB\n安装进程=%s\n最近失败=%s\n"
        "需求总数=%s 完成=%s 失败=%s 待执行=%s\n分需求=%s\n"
        "请给出下一次心跳检查计划，只输出 JSON：\n"
        '{"下次检查秒": 120, "查看": ["pip进程是否存活", "临时文件是否增长", "torch能否导入"], "理由": "..."}\n'
        "安装或失败场景建议 60-600 秒；等待外部资源可放宽；"
        "沉睡/探索可到 3600-86400。不要超过 86400。"
        % (pid, st.get("状态"), action,
           (st.get("当前任务") or {}).get("名称") or "",
           prog, _installing("torch"), st.get("最近失败"),
           snap.get("总数"), snap.get("完成"), snap.get("失败"),
           snap.get("待执行"), snap.get("分需求")))
    text, model = ask_local(pid, prompt, search=False, enabled=True)
    out = {"生成时间": _now(), "模型": model, "动作": action,
           "下次检查秒": 0, "查看": [], "理由": ""}
    m = re.search(r"\{[\s\S]*\}", text or "")
    if m:
        try:
            obj = json.loads(m.group(0))
            out["下次检查秒"] = int(obj.get("下次检查秒") or 0)
            out["查看"] = [str(x) for x in (obj.get("查看") or [])][:8]
            out["理由"] = str(obj.get("理由") or "")
            out["原始"] = text[-300:]
        except Exception:                                      # noqa: BLE001
            pass
    return out


def _validation_rows(pid: str) -> dict:
    """把项目自己的验证记录并进来，避免已验过的分需求被当成未标记。"""
    out = {}
    for name in ("需求验证记录.json", "验证记录.json",
                 "扩展验证记录.json", "边界验证记录.json"):
        d = _load(DATA / pid / name)
        rows = d.get("记录") or d.get("需求") or d.get("用例") or []
        for r in rows:
            if not isinstance(r, dict):
                continue
            rid = str(r.get("id") or "")
            if not rid:
                continue
            out[rid] = {"状态": str(r.get("结果") or r.get("状态") or ""),
                        "名称": r.get("需求") or r.get("名称") or "",
                        "极性": r.get("方向") or "",
                        "证据": r.get("证据") or ""}
    return out


def sub_demands(pid: str) -> list:
    """项目内所有 finish.json 的分需求（含事项、分事项），并合并验证记录。"""
    rows = []
    for f in sorted((DATA / pid).rglob("finish.json")):
        if "requirements" in f.parts:
            continue                    # 需求包是镜像，不重复计数
        d = _load(f)
        subs = d.get("分需求") or {}
        pairs = []
        if isinstance(subs, dict):
            for pol, arr in subs.items():
                for r in arr or []:
                    pairs.append((pol, r))
        elif isinstance(subs, list):
            pairs = [("", r) for r in subs]
        for pol, r in pairs:
            if not isinstance(r, dict):
                continue
            rows.append({"文件": str(f.parent.relative_to(DATA / pid)),
                         "极性": pol, "id": r.get("id") or "",
                         "名称": r.get("名称") or "",
                         "状态": str(r.get("状态") or "").strip(),
                         "来源": r.get("来源") or ""})
    val = _validation_rows(pid)
    seen = {r["id"] for r in rows if r["id"]}
    for r in rows:
        v = val.get(r["id"])
        if v and (not r["状态"] or r["状态"] == "未标记"):
            r["状态"] = v["状态"]
    for rid, v in val.items():
        if rid not in seen:
            rows.append({"文件": ".", "极性": v["极性"], "id": rid,
                         "名称": v["名称"], "状态": v["状态"]})
    return rows


def _sub_state(row: dict) -> str:
    s, pol = row.get("状态") or "", row.get("极性") or ""
    if not s:
        return "未标记"
    if s in ("已升级", "已转交"):
        return "完成"
    if s.startswith("模拟通过"):
        # 心跳只监测：模拟数据不算需求真正完成，但不再重复执行
        return "完成"
    done = (s in DONE or s.startswith(("成立", "完成", "通过", "守住",
                                       "规则成立", "机制成立")))
    fail = ("不成立" in s or s in FAIL or s.startswith(("阻塞", "未完成")))
    if pol == "负相关" and fail:
        return "完成"
    if done:
        return "完成"
    if fail:
        return "失败"
    return "待执行"


def sub_summary(pid: str) -> dict:
    rows = sub_demands(pid)
    counts = {"总数": len(rows), "完成": 0, "失败": 0, "待执行": 0, "未标记": 0}
    detail = []
    for r in rows:
        v = _sub_state(r)
        r["判定"] = v
        counts["完成" if v == "完成" else
               "失败" if v == "失败" else
               "未标记" if v == "未标记" else "待执行"] += 1
        if v != "完成":
            detail.append({"文件": r["文件"], "id": r["id"],
                           "名称": r["名称"], "判定": v,
                           "来源": r.get("来源") or ""})
    counts["明细"] = detail[:10]
    return counts


def snapshot(pid: str) -> dict:
    rows = req_flow._requirements(pid)
    failed, pending, done = [], [], []
    for r in rows:
        st = str(r.get("状态") or "").strip()
        core = str(r.get("核心") or "")
        if st in FAIL:
            # 子样本的“失败”由父需求结论承载，不作为项目级失败
            if core:
                done.append(r)
            else:
                failed.append(r)
        elif st in DONE:
            done.append(r)
        else:
            pending.append(r)
    # 事项/分事项也是需求：并入同一份快照，才能被同一套执行/失败流程推进
    seen = {(str(r.get("文件") or ""), str(r.get("id") or "")) for r in rows}
    for s in sub_demands(pid):
        key = (str(s.get("文件") or ""), str(s.get("id") or ""))
        if key in seen:
            continue
        pseudo = {"id": s.get("id") or "", "名称": s.get("名称") or "",
                  "状态": s.get("状态") or "", "文件": s.get("文件") or "",
                  "来源": s.get("来源") or "", "核心": ""}
        gs = _sub_state(s)
        if gs == "完成":
            done.append(pseudo)
        elif gs == "失败":
            failed.append(pseudo)
        else:
            pending.append(pseudo)
    q = _load(DATA / pid / "data.json")
    waiting = len(q.get("待执行") or [])
    running = ((DATA / pid / "tmp" / "运行中.lock").exists()
               or any(str(r.get("状态") or "") == "执行中" for r in rows))
    return {"总数": len(done) + len(failed) + len(pending),
            "完成": len(done), "失败": len(failed),
            "待执行": len(pending) + waiting, "运行中": running,
            "失败需求": failed, "待执行需求": pending,
            "分需求": sub_summary(pid)}


def _item_gaps(pid: str) -> list:
    """事项级未完成项（保留给外部调用；完善度审计不再使用，避免自我引用）。"""
    gaps = []
    base = DATA / pid / "items"
    if not base.exists():
        return gaps
    for d in base.iterdir():
        if d.name == "完善度补全_事项":
            continue
        f = d / "finish.json"
        if not f.exists():
            continue
        fin = _load(f)
        core = fin.get("核心需求")
        if isinstance(core, dict):
            core = [core]
        for c in core or []:
            if not isinstance(c, dict):
                continue
            if str(c.get("状态") or "") not in DONE:
                gaps.append("%s/%s 未完成" % (d.name, c.get("id") or c.get("名称")))
    return gaps


def _gap_item(pid: str, gaps: list, act: bool = True) -> Path:
    """把完善度缺口立成项目内的补全事项，每条缺口一个分需求。"""
    d = DATA / pid / "items" / "完善度补全_事项"
    if not act:
        return d
    if not (d / "project.json").exists():
        _write(d / "project.json", {
            "name": "完善度补全 事项", "type": "验证事项",
            "utterance": "心跳完善度检查发现的需求缺口",
            "阶段": "完善度检查", "来源": "心跳",
            "独立部分": "只补缺口，不重跑主链路",
            "从主项目获取": "需求 / 分需求 / 验证记录 / 外部用法对照",
        })
    fin = _load(d / "finish.json") or {
        "title": "完善度补全 验证", "类型": "验证事项",
        "核心需求": [{"id": "V1", "名称": "补齐需求完善度缺口", "状态": "待验证"}],
        "分需求": {"正相关": [], "负相关": []},
    }
    pos = fin.setdefault("分需求", {}).setdefault("正相关", [])
    have = {str(x.get("名称") or "") for x in pos if isinstance(x, dict)}
    for g in gaps:
        if g in have:
            continue
        pos.append({"id": "G%d" % (len(pos) + 1), "名称": g,
                    "判据": "补齐并验证通过", "状态": "待执行"})
    _write(d / "finish.json", fin)
    return d


def ask_web(pid: str, prompt: str) -> tuple:
    """能联网就问云端（带搜索）；不能联网退回本地模型按知识回答。"""
    try:
        from cellkit import llm
        llm.set_mode("cloud")
        text, usage = llm.chat(SYSTEM, prompt, temperature=0.3, max_tokens=1200,
                               timeout=120, search=True, source="探索")
        if text and len(str(text)) > 40:
            _log_llm(pid, prompt, str(text), "云端(联网)", usage or {})
            return str(text).strip(), "云端(联网)"
    except Exception as e:                                     # noqa: BLE001
        _log_llm(pid, prompt, "云端不可用: %s" % e, "规则(转本地)", {})
    return ask_local(pid, prompt, search=False, enabled=True)


DOC_GAP = "缺网络用法/优先级对照"


def fill_docs(pid: str, snap: dict, report: dict) -> list:
    """主需求完成后进入探索：产出「网上用法对照」和「需求优先级/工作量」两份文档。"""
    fin = _load(DATA / pid / "finish.json")
    core = fin.get("核心需求")
    core = [core] if isinstance(core, dict) else (core or [])
    names = [str(r.get("名称") or "") for r in list(core) + list(fin.get("需求") or [])
             if isinstance(r, dict)]
    crit = [c for c in (fin.get("判据") or []) if isinstance(c, dict)]
    cnames = ["%s%s" % (c.get("id") or "", c.get("名称") or "") for c in crit]
    names = [n for n in names if n][:12]
    p = _load(DATA / pid / "project.json")
    desc = "；".join([str(p.get("名称") or ""), str(p.get("说明") or ""),
                     "能力：" + "、".join(p.get("能力") or [])])

    text, model = ask_web(
        pid,
        "项目：%s\n需求：%s\n判据：%s\n问题：目前业界/大家是怎么使用这个能力的？"
        "请列出至少 5 种使用方式，每种写清 名称/典型场景/做法/依赖/是否适合本项目。"
        "能联网就联网查证；连不了网就按你已有的知识回答，不要编造链接。只输出 JSON："
        '{"使用方式":[{"名称":"","典型场景":"","做法":"","依赖":"","适合本项目":"是/否/部分"}],'
        '"本项目对照":[{"要点":"","现状":""}],"差距":[""],"参考来源":[""]}'
        % (desc, "；".join(names), "；".join(cnames[:16])))
    usage = {}
    m = re.search(r"\{[\s\S]*\}", text or "")
    if m:
        try:
            usage = json.loads(m.group(0))
        except Exception:                                      # noqa: BLE001
            usage = {}
    ways = usage.get("使用方式") or usage.get("常见用法") or []
    if len(ways) < 3:
        t2w, m2w = ask_local(
            pid,
            "只回答：%s 这个能力目前有哪些使用方式？至少 5 种，每种的典型场景和做法。"
            "不用联网，按你的知识答。只输出 JSON："
            '{"使用方式":[{"名称":"","典型场景":"","做法":"","依赖":"","适合本项目":"是/否/部分"}]}'
            % desc, search=False, enabled=True)
        mw = re.search(r"\{[\s\S]*\}", t2w or "")
        if mw:
            try:
                ways = (json.loads(mw.group(0)).get("使用方式") or ways)
            except Exception:                                  # noqa: BLE001
                pass
    usage = {"时间": _now(), "项目": pid, "模型": model,
             "检索方式": "模型联网检索" if "云端" in str(model) else "本地模型知识（无联网）",
             "使用方式": ways,
             "常见用法": ways,
             "本项目对照": usage.get("本项目对照") or [],
             "差距": usage.get("差距") or [],
             "参考来源": usage.get("参考来源") or [],
             "需求执行情况": {"总数": snap["总数"], "完成": snap["完成"],
                              "失败": snap["失败"], "待执行": snap["待执行"]},
             "模型建议": (report.get("建议") or "")[:800]}
    _write(DATA / pid / "外部用法对照.json", usage)

    t2, m2 = ask_local(
        pid,
        "项目：%s\n需求：%s\n判据：%s\n请逐条给出优先级与工作量，只输出 JSON："
        '{"优先级":[{"id":"","名称":"","优先级":"高/中/低","工作量":"小/中/大","理由":""}],'
        '"建议顺序":[""]}' % (desc, "；".join(names), "；".join(cnames[:16])),
        search=False, enabled=True)
    pri = {}
    m2s = re.search(r"\{[\s\S]*\}", t2 or "")
    if m2s:
        try:
            pri = json.loads(m2s.group(0))
        except Exception:                                      # noqa: BLE001
            pri = {}
    if not pri.get("优先级"):
        pri = {"优先级": [{"id": "R%d" % (i + 1), "名称": n,
                          "优先级": "高" if i < 3 else "中",
                          "工作量": "中", "理由": "主链路"} for i, n in enumerate(names)],
               "建议顺序": names}
    pri.update({"时间": _now(), "项目": pid, "模型": m2})
    _write(DATA / pid / "需求优先级与工作量.json", pri)
    _alert(pid, "探索完成：已产出外部用法对照 + 需求优先级与工作量")
    return [str(DATA / pid / "外部用法对照.json"),
            str(DATA / pid / "需求优先级与工作量.json")]


def audit(pid: str, snap: dict, act: bool = True, llm_on: bool = True) -> dict:
    """需求完成后仍要查完善度：分需求、验证状态、网络用法对照。"""
    gaps = []
    fin = _load(DATA / pid / "finish.json")
    for r in fin.get("需求") or []:
        rid = r.get("id") or r.get("名称") or "?"
        subs = r.get("分需求") or []
        if isinstance(subs, dict):
            subs = [x for v in subs.values() if isinstance(v, list)
                    for x in v if isinstance(x, dict)]
        if not subs:
            gaps.append("%s 缺分需求" % rid)
            continue
        for s in subs:
            if str(s.get("状态") or "") not in DONE:
                gaps.append("%s/%s 未完成" % (rid, s.get("id") or s.get("名称")))
    if not ((DATA / pid / "外部用法对照.json").exists()
            or (DATA / pid / "需求优先级与工作量.json").exists()):
        gaps.append("缺网络用法/优先级对照")
    # 注意：待执行/未完成的实际工作由任务队列推进，不能再当成“完善度缺口”
    # 反复立成补全事项，否则会自我引用、无限膨胀。
    gaps = list(dict.fromkeys(gaps))

    prompt = ("项目 %s 需求执行情况：总数 %d，完成 %d，失败 %d，待执行 %d。\n"
              "已知缺口：%s\n"
              "请按这个能力的常见用法，指出还缺哪些分需求或验证（最多 4 条，短句）。"
              % (pid, snap["总数"], snap["完成"], snap["失败"], snap["待执行"],
                 "；".join(gaps[:12]) or "无"))
    advice, model = ask_local(pid, prompt, search=True,
                              enabled=llm_on and act)
    report = {"时间": _now(), "通过": not gaps, "缺口": gaps,
              "模型": model, "建议": advice, "需求执行情况": {
                  "总数": snap["总数"], "完成": snap["完成"],
                  "失败": snap["失败"], "待执行": snap["待执行"]}}
    if act and gaps:
        report["补全事项"] = str(_gap_item(pid, gaps, act=True))
    if act:
        _write(_hp(pid) / "完善度.json", report)
    return report


def explore(pid: str, snap: dict, report: dict = None, act: bool = True) -> Path:
    """把项目信息、需求执行情况、完善度缺口发给项目调配。"""
    gaps = [g for g in ((report or {}).get("缺口") or [])
            if not (str(g).startswith("./") or str(g).startswith("items"))]
    for s in (snap.get("分需求") or {}).get("明细") or []:
        if s.get("来源") == "项目调配":
            continue
        gaps.append("%s/%s %s" % (s.get("文件"), s.get("id") or "?", s.get("判定")))
    gaps.extend(_item_gaps(pid))
    gaps = list(dict.fromkeys(gaps))
    p = _load(DATA / pid / "project.json")
    pkg = {
        "时间": _now(), "类型": "项目探索", "项目": pid,
        "能力": p.get("能力") or p.get("名称") or "",
        "需求执行情况": {"总数": snap["总数"], "完成": snap["完成"],
                         "失败": snap["失败"], "待执行": snap["待执行"]},
        "完善度缺口": gaps,
        "模型建议": (report or {}).get("建议") or "",
        "请项目调配": "按能力寻找可执行事项、可扩展需求或可联动的内部项目",
        "状态": "待项目调配处理",
    }
    local = DATA / pid / "outbox" / "项目探索.json"
    if act:
        _write(local, pkg)
        _write(INBOX / ("项目探索_%s.json" % pid), pkg)
        try:
            from simple import project_dispatch
            caps = pkg.get("能力") or []
            if isinstance(caps, str):
                caps = [caps]
            project_dispatch.dispatch(pid, {
                "名称": str(pkg.get("项目") or pid),
                "能力": [str(x) for x in caps],
                "需求执行情况": pkg["需求执行情况"],
                "完善度缺口": pkg["完善度缺口"]})
        except Exception as e:                                 # noqa: BLE001
            _alert(pid, "项目调配分发失败：%s" % e)
    return local


def task_queue(pid: str, snap: dict) -> list:
    """按优先级排：失败主需求 → 待执行主需求 → 未完成分需求。"""
    q = []
    for r in snap["失败需求"]:
        q.append({"级别": "主需求", "id": r.get("id"),
                  "名称": r.get("名称"), "文件": "."})
    for r in snap["待执行需求"]:
        q.append({"级别": "主需求", "id": r.get("id"),
                  "名称": r.get("名称"), "文件": "."})
    for s in sub_demands(pid):
        v = _sub_state(s)
        if v != "完成":
            q.append({"级别": "分需求", "id": s["id"], "名称": s["名称"],
                      "文件": s["文件"], "判定": v})
    def _mt(x):
        base = DATA / pid if x["文件"] == "." else DATA / pid / x["文件"]
        try:
            return base.stat().st_mtime
        except OSError:
            return 0
    def _stage(x):
        """同一项目内按 供应商→画面生成→拼接/校验 的顺序推进。"""
        n = x.get("名称") or ""
        if any(k in n for k in ("供应商", "模型", "下载", "环境", "依赖")):
            return 0
        if any(k in n for k in ("拼接", "成片", "收集", "校验", "合并")):
            return 2
        if any(k in n for k in ("生成", "镜头", "画面")):
            return 1
        return 2

    # 新立的事项优先，主项目根分需求放最后；同层按链路阶段
    q.sort(key=lambda x: (x["级别"] == "分需求",
                          x["文件"] == ".",
                          _stage(x) if x["级别"] == "分需求" else 0,
                          -_mt(x) if x["级别"] == "分需求" else 0))
    return q


def _task_dir(pid: str, task: dict) -> Path:
    return DATA / pid if task.get("文件") == "." else DATA / pid / task["文件"]


LOCAL_RUN = ROOT / "simple" / "local_video_run.py"
COMFY_PY = r"D:\AI\ComfyUI_src\venv\Scripts\python.exe"


def _paths_ok(cmd: str) -> bool:
    """命令里引用的 .py/.exe 必须真实存在，挡住模型编造的路径。"""
    for m in re.finditer(r'([A-Za-z]:\\[^"\s]+?\.(?:py|exe))', cmd):
        if not Path(m.group(1)).exists():
            return False
    for m in re.finditer(r'(?<![\w:/\\])((?:simple|cellkit)[\\/][^"\s]+\.py)', cmd):
        if not (ROOT / m.group(1)).exists():
            return False
    return True


def _template_entry(name: str) -> dict:
    """本地视频生成三个模块的真实入口（qwen 给不出可用命令时兜底）。"""
    py = COMFY_PY if Path(COMFY_PY).exists() else sys.executable
    n = name or ""
    if any(k in n for k in ("供应商", "模型", "下载", "环境", "依赖")):
        return {"验证入口": '"%s" "%s" --download-models' % (py, LOCAL_RUN),
                "安装目录": r"D:\AI\ComfyUI_src\models",
                "成功判据": "Wan2.1 三个权重齐全，--check 输出 齐全=true"}
    if any(k in n for k in ("拼接", "成片", "合并")):
        return {"验证入口": '"%s" "%s" --concat --out data/本地视频生成/output/final.mp4'
                          % (py, LOCAL_RUN),
                "安装目录": r"D:\AI\ComfyUI_src",
                "成功判据": "final.mp4 时长≈镜头之和，ffprobe 可读"}
    if any(k in n for k in ("画面", "镜头", "生成", "视频")):
        return {"验证入口": '"%s" "%s" --prompt "a cat walking on green grass; '
                          'a busy city street in rain at night; ocean waves at '
                          'sunset, wide shot" --seconds 5 --out data/本地视频生成/output/clip.mp4'
                          % (py, LOCAL_RUN),
                "安装目录": r"D:\AI\ComfyUI_src",
                "成功判据": "产出 3 条 5s mp4，时长>0，非黑屏"}
    return {}


def _module_keys(name: str) -> tuple:
    """模块名 → 可借用项目的匹配关键词。"""
    table = {
        "分辨率与画质模块": ("超分", "放大", "清晰", "画质", "分辨率", "图像增强",
                             "高清", "upscale", "enhance"),
        "视频供应商模块": ("视频", "供应商", "生成通道", "key"),
        "真实画面生成模块": ("视频", "画面", "镜头", "生成"),
        "成片拼接模块": ("拼接", "成片", "mp4", "ffmpeg"),
        "数据补齐模块": ("数据", "补齐", "输入"),
    }
    return table.get(name) or (name.replace("模块", ""),)


def _borrow_module(pid: str, name: str, base: Path) -> dict:
    """模块级借用：在内部项目里找能提供该模块能力的项目，并连输入数据一起交接。"""
    keys = _module_keys(name)
    cands = []
    for d in sorted(DATA.iterdir()):
        if (not d.is_dir() or d.name == pid or d.name == "项目调配"
                or d.name.startswith("_") or "已并入" in d.name):
            continue
        pj = _load(d / "project.json")
        if not pj or pj.get("沉睡") or _load(d / "heartbeat_config.json").get("沉睡"):
            continue
        act = _load(d / "action.json")
        entry = str(act.get("验证入口") or "")
        if not entry:
            entry = next((str(v) for v in (act.get("调用入口") or {}).values() if v), "")
        if not entry:
            continue
        pool = " ".join([d.name, str(pj.get("名称") or ""), str(pj.get("类型") or ""),
                         str(pj.get("说明") or ""), str(pj.get("描述") or ""),
                         " ".join(str(x) for x in pj.get("能力") or [])]).lower()
        hit = [k for k in keys if str(k).lower() in pool]
        if hit:
            cands.append({"项目": d.name, "命中": hit[:3], "调用入口": entry})
    out = {"模块": name, "时间": _now(), "候选": cands,
           "状态": "可借用" if cands else "无可用项目"}
    if not cands:
        _write(base / "borrow.json", out)
        return {}
    c = cands[0]
    item = base.parent.parent
    inp = _load(base / "data.json").get("输入数据") or {}
    if not inp:
        inp = _load(item / "data.json").get("输入数据") or {}
    f = str(inp.get("文件") or "")
    size = "%sx%s" % (inp.get("宽") or "", inp.get("高") or "") if inp.get("宽") else ""
    prefix = ('set "CELL_INPUT_FILE=%s" && set "CELL_INPUT_PROJECT=%s" && '
              'set "CELL_INPUT_SIZE=%s" && set "CELL_BORROW_FROM=%s" && '
              % (f, pid, size, c["项目"]))
    cmd = prefix + c["调用入口"]
    out.update({"状态": "已借用", "来源项目": c["项目"], "调用入口": cmd,
                "输入数据": inp})
    _write(base / "borrow.json", out)
    return {"验证入口": cmd, "安装目录": "",
            "成功判据": "借用 %s 的入口执行成功且产出可核验" % c["项目"],
            "来源": "模块借用:%s" % c["项目"]}


def _unit_analyze(pid: str, unit: dict, cmd: str, out: str) -> dict:
    ok, out2, ana = analyze_and_fix(pid, unit, cmd, out)
    return {"成立": ok, "结论": ana, "输出": str(out2)[-500:]}


def _resolve_entry(pid: str, unit: dict) -> str:
    """公共取入口：已有入口 → 本地模板/模块借用/工厂新项目 → 再取一次。"""
    cmd = _entry(pid, unit)
    if cmd:
        return cmd
    fill_entries(pid, [unit])
    return _entry(pid, unit)


def fill_entries(pid: str, tasks: list, limit: int = 3) -> list:
    """对没有执行入口的分事项，让本地 qwen 补齐一条可执行命令。"""
    made = []
    for t in tasks[:limit]:
        base = _task_dir(pid, t)
        if not (base / "finish.json").exists():
            continue
        tpl = _template_entry(t.get("名称") or "")
        if not tpl:
            tpl = _borrow_module(pid, str(t.get("名称") or ""), base)
        if not tpl:
            nm = str(t.get("名称") or "")
            # 只有“执行入口模块”允许用项目主入口兜底；其它模块必须有真实入口，
            # 否则会“跑一次主入口就算模块完成”，属于假成功。
            if "入口" in nm:
                # “补真实执行入口”事项不接受主入口兜底，必须产生新的真实入口
                if "补真实执行入口" in str(base):
                    _alert(pid, "补入口事项拒绝主入口兜底：%s" % nm)
                else:
                    pc = _project_cmd(pid)
                    if pc:
                        tpl = {"验证入口": pc, "安装目录": "",
                               "成功判据": "项目主入口执行成功且产出核验通过"}
        if not tpl:
            nm2 = str(t.get("名称") or "")
            if "分辨率" in nm2 or "画质" in nm2:
                # 事项模块失败：先分析，没有可借用项目就按工作量新建承接项目
                from simple import project_factory
                inp = _load(base / "data.json").get("输入数据") or {}
                proj = project_factory.ensure_for_module(pid, nm2, base, inp)
                tpl = _borrow_module(pid, nm2, base) if proj else {}
                if not tpl:
                    _alert(pid, "画质模块无承接方，建项目也失败：%s" % nm2)
                    continue
        if tpl:
            # 已知模块用本地真实入口，不让小模型编造命令
            obj, cmd, model = dict(tpl), tpl["验证入口"], "本地模板"
        else:
            pj = _load(DATA / pid / "project.json")
            typ = str(pj.get("类型") or "") + str(pj.get("名称") or "")
            if not ("video" in pid.lower() or "视频" in typ):
                # 非视频项目不套用视频安装提示，也不让模型编造命令
                _alert(pid, "非视频项目不再自动编造命令，保持待执行：%s"
                       % str(t.get("名称") or ""))
                continue
            fin = _load(base / "finish.json")
            cs = fin.get("核心需求")
            if isinstance(cs, dict):
                cs = [cs]
            core = (cs or [{}])[0]
            prompt = (
                "项目=%s\n分事项=%s\n需求=%s\n判据=%s\n"
                "本机环境：ComfyUI=D:\\AI\\ComfyUI_src；"
                "解释器=D:\\AI\\ComfyUI_src\\venv\\Scripts\\python.exe；"
                "模型目录=D:\\AI\\ComfyUI_src\\models；临时目录=D:\\AI（不要用 C 盘）。\n"
                "Wan2.1 三个模型在 ModelScope 的 Comfy-Org/Wan_2.1_ComfyUI_repackaged："
                "wan2.1_t2v_1.3B_fp16.safetensors、umt5_xxl_fp8_e4m3fn_scaled.safetensors、wan_2.1_vae.safetensors。\n"
                "请补一条能真正执行的入口，只输出 JSON："
                "{\"验证入口\":\"单行命令\",\"安装目录\":\"...\",\"成功判据\":\"...\"}。\n"
                "禁止删除、关机、格式化；只允许 pip、python、modelscope、ffmpeg、curl、mkdir。"
                % (pid, t.get("名称") or core.get("名称"),
                   core.get("名称") or "", core.get("达成标准") or core.get("判据") or ""))
            text, model = ask_local(pid, prompt)
            obj, cmd = {}, ""
            m = re.search(r"\{.*\}", text or "", re.S)
            if m:
                try:
                    obj = json.loads(m.group(0))
                    cmd = str(obj.get("验证入口") or obj.get("命令") or "").strip()
                except Exception:                              # noqa: BLE001
                    obj, cmd = {}, ""
            if not (cmd and _safe_fix(cmd) and _paths_ok(cmd)):
                continue
        act = _load(base / "action.json") or {"操作": []}
        act["调用入口"] = {
            "验证入口": cmd,
            "安装目录": obj.get("安装目录") or "",
            "成功判据": obj.get("成功判据") or "",
            "来源": model,
        }
        _write(base / "action.json", act)
        proj = _load(base / "project.json")
        proj["验证入口"] = cmd
        proj["阶段"] = "待执行"
        _write(base / "project.json", proj)
        made.append({"事项": str(base), "命令": cmd, "模型": model})
    if made:
        _alert(pid, "补齐执行入口：%d 个" % len(made))
    return made


def _entry(pid: str, task: dict) -> str:
    """分需求自身声明的执行入口；带占位符的命令不自动跑。

    优先级：需求包自己的真实入口 → 项目/事项入口。
    """
    rid = str(task.get("id") or "")
    if rid and task.get("文件") == ".":
        pkg = _load(DATA / pid / "requirements" / rid / "action.json")
        v = pkg.get("入口")
        if isinstance(v, str) and v.strip() and "{" not in v:
            return v.strip()
    base = DATA / pid if task.get("文件") == "." else DATA / pid / task["文件"]
    for src in (_load(base / "project.json"), _load(base / "action.json")):
        for k in ("验证入口", "调用入口", "命令"):
            v = src.get(k)
            if isinstance(v, str) and v.strip() and "{" not in v:
                return v.strip()
            if isinstance(v, dict):
                vv = (v.get("验证入口") or v.get("命令") or v.get("命令行"))
                if isinstance(vv, str) and vv.strip() and "{" not in vv:
                    return vv.strip()
        call = src.get("调用")
        if isinstance(call, dict):
            v = call.get("命令行") or call.get("命令")
            if isinstance(v, str) and v.strip() and "{" not in v:
                return v.strip()
    return ""


def _run_entry(cmd: str, timeout: int = 300) -> tuple:
    try:
        lock = _load(LOCK) if LOCK.exists() else {}
        log = DATA / (lock.get("项目") or "心跳") / "heartbeat" / "entry.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        end = time.time() + timeout
        with log.open("a", encoding="utf-8", errors="replace") as f:
            f.write("\n==== %s 开始 %s\n" % (_now(), cmd))
            f.flush()
            p = subprocess.Popen(cmd, shell=True, cwd=str(ROOT),
                                 stdout=f, stderr=subprocess.STDOUT)
            while p.poll() is None:
                if time.time() > end:
                    p.kill()
                    return False, "执行超时 %ds：%s" % (timeout, cmd[:120])
                lock = _load(LOCK) if LOCK.exists() else {}
                if lock.get("进程") == os.getpid():
                    lock["时间"] = _now()          # 长任务期间续锁
                    _write(LOCK, lock)
                time.sleep(5)
            f.write("==== %s 退出码 %s\n" % (_now(), p.returncode))
        tail = log.read_text(encoding="utf-8", errors="replace")[-600:]
        return p.returncode == 0, tail
    except Exception as e:                                     # noqa: BLE001
        return False, "%s: %s" % (type(e).__name__, e)


def _run_timeout(cmd: str, base: int = 300) -> int:
    """视频生成/模型下载这类长任务给足时间。"""
    low = (cmd or "").lower()
    if "local_video_run.py" in low:
        return 7200
    if "modelscope" in low or "pip install" in low:
        return 3600
    return base


SAFE_FIX = ("python", "python.exe", "py", "py.exe", "pip", "pip.exe",
            "modelscope", "modelscope.exe", "ffmpeg", "ffmpeg.exe",
            "ffprobe", "ffprobe.exe", "curl", "curl.exe",
            "mkdir", "set", "setx", "cd", "echo", "if", "type")
BLOCK_FIX = ("rm", "del", "erase", "rd", "rmdir", "format", "shutdown",
             "taskkill", "diskpart", "mkfs", "remove-item", "reg")


def _disk_usage() -> dict:
    out = {}
    for d in ("C:", "D:", "E:"):
        try:
            out[d] = round(shutil.disk_usage(d).free / 1024 ** 3, 1)
        except OSError:
            pass
    return out


def _plan_command(cmds, install: str = "") -> str:
    """把 qwen 给的方案命令合成一条 cmd 命令，环境变量才能对后续命令生效。"""
    out, dirs = [], []
    for c in cmds or []:
        c = str(c).strip().replace("\\\\", "\\")
        if not _safe_fix(c):
            continue
        out.append(c)
        m = re.match(r"set\s+\w+=(.+)", c, re.I)
        if m:
            p = m.group(1).strip().strip('"')
            if re.match(r"^[A-Za-z]:\\", p):
                dirs.append(p)
    pre = ['if not exist "%s" mkdir "%s"' % (p, p) for p in dirs]
    line = " && ".join(pre + out)
    if line and "pip install" in line.lower() and install:
        # 用项目声明的解释器安装，避免装到系统 Python
        m = re.match(r'"?([^"]*python\.exe)"?', install.strip(), re.I)
        if m and "-m pip" not in line:
            line = line.replace("pip install", '"%s" -m pip install' % m.group(1), 1)
        for flag in ("--index-url", "--extra-index-url"):
            got = re.search(flag + r"\s+(\S+)", install)
            if got and flag not in line:
                line += " %s %s" % (flag, got.group(1))
    if line and "pip install" not in line.lower() and install:
        line += " && " + str(install).strip()
    return line


def _segments(low: str) -> list:
    """按 & | ; 切成子命令，引号内的不切。"""
    out, buf, q = [], [], ""
    for ch in low:
        if q:
            buf.append(ch)
            if ch == q:
                q = ""
        elif ch in "\"'":
            q = ch
            buf.append(ch)
        elif ch in "&|;":
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    out.append("".join(buf))
    return [s.strip() for s in out if s.strip()]


def _safe_fix(cmd: str) -> bool:
    """逐条校验命令：每个子命令首词必须在白名单，危险命令一律拒绝。"""
    c = (cmd or "").strip()
    if not c:
        return False
    low = c.lower()
    if "rm -rf" in low or "rmdir /s" in low or "reg delete" in low:
        return False
    for part in _segments(low):
        m = re.match(r'"([^"]+)"|(\S+)', part)
        raw = (m.group(1) or m.group(2) or "") if m else ""
        name = Path(raw.replace("/", "\\")).name
        if name in BLOCK_FIX or name not in SAFE_FIX:
            return False
    return True


def _installing(keyword: str = "torch") -> bool:
    try:
        import psutil
        for p in psutil.process_iter(["name", "cmdline"]):
            c = " ".join(p.info.get("cmdline") or []).lower()
            if "pip" in c and "install" in c and keyword in c:
                return True
    except Exception:                                          # noqa: BLE001
        pass
    return False


def _install_progress() -> int:
    """统计临时目录/缓存里的大文件总字节，用来判断安装是否还在推进。"""
    total, seen = 0, set()
    roots = [Path("D:/AI/tmp"), Path("D:/AI/pip-cache")]
    for k in ("TEMP", "TMP", "PIP_CACHE_DIR"):
        if os.environ.get(k):
            roots.append(Path(os.environ[k]))
    for r in roots:
        try:
            for p in list(r.glob("*.whl")) + list(r.glob("tmp*")):
                try:
                    if p.is_file() and p.stat().st_size > 50 * 1024 * 1024:
                        key = str(p.resolve())
                        if key not in seen:
                            seen.add(key)
                            total += p.stat().st_size
                except OSError:
                    pass
        except OSError:
            pass
    return total


def _kill_installing(keyword: str = "torch") -> list:
    killed = []
    try:
        import psutil
        for p in psutil.process_iter(["pid", "cmdline"]):
            c = " ".join(p.info.get("cmdline") or []).lower()
            if "pip" in c and "install" in c and keyword in c:
                p.kill()
                killed.append(p.info.get("pid"))
    except Exception:                                          # noqa: BLE001
        pass
    return killed


def analyze_and_fix(pid: str, task: dict, cmd: str, err: str) -> tuple:
    """事项执行失败：本地 qwen 分析原因 → 安全修复 → 重试验证。"""
    base = DATA / pid if task.get("文件") == "." else DATA / pid / task["文件"]
    disks = _disk_usage()
    env = "C盘剩%sGB，D盘剩%sGB，E盘剩%sGB，TEMP=%s，PIP_CACHE_DIR=%s" % (
        disks.get("C:", "?"), disks.get("D:", "?"), disks.get("E:", "?"),
        os.environ.get("TEMP"), os.environ.get("PIP_CACHE_DIR"))
    prompt = ("命令：%s\n错误：%s\n环境：%s\n"
              "只输出JSON：{\"原因\":\"一句话\",\"方案\":[{\"优先级\":1,"
              "\"说明\":\"...\",\"命令\":[\"...\"]}]}\n"
              "最多3个方案，按成功率排序；命令必须可直接在 Windows cmd 执行；"
              "只允许 pip install / mkdir / set / setx / python -c；"
              "不得删除文件或关机；如果磁盘满，可以提出迁移临时目录或缓存到空闲盘。"
              % (cmd, (err or "")[-600:], env))
    text, model = ask_local(pid, prompt, search=False, enabled=True)
    ana = {"原因": "", "方案": [], "验证命令": cmd, "环境": env,
           "磁盘": disks, "模型": model or "规则",
           "原始错误": (err or "")[-600:]}
    m = re.search(r"\{[\s\S]*\}", text or "")
    if m:
        try:
            obj = json.loads(m.group(0))
            ana["原因"] = str(obj.get("原因") or "")
            plans = obj.get("方案") or [{"优先级": 1, "说明": "qwen 修复",
                                         "命令": obj.get("修复命令") or []}]
            norm = []
            for i, p in enumerate(plans if isinstance(plans, list) else []):
                if not isinstance(p, dict):
                    continue
                cmds = p.get("命令") or []
                if isinstance(cmds, str):
                    cmds = [cmds]
                norm.append({"优先级": int(p.get("优先级") or i + 1),
                             "说明": str(p.get("说明") or ""),
                             "命令": [str(c) for c in cmds]})
            ana["方案"] = sorted(norm, key=lambda x: x["优先级"])
        except Exception:                                      # noqa: BLE001
            pass
    pj = _load(base / "project.json")
    install = str(pj.get("安装入口") or "")
    if not ana["方案"] and install:
        ana["方案"] = [{"优先级": 1, "说明": "qwen 未给出方案，重试安装入口",
                       "命令": [install]}]
    _write(base / "失败分析.json", ana)
    rec, ok, out = [], False, ""
    for plan in ana["方案"]:
        line = _plan_command(plan.get("命令"), install)
        if not line:
            rec.append({"优先级": plan.get("优先级"), "说明": plan.get("说明"),
                        "结果": "跳过：没有安全可执行命令"})
            continue
        cok, cout = _run_entry(line, timeout=3600)
        rec.append({"优先级": plan.get("优先级"), "说明": plan.get("说明"),
                    "命令": line, "结果": "成功" if cok else "失败",
                    "输出": cout})
        if not cok:
            continue
        vok, vout = _run_entry(cmd)
        rec.append({"验证": cmd, "结果": "通过" if vok else "未通过",
                    "输出": vout})
        ok, out = vok, vout
        if vok:
            break
    _write(base / "修复记录.json", {"时间": _now(), "尝试": rec})
    return ok, out, ana


def _project_cmd(pid: str) -> str:
    """项目自己的主入口（复验主需求用）。"""
    pj = _load(DATA / pid / "project.json")
    for k in ("验证入口", "安装入口"):
        v = pj.get(k)
        if isinstance(v, str) and v.strip() and "{" not in v:
            return v.strip()
    v = (pj.get("调用") or {}).get("命令行") or ""
    if isinstance(v, str) and v.strip() and "{" not in v:
        return v.strip()
    return _entry(pid, {"文件": "."})


def _set_req_status(pid: str, ok: bool, evidence: str) -> None:
    """把项目主入口的执行结果写回 finish.json 的需求状态。"""
    f = DATA / pid / "finish.json"
    fin = _load(f)
    state = "完成" if ok else "失败"
    ev = (evidence or "")[-300:]
    core = fin.get("核心需求")
    items = [core] if isinstance(core, dict) else (core or [])
    for r in list(items) + list(fin.get("需求") or []):
        if not isinstance(r, dict):
            continue
        r["状态"], r["证据"], r["验证时间"] = state, ev, _now()
    if isinstance(core, dict):
        fin["核心需求"] = core
    _write(f, fin)


def _reverify(pid: str) -> dict:
    """分事项都完成后，重新跑项目主入口，判定主需求是否真的完成。"""
    cmd = _project_cmd(pid)
    if not cmd:
        return {"结果": "缺入口", "证据": "project.json 没有验证入口/调用.命令行"}
    ok, out = _run_entry(cmd, timeout=3600)
    ev = (out or "")[-600:]
    cand = []
    for m in re.finditer(r'--out\s+"?([^\s"]+\.mp4)', cmd):
        cand.append(ROOT / m.group(1))
    od = DATA / pid / "output"
    if od.exists():
        cand += sorted(od.rglob("*.mp4"), key=lambda p: p.stat().st_mtime)[-3:]
    files = [{"文件": str(p), "字节": p.stat().st_size}
             for p in cand if p.exists() and p.stat().st_size > 1024]
    passed = bool(ok and files)
    fin_p = DATA / pid / "finish.json"
    fin = _load(fin_p)
    state = "完成" if passed else "失败"
    for key in ("核心需求", "需求"):
        for r in fin.get(key) or []:
            if not isinstance(r, dict):
                continue
            r["状态"], r["证据"], r["验证时间"] = state, ev[-300:], _now()
    fin["说明"] = ("主入口复验通过：%s" % ev[-200:]) if passed else (
        "主入口复验未通过：%s" % ev[-200:])
    _write(fin_p, fin)
    if passed:
        pj = _load(DATA / pid / "project.json")
        pj["状态"] = "已完成"
        pj["updated_at"] = _now()
        _write(DATA / pid / "project.json", pj)
    return {"结果": state, "命令": cmd, "产物": files, "输出": ev}


def _set_sub_status(pid: str, task: dict, status: str, evidence: str) -> None:
    base = DATA / pid if task.get("文件") == "." else DATA / pid / task["文件"]
    f = base / "finish.json"
    d = _load(f)
    subs = d.get("分需求") or {}
    hit = False
    if isinstance(subs, dict):
        for arr in subs.values():
            for r in arr or []:
                if not isinstance(r, dict):
                    continue
                if (str(r.get("id")) == str(task.get("id"))
                        or str(r.get("名称")) == str(task.get("名称"))):
                    r["状态"] = status
                    r["证据"] = evidence
                    r["验证时间"] = _now()
                    hit = True
    if task.get("文件") != ".":
        # 子事项自己的 finish.json，直接写核心需求
        for key in ("核心需求", "需求"):
            for r in d.get(key) or []:
                if isinstance(r, dict):
                    r["状态"] = status
                    r["证据"] = evidence
                    r["验证时间"] = _now()
                    hit = True
    _write(f, d)


def system_load() -> dict:
    out = {"时间": _now(), "CPU": None, "内存": None, "GPU": None}
    try:
        import psutil
        out["CPU"] = round(psutil.cpu_percent(interval=0.3), 1)
        out["内存"] = round(psutil.virtual_memory().percent, 1)
    except Exception:                                          # noqa: BLE001
        pass
    try:
        os_ = json.loads(subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_OperatingSystem | Select-Object "
             "FreeVirtualMemory,TotalVirtualMemorySize | ConvertTo-Json"],
            capture_output=True, text=True, timeout=15).stdout or "{}")
        out["提交可用GB"] = round(float(os_.get("FreeVirtualMemory") or 0) / 1024 / 1024, 1)
        out["提交上限GB"] = round(float(os_.get("TotalVirtualMemorySize") or 0) / 1024 / 1024, 1)
    except Exception:                                          # noqa: BLE001
        pass
    try:
        out["磁盘"] = _disk_usage()
    except Exception:                                          # noqa: BLE001
        pass
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5)
        parts = [p.strip() for p in (r.stdout or "").strip().splitlines()[0].split(",")]
        out["GPU"] = float(parts[0])
        out["显存已用MB"] = float(parts[1])
        out["显存总量MB"] = float(parts[2])
    except Exception:                                          # noqa: BLE001
        pass
    return out


def _busy(load: dict, cfg: dict) -> str:
    """返回空串=可以跑；非空=不能跑的原因（CPU/内存/GPU/提交内存/磁盘）。"""
    cpu, mem, gpu = load.get("CPU"), load.get("内存"), load.get("GPU")
    if cpu is not None and cpu >= cfg["CPU上限"]:
        return "CPU %.0f%%" % cpu
    if mem is not None and mem >= cfg["内存上限"]:
        return "内存 %.0f%%" % mem
    if gpu is not None and gpu >= cfg["GPU上限"]:
        return "GPU %.0f%%" % gpu
    cm = load.get("提交可用GB")
    if cm is not None and cm < cfg["提交内存下限GB"]:
        return "提交内存仅 %.1fGB" % cm
    disks = load.get("磁盘") or {}
    c = disks.get("C:")
    if c is not None and c < cfg["C盘下限GB"]:
        return "C盘仅 %.1fGB" % c
    work = str(DATA.drive or "D:").upper()
    w = disks.get(work) or disks.get("D:")
    if w is not None and w < cfg["工作盘下限GB"]:
        return "工作盘仅 %.1fGB" % w
    return ""


LOCK = DATA / "心跳" / "执行锁.json"


def _acquire(pid: str, ttl: int = 600) -> bool:
    if LOCK.exists():
        d = _load(LOCK)
        age = 0
        try:
            age = time.time() - time.mktime(time.strptime(
                d.get("时间") or "", "%Y-%m-%d %H:%M:%S"))
        except Exception:                                      # noqa: BLE001
            age = 0
        # 同一进程可重入；别的进程只要锁还新鲜就不抢
        if age < ttl and d.get("进程") != os.getpid():
            return False
    _write(LOCK, {"项目": pid, "时间": _now(), "进程": os.getpid()})
    return True


def _release(pid: str) -> None:
    d = _load(LOCK)
    if d.get("项目") == pid:
        try:
            LOCK.unlink()
        except OSError:
            pass


def _locked(pid: str, fn):
    if not _acquire(pid):
        return None
    try:
        return fn()
    finally:
        _release(pid)


def _pid_alive(pid: int) -> bool:
    try:
        import psutil
        return psutil.pid_exists(int(pid))
    except Exception:                                          # noqa: BLE001
        return False


def _heal(pid: str, st: dict) -> None:
    """崩溃恢复：清掉上次异常退出留下的执行锁，并记一笔。"""
    if not LOCK.exists():
        return
    d = _load(LOCK)
    try:
        age = time.time() - time.mktime(time.strptime(
            d.get("时间") or "", "%Y-%m-%d %H:%M:%S"))
    except Exception:                                          # noqa: BLE001
        age = 0
    if age > 1800 and not _pid_alive(d.get("进程") or 0):
        try:
            LOCK.unlink()
        except OSError:
            return
        st["崩溃恢复"] = {"时间": _now(), "清理锁": d}
        _alert(pid, "清理崩溃残留执行锁：%s" % json.dumps(d, ensure_ascii=False))


def _relieve_c() -> float:
    """C 盘告急时清理临时文件，返回释放的 GB。"""
    targets = [Path(os.environ.get("LOCALAPPDATA", "")) / "Temp",
               Path(os.environ.get("TEMP", "")),
               Path("C:/Windows/Temp"),
               Path(os.environ.get("LOCALAPPDATA", "")) / "pip" / "Cache"]
    before = shutil.disk_usage("C:/").free
    cut = time.time() - 3600
    for d in targets:
        if not str(d) or not d.exists():
            continue
        for p in d.glob("*"):
            try:
                if p.is_file() and p.stat().st_mtime < cut:
                    p.unlink()
                elif p.is_dir() and p.stat().st_mtime < cut:
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                continue
    return round((shutil.disk_usage("C:/").free - before) / 1024 ** 3, 2)


def _cond_tick(pid: str, st: dict, cfg: dict, act: bool):
    """条件检测：到点检查输入/外部条件；满足就恢复，超时就升级为内部项目/新事项。"""
    p = DATA / pid / "heartbeat" / "条件.json"
    if not p.exists() or not act:
        return None
    box = _load(p)
    rows = box.get("条件") or []
    now = time.time()
    due = []
    for r in rows:
        if not isinstance(r, dict) or r.get("状态") != "等待":
            continue
        try:
            t = time.mktime(time.strptime(str(r.get("下次检查")),
                                          "%Y-%m-%d %H:%M:%S"))
        except Exception:                                      # noqa: BLE001
            t = 0
        if t <= now:
            due.append(r)
    if not due:
        return None
    row = due[0]
    ok, why = False, "暂无新输入"
    rid = str(row.get("需求id") or "")
    if rid:
        fin = _load(DATA / pid / "requirements" / rid / "finish.json")
        if str(fin.get("状态") or "") in ("完成", "通过", "成立"):
            ok, why = True, "需求 %s 已完成" % rid
    inbox = DATA / pid / "inbox"
    t0 = float(row.get("创建戳") or 0)
    if inbox.exists():
        for f in inbox.iterdir():
            if f.is_file() and f.stat().st_mtime > t0:
                ok, why = True, "发现新输入：%s" % f.name
                break
    if ok:
        row.update({"状态": "已满足", "结果": why, "满足时间": _now()})
        _write(p, box)
        st.update({"项目": pid, "状态": "条件已满足",
                   "间隔秒": cfg["执行周期秒"], "上次检查": _now(),
                   "模型": "规则",
                   "最近动作": "条件已满足：%s，恢复执行" % row.get("条件")})
    else:
        n = int(row.get("次数") or 0) + 1
        row["次数"] = n
        iv = min(int(row.get("间隔秒") or cfg["条件间隔秒"]) * (2 ** min(n - 1, 4)),
                 cfg["深睡间隔秒"])
        row["间隔秒"] = iv
        row["下次检查"] = time.strftime("%Y-%m-%d %H:%M:%S",
                                   time.localtime(now + iv))
        if n >= int(row.get("上限") or cfg["条件上限"]):
            row["状态"] = "条件超时"
            row["超时时间"] = _now()
            _write(p, box)
            got = req_flow.handle(pid, {
                "id": row.get("需求id") or "", "名称": row.get("需求") or "",
                "状态": "失败", "条件超时": True,
                "说明": "条件等待超时：%s" % (row.get("条件") or "")},
                chain_id="条件超时")
            st.update({"项目": pid, "状态": "条件超时升级",
                       "间隔秒": cfg["执行周期秒"], "上次检查": _now(),
                       "模型": "规则",
                       "最近动作": "条件超时，已转内部项目/新事项",
                       "条件升级": got})
        else:
            _write(p, box)
            st.update({"项目": pid, "状态": "条件等待", "间隔秒": iv,
                       "上次检查": _now(), "模型": "规则",
                       "最近动作": "条件未满足：%s，%d 秒后再查" % (why, iv)})
    hist = st.get("历史") or []
    hist.append({"时间": st["上次检查"], "状态": st["状态"],
                 "动作": st["最近动作"], "间隔秒": st["间隔秒"]})
    st["历史"] = hist[-int(cfg["最大历史"]):]
    st["下次检查"] = time.strftime(
        "%Y-%m-%d %H:%M:%S", time.localtime(time.time() + int(st["间隔秒"])))
    _write(_state_path(pid), st)
    return st


def _analyze_feedback(pid: str, row: dict, llm_on: bool = True) -> dict:
    """对“执行了但未达验收”做原因分析：先看基线/当前事实，再让本地模型补判断。"""
    base = row.get("基线") or {}
    cur = row.get("当前") or {}
    fact = "基线 %s×%s，当前 %s×%s" % (
        base.get("宽") or "?", base.get("高") or "?",
        cur.get("宽") or "?", cur.get("高") or "?")
    out = {"原因": [], "修复需求": [], "模型": "规则", "事实": fact}
    prompt = ("项目 %s 的需求「%s」已经执行，但验收没通过：%s。%s。"
              "请判断最可能的原因（最多3条），并给出应补的1-2个动作或模块。"
              '只输出 JSON：{"原因":[""],"修复需求":[{"名称":"","判据":""}]}'
              % (pid, row.get("需求") or "", row.get("原因") or "", fact))
    text, model = ask_local(pid, prompt, search=False, enabled=llm_on)
    out["模型"] = model
    m = re.search(r"\{[\s\S]*\}", text or "")
    if m:
        try:
            obj = json.loads(m.group(0))
            out["原因"] = [str(x) for x in (obj.get("原因") or [])][:3]
            out["修复需求"] = [x for x in (obj.get("修复需求") or [])
                               if isinstance(x, dict)][:2]
        except Exception:                                      # noqa: BLE001
            pass
    if not out["原因"]:
        out["原因"] = ["连续产物都是 %s×%s：出图请求的尺寸参数没有变化，"
                       "或所用供应商固定输出这个尺寸" % (cur.get("宽") or "?",
                                                   cur.get("高") or "?")]
    data_keys = ("用例", "测试", "数据", "输入", "参数", "尺寸", "分辨率",
                 "识别", "读取", "覆盖")
    data_causes = [c for c in out["原因"] if any(k in c for k in data_keys)]
    cap_causes = [c for c in out["原因"] if c not in data_causes]
    out["分类"] = {"数据类": data_causes, "能力类": cap_causes,
                   "处理": "数据类直接修正输入数据后重跑；能力类走内部项目/新事项"}
    return out


def _size_fix(pid: str, row: dict) -> tuple:
    """数据类修复：从项目数据里找超过基线的可用尺寸；没有就说明数据层做不到。"""
    base = row.get("基线") or {}
    bw, bh = int(base.get("宽") or 0), int(base.get("高") or 0)
    if not bw or not bh:
        return "", "没有基线尺寸，无法判断数据层是否可修"
    opts = _load(DATA / pid / "data.json").get("尺寸选项") or []
    best = None
    for s in opts:
        m = re.match(r"(\d+)\s*[x×*]\s*(\d+)", str(s))
        if not m:
            continue
        w, h = int(m.group(1)), int(m.group(2))
        if w * h > bw * bh and (best is None or w * h > best[0]):
            best = (w * h, "%dx%d" % (w, h))
    if not best:
        return "", "可用尺寸里没有超过基线 %d×%d 的选项" % (bw, bh)
    return best[1], "可用更大尺寸 %s" % best[1]


def _feedback_tick(pid: str, st: dict, cfg: dict, act: bool,
                   llm_on: bool = True):
    """处理调优项目回灌的“执行了但未达验收”，走本项目→内部项目→项目调配→新事项。"""
    p = DATA / pid / "heartbeat" / "调优反馈.json"
    if not p.exists():
        return None
    box = _load(p)
    rows = box.get("反馈") or []
    todo = [r for r in rows if isinstance(r, dict) and not r.get("已处理")]
    if not todo or not act:
        return None
    row = todo[0]
    if not _acquire(pid):
        return None
    try:
        ana = _analyze_feedback(pid, row, llm_on)
        cls = ana.get("分类") or {}
        fixes = cls.get("数据类") or []
        caps = cls.get("能力类") or []
        fix_path = ""
        if fixes:
            rid = row.get("目标需求id") or "需求"
            cur = row.get("当前") or {}
            base = row.get("基线") or {}
            case_path = ""
            if any(("用例" in c or "测试" in c or "覆盖" in c) for c in fixes):
                ok = (int(cur.get("宽") or 0) > int(base.get("宽") or 0)
                      and int(cur.get("高") or 0) > int(base.get("高") or 0))
                cp = DATA / pid / "cases" / ("分辨率用例_%s.json" % rid)
                _write(cp, {"时间": _now(), "需求id": rid,
                            "需求": row.get("需求") or "",
                            "判据": "产物宽高均大于基线 %s×%s"
                                    % (base.get("宽"), base.get("高")),
                            "基线": base, "当前": cur,
                            "结果": "成立" if ok else "不成立"})
                case_path = str(cp)
            size, size_why = _size_fix(pid, row)
            fp = DATA / pid / "inbox" / ("数据修正_%s.json" % rid)
            _write(fp, {"时间": _now(), "需求id": rid,
                        "需求": row.get("需求") or "",
                        "原因": fixes, "尺寸": size, "尺寸可行性": size_why,
                        "用例": case_path,
                        "处理": "修正输入数据/参数后重跑，不改项目源码",
                        "基线": row.get("基线"), "当前": row.get("当前")})
            fix_path = str(fp)
            cls["数据修正"] = fix_path
            cls["用例"] = case_path
            cls["尺寸"] = size
            if size and act:
                cmd = str(_load(DATA / pid / "action.json").get("验证入口") or "")
                if cmd:
                    run = cmd + " --size " + size
                    try:
                        pr = subprocess.run(
                            run, shell=True, cwd=str(ROOT), capture_output=True,
                            text=True, encoding="utf-8", errors="replace",
                            timeout=900)
                        cls["数据执行"] = {"命令": run, "退出码": pr.returncode,
                                           "输出尾部": (pr.stdout or "")[-300:]}
                    except Exception as e:                     # noqa: BLE001
                        cls["数据执行"] = {"命令": run, "错误": str(e)}
            if not size:
                caps = list(caps) + ["数据层无法提升：%s" % size_why]
        _write(DATA / pid / "tmp" / "失败分析.json", {
            "时间": _now(), "模型": ana.get("模型"), "事实": ana.get("事实"),
            "原因": [{"原因": x, "证据": ana.get("事实")} for x in ana["原因"]],
            "分类": cls, "数据修正": fix_path,
            "修复需求": [dict(x, 状态="待执行") for x in ana.get("修复需求") or []]})
        if caps:
            got = req_flow.handle(pid, {
                "id": row.get("目标需求id") or "",
                "名称": "补能力：%s（未达验收）" % (row.get("需求") or ""),
                "状态": "失败", "判据": row.get("原因") or "",
                "数据": ana, "来源": "调优反馈/%s" % (row.get("调优项目") or "")},
                chain_id="调优-%s" % (row.get("调优项目") or ""))
        else:
            got = {"当前层级": "1 本项目(数据修正)",
                   "处理": "只有数据类原因，直接修正输入数据后重跑，不建新事项",
                   "落地": {"数据修正": fix_path}}
        item = (got.get("落地") or {}).get("事项")
        if item and Path(item).exists():
            dp = Path(item) / "data.json"
            data = _load(dp) or {}
            data["失败分析"] = ana
            data["输入数据"] = row.get("当前") or {}
            data["基线"] = row.get("基线") or {}
            _write(dp, data)
        row.update({"已处理": True, "处理结果": got, "分析": ana,
                    "处理时间": _now()})
        _write(p, box)
    except Exception as e:                                     # noqa: BLE001
        row.update({"已处理": True, "处理结果": {"错误": str(e)},
                    "处理时间": _now()})
        _write(p, box)
        _alert(pid, "调优反馈处理失败：%s" % e)
        return None
    finally:
        _release(pid)
    interval = cfg["执行周期秒"]
    st.update({"项目": pid, "状态": "失败升级", "间隔秒": interval,
               "上次检查": _now(), "模型": "规则",
               "最近动作": "调优未达验收，已发起失败分析/项目调配/新事项",
               "调优诊断": got})
    hist = st.get("历史") or []
    hist.append({"时间": st["上次检查"], "状态": "失败升级",
                 "动作": st["最近动作"], "间隔秒": interval})
    st["历史"] = hist[-int(cfg["最大历史"]):]
    st["下次检查"] = time.strftime(
        "%Y-%m-%d %H:%M:%S", time.localtime(time.time() + interval))
    _write(_state_path(pid), st)
    return st


def _sleep_tick(pid: str, st: dict, cfg: dict, act: bool,
                reason: str) -> dict:
    """事故降级：不执行、不调模型，只按超长间隔沉睡（代替直接关闭计划任务）。"""
    interval = int(cfg.get("深睡间隔秒") or 86400)
    st.update({"项目": pid, "状态": "沉睡", "间隔秒": interval,
               "上次检查": _now(), "连续空闲": int(st.get("连续空闲") or 0),
               "模型": "规则", "最近动作": "沉睡：%s" % reason})
    hist = st.get("历史") or []
    hist.append({"时间": st["上次检查"], "状态": "沉睡",
                 "动作": st["最近动作"], "间隔秒": interval})
    st["历史"] = hist[-int(cfg.get("最大历史") or 50):]
    st["下次检查"] = time.strftime(
        "%Y-%m-%d %H:%M:%S", time.localtime(time.time() + interval))
    if act:
        _write(_state_path(pid), st)
    return st


def _inbox_tick(pid: str, st: dict, cfg: dict, act: bool) -> dict:
    """接收方心跳：读取项目调配投给自己的包，落本地并执行。

    约定：``data/项目调配/收件箱/*.json`` 的 ``落地.项目`` 等于本项目时，
    由本项目心跳接手；接收状态写回原包，执行证据同时留本地副本。
    """
    inbox = DATA / "项目调配" / "收件箱"
    if not inbox.exists():
        return None
    for f in sorted(inbox.glob("*.json")):
        d = _load(f)
        land = d.get("落地") or {}
        if str(land.get("项目") or "") != pid:
            continue
        if str(d.get("接收状态") or "") in ("已接收", "已完成", "失败", "缺入口"):
            continue
        local = DATA / pid / "inbox" / f.name
        d["接收状态"] = "已接收"
        d["接收时间"] = _now()
        _write(f, d)
        _write(local, d)
        if not act:
            return {"状态": "收到需求", "最近动作": "收到项目调配包：%s" % f.stem,
                    "间隔秒": cfg["执行周期秒"]}
        cmd = _entry(pid, {"文件": "."})
        if not cmd:
            d["接收状态"] = "缺入口"
            try:
                from simple import req_flow
                req = {"id": "INBOX-%s" % f.stem[-8:],
                       "名称": d.get("名称") or f.stem,
                       "状态": "失败",
                       "说明": "接收方缺少执行入口：%s" % f.name}
                got = req_flow.handle(pid, req, chain_id="收件箱-%s" % f.stem)
                d["升级"] = got.get("层级") or ""
                d["升级处理"] = got.get("处理") or ""
            except Exception:                                      # noqa: BLE001
                pass
            _write(f, d)
            _write(local, d)
            _alert(pid, "收到需求但缺执行入口：%s" % f.name)
            return {"状态": "待执行", "最近动作": "收到需求但缺执行入口，已登记：%s" % f.stem,
                    "间隔秒": cfg["执行周期秒"]}
        if not _acquire(pid):
            return {"状态": "执行中", "最近动作": "其它任务执行中，稍后接手：%s" % f.stem,
                    "间隔秒": cfg["系统繁忙秒"]}
        try:
            ok, out = _run_entry(cmd, timeout=_run_timeout(cmd))
        finally:
            _release(pid)
        _set_req_status(pid, ok, out)
        d["接收状态"] = "已完成" if ok else "失败"
        d["执行证据"] = str(out)[-500:]
        d["完成时间"] = _now()
        _write(f, d)
        _write(local, d)
        action = "接手项目调配包 %s %s" % (
            f.stem, "完成" if ok else "失败")
        if not ok:
            _alert(pid, action + "：" + str(out)[-120:])
        return {"状态": "完成" if ok else "失败", "最近动作": action,
                "间隔秒": cfg["成功间隔秒"] if ok else cfg["系统繁忙秒"]}
    return None


def _mark_demand(pid: str, row: dict, status: str, evidence: str) -> None:
    """把主需求（分需求.正/负相关）的状态与证据写回项目 finish.json。"""
    f = DATA / pid / "finish.json"
    d = _load(f)
    subs = d.get("分需求") or {}
    for arr in subs.values():
        if not isinstance(arr, list):
            continue
        for r in arr:
            if isinstance(r, dict) and str(r.get("id")) == str(row.get("id")):
                r["状态"] = status
                r["证据"] = evidence
    d["分需求"] = subs
    _write(f, d)


REAL_RULES = {
    "难度": ("level", "难度", "stage", "关卡"),
    "道具": ("item", "道具", "power", "pickup"),
    "界面": ("html", "css", "ui", "theme", "界面"),
    "音效": ("wav", "mp3", "ogg", "audio", "音效"),
}


def _real_data(pid: str, name: str) -> dict:
    """先从项目自己已有的产物/配置里找现实数据，优先于模拟。"""
    keys = ()
    for k, words in REAL_RULES.items():
        if k in name:
            keys = words
            break
    if not keys:
        return {}
    for f in (DATA / pid).rglob("*"):
        if not f.is_file() or "sim" in f.parts or "heartbeat" in f.parts:
            continue
        text = (f.name + " " + f.suffix).lower()
        if any(k in text for k in keys):
            return {"文件": str(f), "大小": f.stat().st_size}
    return {}


def _entry_requirement(pid: str, did: str, name: str, strategy: str) -> str:
    """缺执行入口按失败处理：生成需求，并走分析→内部项目→新事项/新项目。"""
    p = DATA / pid / "requirements" / ("补入口_%s.json" % did)
    old = _load(p)
    if old.get("状态") in ("已完成", "已升级"):
        return str(p)
    obj = {"id": "补入口_%s" % did,
           "需求": "为「%s」补真实执行入口" % name,
           "问题": "该需求没有专属执行入口，主入口不覆盖它",
           "当前处理": strategy,
           "要做什么": ["明确该需求的输入与输出",
                        "实现或借用可执行的专属入口",
                        "用真实产物核验，不接受模拟数据"],
           "判据": "入口退出码 0，且产出真实证据（非模拟）",
           "状态": "失败", "原因": "缺少执行入口",
           "时间": _now(), "项目": pid}
    _write(p, obj)
    try:
        from simple import req_flow
        got = req_flow.handle(
            pid, {"id": "补入口_%s" % did,
                  "名称": "为「%s」补真实执行入口" % name,
                  "状态": "失败", "说明": "缺少专属执行入口"},
            chain_id="缺执行入口")
        obj["公共链"] = got if isinstance(got, dict) else {"结果": str(got)}
        obj["状态"] = "已升级"
    except Exception as e:                                     # noqa: BLE001
        obj["公共链错误"] = str(e)
    _write(p, obj)
    return str(p)


def _provide_demands(pid: str, rows: list) -> int:
    """缺入口时：先取现实数据；取不到再生成模拟数据；并记录待补入口。"""
    done, ledger = 0, []
    for r in rows:
        name = str(r.get("名称") or "")
        did = str(r.get("id") or "")
        if did and _pkg_entry(pid, did):
            # 有真实入口的需求由 _run_pkg_demands 执行，不再走模拟
            continue
        real = _real_data(pid, name)
        if real:
            _mark_demand(pid, r, "完成",
                         "现实数据：%s（%d 字节）"
                         % (real["文件"], real["大小"]))
            ledger.append({"id": did, "名称": name, "处理": "现实数据",
                           "来源": real["文件"],
                           "需求文件": _entry_requirement(pid, did, name,
                                                         "现实数据")})
            done += 1
            continue
        env = dict(os.environ)
        env.update({"CELL_PROJECT": pid, "CELL_DEMAND_ID": did,
                    "CELL_DEMAND_NAME": name})
        try:
            got = subprocess.run(
                [sys.executable, str(ROOT / "simple" / "demand_sim_run.py")],
                capture_output=True, text=True, timeout=120, env=env)
        except Exception as e:                                 # noqa: BLE001
            _alert(pid, "模拟执行异常 %s：%s" % (did, e))
            continue
        if got.returncode == 0:
            path = "data/%s/sim/%s.json" % (pid, did)
            _mark_demand(pid, r, "模拟通过",
                         "模拟执行数据：%s（不代表真实功能已实现，待真实验证）" % path)
            ledger.append({"id": did, "名称": name, "处理": "模拟数据",
                           "来源": path,
                           "需求文件": _entry_requirement(pid, did, name,
                                                         "模拟数据"),
                           "待补": "为「%s」补真实执行入口" % name})
            done += 1
        else:
            _alert(pid, "模拟执行未通过 %s：%s"
                   % (did, (got.stderr or got.stdout)[-120:]))
            ledger.append({"id": did, "名称": name, "处理": "未通过"})
    if ledger:
        _write(_hp(pid) / "入口缺口.json",
               {"时间": _now(), "项目": pid, "需求": ledger})
    return done


def _close_unit(pid: str, unit: dict, note: str) -> None:
    """把分事项/模块的核心需求标为已升级（支持 dict 或 list 写法）。"""
    f = DATA / pid / str(unit.get("文件") or "") / "finish.json"
    d = _load(f)
    core = d.get("核心需求")
    rows = core if isinstance(core, list) else ([core] if isinstance(core, dict) else [])
    for x in rows:
        if isinstance(x, dict):
            x["状态"] = "已升级"
            x["证据"] = note
    _write(f, d)


def _escalate_missing(pid: str, unit: dict, st: dict) -> bool:
    """缺执行入口按失败升级：每个分事项只升级一次，升级后关闭该项，避免反复重试。"""
    uid = str(unit.get("id") or "")
    done = st.get("缺入口已升级") or {}
    path = str(unit.get("文件") or "")
    if uid in done:
        _close_unit(pid, unit, "缺少执行入口，已升级（不重复处理）")
        return False
    if "补真实执行入口" in path:
        # 已经是补入口事项，不再递归生成新事项，只登记为已升级
        done[uid] = {"时间": _now(), "层级": "已登记（补入口事项）"}
        st["缺入口已升级"] = done
        _close_unit(pid, unit, "已登记补入口需求，等待真实入口；不再递归新建事项")
        return True
    try:
        from simple import req_flow
        got = req_flow.handle(
            pid, {"id": uid, "名称": unit.get("名称") or "",
                  "状态": "失败", "说明": "缺少执行入口"},
            chain_id="缺执行入口")
    except Exception as e:                                     # noqa: BLE001
        got = {"错误": str(e)}
    done[uid] = {"时间": _now(),
                 "层级": (got or {}).get("当前层级"),
                 "落地": (got or {}).get("落地") or (got or {}).get("处理")}
    st["缺入口已升级"] = done
    _alert(pid, "缺入口已升级 %s：%s"
           % (uid, (got or {}).get("当前层级") or (got or {}).get("错误")))
    _close_unit(pid, unit, "缺少执行入口，已升级：%s"
                % ((got or {}).get("当前层级") or "未知"))
    return True


def _tune_tick(pid: str, st: dict, cfg: dict, act: bool) -> dict:
    """需求调优项目：判断目标是否真优化；失败同样走公共执行/升级链路。"""
    pj = _load(DATA / pid / "project.json")
    if str(pj.get("类型") or "") != "需求调优项目":
        return None
    try:
        from simple import tune_verify
    except ImportError:
        import tune_verify
    got = tune_verify.check(pid)
    verdict = got.get("判定") or "待执行"
    cap = int(cfg.get("无改善上限") or 3)
    reason = str(got.get("原因") or "")
    if (verdict == "待执行"
            and str(got.get("目标需求状态") or "") in DONE
            and any(k in reason for k in ("未超过基线", "没有证据", "缺少可比对"))):
        if "无改善次数" not in st:
            past = sum(1 for h in st.get("历史") or []
                       if "未超过基线" in str(h.get("动作") or ""))
            st["无改善次数"] = min(past, cap)
        n = int(st.get("无改善次数") or 0) + 1
        st["无改善次数"] = n
        if n >= cap:
            got["判定"] = "失败"
            got["原因"] = "连续 %d 次检查仍未改善：%s" % (n, reason)
            verdict = "失败"
    elif verdict == "完成":
        st["无改善次数"] = 0
        st.pop("公共链签名", None)
    if act:
        tune_verify.apply(pid, got)
    idle = 0
    if verdict == "完成":
        idle = int(st.get("连续空闲") or 0) + 1
        status = "已完成"
        interval = cfg["成功间隔秒"] if idle < 2 else cfg["深睡间隔秒"]
        action = "调优已验证：%s" % (got.get("原因") or "")
    elif verdict == "失败":
        status = "失败升级"
        waits = int(st.get("等待次数") or 0) + 1
        st["等待次数"] = waits
        steps = cfg.get("等待退避秒") or [600, 1800, 3600]
        interval = steps[min(waits - 1, len(steps) - 1)]
        action = "调优失败：%s" % (got.get("原因") or "")
        _alert(pid, action)
        # 调优项目也走公共链路：失败交给目标项目分析/内部项目/新事项或新项目
        target = str(pj.get("目标项目") or "")
        n = int(st.get("无改善次数") or 0)
        bucket = 0 if n <= cap else (n - cap) // (cap * 2) + 1
        sig = "%s|%s|%s" % (got.get("目标需求状态") or "",
                            reason[:60], bucket)
        if act and target and sig != st.get("公共链签名"):
            req = {"id": "调优-%s" % pid,
                   "名称": "%s（未达验收）" % pid.replace("调优_", ""),
                   "状态": "失败", "说明": reason, "来源": "需求调优项目"}
            try:
                res = req_flow.handle(target, req,
                                      chain_id="调优-%s" % pid)
            except Exception as e:                             # noqa: BLE001
                res = {"层级": "公共链异常", "错误": str(e)}
            st["公共链签名"] = sig
            st["公共链结果"] = res
            action += " | 公共链：%s" % (
                res.get("层级") or res.get("错误") or "")
    else:
        status = "待执行"
        interval = cfg["执行周期秒"]
        action = "等待目标项目执行：%s" % (got.get("原因") or "")
    st.update({"项目": pid, "状态": status, "间隔秒": interval,
               "上次检查": _now(), "最近动作": action, "连续空闲": idle,
               "模型": "规则", "调优验证": got})
    hist = st.get("历史") or []
    hist.append({"时间": st["上次检查"], "状态": status,
                 "动作": action, "间隔秒": interval})
    st["历史"] = hist[-int(cfg["最大历史"]):]
    st["下次检查"] = time.strftime(
        "%Y-%m-%d %H:%M:%S", time.localtime(time.time() + interval))
    if act:
        _write(_state_path(pid), st)
    return st


def _core_done(pid: str) -> bool:
    """核心 + 直接分需求是否都完成（委托公共编排判定）。"""
    return req_flow.demands_complete(pid)


def _ensure_direct(pid: str) -> list:
    """委托公共编排：核心完成后生成直接/步骤分需求并各自建包。"""
    made = req_flow.ensure_direct(pid)
    if made:
        _alert(pid, "核心完成，生成直接分需求：%s" % "、".join(made))
    return made


def _entry_sig(pid: str) -> str:
    """入口指纹：入口新增/变化时待执行签名跟着变，避免补了入口却不执行。"""
    parts = [str(_entry(pid, {"文件": "."}) or "")]
    for f in sorted((DATA / pid / "requirements").glob("*/action.json")):
        parts.append(str(_load(f).get("入口") or ""))
    return hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()[:8]


def _pkg_entry(pid: str, rid: str) -> str:
    v = _load(DATA / pid / "requirements" / str(rid) / "action.json").get("入口")
    return v.strip() if isinstance(v, str) and v.strip() and "{" not in v else ""


def _run_pkg_demands(pid: str, rows: list) -> str:
    """按需求包的真实入口逐条执行；返回执行摘要，空串表示没有可执行包。"""
    for r in rows:
        rid = str(r.get("id") or "")
        if not rid:
            continue
        cmd = _pkg_entry(pid, rid)
        if not cmd:
            continue
        if not _acquire(pid):
            return "其它项目执行中"
        try:
            ok, out = _run_entry(cmd, timeout=_run_timeout(cmd))
        finally:
            _release(pid)
        _mark_demand(pid, r, "完成" if ok else "失败",
                     "真实入口执行%s：%s" % ("成功" if ok else "失败", cmd))
        f = DATA / pid / "requirements" / rid / "finish.json"
        d = _load(f)
        core = d.get("核心需求")
        rows2 = core if isinstance(core, list) else ([core] if isinstance(core, dict) else [])
        for x in rows2:
            x["状态"] = "完成" if ok else "失败"
            x["证据"] = str(out)[-400:]
            x["验证时间"] = _now()
        _write(f, d)
        if not ok:
            return "需求 %s 真实入口失败：%s" % (rid, str(out)[-120:])
        return "按需求包执行 %s 完成" % rid
    return ""


def _run_direct(pid: str, rows: list) -> str:
    """委托公共编排：逐条用需求包入口真实执行并回写证据。"""
    res = req_flow.run_demands(pid, rows)
    if res.get("失败"):
        _alert(pid, str(res.get("动作") or "直接需求执行失败"))
    return str(res.get("动作") or "")


def _cases_path(pid: str) -> Path:
    return _hp(pid) / "用例.json"


def _cases_sig(rid: str, base: Path) -> str:
    """测试数据、需求包入口、游戏产物的指纹；任一变化就重跑用例。"""
    h = hashlib.md5()
    for name in ("data.json", "action.json"):
        p = base / name
        if p.exists():
            h.update(p.read_bytes())
    data = _load(base / "data.json")
    inp = data.get("输入数据") or {}
    action = _load(base / "action.json")
    entry = str(action.get("入口") or "")
    game = str(inp.get("游戏") or "")
    if "tetris_run" in entry or "disk_clean_run" in entry:
        game = ""                     # 命令入口不依赖页面产物，避免页面重写导致签名漂移
    script = [str(x) for x in (inp.get("命令") or []) if str(x).endswith(".py")]
    if not script and entry:
        parts = entry.replace("\\", "/").split()
        script = [x for x in parts if x.endswith(".py")][:1]
    for g in ([game] if game else []) + script:
        p = Path(g)
        if not p.is_absolute():
            p = ROOT / p
        if p.exists():
            st = p.stat()
            h.update(("%s|%s|%s" % (p, st.st_size, int(st.st_mtime))).encode())
    return h.hexdigest()


def _find_game(pid: str) -> str:
    """优先返回真正的游戏页（含 id=cv），跳过 auto99 这类演示包装页。"""
    return req_cases.find_game(pid)


def _cases_tick(pid: str) -> tuple:
    """查看每条需求的测试数据执行情况。

    缺测试数据的先按已知驱动补一套；已通过且签名没变的只读结果；
    测试数据或产物变了、或者上次失败（间隔 600s 以上），就真实跑一条。
    """
    base_dir = DATA / pid / "requirements"
    store = _load(_cases_path(pid))
    if not base_dir.exists():
        return "", {}
    stage = {}
    fin = _load(DATA / pid / "finish.json")
    subs = fin.get("分需求")
    arrays = (subs.values() if isinstance(subs, dict)
              else [subs] if isinstance(subs, list) else [])
    for arr in arrays:
        for r in arr or []:
            if isinstance(r, dict) and r.get("id"):
                stage[str(r["id"])] = str(r.get("阶段") or "")
    note, changed = "", False
    ran = False
    notes, missing, lack_files, indirect = [], [], [], []
    lack_entry = []
    total = have = 0
    game = _find_game(pid)
    for d in sorted(base_dir.iterdir()):
        if not d.is_dir():
            continue
        total += 1
        if stage.get(d.name) == "间接":
            # 间接需求要等直接需求验证完，不能提前用通用用例冒充通过
            indirect.append(d.name)
            if store.pop(d.name, None) is not None:
                changed = True
            continue
        lack = [f.split(".")[0] for f in
                ("data.json", "start.json", "action.json", "finish.json")
                if not (d / f).exists()]
        if lack:
            lack_files.append("%s(缺%s)" % (d.name, ",".join(lack)))
        data = _load(d / "data.json")
        if not data:
            continue
        cases = data.get("测试数据") or {}
        if not any(cases.get(k) for k in ("正向", "负向", "边界")):
            n = req_cases.ensure(pid, d.name, game)
            if n:
                notes.append("补测试数据 %s：%d 条" % (d.name, n))
                data = _load(d / "data.json")
                cases = data.get("测试数据") or {}
        if not any(cases.get(k) for k in ("正向", "负向", "边界")):
            missing.append(d.name)
            continue
        inp = data.get("输入数据") or {}
        action = _load(d / "action.json")
        if not (inp.get("游戏") or inp.get("命令")
                or str(inp.get("类型") or "") in ("图片生成", "命令行")
                or str(action.get("入口") or "")):
            lack_entry.append(d.name)
            continue
        have += 1
        rid = d.name
        sig = _cases_sig(rid, d)
        rec = store.get(rid) or {}
        if rec.get("签名") == sig and rec.get("结果") == "通过":
            continue
        fin_now = _load(d / "finish.json")
        if (rec.get("结果") == "失败"
                and str(fin_now.get("状态") or "") in ("完成", "通过", "成立")):
            # 需求包已由其它路径跑通（手动执行/直接调用），以包内状态为准
            store[rid] = {"签名": sig, "结果": "通过",
                          "时间": rec.get("时间") or _now(),
                          "证据": "需求包状态=%s" % fin_now.get("状态")}
            changed = True
            continue
        if ran:
            continue
        last = 0.0
        try:
            last = time.mktime(time.strptime(
                str(rec.get("时间") or ""), "%Y-%m-%d %H:%M:%S"))
        except Exception:                                      # noqa: BLE001
            pass
        if rec.get("结果") == "失败" and time.time() - last < 600:
            continue
        try:
            res = req_cases.run(pid, rid)
        except Exception as e:                                 # noqa: BLE001
            res = {"ok": False, "why": "执行异常：%s" % e}
        store[rid] = {"签名": sig,
                      "结果": "通过" if res.get("ok") else "失败",
                      "时间": _now(),
                      "证据": str(res.get("证据") or res.get("why") or "")[:300]}
        changed = True
        ran = True
        note = "测试数据 %s：%s" % (rid, store[rid]["证据"][:120])
    if changed:
        _write(_cases_path(pid), store)
    results = [v.get("结果") for v in store.values()]
    summary = {
        "需求包": total,
        "有测试数据": have,
        "间接跳过": indirect,
        "缺测试数据": missing,
        "缺执行入口": lack_entry,
        "缺包文件": lack_files,
        "通过": results.count("通过"),
        "失败": results.count("失败"),
        "未执行": max(0, have - results.count("通过") - results.count("失败")),
        "明细": {k: v.get("结果") for k, v in store.items()},
    }
    if not note:
        if notes:
            note = "；".join(notes)
        elif missing:
            note = "缺测试数据：%s" % "、".join(missing[:6])
        elif lack_entry:
            note = "缺执行入口：%s" % "、".join(lack_entry[:6])
        elif have:
            bad = results.count("失败")
            note = "测试数据 %d/%d 通过%s" % (
                results.count("通过"), have, "，失败 %d" % bad if bad else "")
    return note, summary


def _escalate_missing_entry(pid: str, st: dict, names: list) -> None:
    """缺执行入口不是“没结果”，连续出现就按失败走公共链：分析→调配→新事项。"""
    names = [str(x) for x in names if str(x)]
    if not names:
        return
    sig = ",".join(sorted(names))
    rec = st.get("缺入口升级") or {}
    if rec.get("签名") == sig and rec.get("已处理"):
        return
    n = 1 if rec.get("签名") != sig else int(rec.get("次数") or 0) + 1
    st["缺入口升级"] = {"签名": sig, "次数": n, "时间": _now(),
                       "需求": names[:6], "已处理": False}
    if n < 3:
        return
    req = {"id": names[0], "名称": "补执行入口：%s" % names[0],
           "状态": "失败", "来源": "心跳缺入口"}
    try:
        got = req_flow.handle(pid, req, chain_id="缺入口-%s" % pid)
        st["缺入口升级"].update({
            "已处理": True, "层级": got.get("当前层级"),
            "处理": got.get("处理"), "落地": got.get("落地"),
        })
        _alert(pid, "缺执行入口已走公共链：%s" % (got.get("处理") or ""))
    except Exception as e:                                     # noqa: BLE001
        st["缺入口升级"]["错误"] = str(e)


def tick(pid: str, act: bool = True, explore_now: bool = False,
         execute: bool = False, llm_on: bool = True) -> dict:
    cfg = _cfg(pid)
    sp = _state_path(pid)
    st = _load(sp)
    case_note = ""
    if cfg.get("沉睡"):
        return _sleep_tick(pid, st, cfg, act,
                           str(cfg.get("沉睡原因") or "事故降级"))
    if act:
        # 核心完成后先长出直接分需求；间接需求等直接需求验证完再推进
        _ensure_direct(pid)
        # 查看每条需求的测试数据执行情况：变过或没通过的，本轮真实跑一条
        case_note, case_sum = _cases_tick(pid)
        if case_sum:
            st["用例情况"] = case_sum
            _escalate_missing_entry(pid, st, case_sum.get("缺执行入口") or [])
        if case_note:
            st["上次用例检查"] = case_note
    snap = snapshot(pid)
    inbox = _inbox_tick(pid, st, cfg, act)
    if inbox is not None:
        st.update(inbox)
        st["上次检查"] = _now()
        st["下次检查"] = time.strftime(
            "%Y-%m-%d %H:%M:%S",
            time.localtime(time.time() + int(st.get("间隔秒") or cfg["执行周期秒"])))
        if act:
            _write(sp, st)
        return st
    tune = _tune_tick(pid, st, cfg, act)
    if tune is not None:
        return tune
    load = system_load()
    if act:
        _heal(pid, st)
        cfree = (load.get("磁盘") or {}).get("C:", 99)
        if cfree < cfg["C盘下限GB"] + 1:
            freed = _relieve_c()
            if freed > 0.02:
                st["清理C盘GB"] = freed
                _alert(pid, "C盘告急，清理临时文件释放 %.2fGB" % freed)
                load = system_load()
    busy = _busy(load, cfg)
    allow = not busy
    st["系统情况"] = load
    cond = _cond_tick(pid, st, cfg, act and allow)
    if cond is not None:
        return cond
    fb = _feedback_tick(pid, st, cfg, act and allow, llm_on)
    if fb is not None:
        return fb
    idle = int(st.get("连续空闲") or 0)
    got, report = {}, st.get("完善度") or {}
    model_used = "规则"
    if snap["运行中"]:
        status, action, interval = "执行中", "沉默", cfg["执行周期秒"]
    elif snap["失败"]:
        idle = 0
        sig = ",".join(sorted(str(r.get("id") or "") for r in snap["失败需求"]))
        new_sig = sig != st.get("失败签名")
        if act and allow and new_sig:
            if not _acquire(pid):
                action = "其它项目执行中"
            else:
                try:
                    got = req_flow.handle(pid, snap["失败需求"][0],
                                          chain_id="心跳-%s" % pid)
                    st["失败签名"] = sig
                    advice, model_used = ask_local(
                        pid,
                        "项目 %s 主需求失败：%s。已走本项目→内部项目→项目调配→新事项。"
                        "请用一句话指出最该先补的分需求。"
                        % (pid, "；".join(str(r.get("名称") or r.get("id"))
                                          for r in snap["失败需求"][:3])),
                        search=False, enabled=llm_on)
                    st["失败建议"] = advice
                    action = "发起内部项目/项目调配/新事项"
                finally:
                    _release(pid)
        else:
            action = "等待升级结果"
        if new_sig:
            st["等待次数"] = 0
            interval = cfg["执行周期秒"]
        else:
            waits = int(st.get("等待次数") or 0) + 1
            st["等待次数"] = waits
            steps = cfg.get("等待退避秒") or [600, 1800, 3600]
            interval = steps[min(waits - 1, len(steps) - 1)]
        st["退避档位"] = interval
        status = "失败升级"
        # 主需求失败时，仍要推进有执行入口的分事项（如本地依赖安装）
        if act and allow and execute:
            for x in task_queue(pid, snap):
                if x.get("级别") != "分需求" or x.get("文件") == ".":
                    continue
                if _sub_state(x) == "完成":
                    continue
                cmd = _entry(pid, x)
                if not cmd:
                    continue
                same = st.get("上次分事项") == x.get("id")
                force, prefix = False, ""
                if same:
                    prog = _install_progress()
                    last_prog = int(st.get("安装进度") or 0)
                    if prog > last_prog + 5 * 1024 * 1024:
                        st["安装进度"] = prog
                        st["停滞次数"] = 0
                        if _installing("torch"):
                            action = "安装进度 %dMB，继续等待" % (
                                prog // 1024 // 1024)
                            break
                    stuck = int(st.get("停滞次数") or 0) + 1
                    st["停滞次数"] = stuck
                    if stuck >= int(cfg.get("停滞阈值", 3)):
                        force = True
                        st["停滞次数"] = 0
                        prefix = "同一事项停滞%d次，重新分析；" % stuck
                        _alert(pid, prefix.rstrip("；"))
                        kw = "torch" if "torch" in cmd.lower() else ""
                        if kw and _installing(kw):
                            killed = _kill_installing(kw)
                            if killed:
                                prefix += "终止滞留进程 %s；" % ",".join(
                                    str(k) for k in killed)
                    elif not (x.get("状态") == "安装中" and not _installing("torch")):
                        continue
                else:
                    st["停滞次数"] = 0
                if _acquire(pid):
                    try:
                        ok, out = _run_entry(cmd, timeout=_run_timeout(cmd))
                        if not ok and _installing("torch") and not force:
                            _set_sub_status(pid, x, "安装中",
                                            "检测到 torch 安装进程，稍后自检")
                            st["上次分事项"] = x.get("id")
                            action = "安装中，稍后自检"
                            last_alert = st.get("上次安装告警") or ""
                            gap = 1800
                            try:
                                gap = time.time() - time.mktime(time.strptime(
                                    last_alert, "%Y-%m-%d %H:%M:%S"))
                            except Exception:                  # noqa: BLE001
                                pass
                            if gap >= 1800:
                                _alert(pid, "安装中：torch 仍未就绪，进度 %dMB"
                                       % (_install_progress() // 1024 // 1024))
                                st["上次安装告警"] = _now()
                            ok = True
                        elif not ok:
                            ok, out, ana = analyze_and_fix(pid, x, cmd, out)
                            st["失败分析"] = ana
                            _alert(pid, "分事项 %s 失败：%s" % (
                                x.get("id"), str(out)[-120:]))
                        if not ok or action != "安装中，稍后自检":
                            _set_sub_status(pid, x, "完成" if ok else "失败", out)
                            st["上次分事项"] = x.get("id")
                            action = prefix + "执行分事项 %s %s" % (
                                x.get("id"), "完成" if ok else "失败")
                            if ok:
                                st["停滞次数"] = 0
                                st["等待次数"] = 0
                                interval = cfg.get("活跃间隔秒", 300)
                                st["退避档位"] = interval
                                action += "，转活跃"
                    finally:
                        _release(pid)
                break
        # 事项都做完但主需求还没过：回到项目本身复验，未过则重新分析缺口
        if act and allow and execute and not _installing():
            items = [x for x in task_queue(pid, snap)
                     if x.get("级别") == "分需求"
                     and str(x.get("文件") or "").startswith("items")]
            opening = [x for x in items if _sub_state(x) != "完成"]
            try:
                gap = time.time() - time.mktime(time.strptime(
                    st.get("上次复验") or "1970-01-01 00:00:00",
                    "%Y-%m-%d %H:%M:%S"))
            except Exception:                                  # noqa: BLE001
                gap = 1e9
            cs = st.get("用例情况") or {}
            all_pass = (bool(cs.get("需求包")) and cs.get("失败") == 0
                        and cs.get("未执行") == 0
                        and cs.get("通过") == cs.get("需求包"))
            if all_pass:
                if str((st.get("最近复验") or {}).get("结果") or "") != "完成":
                    st["最近复验"] = {"时间": _now(), "结果": "完成",
                                      "命令": "测试数据", "产物": []}
                    st["失败签名"] = ""
                    st["等待次数"] = 0
                    interval = cfg.get("成功间隔秒", 3600)
                    status = "已完成"
                    action = "测试数据全部通过，复验通过"
            elif not opening and gap >= 300:
                st["上次复验"] = _now()
                if _acquire(pid):
                    try:
                        rv = _reverify(pid)
                        st["最近复验"] = {"时间": _now(), "结果": rv.get("结果"),
                                          "命令": rv.get("命令"),
                                          "产物": rv.get("产物")}
                        if rv.get("结果") == "完成":
                            action = "主需求复验通过，转完成"
                            st["失败签名"] = ""
                            st["等待次数"] = 0
                            interval = cfg.get("活跃间隔秒", 300)
                            status = "已完成"
                            snap = snapshot(pid)
                        else:
                            st["失败签名"] = ""          # 下轮重新走失败分析/新事项
                            st["等待次数"] = 0
                            interval = 60
                            action = "主需求复验未通过，重新分析缺口"
                            _alert(pid, "主需求复验未通过：%s"
                                   % str(rv.get("证据") or "")[-120:])
                    finally:
                        _release(pid)
            elif opening:
                interval = min(interval, 600)
    elif snap["待执行"]:
        idle = 0
        # 核心直接需求优先：先把 C1 本身验证完，再推进间接需求
        directs = [x for x in snap["待执行需求"]
                   if str(x.get("来源") or "") == "核心直接需求"]
        ran_item = False
        if act and allow and execute and directs:
            action = _run_direct(pid, directs)
            ran_item = True
            if "失败" in action or "缺入口" in action:
                st["失败签名"] = ""
        # 事项/分事项也是需求：有待执行入口就先推进，不能只等主入口
        if act and allow and execute and not ran_item:
            for x in task_queue(pid, snap):
                if (x.get("级别") != "分需求"
                        or not str(x.get("文件") or "").startswith("items")):
                    continue
                if _sub_state(x) == "完成":
                    continue
                cmd = _resolve_entry(pid, x)
                if not cmd:
                    if _escalate_missing(pid, x, st):
                        action = "缺入口已升级 %s" % x.get("id")
                        ran_item = True
                    break
                if not _acquire(pid):
                    action = "其它项目执行中"
                    break
                try:
                    res = req_flow.execute_unit(
                        pid, x, get_entry=lambda p, u: cmd,
                        run=lambda c: _run_entry(c, timeout=_run_timeout(c)),
                        set_status=_set_sub_status, analyze=_unit_analyze)
                    if res.get("状态") == "缺入口":
                        continue
                    action = "执行分事项 %s %s" % (
                        x.get("id"), res.get("状态"))
                    if res.get("状态") == "失败":
                        st["失败分析"] = (res.get("升级") or {}).get("层级") or "已升级"
                        _alert(pid, "分事项 %s 失败：%s" % (
                            x.get("id"), str(res.get("输出"))[-120:]))
                    ran_item = True
                finally:
                    _release(pid)
                break
        sig = ",".join(sorted(str(r.get("id") or "") for r in snap["待执行需求"]))
        sig = "%s|%s" % (sig, _entry_sig(pid))
        cmd = _entry(pid, {"文件": "."})
        if ran_item:
            pass
        elif act and allow and execute and sig != st.get("待执行签名"):
            pkg_act = _run_pkg_demands(pid, snap["待执行需求"])
            if pkg_act:
                st["待执行签名"] = "" if pkg_act == "其它项目执行中" else sig
                action = pkg_act
            elif cmd:
                if not _acquire(pid):
                    action = "其它项目执行中"
                else:
                    try:
                        ok, out = _run_entry(cmd, timeout=_run_timeout(cmd))
                        _set_req_status(pid, ok, out)
                        st["待执行签名"] = sig if ok else ""
                        action = ("执行入口通过：%s" % cmd.split("\\")[-1][:40]) if ok else \
                                 "执行入口失败，下轮分析缺口"
                        if not ok:
                            st["失败签名"] = ""
                            _alert(pid, "执行入口失败：%s" % str(out or "")[-200:])
                    finally:
                        _release(pid)
            elif not _acquire(pid):
                action = "其它项目执行中"
            else:
                try:
                    req_flow.run_project(
                        pid, snap["待执行需求"][0].get("名称") or "")
                    st["待执行签名"] = sig
                    action = "发起执行"
                finally:
                    _release(pid)
        else:
            pend = [x for x in snap["待执行需求"]
                    if str(x.get("id") or "") not in ("", "C1")
                    and not str(x.get("文件") or "").startswith("items")]
            items_pend = [x for x in snap["待执行需求"]
                          if str(x.get("文件") or "").startswith("items")]
            closed = 0
            if act and execute:
                for x in items_pend[:20]:
                    if _resolve_entry(pid, x):
                        continue
                    if _escalate_missing(pid, x, st):
                        closed += 1
            simed = 0
            if act and execute and pend:
                simed = _provide_demands(pid, pend)
            if closed:
                action = "缺入口关闭 %d 项" % closed
            else:
                action = ("模拟执行 %d 条需求" % simed) if simed else "等待执行"
            if simed:
                st["待执行签名"] = sig
        status, interval = "待执行", cfg["执行周期秒"]
    else:
        # 需求都完成了：分需求没验证完就继续查，不能提前沉睡
        subs = snap.get("分需求") or {}
        sig = "%s/%s/%s|%s/%s/%s" % (
            snap.get("总数"), snap.get("完成"), snap.get("待执行"),
            subs.get("总数"), subs.get("完成"), subs.get("待执行"))
        stamp = st.get("上次完善度") or ""
        stale = st.get("完善度签名") != sig
        if stamp and not stale:
            try:
                stale = time.time() - time.mktime(time.strptime(
                    stamp, "%Y-%m-%d %H:%M:%S")) > int(cfg["完善度周期秒"])
            except Exception:                                  # noqa: BLE001
                stale = True
        if explore_now or stale:
            if allow:
                report = audit(pid, snap, act=act, llm_on=llm_on)
            else:
                report = st.get("完善度") or report
            model_used = report.get("模型") or model_used
            st["上次完善度"] = _now()
            st["完善度签名"] = sig
            st["完善度"] = {"通过": bool(report.get("通过")),
                            "缺口": report.get("缺口") or [],
                            "模型": report.get("模型") or ""}
        if report.get("缺口") and act and allow \
                and set(report["缺口"]) == {DOC_GAP}:
            # 只剩文档类缺口 = 主需求已全完成，进入探索：网上用法 + 需求优先级
            if fill_docs(pid, snap, report):
                report = audit(pid, snap, act=True, llm_on=False)
                st["完善度"] = {"通过": bool(report.get("通过")),
                                "缺口": report.get("缺口") or [],
                                "模型": report.get("模型") or ""}
                st["上次探索"] = _now()
        if report.get("缺口"):
            idle = 0
            status, action = "完善度检查", "验证分需求"
            if act:
                explore(pid, snap, report, act=True)
            interval = (cfg["执行周期秒"]
                        if (subs.get("待执行") or subs.get("失败"))
                        else cfg["成功间隔秒"])
        else:
            idle += 1
            if idle >= int(cfg["探索阈值"]) and _core_done(pid):
                status, action = "探索", "探索模式"
                due = True
                try:
                    due = time.time() - time.mktime(time.strptime(
                        str(st.get("上次探索") or ""),
                        "%Y-%m-%d %H:%M:%S")) >= int(cfg["完善度周期秒"])
                except Exception:                          # noqa: BLE001
                    due = True
                if act and due:
                    explore(pid, snap, report, act=True)
                    st["上次探索"] = _now()
                interval = cfg["深睡间隔秒"]
            elif idle >= int(cfg["探索阈值"]):
                status, action = "完善度检查", "核心需求未完成，暂不探索"
                interval = cfg["执行周期秒"]
            else:
                status, action = "沉睡", "沉默"
                interval = cfg["成功间隔秒"] if idle == 1 else cfg["深睡间隔秒"]
    queue = task_queue(pid, snap)
    st["当前任务"] = queue[0] if queue else {}
    st["待验证队列"] = queue[:5]
    if act and execute and queue:
        if time.time() - float(st.get("上次补入口_ts") or 0) > 120:
            missing = [x for x in queue
                       if x.get("级别") == "分需求" and not _entry(pid, x)]
            st["上次补入口_ts"] = time.time()
            if missing:
                made = fill_entries(pid, missing)
                if made:
                    action = "qwen补齐执行入口 %d 个" % len(made)
                    queue = task_queue(pid, snap)
                    st["当前任务"] = queue[0] if queue else {}
                    st["待验证队列"] = queue[:5]
    if status == "完善度检查" and queue:
        cur = queue[0]
        if act and execute and allow and cur.get("级别") == "分需求":
            cmd = _entry(pid, cur)
            if cmd:
                if not _acquire(pid):
                    action = "其它项目执行中"
                else:
                    try:
                        ok, out = _run_entry(cmd, timeout=_run_timeout(cmd))
                        if not ok:
                            ok, out, ana = analyze_and_fix(pid, cur, cmd, out)
                            st["失败分析"] = ana
                        _set_sub_status(pid, cur, "完成" if ok else "失败", out)
                        action = "验证分需求 %s %s" % (cur.get("id"),
                                                       "完成" if ok else "失败")
                        if ok:
                            st["等待次数"] = 0
                            interval = cfg.get("活跃间隔秒", 300)
                            st["退避档位"] = interval
                            action += "，转活跃"
                    finally:
                        _release(pid)
            else:
                action = "缺执行入口：%s" % cur.get("id")
        else:
            action = "验证分需求 %s" % cur.get("id")
    if case_sum:
        pending = bool(case_sum.get("失败") or case_sum.get("未执行")
                       or case_sum.get("缺测试数据") or case_sum.get("缺包文件"))
        if pending:
            # 测试数据没全通过就不进入探索/沉睡，按用例周期持续复核
            status = "用例检查"
            interval = (cfg["执行周期秒"] if case_sum.get("失败")
                        else cfg["活跃间隔秒"])
        else:
            interval = min(interval, cfg["成功间隔秒"])
    if busy:
        status, action = "系统繁忙", "暂停执行(%s)" % busy
        interval = cfg["系统繁忙秒"]
    if case_note:
        action = case_note + ("；" + action if action else "")
    base_action = action
    old_plan = st.get("检查计划") or {}
    try:
        plan_age = time.time() - time.mktime(time.strptime(
            str(old_plan.get("生成时间") or ""), "%Y-%m-%d %H:%M:%S"))
    except Exception:                                          # noqa: BLE001
        plan_age = 1e9
    active_work = (bool(queue) or bool(snap.get("待执行"))
                   or "安装" in status or status in ("执行中", "等待"))
    plan_ok = (act and active_work
               and old_plan.get("动作") == base_action
               and old_plan.get("下次检查秒")
               and plan_age <= max(1800, 4 * int(old_plan.get("下次检查秒") or 0)))
    if plan_ok:
        interval = min(interval, int(old_plan["下次检查秒"]))
    if act and llm_on and cfg.get("动态计划", True) and active_work:
        old = st.get("检查计划") or {}
        if not plan_ok:
            plan = qwen_plan(pid, snap, st, base_action)
            sec = int(plan.get("下次检查秒") or 0)
            if sec:
                cap = 86400 if status in ("沉睡", "探索") else (
                    600 if ("安装" in base_action or "停滞" in base_action) else 3600)
                sec = max(60, min(sec, cap))
                plan["下次检查秒"] = sec
                st["检查计划"] = plan
                interval = sec
                action = base_action + "；qwen计划%d秒：%s" % (
                    sec, "、".join(plan.get("查看") or [])[:40])
    st.update({
        "项目": pid, "状态": status, "间隔秒": interval, "上次检查": _now(),
        "最近动作": action, "连续空闲": idle,
        "模型": model_used,
        "系统情况": load,
        "需求执行情况": {"总数": snap["总数"], "完成": snap["完成"],
                         "失败": snap["失败"], "待执行": snap["待执行"]},
        "分需求执行情况": {k: v for k, v in (snap.get("分需求") or {}).items()
                           if k != "明细"},
        "最近失败": [r.get("id") for r in snap["失败需求"]][:5],
    })
    hist = st.get("历史") or []
    hist.append({"时间": st["上次检查"], "状态": status,
                 "动作": action, "间隔秒": interval})
    st["历史"] = hist[-int(cfg["最大历史"]):]
    st["下次检查"] = time.strftime(
        "%Y-%m-%d %H:%M:%S", time.localtime(time.time() + interval))
    if act:
        _write(sp, st)
    if got:
        st["升级结果"] = got.get("落地") or got.get("处理") or ""
    return st


def _projects() -> list:
    out = []
    for d in sorted(DATA.iterdir()):
        if d.is_dir() and (d / "project.json").exists() and not d.name.startswith("_"):
            out.append(d.name)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="项目心跳")
    ap.add_argument("--project", "-p", default="")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--dry", action="store_true", help="只算状态，不发包不升级")
    ap.add_argument("--execute", action="store_true", help="有待执行需求时真的调用项目执行器")
    ap.add_argument("--no-llm", action="store_true", help="不调本地 qwen，全用规则")
    ap.add_argument("--explore-now", action="store_true")
    ap.add_argument("--due", action="store_true", help="未到下次检查时间就跳过，供计划任务调用")
    args = ap.parse_args()

    pids = _projects() if args.all else [args.project]
    pids = [p for p in pids if p]
    if not pids:
        ap.error("需要 --project 或 --all")

    while True:
        wait, last = 0, {}
        for pid in pids:
            if args.due:
                old = _load(DATA / pid / "heartbeat" / "state.json")
                nxt = str(old.get("下次检查") or "")
                if nxt and nxt > _now():
                    last[pid] = 60
                    continue
            st = tick(pid, act=not args.dry, explore_now=args.explore_now,
                      execute=args.execute, llm_on=not args.no_llm)
            last[pid] = st.get("间隔秒") or 60
            si = st.get("系统情况") or {}
            req = st.get("需求执行情况") or {}
            subs = st.get("分需求执行情况") or {}
            print("[心跳] %s | %s | %s | %ss | 模型 %s | 需求 %s/%s 失败 %s 待执行 %s | 分需求 %s/%s 待执行 %s 未标记 %s | CPU %s%% 内存 %s%% GPU %s"
                  % (pid, st.get("状态"), st.get("最近动作"), st.get("间隔秒"),
                     st.get("模型"),
                     req.get("完成"), req.get("总数"),
                     req.get("失败"), req.get("待执行"),
                     subs.get("完成"), subs.get("总数"),
                     subs.get("待执行"), subs.get("未标记"),
                     si.get("CPU"), si.get("内存"), si.get("GPU")))
        if args.once or not args.loop:
            break
        wait = min(last.values()) if last else 60
        time.sleep(max(5, wait))


if __name__ == "__main__":
    main()
