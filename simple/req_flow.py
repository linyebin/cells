# -*- coding: utf-8 -*-
"""公共需求流程：任一项目的任一需求（含分需求）都走同一条六级升级链。

  0 已完成 → 1 自身执行 → 2 失败分析（缺什么）
    → 3 内部项目借用能力 → 4 项目调配分配执行
    → 5 新启事项验证 → 6 缺协助

用法::

    python simple/req_flow.py --project 植物大战僵尸
    python simple/req_flow.py --all            # 所有项目逐个走一遍
    python simple/req_flow.py --all --dry      # 只算层级，不发包、不起事项

任一项目执行失败 / 缺模块时调 ``handle(项目, 需求)``：先借内部项目能力，
再由项目调配分配，没有项目可承接就新启事项验证。

内部项目借用会推导“调用模式”：首次 ``verify_call`` 不带参数探通道并记录耗时，
验证通过后 ``invoke_call`` 带方向 / 帧数参数直连同一执行器，速度与本项目调用一致。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
INBOX = DATA / "项目调配" / "收件箱"


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _load(p: Path) -> dict:
    try:
        got = json.loads(Path(p).read_text(encoding="utf-8"))
        return got if isinstance(got, dict) else {}
    except Exception:                                          # noqa: BLE001
        return {}


def _write(p: Path, obj: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def is_planner(pid: str) -> bool:
    """内部规划类项目（如赚钱计划）：只出模式与执行清单，不执行动作。"""
    p = _load(DATA / pid / "project.json")
    txt = "%s %s %s" % (p.get("类型") or "", p.get("角色") or "", p.get("能力") or "")
    return "内部项目" in txt or "规划" in txt


def is_tune(pid: str) -> bool:
    """需求调优项目只做验证观察，不承接其它项目派来的执行需求。"""
    p = _load(DATA / pid / "project.json")
    return str(p.get("类型") or "") == "需求调优项目"


def _has_runner(pid: str) -> bool:
    live = _load(DATA / pid / "real_exec" / "live.json")
    if live.get("整局命令") or live.get("观察命令"):
        return True
    if _load(DATA / pid / "chat_template.json").get("运行词"):
        return True
    act = _load(DATA / pid / "action.json")
    if act.get("验证入口"):
        return True
    if any(v for v in (act.get("调用入口") or {}).values()):
        return True
    return bool(act.get("调用动作"))


def missing_note(name: str) -> str:
    """第 6 级：说明缺什么、需要什么协助。"""
    if "视频" in name:
        return "缺视频发布能力：发布账号/接口、剪辑与合规审核"
    if "直播" in name:
        return "缺直播开播能力：账号、推流与排期"
    if "游戏" in name:
        return "缺游戏执行环境：真机/模拟器与对局控制"
    return "缺能承接「%s」的项目或执行能力" % name


SKIP_PIDS = ("项目调配", "默认项目", "内部项目信息获取", "外部信息获取")
CAP_TERMS = ("上", "下", "左", "右", "方向", "键盘", "鼠标", "按键",
             "点击", "拖动", "截图", "识别")
DIRS = ("上", "下", "左", "右")
DIR_EN = {"上": "up", "下": "down", "左": "left", "右": "right"}
# 方向词必须和操作语义连在一起才算命中，避免「线下」「右下角」这类噪音。
DIR_TAILS = ("移", "键", "方向", "走", "跳", "转", "跑", "退", "进", "滑", "滚")


def _term_hit(text: str, term: str) -> bool:
    if term in DIRS:
        if ("按" + term) in text or ("向" + term) in text:
            return True
        return any((term + t) in text for t in DIR_TAILS)
    return term in text


def _fin_names(fin: dict) -> set:
    """把 finish 里的核心需求 / 需求 / 分目标 / 分需求名都收成一个集合。"""
    out = set()
    for key in ("核心需求", "需求", "分目标"):
        v = fin.get(key)
        if isinstance(v, dict):
            v = [v]
        for r in v or []:
            if isinstance(r, dict):
                out.add(str(r.get("id") or ""))
                out.add(str(r.get("名称") or ""))
    sub = fin.get("分需求")
    if isinstance(sub, dict):
        for xs in sub.values():
            for r in xs if isinstance(xs, list) else []:
                if isinstance(r, dict):
                    out.add(str(r.get("id") or ""))
                    out.add(str(r.get("名称") or ""))
    elif isinstance(sub, list):
        for r in sub:
            if isinstance(r, dict):
                out.add(str(r.get("id") or ""))
                out.add(str(r.get("名称") or ""))
    return out


def diagnose(project: str, req: dict, why: str) -> dict:
    """第 2 级：对照本项目的 start / action / finish / 执行入口，分析这次需求缺什么。"""
    rid = str(req.get("id") or "")
    name = str(req.get("名称") or "")
    start = _load(DATA / project / "start.json")
    act = _load(DATA / project / "action.json")
    fin = _load(DATA / project / "finish.json")
    gaps = []

    ops = [o for o in (act.get("操作") or []) + (act.get("动作") or [])
           if isinstance(o, dict)]
    if not any((rid and rid == str(o.get("对应需求") or ""))
               or (name and name in str(o.get("名称") or "")) for o in ops):
        gaps.append("缺对应动作")

    js = [j for j in start.get("判断") or [] if isinstance(j, dict)]
    if not any((rid and rid == str(j.get("对应需求") or ""))
               or (name and name in str(j.get("名称") or "")) for j in js):
        gaps.append("缺前置判断")

    names = _fin_names(fin)
    if not ((rid and rid in names) or (name and name in names)):
        gaps.append("缺结束判据")

    if not _has_runner(project):
        gaps.append("缺执行入口")

    if not (req.get("数据") or req.get("输入") or req.get("信息")
            or req.get("验证数据")):
        gaps.append("缺可用输入/数据")

    return {"失败原因": why, "需求": name,
            "缺少": gaps or ["缺可承接的模块或项目"]}


def _dir_ops(txt: str, oid: str, search: set) -> list:
    """把“上/下/左/右 → up/down/left/right”这类桥接映射拆成四条可调用方向操作。"""
    if not (search & set(DIRS)):
        return []
    low = txt.lower()
    mapping = ("上/下/左/右" in txt or "上下左右" in txt) and (
        "up" in low or "turn:" in low or "方向键" in txt or "按键" in txt)
    if not mapping:
        return []
    return [{"id": "%s·%s" % (oid, ch), "名称": "向" + ch,
             "调用": "turn:" + DIR_EN[ch], "_dir": True}
            for ch in DIRS]


def find_capability(project: str, terms: list) -> dict:
    """第 3 级：在其它内部项目里找可借用的能力，并提取具体操作。"""
    if not terms:
        return {}
    search = set(terms)
    if search & set(DIRS):
        search |= set(DIRS)
    best, best_key = {}, (0, 0)
    for d in DATA.iterdir():
        pid = d.name
        if (not d.is_dir() or pid == project or pid in SKIP_PIDS
                or pid.startswith("_") or is_planner(pid)):
            continue
        act = _load(d / "action.json")
        ops = [x for k in ("操作", "动作") for x in act.get(k) or [] if isinstance(x, dict)]
        hits, covered = [], set()
        for o in ops:
            oid = o.get("id") or ""
            txt = "%s %s" % (o.get("名称") or "", o.get("做什么") or "")
            extra = _dir_ops(txt, oid, search)
            if extra:
                hits.extend(extra)
                covered |= set(DIRS)
            matched = [t for t in search if _term_hit(txt, t)]
            if matched:
                covered.update(matched)
                hits.append({"id": oid, "名称": o.get("名称") or "",
                             "调用": o.get("prim") or o.get("seq") or "",
                             "_dir": bool(set(matched) & set(DIRS))})
        for k, v in (act.get("原语") or {}).items():
            matched = [t for t in search if _term_hit(str(v), t)]
            if matched:
                covered.update(matched)
                hits.append({"id": k, "名称": str(v), "调用": k,
                             "_dir": bool(set(matched) & set(DIRS))})
        key = (len(covered), len(hits))
        if hits and key > best_key:
            best_key = key
            # 方向类需求优先提取方向操作，避免把无关操作一起带走
            ordered = sorted(hits, key=lambda x: not x["_dir"])
            best = {"项目": pid, "依据": "%s/action.json 提供 %d 个可借用操作"
                            % (pid, len(hits)), "覆盖": sorted(covered),
                    "提取": [{k: v for k, v in x.items() if k != "_dir"}
                             for x in ordered[:6]]}
    return best


# ---------------------------------------------------------------- 跨项目调用层
CALLBOOK = DATA / "内部项目调用" / "调用模式.json"
HTTP_TIMEOUT = 1.5


def _callbook() -> dict:
    obj = _load(CALLBOOK)
    if not isinstance(obj.get("模式"), list):
        obj["模式"] = []
    return obj


def _pattern(project: str, op: str, name: str = "") -> dict:
    for r in _callbook()["模式"]:
        if r.get("项目") != project:
            continue
        if name and r.get("名称") == name:
            return r
        if not name and str(r.get("操作")) == str(op):
            return r
    return {}


def _keep_pattern(row: dict) -> dict:
    key = (row.get("项目"), row.get("名称") or row.get("操作"))
    obj = _callbook()
    obj["模式"] = [r for r in obj["模式"]
                   if (r.get("项目"), r.get("名称") or r.get("操作")) != key]
    obj["模式"].append(row)
    obj["updated_at"] = _now()
    _write(CALLBOOK, obj)
    return row


def _service(project: str) -> str:
    live = _load(DATA / project / "real_exec" / "live.json")
    return str(live.get("真实服务") or live.get("页面") or "").rstrip("/")


def _http(text: str) -> dict:
    """解析 'POST http://host/path {json}' 形式的调用入口。"""
    m = re.match(r"\s*(GET|POST|PUT)\s+(\S+)(?:\s+(\{.*\}))?\s*$", str(text or ""), re.I)
    if not m:
        return {}
    out = {"方式": "HTTP", "方法": m.group(1).upper(), "地址": m.group(2)}
    if m.group(3):
        try:
            out["参数"] = json.loads(m.group(3))
        except Exception:                                      # noqa: BLE001
            out["参数文本"] = m.group(3)
    return out


def _op_fields(op) -> tuple:
    if isinstance(op, dict):
        return (str(op.get("id") or op.get("操作") or ""),
                str(op.get("名称") or ""), op)
    return str(op or ""), "", {}


def derive_call(project: str, op) -> dict:
    """推导一条操作的调用模式：已记录 > 操作自带入口 > 真机方向约定 > 命令 / 原语。"""
    oid, name, data = _op_fields(op)
    hit = _pattern(project, oid, name)
    if hit:
        return dict(hit.get("调用") or {}, 来源="已记录")
    raw = " ".join(str(data.get(k) or "") for k in ("调用", "接口", "实现"))
    http = _http(raw)
    if http:
        return dict(http, 来源="操作入口")
    base = _service(project)
    for d, en in DIR_EN.items():
        if d in name and base:
            return {"方式": "HTTP", "方法": "POST", "地址": base + "/api/control",
                    "参数": {"op": "turn", "dir": en},
                    "通道": "直连真机 API（与本项目调用同一条）",
                    "来源": "真机方向约定"}
    live = _load(DATA / project / "real_exec" / "live.json")
    if live.get("整局命令"):
        return {"方式": "命令", "命令": live["整局命令"], "来源": "real_exec.live"}
    prim = str(data.get("调用") or "")
    if prim:
        return {"方式": "原语", "原语": prim, "来源": "action.json 原语"}
    return {"方式": "未知", "来源": "无可用入口"}


def exec_target(borrower: str, source: str, op) -> str:
    """借用操作在哪执行：方向类优先落在借用方自己的真机，否则用提供方服务。"""
    _, name, _ = _op_fields(op)
    if _service(borrower) and any(d in name for d in DIR_EN):
        return borrower
    if _service(source):
        return source
    return borrower


def verify_call(project: str, op) -> dict:
    """首次验证：不带参数，只探通道是否可用；耗时与结论写入调用模式。"""
    oid, name, _ = _op_fields(op)
    call = derive_call(project, op)
    row = {"项目": project, "操作": oid, "名称": name, "调用": call,
           "验证": {"状态": "待验证", "方式": "无参数", "时间": _now()}}
    base = _service(project)
    if call.get("方式") != "HTTP" or not base:
        row["验证"].update({"状态": "不可直接调用", "依据": call.get("来源")})
        _keep_pattern(row)
        return row
    t0 = time.time()
    try:
        with urllib.request.urlopen(base + "/api/state", timeout=HTTP_TIMEOUT) as r:
            r.read()
        row["验证"].update({"状态": "已验证",
                          "耗时毫秒": int((time.time() - t0) * 1000)})
    except Exception as e:                                     # noqa: BLE001
        row["验证"].update({"状态": "失败", "依据": "%s: %s" % (type(e).__name__, e)})
    _keep_pattern(row)
    return row


def invoke_call(project: str, op, frames: int = 0) -> dict:
    """带参数调用：方向 / 帧数按已记录的调用模式下发，并回写耗时。"""
    oid, name, _ = _op_fields(op)
    call = derive_call(project, op)
    if call.get("方式") != "HTTP":
        return {"ok": False, "调用模式": call,
                "依据": "该操作没有 HTTP 入口，需要本项目的执行器承接"}
    body = dict(call.get("参数") or {})
    if frames:
        body["frames"] = int(frames)
    t0 = time.time()
    try:
        req = urllib.request.Request(call["地址"], method=call.get("方法") or "POST",
                                     data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            txt = r.read().decode("utf-8", "ignore")
        ms, ok, why = int((time.time() - t0) * 1000), True, ""
    except Exception as e:                                     # noqa: BLE001
        ms, ok, txt = int((time.time() - t0) * 1000), False, ""
        why = "%s: %s" % (type(e).__name__, e)
    _keep_pattern({"项目": project, "操作": oid, "名称": name, "调用": call,
                   "验证": {"状态": "已验证(带参数)" if ok else "失败",
                          "方式": "带参数", "参数": body, "耗时毫秒": ms,
                          "时间": _now(), "依据": why}})
    try:
        reply = json.loads(txt) if txt else {}
    except Exception:                                          # noqa: BLE001
        reply = {}
    out = {"ok": ok, "耗时毫秒": ms, "调用模式": call,
           "参数": body, "响应": txt[:200], "依据": why}
    if isinstance(reply, dict):
        out["状态"] = reply.get("state") or reply
    return out


def _run_cmd(project: str, cmd: str, cwd: str, need: str,
             timeout: int = 240) -> dict:
    """公共命令执行：把 {topic}/{text}/{style} 等占位符替换成可用默认值。"""
    out = DATA / project / "output"
    out.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w\u4e00-\u9fa5]", "", need)[:20] or "run"
    cmd = (cmd.replace("{topic}", need).replace("{text}", need)
              .replace("{need}", need).replace("{style}", "cinematic")
              .replace("{quality}", "hd").replace("{duration}", "15")
              .replace("{mode}", "auto")
              .replace("{out}", str(out / ("%s.wav" % safe))))
    t0 = time.time()
    try:
        r = subprocess.run(cmd, shell=True, cwd=cwd or str(ROOT),
                           capture_output=True, text=True, timeout=timeout)
    except Exception as e:                                     # noqa: BLE001
        return {"执行状态": "失败", "方式": "命令", "命令": cmd,
                "依据": "%s: %s" % (type(e).__name__, e)}
    txt = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
    return {"执行状态": "完成" if r.returncode == 0 else "失败",
            "方式": "命令", "命令": cmd, "工作目录": cwd,
            "返回码": r.returncode,
            "耗时毫秒": int((time.time() - t0) * 1000),
            "依据": txt[-500:]}


def run_project(project: str, need: str, timeout: int = 240) -> dict:
    """公共执行：按项目自己的能力真正启动一条需求。

    顺序：真机 HTTP 服务 → action.json 调用入口（端到端优先）→ project.json 调用.命令行。
    """
    svc = _service(project)
    if svc:
        got = invoke_call(project, {"id": "", "名称": need, "调用": ""})
        if got.get("ok"):
            return {"执行状态": "完成", "方式": "HTTP", "地址": svc,
                    "耗时毫秒": got.get("耗时毫秒"),
                    "依据": "下发 %s" % need, "状态": got.get("状态")}
    act = _load(DATA / project / "action.json")
    entries = {k: v for k, v in (act.get("调用入口") or {}).items()
               if isinstance(v, dict) and v.get("cmd")}
    order = sorted(entries.items(), key=lambda kv: 0 if kv[0] == "端到端" else 1)
    for name, e in order:
        if name in need or need in name or name == "端到端":
            return _run_cmd(project, e["cmd"], e.get("cwd") or str(ROOT),
                            need, timeout)
    if entries:
        name, e = next(iter(entries.items()))
        return _run_cmd(project, e["cmd"], e.get("cwd") or str(ROOT), need, timeout)
    cmd = (_load(DATA / project / "project.json").get("调用") or {}).get("命令行")
    if cmd:
        return _run_cmd(project, cmd, str(ROOT), need, timeout)
    return {"执行状态": "不可执行", "依据": "项目没有可用的执行入口"}


def _self_can(project: str, rid: str, name: str, status: str,
              owner: str, self_action: str) -> tuple:
    """第 1 级：本项目（或归属项目）自己能不能做。"""
    if owner and owner != project:
        return True, "归属项目：%s" % owner
    if status in ("失败", "不成立", "未完成", "阻塞", "缺项目"):
        return False, "状态=%s，本项目执行未通过" % status
    if is_planner(project):
        return False, "内部规划项目只出模式，不执行动作"
    if status == "执行中":
        return True, "需求执行中"
    act = _load(DATA / project / "action.json")
    ops = [o for o in (act.get("操作") or []) + (act.get("动作") or [])
           if isinstance(o, dict)]
    for o in ops:
        txt = "%s %s %s" % (o.get("名称") or "", o.get("对应需求") or "",
                            o.get("做什么") or "")
        if (rid and rid == str(o.get("对应需求") or "")) or (name and name in txt):
            return True, "自身操作：%s %s" % (o.get("id") or "", o.get("名称") or "")
    fin = _load(DATA / project / "finish.json")
    own = {str(r.get("id")) for r in fin.get("需求") or [] if isinstance(r, dict)}
    core = fin.get("核心需求")
    if isinstance(core, dict):
        core = [core]
    own |= {str(r.get("id")) for r in core or [] if isinstance(r, dict)}
    own |= {str(g.get("id")) for g in fin.get("分目标") or [] if isinstance(g, dict)}
    if rid and rid in own:
        if _has_runner(project):
            return True, "本项目分需求：%s，有执行入口" % rid
        return False, "本项目分需求：%s，但缺对应操作和执行入口" % rid
    if self_action:
        return True, "自身操作：%s" % self_action
    return False, "自身没有对应操作%s" % ("，也没有执行入口" if not _has_runner(project) else "")


def _out(req: dict, level: str, state: str, why: str, rungs: list) -> dict:
    return {"id": str(req.get("id") or ""), "名称": str(req.get("名称") or ""),
            "状态": str(req.get("状态") or ""), "当前层级": level,
            "执行状态": state, "依据": why, "路径": rungs}


COND_KEYS = ("超时", "等待", "未返回", "未到", "没给到", "缺数据", "缺可用输入",
             "限流", "额度", "网络", "离线", "未就绪", "排队", "忙碌", "稍后", "重试")


def _is_condition(req: dict, why: str, gaps: list) -> bool:
    """条件类失败：等数据、等外部恢复、限流等，不改项目，按条件等待重试。"""
    if req.get("条件超时"):
        return False
    if any(g in ("缺执行入口", "缺对应动作") for g in gaps):
        return False
    text = " ".join([str(req.get("名称") or ""), str(req.get("判据") or ""),
                     str(req.get("说明") or ""), str(why or ""),
                     " ".join(str(g) for g in gaps)])
    return any(k in text for k in COND_KEYS)


def _cond_file(pid: str) -> Path:
    return DATA / pid / "heartbeat" / "条件.json"


def _register_condition(project: str, req: dict, gaps: list,
                        interval: int = 600) -> dict:
    """把条件类失败登记进项目心跳：检测什么、多久查一次、几次后升级。"""
    p = _cond_file(project)
    box = _load(p)
    rows = box.setdefault("条件", [])
    rid = str(req.get("id") or req.get("名称") or "")
    text = "、".join(str(g) for g in gaps) or str(req.get("说明") or "条件未满足")
    key = "%s|%s" % (rid, text[:40])
    ts = time.time()
    for r in rows:
        if isinstance(r, dict) and r.get("键") == key:
            r["下次检查"] = time.strftime(
                "%Y-%m-%d %H:%M:%S",
                time.localtime(ts + int(r.get("间隔秒") or interval)))
            _write(p, box)
            return r
    row = {"键": key, "id": "cond-%d" % int(ts),
           "需求id": rid, "需求": str(req.get("名称") or ""),
           "条件": text, "判据": str(req.get("判据") or ""),
           "检测": "检查 inbox 是否有新输入数据；没有就按时重查",
           "间隔秒": interval, "次数": 0, "上限": 3, "状态": "等待",
           "来源": str(req.get("来源") or ""),
           "创建时间": _now(), "创建戳": ts,
           "下次检查": time.strftime("%Y-%m-%d %H:%M:%S",
                                time.localtime(ts + interval))}
    rows.append(row)
    _write(p, box)
    return row


def escalate(project: str, req: dict, owner: str = "", self_action: str = "") -> dict:
    """一条需求走公共链：自身 → 失败分析 → 项目调配 → 新事项 → 缺协助。"""
    rid, name = str(req.get("id") or ""), str(req.get("名称") or "")
    status = str(req.get("状态") or "")
    if status in ("完成", "已完成"):
        rungs = [{"层级": "0 已完成", "项目": project, "状态": "完成", "依据": "需求已完成"}]
        return _out(req, "0 已完成", "已完成", "需求已完成", rungs)
    can, why = _self_can(project, rid, name, status, owner, self_action)
    rungs, current, out_state, out_why = [], "", "", ""
    if can:
        lv = "1 归属项目" if owner and owner != project else "1 自身执行"
        out_state = "执行中" if status == "执行中" else "可执行"
        rungs.append({"层级": lv, "项目": owner or project, "状态": out_state, "依据": why})
        current, out_why = lv, why
    else:
        rungs.append({"层级": "1 自身执行", "项目": project, "状态": "不满足", "依据": why})

    diag = diagnose(project, req, why)
    gaps = diag["缺少"]
    wait_cond = (not can and status in ("失败", "不成立", "未完成", "阻塞")
                 and _is_condition(req, why, gaps))
    rungs.append({"层级": "2 失败分析", "状态": "完成" if not can else "备用",
                  "依据": "%s；缺 %s" % (why, "、".join(gaps)),
                  "缺少": gaps})
    if wait_cond:
        current, out_state = "2.5 条件等待", "等待条件"
        out_why = "属于条件未满足（%s），按条件等待，不新建模块或项目" % "、".join(gaps)
    elif not can:
        current, out_state = "4 项目调配", "缺项目"
        out_why = "自身承接不了；失败分析与待执行信息交项目调配选择内部项目运行"
    rungs.append({"层级": "2.5 条件等待",
                  "状态": "等待" if wait_cond else ("备用" if can else "不适用"),
                  "依据": out_why if wait_cond else
                  "数据/外部状态等条件类缺口，只等待或重试，不改项目"})
    rungs.append({"层级": "3 内部项目",
                  "状态": "备用" if (can or wait_cond) else "交项目调配",
                  "依据": "内部项目统一由项目调配选择并运行"})
    rungs.append({"层级": "4 项目调配",
                  "状态": "待分配" if current == "4 项目调配" else "备用",
                  "依据": out_why if current == "4 项目调配" else "由项目调配分配内部项目执行"})
    rungs.append({"层级": "5 新启事项", "状态": "备用",
                  "依据": "项目调配仍失败时，起验证事项（正/负相关需求）"})
    rungs.append({"层级": "6 缺协助", "状态": "备用", "依据": missing_note(name)})
    got = _out(req, current, out_state, out_why, rungs)
    got["诊断"] = diag
    return got


def send_package(project: str, req: dict, upstream: str = "",
                 chain_id: str = "", diag: dict = None) -> Path:
    """第 4 级：把失败分析与待执行信息封装成信息包，发项目调配选择内部项目运行。"""
    name = str(req.get("名称") or "执行")
    slug = re.sub(r"[\\/:*?\"<>|\s]", "", name)[:24] or "执行"
    for old in INBOX.glob("*_执行需求_%s.json" % slug):
        o = _load(old)
        if (o.get("规划项目") == project and o.get("需要执行") == name
                and (not upstream or o.get("上游项目") == upstream)):
            if chain_id:
                o["来源链"] = chain_id
            if diag:
                o["失败分析"] = diag
                o["缺少项"] = diag.get("缺少") or []
            _write(old, o)
            return old
    gaps = (diag or {}).get("缺少") or [missing_note(name)]
    p = INBOX / ("%s_执行需求_%s.json" % (time.strftime("%Y%m%d_%H%M%S"), slug))
    _write(p, {
        "时间": _now(), "类型": "执行需求", "来源链": chain_id,
        "上游项目": upstream, "规划项目": project, "需要执行": name,
        "规划动作": req.get("规划动作") or "",
        "对应需求": req.get("对应需求") or req.get("id") or "",
        "失败分析": diag or {},
        "缺少项": gaps,
        "缺少什么": "；".join(gaps),
        "正相关": ["执行完成后有可量化结果（播放量/收益/得分）"],
        "负相关": ["执行失败或拿不到可核验证据"],
        "说明": "自身承接不了；请项目调配按失败分析与待执行信息选择内部项目运行，没有项目再起新事项。",
        "状态": "待项目调配选择",
    })
    return p


def _cap_text(pid: str) -> str:
    """把一个项目对外可承接的能力拼成一段文本：描述/需求/判据/动作。"""
    parts = []
    p = _load(DATA / pid / "project.json")
    for k in ("项目描述", "描述", "能力", "主需求", "需求", "说明", "summary", "title"):
        v = p.get(k)
        if isinstance(v, str):
            parts.append(v)
        elif isinstance(v, list):
            parts += [str(x.get("名称") if isinstance(x, dict) else x) for x in v]
    for e in _load(DATA / "内部项目信息获取" / "项目信息.json").get("项目") or []:
        if isinstance(e, dict) and e.get("项目") == pid:
            for r in e.get("需求") or []:
                if isinstance(r, dict):
                    parts.append(str(r.get("名称") or ""))
    fin = _load(DATA / pid / "finish.json")
    for key in ("核心需求", "需求", "分目标"):
        v = fin.get(key)
        if isinstance(v, dict):
            v = [v]
        for r in v or []:
            if isinstance(r, dict):
                parts.append(str(r.get("名称") or ""))
    sub = fin.get("分需求")
    if isinstance(sub, dict):
        for xs in sub.values():
            for r in xs if isinstance(xs, list) else []:
                if isinstance(r, dict):
                    parts.append(str(r.get("名称") or ""))
    elif isinstance(sub, list):
        for r in sub:
            if isinstance(r, dict):
                parts.append(str(r.get("名称") or ""))
    act = _load(DATA / pid / "action.json")
    for k in ("操作", "动作"):
        for o in act.get(k) or []:
            if isinstance(o, dict):
                parts.append(str(o.get("名称") or ""))
    return " ".join(x for x in parts if x)


DOMAIN_WORDS = {
    "语音": ("配音", "音色", "男女声", "情绪", "语速", "音量", "音效", "bgm",
             "音画", "音频", "语音", "文字转语音", "合成语音"),
    "画面": ("角色一致", "场景一致", "分镜", "镜头", "图生视频", "文生视频", "首尾帧",
             "清晰度", "画幅", "供应商适配", "视频生成"),
    "审核": ("审核", "合规", "敏感词", "版权", "肖像"),
}


def _project_text(pid: str) -> str:
    """只看项目自己声明能承接的能力，避免被 finish 里的参考描述带偏。"""
    pj = _load(DATA / pid / "project.json")
    parts = [str(pj.get(k) or "") for k in ("名称", "说明", "utterance", "需求", "主需求")]
    parts += [str(x) for x in pj.get("能力") or []]
    return " ".join(parts).lower()


def _asleep(pid: str) -> bool:
    """事故降级/沉睡的项目不参与承接，避免把新需求派给不该运行的项目。"""
    pj = _load(DATA / pid / "project.json")
    if str((pj.get("心跳") or {}).get("模式") or "") == "沉睡":
        return True
    return bool(_load(DATA / pid / "heartbeat_config.json").get("沉睡"))


def nearest_project(need: str, exclude: str = "", require_runner: bool = True) -> dict:
    """按能力域找最接近的内部项目；没有完全匹配但很接近时，交给它扩展。"""
    text = str(need or "").strip().lower()
    if not text:
        return {"项目": "", "相关": False, "依据": "无需求文本"}
    hits = {d: [w for w in ws if w in text] for d, ws in DOMAIN_WORDS.items()}
    domains = [d for d, ws in hits.items() if ws]
    if not domains:
        return {"项目": "", "相关": False, "依据": "没有可匹配的能力域"}
    if "音画" in text or "配音" in text:
        domains.sort(key=lambda d: 0 if d == "语音" else 1)
    skip = {x for x in str(exclude or "").split(",") if x}
    best = {"项目": "", "分数": 0, "命中": [], "依据": ""}
    for d in DATA.iterdir():
        pid = d.name
        if (not d.is_dir() or pid.startswith("_") or pid in SKIP_PIDS
                or pid in skip or is_planner(pid) or is_tune(pid) or _asleep(pid)
                or not (d / "project.json").exists()):
            continue
        if require_runner and not _has_runner(pid):
            continue
        txt = _project_text(pid)
        hit = [w for dom in domains for w in hits[dom] if w in txt]
        score = len(hit) + sum(1 for dom in domains
                               if any(w in txt for w in DOMAIN_WORDS[dom]))
        if score > best["分数"]:
            best = {"项目": pid, "分数": score, "命中": hit,
                    "依据": "能力域 %s；命中 %s"
                            % ("/".join(domains), "、".join(hit) or "同域")}
    best["相关"] = bool(best["项目"]) and best["分数"] >= 2
    return best


def pick_project(name: str, exclude: str = "") -> str:
    """项目调配选项目：项目名精确/子串优先，再按能力文本的最长公共片段匹配。"""
    name = str(name or "").strip()
    if not name:
        return ""
    skip = {x for x in str(exclude or "").split(",") if x}
    cands, best, best_score = [], "", 0
    for d in DATA.iterdir():
        pid = d.name
        if (not d.is_dir() or pid.startswith("_") or pid in SKIP_PIDS
                or pid in skip or is_planner(pid) or is_tune(pid) or _asleep(pid)
                or not (d / "project.json").exists()):
            continue
        if pid == name:
            return pid
        if name in pid or pid in name:
            cands.append(pid)
        if not _has_runner(pid):
            continue
        txt = _cap_text(pid)
        if name in txt:
            score = max(10, len(name))
        else:
            score = 0
            for n in range(min(len(name), 8), 3, -1):
                if any(name[i:i + n] in txt for i in range(len(name) - n + 1)):
                    score = n
                    break
        if score > best_score:
            best, best_score = pid, score
    if cands:
        return sorted(cands, key=len)[0]
    if best_score >= 4:
        return best
    near = nearest_project(name, exclude)
    return str(near.get("项目") or "") if near.get("相关") else ""


def handle(project: str, req: dict, owner: str = "", self_action: str = "",
           chain_id: str = "", verify_calls: bool = False) -> dict:
    """任一项目执行失败 / 缺模块时的公共处理。

    顺序固定：失败分析 → 信息包发项目调配 → 项目调配选择内部项目运行
    → 没有项目再起新事项验证。
    """
    got = escalate(project, req, owner=owner, self_action=self_action)
    level = got["当前层级"]
    if level.startswith("2.5"):
        cond = _register_condition(project, req,
                                   (got.get("诊断") or {}).get("缺少") or [])
        got.update({"处理": "条件未满足，已登记条件检测，按条件等待重试",
                    "落地": {"条件": cond}})
        return got
    if level.startswith("4"):
        pkg = send_package(project, req, upstream=owner, chain_id=chain_id,
                           diag=got.get("诊断"))
        got["信息包"] = str(pkg)
        pid = ""
        if not _load(DATA / project / "project.json").get("核心自解决"):
            pid = pick_project(str(req.get("名称") or ""), exclude=project)
        if pid:
            for rung in got["路径"]:
                if rung.get("层级") == "4 项目调配":
                    rung["状态"], rung["项目"] = "已分配", pid
            pkg_obj = _load(pkg)
            pkg_obj["落地"] = {"项目": pid, "信息包": str(pkg)}
            pkg_obj["状态"] = "已分配"
            pkg_obj["接收状态"] = "待接收"
            _write(pkg, pkg_obj)
            got["处理"] = "项目调配分配"
            got["落地"] = {"项目": pid, "信息包": str(pkg)}
            got["依据"] = "失败分析与待执行信息已交项目调配，分配 %s 运行" % pid
            return got
        item = make_item(project, req, source=chain_id or owner or "公共流程",
                         gaps=(got.get("诊断") or {}).get("缺少"))
        cands = (got.get("诊断") and possible_requirements(
            req, got["诊断"].get("缺少"))) or []
        for rung in got["路径"]:
            if rung.get("层级") == "4 项目调配":
                rung["状态"] = "不满足"
                rung["依据"] = "项目调配没有现成项目承接"
            elif rung.get("层级") == "5 新启事项":
                rung["状态"], rung["事项"] = "已起事项", str(item)
        got["当前层级"] = "5 新启事项"
        got["执行状态"] = "待起事项"
        got["依据"] = "项目调配没有现成项目承接，已起验证事项"
        got["处理"] = "新启事项验证"
        mods = failure_modules(project, (got.get("诊断") or {}).get("缺少"))
        subs = make_sub_items(item, mods)
        if subs:
            fin = _load(item / "finish.json")
            fin["分事项"] = [{"模块": m["模块"], "路径": str(p), "需求": m["需求"]}
                             for m, p in zip(mods, subs)]
            _write(item / "finish.json", fin)
        got["落地"] = {"信息包": str(pkg), "事项": str(item),
                       "候选需求": len(cands),
                       "模块": [m["模块"] for m in mods],
                       "分事项": [str(p) for p in subs]}
        return got
    got["处理"] = "已完成" if level.startswith("0") else "自身执行"
    return got


ALT_RULES = [
    (("画面", "视频", "真实", "成片", "镜头"), [
        {"名称": "配置云端供应商 Key", "方式": "设置 providers.json 对应 env_key",
         "需要Key": True, "工作量": "低"},
        {"名称": "切换其它云端供应商", "方式": "replicate / fal / dashscope 任一配 Key",
         "需要Key": True, "工作量": "低"},
        {"名称": "本地部署开源模型", "方式": "ComfyUI + Wan2.1 1.3B / LTX-Video 离线生成",
         "需要Key": False, "工作量": "高"},
        {"名称": "图生视频/运镜兜底", "方式": "本地图片 + ffmpeg zoompan 出 mp4",
         "需要Key": False, "工作量": "低"},
        {"名称": "历史素材复用", "方式": "复用已有真实片段，仅验证链路不冒充新内容",
         "需要Key": False, "工作量": "低"},
        {"名称": "外部素材库", "方式": "Pexels / Pixabay 下载，需 API Key",
         "需要Key": True, "工作量": "中"},
    ]),
    (("动作", "入口", "模块", "命令"), [
        {"名称": "包装本项目 CLI", "方式": "复用已有命令行入口并补参数",
         "需要Key": False, "工作量": "中"},
        {"名称": "借用内部项目执行器", "方式": "项目调配选择同能力内部项目",
         "需要Key": False, "工作量": "中"},
    ]),
]


def execute_unit(project: str, unit: dict, *, get_entry, run, set_status,
                 analyze=None) -> dict:
    """公共执行方法：项目需求、事项、模块借用都走同一套流程。

    1 取入口：本地模板 / 借用内部项目模块 / 工厂新建项目（由 get_entry 提供）
    2 执行：run(entry) -> (ok, 输出)
    3 回写：set_status(project, unit, 状态, 输出)
    4 失败：analyze 出结论，再交给公共失败链（条件 / 项目调配 / 新事项或新项目）
    """
    name = str(unit.get("名称") or unit.get("id") or "")
    entry = get_entry(project, unit)
    if not entry:
        return {"状态": "缺入口", "单元": name}
    ok, out = run(entry)
    set_status(project, unit, "完成" if ok else "失败", out)
    res = {"状态": "完成" if ok else "失败", "单元": name,
           "入口": entry, "输出": str(out)[-800:]}
    if ok:
        return res
    res["分析"] = analyze(project, unit, entry, out) if analyze else {}
    req = {"id": unit.get("id") or "", "名称": name, "状态": "失败",
           "说明": str(out)[-500:], "来源": unit.get("来源") or "事项"}
    res["升级"] = handle(project, req,
                        chain_id="单元-%s" % (unit.get("id") or name or "?"))
    return res


def possible_requirements(req: dict, gaps: list = None) -> list:
    """主需求未完成时，生成多条可能完成的路径，而不是只卡在单一阻塞点。"""
    text = "%s %s" % (req.get("名称") or "", " ".join(gaps or []))
    out, seen = [], set()
    for keys, rows in ALT_RULES:
        if not any(k in text for k in keys):
            continue
        for r in rows:
            if r["名称"] in seen:
                continue
            seen.add(r["名称"])
            out.append(dict(r, id="C%d" % (len(out) + 1), 状态="待验证",
                            来源="可能完成路径"))
    return out


def _write_candidates(d: Path, cands: list) -> None:
    if not cands:
        return
    fin = _load(d / "finish.json")
    if fin.get("候选需求"):
        return
    fin["候选需求"] = cands
    _write(d / "finish.json", fin)
    _write(d / "候选需求.json", {
        "候选需求": cands,
        "说明": "主需求未完成时并列尝试这些可能路径，全部失败才升级到缺协助",
    })


MODULE_RULES = [
    (("分辨率", "尺寸", "清晰度", "画质"), "分辨率与画质模块",
     "让出图请求支持更大尺寸并对产物做分辨率校验",
     "产物分辨率超过基线且文件可读"),
    (("key", "供应商", "环境"), "视频供应商模块",
     "配置或替换可用的视频生成通道", "供应商配置存在且 Key 非空，或本地模型可生成"),
    (("离线", "兜底", "画面", "镜头", "stub"), "真实画面生成模块",
     "把占位镜头换成真实生成画面", "镜头文件 >0 字节且来源不是 offline"),
    (("manifest", "拼接", "mp4", "成片"), "成片拼接模块",
     "下载镜头并拼成可播放 mp4", "ffmpeg 输出 mp4，ffprobe 可读且时长>0"),
    (("缺入口", "缺对应动作", "无入口", "入口缺失"), "执行入口模块",
     "补齐可调用的动作或入口", "入口可被调用并返回结果"),
    (("缺可用输入", "缺数据", "字段缺失", "缺输入"), "数据补齐模块",
     "补齐验证所需的输入与字段", "所需字段齐全且非空"),
]


VIDEO_MODULES = {"视频供应商模块", "真实画面生成模块", "成片拼接模块"}


def _is_video_project(pid: str) -> bool:
    pj = _load(DATA / pid / "project.json")
    text = " ".join([str(pj.get(k) or "") for k in ("名称", "说明", "主需求")]
                    + [str(x) for x in pj.get("能力") or []])
    return any(k in text for k in ("视频", "成片", "镜头", "分镜", "图生视频", "文生视频"))


def failure_modules(project: str, gaps: list = None) -> list:
    """第 2 级产物：把失败分析归并成需要新建的模块（含需求与判据）。"""
    fa = _load(DATA / project / "tmp" / "失败分析.json")
    texts = []
    for c in fa.get("原因") or []:
        if isinstance(c, dict):
            texts.append("%s %s" % (c.get("原因") or "", c.get("证据") or ""))
    for f in fa.get("修复需求") or []:
        if isinstance(f, dict) and f.get("状态") not in ("完成", "已完成"):
            texts.append("%s %s" % (f.get("名称") or "", f.get("判据") or ""))
    if not texts:
        texts = list(gaps or [])
    mods = []
    video = _is_video_project(project)
    for keys, name, need, judge in MODULE_RULES:
        if name in VIDEO_MODULES and not video:
            continue
        hit = [t for t in texts if any(k in t.lower() for k in keys)]
        if hit:
            mods.append({"模块": name, "需求": need, "判据": judge,
                         "依据": hit[:2], "状态": "待验证"})
    return mods


SUB_DEMANDS = {
    "视频供应商模块": [
        ("S1", "本地安装运行时", "运行时已安装且能启动", "启动无报错"),
        ("S2", "下载生成模型", "模型文件齐全且可加载", "文件齐全，加载成功"),
        ("S3", "配置云端 Key（可选）", "任一供应商 Key 非空", "Key 非空或本地模型可用"),
        ("S4", "通道自检", "最小输入能生成", "产出文件 >0 且来源不是 offline"),
    ],
    "真实画面生成模块": [
        ("S1", "取主项目分镜 prompt", "从父事项/主项目读到 scenes[].prompt", "prompt 非空"),
        ("S2", "生成一条真实镜头", "单条分镜生成 mp4", "文件 >0，ffprobe 可读"),
        ("S3", "生成三条并去 stub", "三条镜头均非占位", "shots 全部真实且 _src!=offline"),
    ],
    "成片拼接模块": [
        ("S1", "收集镜头文件", "真实镜头路径齐全", "3 个文件都存在且 >0"),
        ("S2", "ffmpeg 拼接", "拼成可播放 mp4", "ffprobe 时长 = 镜头时长和"),
        ("S3", "成片校验", "非黑屏、可播放", "blackdetect 无整段黑屏"),
    ],
    "执行入口模块": [
        ("S1", "补齐调用入口", "入口可被调用并返回结果", "调用返回 0 且有产物"),
    ],
    "数据补齐模块": [
        ("S1", "补齐输入字段", "所需字段齐全且非空", "字段齐全"),
    ],
}


def _sub_demands(mod: dict) -> list:
    rows = SUB_DEMANDS.get(mod.get("模块") or "") or [
        ("S1", "按判据产出结果", mod.get("判据") or "", "结果可核验")]
    return [{"id": sid, "名称": name, "判据": judge, "达成标准": std,
             "状态": "待执行"} for sid, name, judge, std in rows]


def _merge_subs(fin: dict, mod: dict) -> bool:
    block = fin.setdefault("分需求", {})
    pos = block.setdefault("正相关", [])
    have = {str(x.get("id") or "") for x in pos if isinstance(x, dict)}
    changed = False
    for row in _sub_demands(mod):
        if row["id"] not in have:
            pos.append(row)
            changed = True
    return changed


def apply_selected_model() -> dict:
    """把 Web 里选择的模型写进环境；本地/线上都走同一个 gpt_api 入口。"""
    cfg = _load(DATA / "llm_settings.json")
    models = cfg.get("模型") if isinstance(cfg.get("模型"), list) else []
    models = [m for m in models if isinstance(m, dict) and m.get("model")]
    if not models:
        return {}
    cur = str(cfg.get("当前") or "")
    m = next((x for x in models if str(x.get("id")) == cur), models[0])
    os.environ["GPT_API_BASE"] = m.get("base_url") or ""
    os.environ["CELL_GPT_MODEL"] = m.get("model") or ""
    key = m.get("api_key") or ""
    if key:
        os.environ["DASHSCOPE_API_KEY"] = key
    elif (m.get("模式") or "online") == "local":
        os.environ["DASHSCOPE_API_KEY"] = "local"
    os.environ["CELL_LLM_MODE"] = "gpt_api"
    try:
        from cellkit import llm
        llm.set_mode("gpt_api")
    except Exception:                                          # noqa: BLE001
        pass
    return {"模型": m.get("model") or "", "模式": m.get("模式") or "online",
            "base_url": m.get("base_url") or ""}


def _llm_hint(need: str) -> str:
    """按 Web 选择的模型给一条验证入口建议；不可用就返回空。"""
    try:
        from cellkit import llm
        if not apply_selected_model():
            llm.set_mode("local")
        text, _ = llm.chat(
            "只输出一条可执行的验证入口和一条负向判据，不要解释。",
            "事项：%s" % need, max_tokens=160, timeout=60)
        return (text or "").strip()
    except Exception:                                          # noqa: BLE001
        return ""


def _ensure_triplet(d: Path, name: str, judge: str, entry: str = "",
                    parent: str = "") -> None:
    """事项必须和项目一样有 start / action / environment / data。"""
    if not (d / "start.json").exists():
        _write(d / "start.json", {
            "判断": [{"id": "S0", "名称": "前置条件满足",
                      "判断": judge or "所需输入/环境可用",
                      "对应需求": "M1"}],
            "来源": parent,
        })
    if not (d / "action.json").exists():
        call = {}
        if entry:
            call["验证入口"] = entry
        _write(d / "action.json", {
            "操作": [{"id": "A1", "名称": name,
                      "做什么": "按判据执行并留证", "对应需求": "M1"}],
            "调用入口": call,
            "说明": "心跳执行时优先用 调用入口 / 验证入口。",
        })
    if not (d / "environment.json").exists():
        _write(d / "environment.json", {"父事项": parent, "依赖": [],
                                        "数据": "从父事项/主项目获取"})
    if not (d / "data.json").exists():
        _write(d / "data.json", {"待执行": [], "已执行": []})


def make_sub_items(parent: Path, mods: list) -> list:
    """按新模块立分事项：每个模块一个独立验证事项，数据从父事项/主项目取。"""
    out = []
    for m in mods:
        slug = re.sub(r"[\\/:*?\"<>|\s]", "", m["模块"])[:20]
        d = parent / "子事项" / slug
        if (d / "finish.json").exists():
            fin = _load(d / "finish.json")
            if _merge_subs(fin, m):
                _write(d / "finish.json", fin)
            _ensure_triplet(d, m["需求"], str(m.get("判据") or ""),
                            str(m.get("验证入口") or ""), parent.name)
            out.append(d)
            continue
        _write(d / "project.json", {
            "name": "%s_分事项" % m["模块"], "type": "分事项",
            "父事项": parent.name, "模块": m["模块"],
            "需求": m["需求"], "判据": m["判据"],
            "依据": m["依据"], "状态": "待验证",
            "独立部分": m["模块"],
            "从主项目获取": "分镜 prompt / 输入文本 / 成片路径 / 供应商配置",
        })
        fin = {
            "title": m["模块"], "类型": "分事项",
            "核心需求": [{"id": "M1", "名称": m["需求"], "判据": m["判据"],
                          "状态": "待验证"}],
            "分需求": {
                "正相关": [{"id": "M1P1", "名称": "按判据产出可核验结果",
                            "状态": "待验证"}],
                "负相关": [{"id": "M1N1", "名称": "失败时不得用占位冒充",
                            "状态": "待验证"}],
            },
            "候选需求": possible_requirements({"名称": m["需求"]}, [m["依据"] and str(m["依据"])]),
            "说明": "验证成功后回填父事项，父事项通过后再并入主项目。",
        }
        _merge_subs(fin, m)
        _write(d / "finish.json", fin)
        _ensure_triplet(d, m["需求"], str(m.get("判据") or ""),
                        str(m.get("验证入口") or ""), parent.name)
        out.append(d)
    return out


def make_item(project: str, req: dict, source: str = "", gaps: list = None) -> Path:
    """第 5 级：项目调配也没有项目时，起验证事项（正/负相关需求）。"""
    rid = str(req.get("id") or "")
    name = str(req.get("名称") or "新事项")
    cands = possible_requirements(req, gaps)
    base = DATA / project / "items"
    if base.exists():
        for d in base.iterdir():
            if not d.is_dir():
                continue
            pj = _load(d / "project.json")
            if rid and rid in [str(x) for x in pj.get("对应需求") or []]:
                _write_candidates(d, cands)
                return d
            if name and name in (str(pj.get("name") or "") + str(pj.get("项目名") or "")):
                _write_candidates(d, cands)
                return d
    slug = re.sub(r"[\\/:*?\"<>|\s]", "", name)[:24] or "新事项"
    d = DATA / project / "items" / ("%s_验证" % slug)
    hint = _llm_hint(name)
    _write(d / "project.json", {
        "name": "%s 验证事项" % name, "项目名": name, "type": "验证事项",
        "utterance": "按需求流程生成：验证「%s」能否完成" % name,
        "阶段": "事项验证中", "来源": source,
        "模型建议": hint,
    })
    tech = any(k in name for k in ("补能力", "分辨率", "画质", "入口",
                                   "数据", "模块", "环境", "依赖", "接口", "参数"))
    if tech:
        cal = {
            "类型": "技术",
            "正相关": {"名称": "技术产出达到判据",
                       "判据": "产物存在、宽高/指标超过基线、账本记录成功"},
            "负相关": {"名称": "假成功或占位",
                       "判据": "占位文件、返回码 0 但无产物、未落盘、拿旧产物冒充"},
            "状态": "待判定",
        }
        core_std = "产出超过基线且账本可核验"
    else:
        cal = {
            "类型": "业务",
            "正相关": {"名称": "完成后有正向结果",
                       "判据": "结果可量化（播放量/收益/得分）"},
            "负相关": {"名称": "执行失败或受限",
                       "判据": "账号受限、无结果文件、判据不满足"},
            "状态": "待判定",
        }
        core_std = "有可核验的完成证据（结果文件/截图/发布链接）"
    _write(d / "finish.json", {
        "title": "%s 验证" % name, "类型": "验证事项",
        "总目标": "验证「%s」能否完成，并给出可判定证据。" % name,
        "核心需求": [{"id": "V1", "名称": "验证动作可完成：%s" % name,
                      "达成标准": core_std,
                      "失败标准": "执行失败，或拿不到可核验证据",
                      "状态": "待验证"}],
        "分需求": {},
        "校准": cal,
        "说明": "正/负校准是判据，不参与执行队列；项目调配分配不到项目时，"
                "用事项单独验证；仍失败再升级到缺协助。",
    })
    _ensure_triplet(d, name, "有可核验的完成证据",
                    str(req.get("验证入口") or ""), project)
    _write_candidates(d, cands)
    return d


def direct_demands(pid: str) -> list:
    """核心需求 C1 完成后的「直接分需求」：按执行流程逐步生成。

    规律：
      1. 每一步都必须直接支撑主需求完成，不复述核心需求名称；
      2. 按 action.json 的操作流程顺序生成，前一步是后一步的前提；
      3. 没有声明操作流程就不猜，返回空。
    """
    fin = _load(DATA / pid / "finish.json")
    core = fin.get("核心需求")
    if isinstance(core, list):
        core = core[0] if core else {}
    if not isinstance(core, dict) or not core:
        return []
    if str(core.get("状态") or "").strip() not in ("完成", "已完成", "通过", "成立"):
        return []
    act = _load(DATA / pid / "action.json")
    steps = [x for x in (act.get("操作") or act.get("动作") or [])
             if isinstance(x, dict)]
    steps = [x for x in steps if str(x.get("名称") or "").strip()]
    rows = []
    for i, x in enumerate(steps, 1):
        label = str(x.get("名称") or "").strip()
        what = str(x.get("做什么") or x.get("说明") or "").strip()
        std = str(x.get("成功判据") or what or label).strip()
        rows.append({
            "id": "D%d" % i, "标注": "正相关", "名称": label,
            "说明": "主需求执行流程第 %d 步：%s" % (i, what or label),
            "判据": std, "达成标准": std,
            "失败标准": "该步骤未通过，或拿不到真实证据",
            "状态": "待执行", "来源": "核心直接需求",
            "阶段": "直接", "流程序号": i,
            "入口": str(x.get("入口") or "").strip()})
    return rows


CORE_DONE = ("完成", "已完成", "通过", "成立")


def _core_row(fin: dict) -> dict:
    core = fin.get("核心需求")
    if isinstance(core, list):
        core = core[0] if core else {}
    return core if isinstance(core, dict) else {}


def _sub_arrays(fin: dict) -> dict:
    subs = fin.get("分需求")
    if not isinstance(subs, dict):
        subs = {"正相关": [], "负相关": []}
        fin["分需求"] = subs
    for pol in list(subs):
        if not isinstance(subs[pol], list):
            subs[pol] = []
    return subs


def ensure_core(pid: str) -> dict:
    """公共：保证项目一定有核心需求，且核心需求有自己的 data/start/action/finish。"""
    f = DATA / pid / "finish.json"
    fin = _load(f)
    core = _core_row(fin)
    if not core:
        pj = _load(DATA / pid / "project.json")
        dj = _load(DATA / pid / "data.json")
        name = (pj.get("名称") or dj.get("title") or pj.get("utterance")
                or dj.get("说明") or pid)
        core = {"id": "C1", "名称": str(name),
                "说明": str(pj.get("utterance") or dj.get("说明") or ""),
                "状态": "待执行", "来源": "项目对话"}
        fin["核心需求"] = core
        _sub_arrays(fin)
        _write(f, fin)
    rid = str(core.get("id") or "C1")
    if not (DATA / pid / "requirements" / rid / "finish.json").exists():
        try:
            from simple import req_package
        except ImportError:
            import req_package
        req_package.create(pid, core, {"来源": core.get("来源") or "项目对话",
                                       "目标项目": pid,
                                       "入口": _project_entry(pid)})
    return core


def _project_entry(pid: str) -> str:
    try:
        from simple import req_heartbeat as hb
        return str(hb._entry(pid, {"文件": "."}) or "")
    except Exception:                                          # noqa: BLE001
        act = _load(DATA / pid / "action.json")
        pj = _load(DATA / pid / "project.json")
        return str(act.get("验证入口") or act.get("调用入口")
                   or pj.get("判定入口") or "")


def ensure_direct(pid: str) -> list:
    """公共：生成「直接相关 + 按执行步骤」的分需求，并给每条建需求包。

    已有直接需求则只补包；其它来源的分需求标为间接，等直接需求做完再推进。
    """
    if is_tune(pid) or is_planner(pid):
        return []
    ensure_core(pid)
    f = DATA / pid / "finish.json"
    fin = _load(f)
    subs = _sub_arrays(fin)
    have, tagged = [], False
    for arr in subs.values():
        for r in arr:
            if not isinstance(r, dict):
                continue
            stage = str(r.get("阶段") or "").strip()
            if stage == "直接":
                have.append(str(r.get("id") or ""))
            elif not stage:
                r["阶段"] = "间接"
                tagged = True
    if tagged:
        _write(f, fin)
    # 直接需求全部完成后，间接需求转正，交给心跳的测试数据执行
    done = {"完成", "已完成", "通过", "成立"}
    direct = []
    for arr in subs.values():
        for r in arr:
            if isinstance(r, dict) and str(r.get("阶段") or "") == "直接":
                direct.append(r)
    if direct and all(str(r.get("状态") or "") in done for r in direct):
        changed = False
        for arr in subs.values():
            for r in arr:
                if isinstance(r, dict) and str(r.get("阶段") or "") == "间接":
                    r["阶段"] = "直接"
                    changed = True
        if changed:
            _write(f, fin)
    if have:
        return []
    if str(_core_row(fin).get("状态") or "").strip() not in CORE_DONE:
        return []
    rows = direct_demands(pid)
    if not rows:
        return []
    try:
        from simple import req_package
    except ImportError:
        import req_package
    entry = _project_entry(pid)
    core = _core_row(fin)
    if core:
        req_package.create(pid, core, {"来源": core.get("来源") or "项目对话",
                                       "目标项目": pid, "入口": entry})
    made = []
    for r in rows:
        subs.setdefault("正相关", []).append(r)
        req_package.create(pid, r, {"来源": "核心直接需求", "目标项目": pid,
                                    "入口": r.get("入口") or entry})
        made.append(str(r.get("id") or ""))
    _write(f, fin)
    return made


def _pkg_entry(pid: str, rid: str) -> str:
    act = _load(DATA / pid / "requirements" / rid / "action.json")
    return str(act.get("入口") or "").strip()


def _run_cmd(cmd: str, timeout: int = 300) -> tuple:
    try:
        p = subprocess.run(cmd, shell=True, cwd=str(ROOT),
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
        out = ((p.stdout or "") + (p.stderr or "")).strip()
        return p.returncode == 0, out[-800:]
    except subprocess.TimeoutExpired:
        return False, "执行超时（%ss）" % timeout
    except Exception as e:                                     # noqa: BLE001
        return False, "执行异常：%s" % e


def _mark(pid: str, rid: str, ok: bool, evidence: str) -> None:
    f = DATA / pid / "finish.json"
    fin = _load(f)
    core = _core_row(fin)
    if str(core.get("id") or "") == rid:
        core["状态"] = "完成" if ok else "失败"
        core["证据"] = evidence
        core["验证时间"] = _now()
    for arr in _sub_arrays(fin).values():
        for r in arr:
            if isinstance(r, dict) and str(r.get("id") or "") == rid:
                r["状态"] = "完成" if ok else "失败"
                r["证据"] = evidence
                r["验证时间"] = _now()
    _write(f, fin)
    pf = DATA / pid / "requirements" / rid / "finish.json"
    d = _load(pf)
    c = _core_row(d)
    if c:
        c["状态"] = "完成" if ok else "失败"
        c["证据"] = evidence
        c["验证时间"] = _now()
        d["状态"] = c["状态"]
        d["证据"] = evidence
        d["验证时间"] = c["验证时间"]
        _write(pf, d)


def _missing_entry(pid: str, rid: str, name: str) -> None:
    try:
        from simple import req_heartbeat as hb
        hb._entry_requirement(pid, rid, name, "核心直接需求")
    except Exception:                                          # noqa: BLE001
        pass


def pending_demands(pid: str) -> list:
    """待执行的核心与直接分需求：核心优先，直接分需求按流程图顺序。"""
    fin = _load(DATA / pid / "finish.json")
    rows = []
    core = _core_row(fin)
    if core and str(core.get("状态") or "").strip() not in CORE_DONE:
        rows.append({"id": str(core.get("id") or "C1"), "文件": ".",
                     "名称": str(core.get("名称") or ""),
                     "来源": "核心需求", "序号": 0})
    for pol, arr in _sub_arrays(fin).items():
        for r in arr:
            if not isinstance(r, dict):
                continue
            if str(r.get("阶段") or "") != "直接":
                continue
            if str(r.get("状态") or "").strip() in CORE_DONE:
                continue
            rows.append({"id": str(r.get("id") or ""), "文件": ".",
                         "名称": str(r.get("名称") or ""),
                         "来源": "核心直接需求", "标注": pol,
                         "序号": int(r.get("流程序号") or 0)})
    rows.sort(key=lambda x: x.get("序号") or 0)
    return rows


def run_demands(pid: str, rows: list = None, execute: bool = True,
                max_batch: int = 8) -> dict:
    """公共：逐条用需求包入口真实执行，把完成/失败和证据写回需求自己。"""
    ensure_core(pid)
    rows = pending_demands(pid) if rows is None else rows
    if not execute or not rows:
        return {"执行": 0, "完成": 0, "失败": 0, "动作": "",
                "剩余": len(pending_demands(pid))}
    try:
        from simple import req_heartbeat as hb
        locked = hb._acquire(pid)
    except Exception:                                          # noqa: BLE001
        hb, locked = None, True
    if not locked:
        return {"执行": 0, "完成": 0, "失败": 0, "动作": "其它项目执行中",
                "剩余": len(rows)}
    done = fail = 0
    notes = []
    try:
        for r in rows[:max_batch]:
            rid = str(r.get("id") or "")
            if not rid:
                continue
            cmd = _pkg_entry(pid, rid) or _project_entry(pid)
            if not cmd:
                _missing_entry(pid, rid, str(r.get("名称") or rid))
                notes.append("%s 缺入口，已走公共链" % rid)
                fail += 1
                break
            ok, out = _run_cmd(cmd)
            _mark(pid, rid, ok, out)
            if not ok:
                notes.append("%s 失败：%s" % (rid, out[-120:]))
                fail += 1
                break
            done += 1
            notes.append("%s 完成" % rid)
    finally:
        if hb is not None:
            try:
                hb._release(pid)
            except Exception:                                  # noqa: BLE001
                pass
    return {"执行": done + fail, "完成": done, "失败": fail,
            "动作": "；".join(notes) or "无",
            "剩余": len(pending_demands(pid))}


def demands_complete(pid: str) -> bool:
    """核心 + 直接分需求是否全部完成。"""
    fin = _load(DATA / pid / "finish.json")
    core = _core_row(fin)
    if core and str(core.get("状态") or "").strip() not in CORE_DONE:
        return False
    for arr in _sub_arrays(fin).values():
        for r in arr:
            if not isinstance(r, dict):
                continue
            if str(r.get("阶段") or "") != "直接":
                continue
            if str(r.get("状态") or "").strip() not in CORE_DONE:
                return False
    return True


def advance(pid: str, execute: bool = True, max_rounds: int = 3) -> dict:
    """公共编排：核心 → 直接/步骤分需求 → 逐条真实执行 → 判定完成。

    对话创建项目后由心跳调用；也可独立运行。
    """
    ensure_core(pid)
    made = ensure_direct(pid)
    actions = []
    rounds = 0
    while execute and rounds < max_rounds:
        rows = pending_demands(pid)
        if not rows:
            break
        res = run_demands(pid, rows, execute=True, max_batch=8)
        actions.append(res.get("动作") or "")
        if res.get("失败"):
            break
        rounds += 1
    return {"项目": pid, "新生成": made,
            "完成": demands_complete(pid),
            "剩余": len(pending_demands(pid)),
            "动作": actions}


def _requirements(project: str) -> list:
    """项目的需求清单：运行需求（项目信息） + 分需求（finish.json）。"""
    out, seen = [], set()
    info = _load(DATA / "内部项目信息获取" / "项目信息.json")
    for p in info.get("项目") or []:
        if not isinstance(p, dict) or p.get("项目") != project:
            continue
        for r in p.get("需求") or []:
            rid = str(r.get("id") or "")
            out.append({"id": rid, "名称": r.get("名称") or "",
                        "状态": r.get("状态") or "", "来源": "运行需求",
                        "核心": r.get("核心") or ""})
            seen.add(rid)
    fin = _load(DATA / project / "finish.json")
    core = fin.get("核心需求")
    if isinstance(core, dict):
        core = [core]
    for r in (core or []) + (fin.get("需求") or []):
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id") or "")
        if rid in seen:
            continue
        out.append({"id": rid, "名称": r.get("名称") or "",
                    "状态": r.get("状态") or "", "来源": "分需求",
                    "核心": r.get("核心") or ""})
        seen.add(rid)
    return out


def plan(project: str, act: bool = True, save: bool = True,
         verify_calls: bool = False) -> dict:
    """一个项目的全部需求各走一遍流程；``act`` 为真时真的借用 / 调配 / 起事项。"""
    rows, packages, items = [], [], []
    for r in _requirements(project):
        e = handle(project, r, verify_calls=verify_calls) if act else escalate(project, r)
        row = {"id": e["id"], "名称": e["名称"], "状态": e["状态"],
               "来源": r.get("来源") or "", "当前层级": e["当前层级"],
               "执行状态": e["执行状态"], "依据": e["依据"], "路径": e["路径"],
               "处理": e.get("处理") or "",
               "诊断": e.get("诊断") or {}, "借用": e.get("借用") or {},
               "落地": e.get("落地") or {}}
        if e.get("验证"):
            row["验证"] = e["验证"]
        if e.get("信息包"):
            row["信息包"] = e["信息包"]
            packages.append(e["信息包"])
        if (e.get("落地") or {}).get("事项"):
            row["新事项"] = e["落地"]["事项"]
            items.append(e["落地"]["事项"])
        rows.append(row)
    stats = {}
    for row in rows:
        stats[row["执行状态"]] = stats.get(row["执行状态"], 0) + 1
    got = {"项目": project, "时间": _now(), "需求数": len(rows),
           "统计": stats, "需求": rows, "信息包": packages, "新事项": items}
    if not save:
        return got
    p = DATA / project / "flow" / ("flow_%s.json" % time.strftime("%Y%m%d_%H%M%S"))
    _write(p, got)
    got["文件"] = str(p)
    return got


def _line(got: dict) -> str:
    L = ["【需求流程】%s｜需求 %d 条：%s" % (
        got["项目"], got["需求数"],
        "｜".join("%s %d" % (k, v) for k, v in got["统计"].items()))]
    for r in got["需求"]:
        if r["执行状态"] in ("已完成",):
            continue
        L.append("  %s %s %s（%s）｜%s" % (r["当前层级"], r["id"], r["名称"],
                                        r["执行状态"], r["依据"]))
        if r.get("处理"):
            L.append("    处理：%s" % r["处理"])
        if r.get("借用"):
            b = r["借用"]
            L.append("    借用 %s：%s" % (b.get("项目"), "、".join(
                "%s %s" % (x.get("id"), x.get("名称")) for x in b.get("提取") or [])))
        for m in (r.get("落地") or {}).get("调用模式") or []:
            L.append("    调用模式 %s：%s %s %s" % (
                m.get("操作"), m.get("方式") or "",
                m.get("地址") or m.get("原语") or m.get("命令") or "",
                m.get("参数") or ""))
        for v in r.get("验证") or []:
            L.append("    验证 %s：%s %s" % (
                v.get("操作"), (v.get("验证") or {}).get("状态"),
                (v.get("验证") or {}).get("耗时毫秒") or ""))
        if r.get("信息包"):
            L.append("    发项目调配：%s" % r["信息包"])
        if r.get("新事项"):
            L.append("    新启事项验证：%s" % r["新事项"])
    if got.get("信息包"):
        L.append("信息包共 %d 个，待项目调配选择" % len(got["信息包"]))
    if got.get("新事项"):
        L.append("新启事项共 %d 个，待验证" % len(got["新事项"]))
    L.append("文件：%s" % got.get("文件"))
    return "\n".join(L)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default="", help="要跑需求流程的项目名；配合 --all 可跑全部")
    ap.add_argument("--all", action="store_true", help="对所有项目逐个跑一遍")
    ap.add_argument("--dry", action="store_true", help="只算层级，不发信息包、不起事项")
    ap.add_argument("--verify-calls", action="store_true",
                    help="借用内部项目时先做一次无参数通道验证")
    ap.add_argument("--call-project", default="", help="直接测某项目的操作调用")
    ap.add_argument("--call-op", default="", help="操作 id 或方向词，如 A1 / 向上移动")
    ap.add_argument("--frames", type=int, default=0, help="带参数调用时的帧数")
    ap.add_argument("--probe", action="store_true", help="只做无参数验证")
    ap.add_argument("--advance", metavar="PID", default="",
                    help="公共推进：核心→直接分需求→逐条真实执行")
    ap.add_argument("--status", metavar="PID", default="", help="查看核心/直接需求状态")
    a = ap.parse_args()
    if a.advance:
        print(json.dumps(advance(a.advance, execute=not a.dry),
                         ensure_ascii=False, indent=2))
        return
    if a.status:
        fin = _load(DATA / a.status / "finish.json")
        rows = [r for arr in _sub_arrays(fin).values() for r in arr
                if isinstance(r, dict) and str(r.get("阶段") or "") == "直接"]
        print(json.dumps({
            "核心": _core_row(fin),
            "直接": [{"id": r.get("id"), "名称": r.get("名称"),
                      "状态": r.get("状态")} for r in rows],
            "完成": demands_complete(a.status),
            "待执行": pending_demands(a.status)},
            ensure_ascii=False, indent=2))
        return
    if a.call_project:
        op = {"id": a.call_op, "名称": a.call_op}
        if a.probe:
            got = verify_call(a.call_project, op)
        else:
            got = invoke_call(a.call_project, op, frames=a.frames)
        print(json.dumps(got, ensure_ascii=False, indent=2))
        return
    if a.all:
        pids = sorted(d.name for d in DATA.iterdir()
                      if d.is_dir() and not d.name.startswith("_")
                      and (d / "project.json").exists())
    elif a.project:
        pids = [a.project]
    else:
        ap.error("需要 --project / --all / --call-project")
        return
    for pid in pids:
        if not (DATA / pid).is_dir():
            print("找不到项目：%s" % pid)
            continue
        print(_line(plan(pid, act=not a.dry, save=not a.dry,
                         verify_calls=a.verify_calls)))


if __name__ == "__main__":
    main()

def _has_entry(pid: str) -> bool:
    a = _load(DATA / pid / "action.json")
    return bool(str(a.get("验证入口") or "").strip())


def _record_item(need: str, pid: str, source: str, state: str,
                 note: str) -> Path:
    """项目调配层的新事项记录（与项目内验证事项分开）。"""
    base = DATA / "项目调配" / "事项"
    base.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[\\/:*?\"<>|\s]", "", str(need))[:24] or "新事项"
    f = base / ("%s_%s.json" % (time.strftime("%Y%m%d_%H%M%S"), slug))
    _write(f, {"id": "IT-%s" % time.strftime("%m%d%H%M%S"),
               "名称": need, "项目": pid, "来源": source,
               "状态": state, "时间": time.strftime("%Y-%m-%d %H:%M:%S"),
               "说明": note})
    return f


def provision(need: str, source: str = "对话", inp: dict = None) -> dict:
    """新需求公共入口：先登记项目调配，再匹配已有项目，没有则建项目。"""
    need = str(need or "").strip()
    if not need:
        return {"项目": "", "新建": False, "信息包": "", "依据": "需求为空"}
    pkg = send_package("新需求", {"名称": need, "规划动作": "按需求匹配项目或新建"},
                       upstream=source)
    try:
        from simple import project_factory as _pf
    except ImportError:
        import project_factory as _pf
    title = _pf.game_title(need)
    pid = pick_project(need)
    if title and pid and title not in _cap_text(pid):
        pid = ""
    if pid and any(k in need for k in ("文字转图片", "文生图", "生成图片", "图片生成", "画图")):
        cap = _cap_text(pid)
        if not any(x in cap for x in ("图片", "图像", "出图", "文生图", "生成图")):
            pid = ""
    if pid:
        o = _load(pkg)
        o["落地"] = {"项目": pid}
        o["状态"] = "已分配"
        o["接收状态"] = "已接收"
        o["接收时间"] = time.strftime("%Y-%m-%d %H:%M:%S")
        o["说明"] = "需求已由承接项目的需求包执行，交接包不再重复执行"
        _write(pkg, o)
        return {"项目": pid, "新建": False, "信息包": str(pkg), "事项": "",
                "依据": "项目调配匹配到现有项目能力，已交给该项目执行"}
    try:
        from simple import project_factory
    except ImportError:
        import project_factory
    before = {x.name for x in DATA.iterdir() if (x / "project.json").exists()}
    pid = project_factory.ensure_demand(need, source=source, inp=inp)
    if pid:
        is_new = pid not in before
        o = _load(pkg)
        o["落地"] = {"项目": pid}
        o["状态"] = "已分配"
        o["接收状态"] = "已接收"
        o["接收时间"] = time.strftime("%Y-%m-%d %H:%M:%S")
        rec = None
        if is_new:
            rec = _record_item(need, pid, "项目调配", "已建项目",
                               "需求没有现成项目，已新建承接项目")
        item = ""
        if is_new and not _has_entry(pid):
            try:
                it = make_item(pid, {"id": "REQ-%s" % time.strftime("%m%d%H%M%S"),
                                     "名称": need, "状态": "待验证",
                                     "说明": "项目调配没有现成项目，生成事项并新建承接项目"},
                               source="项目调配")
                item = str(it.relative_to(DATA))
            except Exception:                                  # noqa: BLE001
                item = ""
        o["新建项目"] = bool(is_new)
        if rec:
            o["事项记录"] = str(rec.relative_to(DATA))
        if item:
            o["事项"] = item
        o["说明"] = "需求已由%s的需求包执行，交接包不再重复执行" % (
            "新建项目" if is_new else "已有项目")
        _write(pkg, o)
        return {"项目": pid, "新建": is_new, "信息包": str(pkg),
                "事项": item or (str(rec.relative_to(DATA)) if rec else ""),
                "依据": ("项目调配没有现成项目，已生成新事项并新建项目" if is_new
                         else "项目调配匹配到现有项目能力（项目工厂复用）")}
    return {"项目": "", "新建": False, "信息包": str(pkg),
            "依据": "没有可承接项目且未建成"}
