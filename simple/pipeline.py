# -*- coding: utf-8 -*-
"""新对话编排：信息获取 → 项目调配 → 内部项目执行。

* 信息获取：解析意图、目标项目、成本/现实验证信号；
* 项目调配：决定调用哪些内部项目（成本监控 / 现实验证），没有归属则新建项目；
* 内部项目：按条件执行，并记录已作用过的需求，避免重复评估。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
STORE = DATA / "_orchestrator" / "dispatch.jsonl"

COST_KEYS = ("广告", "推广", "投放", "营销", "宣传", "补贴", "赔付", "优惠",
             "抽佣", "定价", "收费", "预算", "成本", "服务器", "带宽", "存储",
             "投诉", "退款", "赔偿", "纠纷")
UI_KEYS = ("颜色", "样式", "文案", "排版", "字体", "图标", "按钮位置", "间距")
REAL_KEYS = ("验证", "现实", "落地", "试点", "上线", "区域", "门店", "投诉",
             "体验", "履约", "推广")

COST_RULES = [
    (("广告", "推广", "投放", "营销", "宣传"), "广告投放", "中",
     "按 CPC/CPM 估算，月预算 1-5 万；先小流量 A/B 再放量"),
    (("补贴", "赔付", "券", "优惠"), "补贴与赔付", "中",
     "按 GMV 1% 计提，设单笔上限"),
    (("投诉", "纠纷", "退款", "赔偿"), "纠纷赔付", "中",
     "按 GMV 1% 计提赔付基金，单笔设上限，向责任方追偿"),
    (("服务器", "带宽", "存储", "云"), "基础设施", "低-中", "按量计费，随请求量线性增长"),
    (("抽佣", "定价", "收费"), "定价与收费", "低", "规则配置，无直接支出，需评估用户接受度"),
]


def _projects() -> list:
    return sorted(p.name for p in DATA.iterdir()
                  if p.is_dir() and not p.name.startswith("_")
                  and ((p / "project.json").exists()
                       or (p / "chat_template.json").exists()))


GENERIC = ("平台", "项目", "系统", "验证", "做", "运行", "执行", "开始", "功能")


def _words(pid: str) -> list:
    p = DATA / pid / "chat_template.json"
    try:
        t = json.loads(p.read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        return [pid]
    w = t.get("项目词") or []
    return [pid] + [str(x) for x in w if str(x) not in GENERIC]


def fetch(msg: str) -> dict:
    known = _projects()
    target = ""
    for pid in known:
        if any(w and w in msg for w in _words(pid)):
            target = pid
            break
    has_cost = any(k in msg for k in COST_KEYS)
    ui_only = any(k in msg for k in UI_KEYS) and not any(
        k in msg for k in ("广告", "推广", "投放", "预算", "成本"))
    if ui_only:
        has_cost = False
    return {"原文": msg, "目标项目": target,
            "成本": has_cost,
            "现实验证": any(k in msg for k in REAL_KEYS),
            "界面微调": ui_only}


RUN_WORDS = ("运行", "启动", "执行", "打一局", "跑一局", "来一局", "观察", "停止", "结束")
DEFAULT_PID = "默认项目"
CREATE_RE = re.compile(r"(?:做|建|开发|新增|创建|搭)[一个]*([\u4e00-\u9fa5A-Za-z0-9]{2,12})")


def create_intent(msg: str) -> bool:
    """是否明确要求新建一个项目（做/建/开发/新增/创建/搭）。"""
    return bool(CREATE_RE.search(str(msg or "")))


PLAY_WORDS = ("玩", "做", "建", "开发", "创建", "新增", "来一局", "打一局",
              "运行", "启动", "执行")


def game_intent(msg: str) -> bool:
    """对话里要玩/要做游戏：贪吃蛇、常见游戏名、泛化「玩 XX」。"""
    m = str(msg or "")
    if "贪吃蛇" in m:
        return True
    try:
        from simple import project_factory
    except ImportError:
        import project_factory
    title = project_factory.game_title(m)
    if title:
        return True
    return any(k in m for k in ("小游戏", "游戏")) and any(w in m for w in PLAY_WORDS)


DEMAND_KEYS = ("文字转图片", "文生图", "生成图片", "图片生成", "画图",
               "C盘清理", "清理C盘", "磁盘清理", "空间清理")


def demand_intent(msg: str) -> bool:
    """对话里明确提出了一个能力需求（即使没有“做/建”）。"""
    m = str(msg or "")
    return any(k in m for k in DEMAND_KEYS)


def _test_line(tgt: str) -> str:
    """有执行入口才说“逐条真实执行”，否则如实说明缺入口。"""
    try:
        a = json.loads((DATA / tgt / "action.json").read_text(encoding="utf-8"))
        if str(a.get("验证入口") or "").strip():
            return "每个需求包已生成正向/负向/边界用例，心跳逐条真实执行"
    except Exception:                                      # noqa: BLE001
        pass
    return "已生成文字测试用例；当前缺执行入口，补入口后心跳自动执行"


def ensure_default() -> str:
    """默认项目：新建对话里跟任何项目都无关的内容统一落到这里，正常聊天。"""
    d = DATA / DEFAULT_PID
    if not (d / "project.json").exists():
        d.mkdir(parents=True, exist_ok=True)
        (d / "project.json").write_text(json.dumps({
            "pid": DEFAULT_PID, "项目描述": "新建对话中与已有项目无关的输入统一归到这里",
            "能力": ["普通对话"], "主需求": {}, "需求模板": [], "负需求": []},
            ensure_ascii=False, indent=2), encoding="utf-8")
        (d / "chat_template.json").write_text(json.dumps({
            "项目词": [DEFAULT_PID], "运行词": [], "模块": {}, "默认": {}},
            ensure_ascii=False, indent=2), encoding="utf-8")
    return DEFAULT_PID


def default_route(msg: str) -> str:
    """不属于任何已有项目、也不是建项目请求 → 返回默认项目 pid（用于在里面开新对话）。"""
    if resolve(msg) or create_intent(msg) or game_intent(msg) or demand_intent(msg):
        return ""
    return ensure_default()


def exact_project(msg: str) -> str:
    """消息里直接点名了某个项目（完整项目名）→ 优先归它。"""
    m = str(msg or "")
    return next((pid for pid in _projects() if pid in m), "")


def resolve(msg: str) -> str:
    """解析归属：点名项目 > 建项目请求（留空交给新建） > 项目词匹配 > 无归属。"""
    hit = exact_project(msg)
    if hit:
        return hit
    if create_intent(msg):
        return ""
    return fetch(msg)["目标项目"]


def _has_run(pid: str) -> bool:
    """能不能真正执行：配了 live.json 命令，或自己的对话模板里声明了运行词。"""
    try:
        cfg = json.loads((DATA / pid / "real_exec" / "live.json").read_text(encoding="utf-8"))
        if cfg.get("整局命令") or cfg.get("观察命令"):
            return True
    except Exception:                                            # noqa: BLE001
        pass
    try:
        tpl = json.loads((DATA / pid / "chat_template.json").read_text(encoding="utf-8"))
        return bool(tpl.get("运行词"))
    except Exception:                                            # noqa: BLE001
        return False


def run_directive(msg: str) -> str:
    """「运行/观察/停止 <已有项目>」→ 返回能真正执行的项目 pid。"""
    m = str(msg or "").strip()
    if not any(w in m for w in RUN_WORDS):
        return ""
    hit = exact_project(m)
    if hit and _has_run(hit):
        return hit
    # 同名泛项目（如「贪吃蛇」）没有运行能力时，退到能跑的候选（如「贪吃蛇4」）
    for pid in _projects():
        if pid in m or any(w and w in m for w in _words(pid)):
            if _has_run(pid):
                return pid
    return hit


def _new_project(msg: str) -> str:
    m = re.search(r"(?:做|建|开发|新增|创建)[一个]*([\u4e00-\u9fa5A-Za-z0-9]{2,12})", msg)
    name = (m.group(1) if m else re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", msg)[:8]) or "新项目"
    name = re.sub(r"[\\/:*?\"<>|]", "", name)
    pid, n = name, 2
    while (DATA / pid).exists():
        pid = "%s%d" % (name, n)
        n += 1
    d = DATA / pid
    d.mkdir(parents=True, exist_ok=True)
    (d / "project.json").write_text(json.dumps({
        "pid": pid, "项目描述": msg[:200],
        "能力": ["按对话创建", "需求待补充"],
        "主需求": {"id": "M1", "名称": msg[:24], "说明": msg[:200], "达成标准": "待补充"},
        "需求模板": [], "负需求": []}, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "chat_template.json").write_text(json.dumps({
        "项目词": [pid], "运行词": ["运行", "执行", "开始"],
        "模块": {}, "默认参数": {}}, ensure_ascii=False, indent=2), encoding="utf-8")
    return pid


def _topic(msg: str) -> str:
    for keys, label, _, _ in COST_RULES:
        if any(k in msg for k in keys):
            return label
    return "通用成本"


def _fp(target: str, internal: str, topic: str) -> str:
    return hashlib.sha1(("%s|%s|%s" % (target, internal, topic)).encode("utf-8")).hexdigest()


def _seen(fp: str) -> dict:
    if not STORE.exists():
        return {}
    for line in STORE.read_text(encoding="utf-8", errors="ignore").splitlines():
        try:
            o = json.loads(line)
        except Exception:                                        # noqa: BLE001
            continue
        if o.get("fp") == fp:
            return o
    return {}


def _record(fp: str, target: str, internal: str, topic: str) -> None:
    STORE.parent.mkdir(parents=True, exist_ok=True)
    with STORE.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "fp": fp,
                            "target": target, "internal": internal,
                            "topic": topic}, ensure_ascii=False) + "\n")


def _cost_report(msg: str) -> str:
    rows = []
    for keys, label, level, est in COST_RULES:
        if any(k in msg for k in keys):
            rows.append("  %s：成本等级 %s；%s" % (label, level, est))
    if not rows:
        rows.append("  通用评估：成本等级 中；需给出月度预算上限与回收周期")
    return "【成本监控】\n" + "\n".join(rows)


def _reality_report(target: str) -> str:
    p = DATA / target / "lifecycle.json"
    stages = []
    try:
        flows = json.loads(p.read_text(encoding="utf-8")).get("流程") or []
        for f in flows:
            stages += [s.get("名称") for s in (f.get("阶段") or [])]
    except Exception:                                            # noqa: BLE001
        pass
    sample = [stages[0], stages[len(stages) // 2], stages[-1]] if len(stages) >= 3 else ["正常", "边界", "异常"]
    L = ["【现实验证】隔离事项（不影响正式实例）"]
    for i, nm in enumerate(sample, 1):
        L.append("  事项%d %s：回放 2 个 episode，正常/异常各一，通过后转模板" % (i, nm))
    return "\n".join(L)


def run(msg: str) -> dict:
    info = fetch(msg)
    target = resolve(msg)
    created = ""
    if not target:
        if create_intent(msg) or demand_intent(msg) or game_intent(msg):
            try:
                from simple import req_flow
            except ImportError:
                import req_flow
            got = req_flow.provision(msg, source="对话")
            target = str(got.get("项目") or "")
            created = target if got.get("新建") else ""
            if target:
                try:
                    from simple import req_heartbeat as hb
                except ImportError:
                    import req_heartbeat as hb
                try:
                    from simple import req_flow as _rf
                except ImportError:
                    import req_flow as _rf
                _llm_on = bool(_rf.apply_selected_model())
                r = hb.tick(target, act=True, execute=True, llm_on=_llm_on)
                made = []
                try:
                    made = req_flow.ensure_direct(target)
                except Exception:                              # noqa: BLE001
                    pass
                core, total = "待执行", 0
                try:
                    fin = json.loads((DATA / target / "finish.json").read_text(encoding="utf-8"))
                    core = str((fin.get("核心需求") or {}).get("状态") or "待执行")
                    total = len(list((DATA / target / "requirements").glob("*/data.json")))
                except Exception:                              # noqa: BLE001
                    pass
                reply = "\n".join([
                    "【需求调配】%s" % got.get("依据", ""),
                    "【承接项目】%s%s" % (target, "（新建）" if created else "（已有）"),
                    "【事项】%s" % (got.get("事项") or "现有项目直接执行，不新建事项"),
                    "【信息包】%s" % got.get("信息包", ""),
                    "【心跳】状态=%s；最近动作=%s；下次检查=%s 秒"
                    % (r.get("状态"), r.get("最近动作"), r.get("间隔秒")),
                    "【核心需求】%s" % core,
                    "【需求包】%d 个；本次新增分需求：%s"
                    % (total, "、".join(made) if made else "无"),
                    "【测试数据】%s" % _test_line(target),
                ])
                d = DATA / target / "tmp"
                d.mkdir(parents=True, exist_ok=True)
                with (d / "llm_chats.jsonl").open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                        "模型": "orchestrator", "来源": "web",
                                        "提问": msg, "回复": reply, "usage": {}},
                                       ensure_ascii=False) + "\n")
                return {"reply": reply, "模型": "orchestrator",
                        "分析": "需求调配→项目承接", "pid": target,
                        "新建项目": created}
            target = _new_project(msg)
            created = target
        else:
            # 与已有项目无关、也不是建项目请求 → 归到默认项目里正常对话
            target = ensure_default()
    internals = []
    if info["成本"]:
        internals.append("成本监控")
    if info["现实验证"]:
        internals.append("现实验证")
    L = ["【链路】信息获取 → 项目调配 → 内部项目执行",
         "【信息获取】目标项目：%s%s；成本信号：%s；现实验证信号：%s"
         % (target,
            "（新建）" if created else
            ("（默认对话）" if target == DEFAULT_PID and not info["目标项目"] else ""),
            "有" if info["成本"] else "无", "有" if info["现实验证"] else "无")]
    if info["界面微调"] and not info["成本"]:
        L.append("  UI 微调无直接成本 → 跳过成本监控")
    L.append("【项目调配】内部项目：%s；作用对象：%s"
             % ("、".join(internals) if internals else "无", target))
    topic = _topic(msg)
    real_topic = "验证-" + next((k for k in REAL_KEYS if k in msg), "通用")
    for name in internals:
        tp = topic if name == "成本监控" else real_topic
        fp = _fp(target, name, tp)
        old = _seen(fp)
        if old and "重新" not in msg and "再评估" not in msg:
            L.append("【跳过】%s 已评估过「%s」（%s），不重复作用"
                     % (name, old.get("topic"), old.get("at")))
            continue
        L.append(_cost_report(msg) if name == "成本监控" else _reality_report(target))
        _record(fp, target, name, tp)
    L.append("【结果】已作用于项目：%s" % target)
    reply = "\n".join(L)
    d = DATA / target / "tmp"
    d.mkdir(parents=True, exist_ok=True)
    with (d / "llm_chats.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                            "模型": "orchestrator", "来源": "web",
                            "提问": msg, "回复": reply, "usage": {}},
                           ensure_ascii=False) + "\n")
    return {"reply": reply, "模型": "orchestrator", "分析": "新建对话编排",
            "pid": target, "新建项目": created}
