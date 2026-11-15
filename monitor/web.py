# -*- coding: utf-8 -*-
"""monitor/web.py —— cell_speak 本地 Web（对话 + 项目/实现）。

布局对齐 DSH Web：
* 左侧：项目列表，每个项目下挂「对话」简称与轮数；
* 右侧：对话正文 + 输入框（可直接发消息，走当前模型通道并写回对话记录）；
* 右上角可切到「实现块」，查看 start / action / finish / data / environment / run_sim。

直连模式（``gpt_api``）不创建 DSH 会话，所以内容来自本地
``data/<pid>/tmp/llm_chats.jsonl``；本页只读写这些文件，不经过 DSH。

用法::

    python monitor/web.py                       # 默认 gpt_api，http://127.0.0.1:8090
    python monitor/web.py --mode dsh            # 输入框改走 DSH 会话
    python monitor/web.py --port 8091
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATA = ROOT / "data"
#: 总信息入口：用户输入先进这里，再转交项目调配，所以固定排在所有项目最前
PIN_FIRST = ("内部项目信息获取", "外部信息获取", "输入信息管理")
BLOCKS = ("start", "action", "finish", "data", "environment", "run_sim")
CHAT_LIMIT = 6000
JSON_LIMIT = 300000
CHAT_SYSTEM = "你是 cell_speak 助手，专注于提供简洁、直接的需求项目的问答。回答要简洁、直接，不要输出与本轮问题无关的内容。"
MODE = "gpt_api"
MODEL_NAME = ""

SETTINGS_FILE = DATA / "llm_settings.json"
#: 只作为网页默认值；不写入任何真实密钥
DEFAULT_MODELS = [
    {"id": "online-qwen-plus", "名称": "qwen-plus", "模式": "online",
     "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "model": "qwen-plus", "api_key": ""},
]


def _slug(mode: str, model: str) -> str:
    raw = "%s-%s" % (mode, model)
    return "".join(c if (c.isascii() and (c.isalnum() or c in "-_.")) else "-"
                   for c in raw).strip("-") or mode


def _llm():
    from cellkit import llm
    return llm


def _read_text(p: Path) -> str:
    try:
        return Path(p).read_text(encoding="utf-8", errors="replace")
    except Exception:                                          # noqa: BLE001
        return ""


def _clip(s, n: int) -> str:
    s = "" if s is None else str(s)
    return s if len(s) <= n else s[:n] + "…"


def _read_json(p: Path):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:                                          # noqa: BLE001
        return None


def _mtime(p: Path) -> float:
    try:
        return Path(p).stat().st_mtime
    except Exception:                                          # noqa: BLE001
        return 0.0


def _read_settings_file() -> dict:
    try:
        got = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return got if isinstance(got, dict) else {}
    except Exception:                                          # noqa: BLE001
        return {}


def _settings() -> dict:
    got = _read_settings_file()
    models = got.get("模型") if isinstance(got.get("模型"), list) else []
    models = [m for m in models if isinstance(m, dict) and m.get("model")]
    if not models:
        models = [dict(m) for m in DEFAULT_MODELS]
    ids = [str(m.get("id")) for m in models]
    cur = str(got.get("当前") or "")
    if cur not in ids:
        cur = ids[0]
    return {"模型": models, "当前": cur}


def _current(cfg: dict) -> dict:
    for m in cfg["模型"]:
        if str(m.get("id")) == cfg["当前"]:
            return m
    return cfg["模型"][0]


def _public_settings(cfg: dict) -> dict:
    rows = []
    for m in cfg["模型"]:
        rows.append({"id": m.get("id"), "名称": m.get("名称") or m.get("model"),
                     "模式": m.get("模式") or "online",
                     "base_url": m.get("base_url") or "",
                     "model": m.get("model") or "",
                     "有密钥": bool(m.get("api_key"))})
    return {"当前": cfg["当前"], "模型": rows}


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.6):
            return True
    except OSError:
        return False


_LOCAL_TRIED = 0.0


def _ensure_local(base_url: str) -> str:
    """切到本地模型时，Ollama 没启动就自动拉起 ollama serve。"""
    global _LOCAL_TRIED
    u = urlparse(base_url or "")
    host, port = (u.hostname or "127.0.0.1"), (u.port or 11434)
    if _port_open(host, port):
        return "已在运行"
    now = time.time()
    if now - _LOCAL_TRIED < 30:
        return "启动中"
    _LOCAL_TRIED = now

    def boot():
        try:
            subprocess.Popen(["ollama", "serve"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:                                      # noqa: BLE001
            pass

    threading.Thread(target=boot, daemon=True).start()
    return "已触发启动"


def _wait_local(base_url: str, timeout: float = 12.0) -> bool:
    u = urlparse(base_url or "")
    host, port = (u.hostname or "127.0.0.1"), (u.port or 11434)
    end = time.time() + timeout
    while time.time() < end:
        if _port_open(host, port):
            return True
        time.sleep(0.5)
    return False


def _apply_settings(cfg: dict) -> dict:
    """把当前模型写进进程环境，后续对话立即生效。"""
    global MODE, MODEL_NAME
    m = _current(cfg)
    os.environ["GPT_API_BASE"] = m.get("base_url") or ""
    os.environ["CELL_GPT_MODEL"] = m.get("model") or ""
    key = m.get("api_key") or ""
    if key:
        os.environ["DASHSCOPE_API_KEY"] = key
    elif (m.get("模式") or "online") == "local":
        os.environ["DASHSCOPE_API_KEY"] = "local"
        _ensure_local(m.get("base_url") or "")
    os.environ["CELL_LLM_MODE"] = "gpt_api"
    _llm().set_mode("gpt_api")
    MODE = "gpt_api"
    MODEL_NAME = m.get("model") or ""
    return cfg


def _write_settings(cfg: dict) -> dict:
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                             encoding="utf-8")
    return _apply_settings(cfg)


def _add_model(body: dict) -> dict:
    cfg = _settings()
    mode = "local" if str(body.get("模式") or "").lower() in ("local", "本地") else "online"
    model = str(body.get("model") or "").strip()
    base = str(body.get("base_url") or "").strip()
    if not model:
        raise ValueError("模型名不能为空")
    if not base:
        raise ValueError("接口地址不能为空")
    for m in cfg["模型"]:
        if m.get("模式") == mode and m.get("model") == model:
            m["名称"] = str(body.get("名称") or m.get("名称") or model).strip() or model
            m["base_url"] = base
            key = str(body.get("api_key") or "").strip()
            if key:
                m["api_key"] = key
            return _write_settings(cfg)
    mid = _slug(mode, model)
    ids = {str(m.get("id")) for m in cfg["模型"]}
    n = 2
    while mid in ids:
        mid = "%s-%d" % (_slug(mode, model), n)
        n += 1
    cfg["模型"].append({"id": mid,
                        "名称": str(body.get("名称") or model).strip() or model,
                        "模式": mode, "base_url": base, "model": model,
                        "api_key": str(body.get("api_key") or "").strip()})
    return _write_settings(cfg)


def _remove_model(body: dict) -> dict:
    cfg = _settings()
    mid = str(body.get("id") or "")
    left = [m for m in cfg["模型"] if str(m.get("id")) != mid]
    if not left:
        raise ValueError("至少保留一个模型")
    cfg["模型"] = left
    if cfg["当前"] == mid:
        cfg["当前"] = str(left[0].get("id"))
    return _write_settings(cfg)


def _select_model(body: dict) -> dict:
    cfg = _settings()
    mid = str(body.get("id") or "")
    if mid not in {str(m.get("id")) for m in cfg["模型"]}:
        raise ValueError("模型不存在")
    cfg["当前"] = mid
    return _write_settings(cfg)


def _test_settings(body: dict) -> dict:
    cfg = _settings()
    m = _current(cfg)
    base = str(body.get("base_url") or "").strip() or (m.get("base_url") or "")
    model = str(body.get("model") or "").strip() or (m.get("model") or "")
    key = str(body.get("api_key") or "").strip() or (m.get("api_key") or "")
    if not base:
        return {"ok": False, "error": "接口地址为空", "模型": model}
    if (m.get("模式") or "") == "local":
        _ensure_local(base)
        if not _wait_local(base, 12.0):
            return {"ok": False, "error": "本地 Ollama 未就绪（已尝试自动启动）",
                    "base_url": base, "模型": model}
    url = base.rstrip("/") + "/models"
    t0 = time.time()
    try:
        req = urllib.request.Request(
            url, headers={"Authorization": "Bearer " + (key or "local")})
        with urllib.request.urlopen(req, timeout=6) as r:
            obj = json.loads(r.read().decode("utf-8", "replace") or "{}")
    except Exception as e:                                       # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e),
                "base_url": base, "模型": model}
    models = [str(x.get("id")) for x in (obj.get("data") or []) if isinstance(x, dict)]
    return {"ok": True, "耗时秒": round(time.time() - t0, 2), "模型": model,
            "在线模型数": len(models), "可用": models[:10], "base_url": base}


def _chats(d: Path, after: int = 0):
    p = d / "tmp" / "llm_chats.jsonl"
    rows = []
    total = 0
    if p.exists():
        for i, line in enumerate(_read_text(p).splitlines()):
            if not line.strip():
                continue
            total += 1
            if i < after:
                continue
            try:
                o = json.loads(line)
            except Exception:                                   # noqa: BLE001
                continue
            rows.append({"at": o.get("at"), "模型": o.get("模型"),
                         "来源": o.get("来源") or "",
                         "系统": _clip(o.get("系统"), 1000),
                         "提问": _clip(o.get("提问"), CHAT_LIMIT),
                         "回复": _clip(o.get("回复"), CHAT_LIMIT),
                         "usage": o.get("usage") or {}})
    return rows, total


def _short(text, n: int = 16) -> str:
    """对话简称：取第一句，再截到 n 个字，避免左栏太长。"""
    s = " ".join(str(text or "").split())
    for sep in ("。", "！", "？"):
        i = s.find(sep)
        if 0 < i <= 40:
            s = s[:i]
            break
    return s if len(s) <= n else s[:n] + "…"


#: 只由编号构成的名称（B1 / K05 / B12），左栏不能直接拿它当显示名
_ID_ONLY = re.compile(r"^[A-Za-z]{1,3}\d{1,3}$")


def _item_name(pj: dict, fallback: str) -> str:
    """事项显示名：优先需求名称；只有编号（B1、B2）时退回说明文字。"""
    name = str(pj.get("name") or "").strip()
    if name and not _ID_ONLY.match(name):
        return name
    req = pj.get("需求") if isinstance(pj.get("需求"), dict) else {}
    pair = ("%s → %s" % (pj.get("源项目"), pj.get("目标项目"))
            if pj.get("源项目") and pj.get("目标项目") else "")
    for v in (pj.get("项目名"), req.get("名称"), pj.get("需求名称"), pair,
              pj.get("utterance")):
        s = " ".join(str(v or "").split())
        if s and not _ID_ONLY.match(s):
            return s
    return name or fallback


def _conv_label(rows) -> str:
    """优先用网页里发起的对话开头；老日志里挑一条短的问句当简称。"""
    if not rows:
        return "暂无对话"
    web = [r for r in rows if r.get("来源") == "web"]
    pick = web[0] if web else None
    if pick is None:
        for r in reversed(rows):
            if r.get("来源") == "run":       # 运行状态是自动输出，不拿来当对话简称
                continue
            q = str(r.get("提问") or "")
            if 0 < len(q) <= 140 and not q.lstrip().startswith("【") and "JSON" not in q[:60]:
                pick = r
                break
    return _short((pick or {}).get("提问")) or "直连对话"


def _projects():
    out = []
    if not DATA.is_dir():
        return out
    for d in sorted(DATA.iterdir(), key=lambda x: x.name):
        if not d.is_dir() or d.name.startswith(("_", ".")):
            continue
        cand = d / "tmp" / "run_sim.json"
        blocks = [b for b in BLOCKS if (d / ("%s.json" % b)).exists()]
        rows, n_chat = _chats(d)
        flow = _read_json(d / "tmp" / "flow.json") or {}
        chat_m = _mtime(d / "tmp" / "llm_chats.jsonl")
        # 需求执行 / 创建写出的文件也算项目更新，保证刚跑过的项目排到最上面
        req_m = max([_mtime(d / "simple" / f) for f in
                     ("dual_step.json", "dual_loop.json", "instances.json",
                      "spec.json")] + [0])
        latest = max([_mtime(d / ("%s.json" % b)) for b in blocks] +
                     [_mtime(cand), chat_m, req_m] + [0])
        convs = [{"id": d.name,
                  "label": "💬 主项目对话" if d.name != "项目衔接" else "直连对话",
                  "count": n_chat, "kind": "main", "updated": chat_m}]
        items = d / "items"
        if items.is_dir():
            for it in sorted(items.iterdir(), key=lambda x: _mtime(x), reverse=True):
                if not it.is_dir():
                    continue
                pj = _read_json(it / "project.json") or {}
                label = _short(_item_name(pj, it.name), 30)
                rows_i, n_i = _chats(it)
                t = max(_mtime(it / "project.json"), _mtime(it / "finish.json"),
                        _mtime(it / "说明.md"), _mtime(it / "tmp" / "llm_chats.jsonl"))
                convs.append({"id": "%s/items/%s" % (d.name, it.name),
                              "label": label, "count": max(1, n_i),
                              "kind": "item", "updated": t})
                latest = max(latest, t)
        out.append({"pid": d.name,
                    "标题": d.name,
                    "blocks": blocks,
                    "候选执行": cand.exists(),
                    "对话数": n_chat,
                    "对话简称": _conv_label(rows),
                    "最近对话": chat_m,
                    "对话": convs,
                    "结论": flow.get("结论") or "",
                    "更新": latest})
    # 信息入口项目固定在左栏最前（总入口），其余按最近更新排序
    out.sort(key=lambda x: (0 if x["pid"] in PIN_FIRST else 1, -x["更新"]))
    return out


def _item_detail(pid: str):
    """项目衔接下的事项：project.json / finish.json / 说明.md 当成一轮对话。"""
    base, name = pid.split("/items/", 1)
    d = DATA / base / "items" / name
    if not d.is_dir():
        return None
    pj = _read_json(d / "project.json") or {}
    fin = _read_json(d / "finish.json") or {}
    text = _read_text(d / "说明.md")
    rows, total = _chats(d)
    title = _item_name(pj, Path(pid).name)
    subs = (fin.get("分需求") or [])
    req = fin.get("需求") or {}
    if isinstance(req, list):
        req = req[0] if req else {}
    if not isinstance(req, dict):
        req = {}
    subs = [s for s in (subs if isinstance(subs, list) else (req.get("分需求") or []))
            if isinstance(s, dict)]
    if subs:
        lines = ["【需求】%s %s ｜ %s" % (req.get("id") or "", req.get("名称") or "",
                                        req.get("状态") or req.get("总判定") or "")]
        if req.get("判据"):
            lines.append("【判据】" + str(req["判据"]))
        for n, s in enumerate(subs, 1):
            lines.append("%s·%d [%s%s] %s → %s ｜ 依据：%s" % (
                req.get("id") or "?", n, s.get("类别") or "", s.get("执行方式") or "",
                s.get("名称") or "", s.get("状态") or "",
                s.get("实际") or s.get("依据") or "—"))
        rows.append({"at": fin.get("at"), "模型": "本地执行", "来源": "执行",
                     "系统": "", "提问": "执行需求验证：%s %s" % (req.get("id") or "",
                                                          req.get("名称") or ""),
                     "回复": _clip("\n".join(lines), CHAT_LIMIT), "usage": {}})
        total += 1
    res = {"pid": pid, "标题": title,
           "blocks": {"project": _clip(json.dumps(pj, ensure_ascii=False, indent=2), JSON_LIMIT),
                      "finish": _clip(json.dumps(fin, ensure_ascii=False, indent=2), JSON_LIMIT)},
           "md": {"说明": _clip(text, JSON_LIMIT)},
           "chats": rows[-300:], "对话总数": total,
           "事项": {"说明": _clip(text, CHAT_LIMIT), "项目": pj, "需求": fin},
           "flow": {}, "候选执行": None, "正式执行": None, "run_md": "",
           "备份": [], "模式": MODE, "模型": MODEL_NAME, "需求": {}}
    return res


def _req_view(d: Path):
    """读取 simple/dual_loop 的执行与创建记录，给 Web 的「需求执行 / 需求创建」用。"""
    s = d / "simple"
    step = _read_json(s / "dual_step.json") or {}
    state = _read_json(s / "dual_state.json") or {}
    inst = _read_json(s / "instances.json") or {}
    loop = _read_json(s / "dual_loop.json") or {}
    spec = _read_json(s / "spec.json") or {}
    steps = loop.get("逐条") if isinstance(loop.get("逐条"), list) else []
    if (not step or not step.get("核心")) and steps:
        step = steps[-1]
    if not steps and step:
        steps = [step]
    rows = step.get("需求") if isinstance(step.get("需求"), list) else []
    if not rows:
        st = state.get("需求") if isinstance(state.get("需求"), dict) else {}
        rows = [{"id": k, "状态": (v or {}).get("状态"),
                 "尝试": (v or {}).get("尝试"),
                 "完成度": (v or {}).get("完成度"),
                 "依据": (v or {}).get("依据"),
                 "验证": (v or {}).get("验证") or "未验证",
                 "验证方式": (v or {}).get("验证方式") or "",
                 "验证依据": (v or {}).get("验证依据") or ""}
                for k, v in st.items()]
    insts = inst.get("实例") if isinstance(inst.get("实例"), list) else []
    # 公共 verify_reqs 只更新状态文件，这里把最新验证结果覆盖到需求行
    st_map = state.get("需求") if isinstance(state.get("需求"), dict) else {}
    for r in rows:
        s = st_map.get(str(r.get("id"))) or {}
        if s:
            r["验证"] = s.get("验证") or r.get("验证") or "未验证"
            r["验证方式"] = s.get("验证方式") or r.get("验证方式") or ""
            r["验证依据"] = s.get("验证依据") or r.get("验证依据") or ""
    create = dict(step.get("创建通道") or {})
    if not create.get("初始建立"):
        for x in steps:
            c = x.get("创建通道") or {}
            if c.get("初始建立"):
                create["初始建立"] = c["初始建立"]
                break
    # 移除 / 模拟验证可能发生在前面几步，这里汇总整轮记录
    filt = dict(step.get("筛选") or {})
    removed, simulated = [], []
    seen_rm, seen_sim = set(), set()
    for x in steps:
        for y in (x.get("筛选") or {}).get("移除") or []:
            if y.get("id") not in seen_rm:
                seen_rm.add(y.get("id"))
                removed.append(y)
        for y in x.get("模拟验证") or []:
            if y.get("id") not in seen_sim:
                seen_sim.add(y.get("id"))
                simulated.append(y)
    # verify_reqs 单独调用时没有新步骤，这里从需求行补回模拟验证记录
    for r in rows:
        vm = str(r.get("验证方式") or "")
        if vm.startswith("模拟场景") and r.get("id") not in seen_sim:
            typ = vm[vm.find("（") + 1:vm.find("）")] \
                if "（" in vm and "）" in vm else "场景"
            simulated.append({"id": r.get("id"), "名称": r.get("名称"),
                              "类型": typ, "场景": r.get("验证依据") or "",
                              "命中": []})
            seen_sim.add(r.get("id"))
    if removed:
        filt["移除"] = removed
    uv_step = {x.get("id"): x for x in (step.get("筛选") or {}).get("未验证") or []}
    filt["未验证"] = [{"id": r.get("id"), "名称": r.get("名称"),
                      "场景": (uv_step.get(r.get("id")) or {}).get("场景") or ""}
                     for r in rows if r.get("来源") == "生成需求"
                     and r.get("验证") != "已验证"]
    return {
        "有记录": bool(step or state or insts),
        "更新时间": step.get("at") or loop.get("at") or state.get("at") or "",
        "序号": step.get("序号") or state.get("序号") or 0,
        "信息": step.get("信息") or "",
        "核心": step.get("核心") or {},
        "需求": rows,
        "实例": insts[-80:],
        "下一步": step.get("下一步") or {},
        "核心校准": step.get("核心校准") or {},
        "模拟验证": simulated,
        "筛选": filt,
        "执行": step.get("执行通道") or {},
        "创建": create,
        "生成需求": spec.get("生成需求") or [],
        "历史": [{"序号": x.get("序号"), "信息": x.get("信息"),
                  "创建": x.get("创建通道") or {}, "总结": x.get("总结")}
                 for x in steps[-20:]],
    }


def _req_rows(pid: str, subs: bool = False) -> dict:
    """汇总项目每条需求的实时状态（正/负需求、实例、僵尸等），供右侧条形图使用。"""
    if "/items/" in pid:
        base, name = pid.split("/items/", 1)
        pj = _read_json(DATA / base / "items" / name / "project.json") or {}
        own = str((pj.get("需求") or {}).get("id") or "")
        keep = [own] if own else [str(x) for x in (pj.get("相关") or [])]
        order = {k: n for n, k in enumerate(keep) if k}
        full = _req_rows(base, True)
        rows = [r for r in (full.get("需求") or [])
                if r.get("id") in order or r.get("父") in order]
        rows.sort(key=lambda r: (order.get(r.get("父") or r.get("id"), 999),
                                 1 if r.get("子") else 0))
        stat = {"完成": 0, "执行中": 0, "失败": 0, "待验证": 0, "未执行": 0}
        for r in rows:
            if r.get("子"):
                continue
            s = str(r.get("状态"))
            key = ("失败" if ("失败" in s or "违规" in s) else
                   "完成" if ("完成" in s or "成功" in s or s == "守住") else
                   "待验证" if "待验证" in s else
                   "执行中" if ("执行中" in s or "进行中" in s or "拦截" in s or "触发" in s) else
                   "未执行")
            stat[key] += 1
        return {"pid": pid, "更新": full.get("更新", 0.0), "统计": stat,
                "需求": rows, "游戏页": ""}
    d = DATA / pid
    rows: list = []
    seen: set = set()

    def add(r: dict, polarity: str = "") -> None:
        rid = str(r.get("id") or r.get("tid") or "")
        if not rid or rid in seen:
            return
        seen.add(rid)
        lvl = str(r.get("层级") or "")
        pol = polarity or ("负" if (lvl == "负需求" or str(r.get("模板")) == "negative")
                           else "正")
        prog = r.get("进度")
        rows.append({"id": rid, "名称": r.get("名称") or rid,
                     "状态": r.get("状态") or "未执行",
                     "进度": prog if isinstance(prog, (int, float)) else None,
                     "层级": lvl, "极性": pol,
                     "依据": r.get("依据") or ""})

    led = _read_json(d / "ledger" / "live_ledger.json") or {}
    for r in led.get("requirements") or []:
        add(r)
    snake = _read_json(d / "ledger" / "snake_ledger.json") or {}
    for r in snake.get("requirements") or []:
        add(r)
    run_obj = _read_json(d / "run.json") or {}
    for r in run_obj.get("instances") or []:
        add(r)
    for r in run_obj.get("负需求") or []:
        add(r, "负")
    if not snake.get("requirements"):
        inst = _read_json(d / "simple" / "instances.json") or {}
        for r in inst.get("实例") or inst.get("requirements") or []:
            add(r)
    rt = _read_json(d / "runtime.json") or {}
    for r in rt.get("需求") or []:
        st = {"未完成": "失败", "不可验证": "不可验证"}.get(str(r.get("状态") or ""),
                                                       str(r.get("状态") or "未执行"))
        mode = str(r.get("模式") or r.get("来源") or "")
        add({"id": r.get("id"), "名称": r.get("名称"), "状态": st, "进度": 1.0,
             "层级": "负需求" if "负" in mode else (
                 "分需求" if r.get("核心") else "核心"),
             "依据": r.get("依据") or ""})
        for n, s in enumerate(r.get("分需求") or [], 1) if subs else []:
            rows.append({"id": "%s·%d" % (r.get("id"), n),
                         "名称": "[%s%s] %s" % (s.get("执行方式") or "真实",
                                               s.get("类别") or "", s.get("名称") or ""),
                         "状态": s.get("状态") or "待验证", "进度": 1.0,
                         "层级": "分需求", "子": True, "父": r.get("id"),
                         "依据": "｜".join(str(x) for x in (
                             s.get("环境"), s.get("期望"), s.get("实际")) if x)})

    # 执行中的需求排到最前面（其余保持原有顺序）
    rows.sort(key=lambda r: 0 if any(k in str(r["状态"])
                                     for k in ("执行中", "进行中", "触发")) else 1)

    stat = {"完成": 0, "执行中": 0, "失败": 0, "待验证": 0, "未执行": 0}
    for r in rows:
        if r.get("子"):
            continue
        s = str(r["状态"])
        if "失败" in s or "违规" in s:
            stat["失败"] += 1
        elif "完成" in s or "成功" in s or s == "守住":
            stat["完成"] += 1
        elif "待验证" in s:
            stat["待验证"] += 1
        elif "执行中" in s or "进行中" in s or "拦截" in s or "触发" in s:
            stat["执行中"] += 1
        else:
            stat["未执行"] += 1
    files = [d / "ledger" / "live_ledger.json", d / "ledger" / "snake_ledger.json",
             d / "run.json", d / "simple" / "instances.json", d / "runtime.json"]
    updated = max((_mtime(p) for p in files), default=0.0)
    page = {"贪吃蛇": "http://127.0.0.1:8795/",
            "贪吃蛇4": "http://127.0.0.1:8795/"}.get(pid, "")
    return {"pid": pid, "更新": updated, "统计": stat, "需求": rows, "游戏页": page}


def _item_answer(pid: str, msg: str) -> dict:
    """事项对话兜底：模型不可用时直接用已记录的真实执行数据回答。"""
    d = DATA / pid
    pj = _read_json(d / "project.json") or {}
    req = pj.get("需求") or {}
    fin = _read_json(d / "finish.json") or {}
    lines = ["【%s %s】状态：%s" % (req.get("id") or "", req.get("名称") or "",
                                   req.get("状态") or "未执行"),
             "判据：%s" % (req.get("判据") or "—"),
             "依据：%s" % (req.get("依据") or "—")]
    ad = fin.get("执行数据") or {}
    if ad.get("正样本") or ad.get("负样本"):
        lines += ["正样本：%s" % (ad.get("正样本") or "—"),
                  "负样本：%s" % (ad.get("负样本") or "—")]
    subs = fin.get("分需求") or []
    if subs:
        lines.append("分需求：" + "；".join(
            "%s[%s] %s（%s）" % (x.get("类别"), x.get("执行方式") or "真实", x.get("名称"), x.get("状态"))
            for x in subs))
    rel = fin.get("相关需求") or []
    if rel:
        lines.append("相关需求：" + "；".join(
            "%s %s（%s）" % (x.get("id"), x.get("名称"), x.get("状态")) for x in rel))
    lines.append("（回答基于本条需求已记录的真实执行数据）")
    reply = "\n".join(lines)
    _append_chat(pid, msg, reply, model="live_twb", source="web")
    return {"reply": reply, "模型": "live_twb", "分析": "事项数据回答"}


def _detail(pid: str):
    if "/items/" in pid:
        return _item_detail(pid)
    d = DATA / pid
    if not d.is_dir():
        return None
    res = {"pid": pid, "标题": pid, "blocks": {}, "md": {}, "chats": [], "对话总数": 0,
           "flow": _read_json(d / "tmp" / "flow.json") or {},
           "候选执行": _read_json(d / "tmp" / "run_sim.json"),
           "正式执行": _read_json(d / "run_sim.json"),
           "run_md": _read_text(d / "tmp" / "run_sim.md"),
           "备份": [], "模式": MODE, "模型": MODEL_NAME}
    for b in BLOCKS:
        p = d / ("%s.json" % b)
        if p.exists():
            obj = _read_json(p)
            res["blocks"][b] = _clip(json.dumps(obj, ensure_ascii=False, indent=2),
                                     JSON_LIMIT) if obj is not None else ""
            md = d / ("%s.md" % b)
            if md.exists():
                res["md"][b] = _clip(_read_text(md), JSON_LIMIT)
    rows, total = _chats(d)
    res["chats"] = rows[-300:]
    res["对话总数"] = total
    back = d / "data_back"
    if back.is_dir():
        files = sorted(back.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        res["备份"] = [f.name for f in files[:20]]
    res["需求"] = _req_view(d)
    return res


def _append_item_log(pid: str, system: str, msg: str, reply: str,
                     usage: dict, model: str) -> None:
    """事项对话单独记在事项目录，和项目主对话分开。"""
    d = DATA / pid
    p = d / "tmp" / "llm_chats.jsonl"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                "模式": MODE, "模型": model, "来源": "web",
                                "系统": system, "提问": msg, "回复": reply,
                                "usage": usage}, ensure_ascii=False) + "\n")
    except Exception:                                           # noqa: BLE001
        pass


def _append_chat(pid: str, user: str, reply: str, model: str = "run",
                 source: str = "run") -> None:
    """把运行请求 / 需求状态写进项目对话，网页轮询后直接显示。"""
    p = DATA / pid / "tmp" / "llm_chats.jsonl"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                "模式": "run", "模型": model, "来源": source,
                                "系统": "", "提问": user, "回复": reply,
                                "usage": {}}, ensure_ascii=False) + "\n")
    except Exception:                                           # noqa: BLE001
        pass


# ---------------------------------------------------------------- 项目运行（对话触发）
RUNS: dict = {}
RUN_LOCK = threading.Lock()


def _live_cfg(pid: str) -> dict:
    """读 data/<pid>/real_exec/live.json：整局命令、代码目录、结果文件。"""
    p = DATA / pid / "real_exec" / "live.json"
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:                                           # noqa: BLE001
        return {}


def _run_intent(pid: str, msg: str) -> str:
    """对话里「运行/启动 <项目>」「观察 <项目>」「停止 <项目>」→ start / observe / stop。"""
    if not _live_cfg(pid) and pid not in ("贪吃蛇", "贪吃蛇4"):
        return ""
    m = msg.strip()
    if not (pid in m or "游戏" in m or len(m) <= 8):
        return ""
    if any(w in m for w in ("停止", "结束")):
        return "stop"
    if any(w in m for w in ("观察", "只看", "只读")):
        return "observe"
    if any(w in m for w in ("运行", "启动", "跑一局")):
        return "start"
    return ""


def _follow_run(pid: str, cfg: dict, proc, log_path: str) -> None:
    """跟随 live_status.json 持续刷新需求账本（供右侧条形图），对话只报开始/结束。"""
    from simple import req_ledger
    status = str(cfg.get("结果文件") or "")
    ledger_path = DATA / pid / "ledger" / "live_ledger.json"
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    box = {}

    def _ledger():
        try:
            box["out"] = req_ledger.live(status, interval=1.0, pid=pid,
                                         save=str(ledger_path), max_idle=180)
        except Exception as e:                                  # noqa: BLE001
            box["err"] = "%s: %s" % (type(e).__name__, e)

    threading.Thread(target=_ledger, daemon=True).start()
    while proc.poll() is None:
        time.sleep(2.0)
    rc = proc.returncode
    msg = ["运行结束：%s。需求执行情况见右侧条形图。"
           % ("正常退出" if rc == 0 else "退出码 %s" % rc)]
    if box.get("err"):
        msg.append("需求跟随异常：%s" % box["err"])
    elif rc not in (0, None):
        try:
            lines = Path(log_path).read_text(encoding="utf-8",
                                             errors="replace").splitlines()
            msg.append("日志尾部：\n" + "\n".join(lines[-12:]))
        except Exception:                                       # noqa: BLE001
            pass
    _append_chat(pid, "运行结束 " + time.strftime("%H:%M:%S"), "\n".join(msg))
    RUNS.pop(pid, None)


SNAKE_URL = "http://127.0.0.1:8795"
SNAKE_DIR = Path(r"E:\code\cells\snake")


def _snake_alive() -> bool:
    try:
        with urllib.request.urlopen(SNAKE_URL + "/api/state", timeout=0.8) as r:
            r.read(1)
        return True
    except Exception:                                           # noqa: BLE001
        return False


def _ensure_snake() -> bool:
    """真机服务没起就拉起来（贪吃蛇执行依赖 8795）。"""
    if _snake_alive():
        return True
    if not (SNAKE_DIR / "server.py").is_file():
        return False
    kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} \
        if os.name == "nt" else {}
    try:
        subprocess.Popen([sys.executable, "server.py", "--port", "8795"],
                         cwd=str(SNAKE_DIR), stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **kw)
    except Exception:                                           # noqa: BLE001
        return False
    for _ in range(40):
        time.sleep(0.5)
        if _snake_alive():
            return True
    return False


def _open_game_page(url: str) -> None:
    """把贪吃蛇自己的 Web 页面拉到浏览器，边跑边看。"""
    try:
        import webbrowser
        webbrowser.open(url)
    except Exception:                                           # noqa: BLE001
        pass


def _spawn_logged(args: list, pid: str, name: str) -> subprocess.Popen:
    """子进程输出落到 data/<pid>/tmp/<name>.log，跑挂了能查原因。"""
    log = DATA / pid / "tmp" / (name + ".log")
    log.parent.mkdir(parents=True, exist_ok=True)
    fh = open(log, "a", encoding="utf-8", errors="replace")
    try:
        kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} \
            if os.name == "nt" else {}
        return subprocess.Popen(args, cwd=str(ROOT), stdout=fh,
                                stderr=subprocess.STDOUT, **kw)
    finally:
        fh.close()


def _start_snake(pid: str, target: int = 99, given: bool = False) -> dict:
    """起真机 + 跑一局；snake_live 每 3 帧写账本，右侧条形图直接读它。"""
    old = RUNS.get(pid)
    if old and old["proc"].poll() is None:
        return {"reply": "贪吃蛇已经在跑（进程 %s），目标 %d 分，游戏页 %s，"
                         "右侧条形图会继续更新。"
                         % (old["proc"].pid, target, SNAKE_URL + "/"),
                "模型": "run", "运行": True}
    if not _ensure_snake():
        return {"reply": "贪吃蛇真机服务未就绪（8795 无法连接，自动启动也失败）。",
                "模型": "run"}
    ledger = DATA / pid / "ledger" / "snake_ledger.json"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    try:
        ledger.unlink()
    except FileNotFoundError:
        pass
    # 对话里改了目标 → 先落一条「未执行」需求，跑起来后由真机结果判完成/失败
    pending_id = "T%d" % target if given else ""
    args = [sys.executable, str(ROOT / "simple" / "snake_live.py"),
            "--target", str(target), "--out", str(ledger)]
    if pending_id:
        name = "吃到 %d 颗食物（对话修改目标）" % target
        seed = {"meta": {"pid": pid, "目标": target, "来源": "对话输入",
                         "更新": time.strftime("%Y-%m-%d %H:%M:%S")},
                "requirements": [{"id": pending_id, "名称": name, "状态": "未执行",
                                  "层级": "分需求", "核心": "C1",
                                  "参数": {"目标": target},
                                  "依据": "对话修改目标为 %d，已生成未执行需求" % target}],
                "summary": {"结果": "未执行", "最终得分": 0}}
        ledger.write_text(json.dumps(seed, ensure_ascii=False, indent=2),
                          encoding="utf-8")
        args += ["--pending-id", pending_id, "--pending-name", name]
    proc = _spawn_logged(args, pid, "snake_live")
    RUNS[pid] = {"proc": proc, "at": time.time()}
    threading.Thread(target=_open_game_page,
                     args=(SNAKE_URL + "/",), daemon=True).start()
    extra = ("已按对话改动生成未执行需求 %s「吃到 %d 颗」，正在执行。"
             % (pending_id, target)) if pending_id else ""
    return {"reply": "已启动贪吃蛇执行（目标 %d 分），真机 8795 已就绪，"
                     "已打开游戏页 %s/（可直接看蛇怎么跑），右侧条形图会实时更新。%s"
                     % (target, SNAKE_URL, extra),
            "模型": "run", "运行": True}


def _start_snake_raw(pid: str, target: int = 10, mark_id: str = "") -> dict:
    """原始动作（只上下左右）→ 旧需求失败 → 生成修正需求 → 再验证 → 合并。"""
    old = RUNS.get(pid)
    if old and old["proc"].poll() is None:
        return {"reply": "贪吃蛇已经在跑（进程 %s），先等它结束再做原始动作测试。"
                         % old["proc"].pid, "模型": "run"}
    if not _ensure_snake():
        return {"reply": "贪吃蛇真机服务未就绪（8795 无法连接，自动启动也失败）。",
                "模型": "run"}
    ledger = DATA / pid / "ledger" / "snake_ledger.json"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    # 核心目标沿用原账本（比如 99 颗），本次只验证分需求（默认 10 颗），不直接改核心目标
    core = 99
    base_score, base_frames, base_dead = 0, 0, ""
    try:
        old = json.loads(ledger.read_text(encoding="utf-8"))
        core = int((old.get("meta") or {}).get("目标") or 99)
        best = (old.get("meta") or {}).get("最好成绩") or {}
        base_score = int(best.get("得分") or 0)
        base_frames = int(best.get("帧数") or 0)
        base_dead = str(best.get("结束原因") or "")
    except Exception:                                          # noqa: BLE001
        pass
    try:
        if not mark_id:
            ledger.unlink()          # 全新测试才清空；需求验证要保留主账本
    except FileNotFoundError:
        pass
    args = [sys.executable, str(ROOT / "simple" / "snake_raw.py"),
            "--target", str(target), "--core-target", str(core),
            "--out", str(ledger), "--pid", pid]
    if mark_id:
        args += ["--mark-id", mark_id,
                 "--baseline-score", str(base_score),
                 "--baseline-frames", str(base_frames),
                 "--baseline-dead", base_dead]
    proc = _spawn_logged(args, pid, "snake_raw")
    RUNS[pid] = {"proc": proc, "at": time.time()}
    threading.Thread(target=_open_game_page,
                     args=(SNAKE_URL + "/",), daemon=True).start()
    if mark_id:
        return {"reply": "已新建事项并开始验证需求 %s（本次分需求目标 %d 颗，核心保持 %d 颗）：\n"
                         "1. 读取该需求的失败依据；\n"
                         "2. 生成修正需求 R1~R5 与负需求 G5，逐个新建事项验证；\n"
                         "3. 整局合并验证通过后，把 %s 回写为完成并删除事项。\n"
                         "日志：data/%s/tmp/snake_raw.log"
                         % (mark_id, target, core, mark_id, pid),
                "模型": "run", "运行": True}
    return {"reply": "已启动「原始动作 + 需求修正」测试（核心目标 %d 颗，本次只验证分需求 %d 颗）：\n"
                     "1. 只用上下左右直走，原需求 R0 会先失败；\n"
                     "2. 读取蛇头/食物/方向/死因，分析失败原因；\n"
                     "3. 生成修正需求：食物在下→向下、在上→向上、在右→向右、在左→向左；\n"
                     "4. 分需求逐个新建事项验证，通过后新建 E%d（吃到 %d 颗）事项整局验证，\n"
                     "   通过再合并进主账本；核心需求仍是 %d 颗，不会被改成 %d 颗。\n"
                     "右侧条形图会依次显示 R0 失败 → R1~R5 执行中 → E%d 完成，"
                     "游戏页 %s/ 可看真实过程。"
                     % (core, target, target, target, core, target, target, SNAKE_URL),
            "模型": "run", "运行": True}


def _start_run(pid: str, observe: bool = False, level: str = "") -> dict:
    if pid in ("贪吃蛇", "贪吃蛇4"):
        return _start_snake(pid)
    cfg = _live_cfg(pid)
    key = "观察命令" if observe and cfg.get("观察命令") else "整局命令"
    cmd = [str(x) for x in (cfg.get(key) or [])]
    if not cmd:
        return {"reply": "项目没有配置运行命令（real_exec/live.json 缺「%s」）。" % key,
                "模型": "run"}
    if level and "--level" in cmd:
        cmd[cmd.index("--level") + 1] = str(level)
    with RUN_LOCK:
        old = RUNS.get(pid)
        if old and old["proc"].poll() is None:
            return {"reply": "「%s」已在运行（进程 %s），需求完成情况会继续输出。"
                             % (pid, old["proc"].pid), "模型": "run", "运行": True}
        log_dir = DATA / pid / "real_exec" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / ("chat_run_%s.log" % time.strftime("%Y%m%d_%H%M%S"))
        fh = open(log_path, "wb")
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            proc = subprocess.Popen(cmd, cwd=str(cfg.get("代码目录") or ROOT),
                                    stdout=fh, stderr=subprocess.STDOUT, **kw)
        except Exception as e:                                  # noqa: BLE001
            fh.close()
            return {"reply": "启动失败：%s: %s" % (type(e).__name__, e), "模型": "run"}
        fh.close()
        # 新一轮从头开始：清掉上一轮账本，右侧条形图等新状态写入后再亮
        ledger_path = DATA / pid / "ledger" / "live_ledger.json"
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            ledger_path.unlink()
        except FileNotFoundError:
            pass
        # 进关要 40~60 秒：先落一份“未执行”账本，让需求条立刻显示出来
        if pid == "植物大战僵尸":
            try:
                from simple import req_ledger
                req_ledger.Ledger(pid=pid).save(ledger_path)
            except Exception:                                  # noqa: BLE001
                pass
        RUNS[pid] = {"proc": proc, "log": str(log_path), "at": time.time()}
    threading.Thread(target=_follow_run, args=(pid, cfg, proc, str(log_path)),
                     daemon=True).start()
    reply = ("已启动「%s」（%s）。\n命令：%s\n代码目录：%s\n结果文件：%s\n\n"
             "需求执行情况看右侧条形图（本轮重新开始统计）；"
             "发「停止运行%s」可结束。"
             % (pid, "观察模式：只读信息、不点击游戏" if key == "观察命令" else "完整执行",
                " ".join(cmd), cfg.get("代码目录"), cfg.get("结果文件"), pid))
    return {"reply": reply, "模型": "run", "运行": True}


def _stop_run(pid: str) -> dict:
    cur = RUNS.get(pid)
    if not cur or cur["proc"].poll() is not None:
        return {"reply": "当前没有在运行「%s」的进程。" % pid, "模型": "run"}
    try:
        cur["proc"].terminate()
    except Exception as e:                                      # noqa: BLE001
        return {"reply": "停止失败：%s: %s" % (type(e).__name__, e), "模型": "run"}
    return {"reply": "已发送停止信号（进程 %s），稍后会输出收尾状态。"
                     % cur["proc"].pid, "模型": "run"}


# ---------------------------------------------------------------- 对话模板
#: 每个项目自己的文字分析模式；首次使用会落盘到 data/<pid>/chat_template.json
CHAT_TEMPLATES = {
    "植物大战僵尸": {
        "项目词": ["植物", "僵尸", "关卡", "阳光", "向日葵", "射手", "豌豆"],
        "运行词": ["运行", "执行", "开始", "打一局", "跑一局", "来一局", "观察"],
        "默认": {"范围": "1-6", "关卡": "6", "finish": "游戏胜利"},
        "模块": {
            "data": {"文件": "data.json",
                     "关键词": ["数据", "场景", "关卡", "初始", "模拟", "信息"],
                     "抽取": {"范围": r"\d+\s*[-~到]\s*\d+"}},
            "start": {"文件": "start.json",
                      "关键词": ["开始", "开局", "启动", "进入", "初始"]},
            "action": {"文件": "action.json",
                       "关键词": ["操作", "动作", "种植", "收集", "豌豆", "向日葵",
                                  "射手", "铲", "种"]},
            "finish": {"文件": "finish.json",
                       "关键词": ["完成", "判据", "胜利", "失败", "需求", "结束", "目标"]},
        },
        "无关词": ["你好", "谢谢", "在吗", "天气", "你是谁", "笑话"],
    },
    "贪吃蛇4": {
        "项目词": ["贪吃蛇", "蛇", "食物", "得分", "撞墙", "咬到"],
        "运行词": ["运行", "执行", "开始", "玩", "吃", "跑"],
        "默认": {"目标": "99"},
        "模块": {
            "data": {"文件": "simple/spec.json", "关键词": ["数据", "需求", "定义", "信息"]},
            "start": {"文件": "ledger/snake_ledger.json",
                      "关键词": ["开始", "开局", "启动", "状态"]},
            "action": {"文件": "simple/snake_live.py",
                       "关键词": ["操作", "动作", "方向", "走", "控制"]},
            "finish": {"文件": "ledger/snake_ledger.json",
                       "关键词": ["完成", "判据", "结果", "得分", "结束"]},
        },
        "无关词": ["你好", "谢谢", "在吗", "天气", "你是谁"],
    },
    "C盘清理": {
        "项目词": ["C盘", "磁盘", "清理", "回收站", "临时", "缓存", "空间", "占用"],
        "运行词": ["运行", "执行", "扫描", "清理", "检查"],
        "默认": {"模式": "扫描"},
        "模块": {
            "data": {"文件": "report.txt", "关键词": ["数据", "信息", "扫描", "占用"]},
            "start": {"文件": "trigger.json", "关键词": ["开始", "触发", "周期", "调度"]},
            "action": {"文件": "clean_c.bat",
                       "关键词": ["操作", "动作", "删除", "清理", "回收站"]},
            "finish": {"文件": "run.json", "关键词": ["完成", "判据", "结果", "释放", "结束"]},
        },
        "无关词": ["你好", "谢谢", "在吗", "天气", "你是谁"],
    },
}
# 两个贪吃蛇项目共用同一套对话模板（"运行贪吃蛇" 落到哪个项目都能真跑）
CHAT_TEMPLATES.setdefault("贪吃蛇", CHAT_TEMPLATES["贪吃蛇4"])


def _tpl(pid: str) -> dict:
    """项目自己的对话模板；有文件用文件，没有就用内置并落盘一份方便改。"""
    p = DATA / pid / "chat_template.json"
    got = _read_json(p)
    if isinstance(got, dict) and got.get("模块"):
        return got
    tpl = CHAT_TEMPLATES.get(pid)
    if not tpl:
        return {}
    try:
        p.write_text(json.dumps(tpl, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:                                          # noqa: BLE001
        pass
    return tpl


def _any(text: str, pats) -> bool:
    return any(re.search(str(p), text) for p in (pats or []))


def _analyze_chat(pid: str, msg: str) -> dict:
    """按项目模板解析文字：命中哪些模块、抽出什么参数、是不是要运行。"""
    tpl = _tpl(pid)
    if not tpl:
        return {"相关": False}
    text = " ".join(str(msg or "").split())
    related = _any(text, tpl.get("项目词")) or _any(text, tpl.get("运行词"))
    if not related:
        return {"相关": False}
    mods = {}
    for name, mod in (tpl.get("模块") or {}).items():
        if _any(text, mod.get("关键词")):
            mods[name] = mod
    if not mods:
        mods = dict(tpl.get("模块") or {})
    params = dict(tpl.get("默认") or {})
    given = set()                                  # 用户输入里明确给出的参数（优先于默认）
    for mod in mods.values():
        for key, pat in (mod.get("抽取") or {}).items():
            m = re.search(pat, text)
            if m:
                params[key] = (m.group(0) if not m.groups() else m.group(1))
                given.add(key)
    m = re.search(r"第\s*(\d+)\s*关", text)
    if m:
        params["关卡"] = m.group(1)
        given.add("关卡")
    else:
        m = re.search(r"关卡\s*(\d+)|--level\s*(\d+)", text)
        if m:
            params["关卡"] = m.group(1) or m.group(2)
            given.add("关卡")
    if "关卡" not in given and "范围" in given:
        # 用户只给了区间（如 1-7）时，取区间上界作为本局关卡；没给才用模板默认 1-6/6
        rng = str(params.get("范围") or "")
        m = re.search(r"(\d+)\s*[-~到]\s*(\d+)", rng)
        if m:
            params["关卡"] = m.group(2)
            given.add("关卡")
    if pid in ("贪吃蛇", "贪吃蛇4"):
        m = re.search(r"(?:吃到|目标|吃)\s*(\d+)|(\d+)\s*(?:颗|个|分)", text)
        if m:
            params["目标"] = m.group(1) or m.group(2)
            given.add("目标")
    return {"相关": True, "模块": mods, "参数": params, "显式": given,
            "运行": _any(text, tpl.get("运行词")), "模板": tpl}


def _mod_brief(pid: str, mod: dict) -> str:
    f = DATA / pid / str(mod.get("文件") or "")
    if not mod.get("文件") or not f.is_file():
        return ""
    if f.suffix.lower() == ".json":
        obj = _read_json(f)
        if isinstance(obj, dict):
            for k in ("场景", "模拟记录", "需求", "需求模板", "实例", "requirements"):
                if isinstance(obj.get(k), list):
                    return "%s：%s %d 条" % (f.name, k, len(obj[k]))
            return "%s：%d 个字段" % (f.name, len(obj))
        if isinstance(obj, list):
            return "%s：%d 条" % (f.name, len(obj))
        return "%s：已读取" % f.name
    return "%s：%.1f KB" % (f.name, f.stat().st_size / 1024)


def _plan_text(pid: str, an: dict) -> str:
    p = an["参数"]
    given = an.get("显式") or set()
    lines = ["已解析输入 → 模块：%s" % "、".join(an["模块"])]
    if p.get("范围"):
        lines.append("数据范围：%s（%s）" % (p["范围"], "输入" if "范围" in given else "默认"))
    if p.get("关卡"):
        lines.append("运行关卡：%s（%s）" % (p["关卡"], "输入" if "关卡" in given else "默认"))
    if p.get("finish"):
        lines.append("finish 判据：%s（默认）" % p["finish"])
    if p.get("目标"):
        lines.append("目标：吃到 %s 个（%s）"
                     % (p["目标"], "输入" if "目标" in given else "默认"))
    briefs = [_mod_brief(pid, m) for m in an["模块"].values()]
    briefs = [b for b in briefs if b]
    if briefs:
        lines.append("命中资料：" + "；".join(briefs))
    return "\n".join(lines)


def _project_answer(pid: str, msg: str, an: dict) -> dict:
    """相关输入：能运行就运行，否则用命中的模块资料回答。"""
    plan = _plan_text(pid, an)
    if any(k in msg for k in ("推导", "推理", "衍生")):
        from simple.req_derive import report as derive_report
        need = re.sub(r"^(请|帮我)?(推导|推理|衍生)[：:，,\s]*", "", msg).strip() or msg
        return {"reply": derive_report(need), "模型": "derive", "分析": "需求推导"}
    lp = DATA / pid / "lifecycle.json"
    if lp.is_file() and any(k in msg for k in ("流程", "阶段", "生命周期", "从头到尾", "一开始")):
        from simple.req_lifecycle import Lifecycle
        lc = Lifecycle.load(lp)
        return {"reply": lc.report_sim() if ("模拟" in msg or "验证" in msg) else lc.report(msg),
                "模型": "lifecycle", "分析": "分阶段流程"}
    cp = DATA / pid / "cores.json"
    if cp.is_file():
        cfg = _read_json(cp) or {}
        if any(k in msg for k in (cfg.get("触发词") or [])):
            from simple.req_cores import MultiCore
            return {"reply": MultiCore.load(cp).report(msg),
                    "模型": "cores", "分析": "多核心评估"}
    if (DATA / pid / "explore.json").is_file() and \
            any(k in msg for k in ("探索", "生成需求", "测试需求", "需求验证", "扫描")):
        from simple.req_explore import run_text as explore_text
        mode = ("核心" if "核心" in msg else
                "探索" if "探索" in msg else
                "其它" if any(k in msg for k in ("其它", "其它内容", "调优", "赚钱", "扩展")) else "全部")
        return {"reply": plan + "\n\n" + explore_text(pid, mode),
                "模型": "explore", "分析": "需求生成与验证"}
    if pid == "植物大战僵尸" and any(k in msg for k in ("外部信息", "对局记录", "外部对局")):
        from simple.pvz_flow import run_scope_text, run_text as pvz_text
        body = run_scope_text() if "对比" in msg else pvz_text()
        head = "\n".join(x for x in plan.splitlines()
                         if not x.startswith(("已解析输入", "数据范围：", "运行关卡：")))
        return {"reply": head + "\n\n" + body, "模型": "pvz_flow",
                "分析": "外部信息 → 五件套 → 事项验证 → 未决派生项目"}
    if an.get("运行"):
        if pid == "植物大战僵尸":
            out = _start_run(pid, observe=("观察" in msg),
                             level=str(an["参数"].get("关卡") or ""))
            out["reply"] = plan + "\n\n" + out["reply"]
            out["分析"] = plan
            return out
        if pid in ("贪吃蛇", "贪吃蛇4"):
            if any(k in msg for k in ("原始动作", "不用脚本", "没有脚本", "只有上下左右",
                                      "上下左右", "修正", "纠错", "自动修")):
                target = int(an["参数"].get("目标") or 10)
                target = target if "目标" in an["显式"] else 10
                out = _start_snake_raw(pid, target)
                out["reply"] = plan + "\n\n" + out["reply"]
                out["分析"] = plan
                return out
            target = int(an["参数"].get("目标") or 99)
            out = _start_snake(pid, target, given="目标" in an["显式"])
            out["reply"] = plan + "\n\n" + out["reply"]
            out["分析"] = plan
            return out
        if pid == "C盘清理":
            if "清理" in msg and "确认" not in msg:
                return {"reply": plan + "\n\n这会删除文件。确认请回复「确认清理」；"
                                        "只想看报告就直接回复「扫描」。",
                        "模型": "plan", "分析": plan}
            cmd = [sys.executable, "simple/cdrive_clean.py"]
            if "确认" in msg:
                cmd.append("--apply")
                if "回收站" in msg:
                    cmd.append("--recycle")
            r = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                               errors="ignore", timeout=900)
            tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-25:]
            return {"reply": plan + "\n\n" + "\n".join(tail), "模型": "run",
                    "运行": True, "分析": plan}
    # 问答：把命中的模块资料交给模型，只依据资料回答
    ctx = []
    for mod in an["模块"].values():
        f = DATA / pid / str(mod.get("文件") or "")
        if f.is_file():
            ctx.append("【%s】\n%s" % (f.name, _clip(_read_text(f), 2500)))
    llm = _llm()
    llm.use_project(pid)
    llm.set_mode(MODE)
    system = CHAT_SYSTEM + "\n\n" + plan
    if ctx:
        system += "\n\n【项目模块资料】\n" + "\n\n".join(ctx)
    text, usage = llm.chat(system, msg, temperature=0.4, max_tokens=1500,
                           timeout=300, source="web")
    return {"reply": text, "usage": usage, "模型": MODEL_NAME or "llm", "分析": plan}


_DRAIN = threading.local()
TRIGGER_WORDS = ("检查待执行", "执行待执行", "处理待执行")


def _run_inbox(pid: str) -> dict:
    """执行 data.json 的待执行消息：逐条走项目自己的处理逻辑，完成后标注已执行并删除。"""
    if getattr(_DRAIN, "on", False):
        return {"reply": "正在处理待执行消息，请稍后。", "模型": "inbox"}
    base = pid.split("/items/")[0] if "/items/" in pid else pid
    from simple.data_inbox import done, pending
    rows = pending(base)
    if not rows:
        return {"reply": "【%s】没有待执行消息（data.json 待执行为空）。" % base,
                "模型": "inbox", "分析": "data.json 待执行"}
    _DRAIN.on = True
    outs, inner = [], []
    try:
        for it in rows:
            msg = str(it.get("消息") or "").strip()
            if not msg:
                done(base, it.get("id"), "空消息，跳过")
                continue
            try:
                out = _send_chat(pid, msg, via_inbox=False)
            except Exception as e:                             # noqa: BLE001
                out = {"reply": "%s: %s" % (type(e).__name__, e), "模型": "inbox"}
            done(base, it.get("id"), out.get("reply") or "")
            outs.append({"id": it.get("id"), "消息": msg, "回复": out.get("reply") or ""})
            inner.append(out)
    finally:
        _DRAIN.on = False
    if len(outs) == 1:
        out = dict(inner[0])
        out["待执行"] = outs
        return out
    lines = ["【data.json 待执行】%s 执行 %d 条：" % (base, len(outs))]
    for g in outs:
        lines.append("· %s\n  → %s" % (g["消息"],
                                       g["回复"][:600].replace("\n", "\n  ")))
    return {"reply": "\n".join(lines)[-6000:], "模型": "inbox",
            "分析": "data.json 待执行批量执行", "待执行": outs}


def _send_chat(pid: str, msg: str, via_inbox: bool = True) -> dict:
    llm = _llm()
    base = pid.split("/items/")[0] if "/items/" in pid else pid
    if via_inbox:
        # 对话输入也先落 data.json，再让项目自己检查执行，保持和项目间调用同一入口
        from simple.data_inbox import push
        if msg.strip() not in TRIGGER_WORDS:
            push(base, msg, 来源="web")
        return _run_inbox(pid)
    if base == "内部项目信息获取":
        from simple.req_info import collect as info_collect
        r = info_collect()
        out = {"reply": r["text"][-6000:], "模型": "req_info",
               "分析": "内部项目信息获取"}
        _append_chat(base, msg, out["reply"], model="req_info", source="web")
        return out
    if base == "外部信息获取":
        from simple.req_web_info import collect as web_collect
        r = web_collect()
        out = {"reply": r["text"][-6000:], "模型": "req_web_info",
               "分析": "外部信息获取"}
        _append_chat(base, msg, out["reply"], model="req_web_info", source="web")
        return out
    if base == "投维宝需求测试探索" and any(k in msg for k in ("总结", "需求点清单", "汇总需求")):
        from simple.req_explore_twb import summarize as twb_summary
        report = twb_summary()["text"]
        out = {"reply": report[-6000:], "模型": "explore_twb", "分析": "投维宝需求点总结"}
        _append_chat(base, msg, out["reply"], model="explore_twb", source="web")
        return out
    if base in ("投维宝需求测试探索", "贪吃蛇需求测试探索") and \
            any(k in msg for k in ("执行", "验证", "运行", "跑一下", "试试", "关闭", "关掉", "停止")) and \
            not any(k in msg for k in ("总结", "生成需求", "建事项", "逐个执行", "逐条执行", "依次执行")):
        from simple.req_web_run import run as web_run
        r = web_run(base, msg)
        reply = r["text"][-6000:]
        if "/items/" in pid:
            import shutil
            shutil.rmtree(DATA / pid, ignore_errors=True)
            reply += "\n\n【合并】事项已验证完成，结论已写入主项目对话并删除该事项。"
        out = {"reply": reply, "模型": "req_web_run", "分析": "对话驱动需求执行"}
        _append_chat(base, msg, out["reply"], model="req_web_run", source="web")
        return out
    m_id = re.search(r"\b([KETMRX]\d{2})\b", msg.upper())
    if base == "投维宝需求测试探索" and (
            any(k in msg for k in ("逐个执行", "逐条执行", "依次执行", "一个需求一个",
                                   "每个需求", "事项验证", "新建事项")) or
            (m_id and ("事项" in msg or "单独" in msg))):
        from simple.req_items_twb import run as twb_items
        only = "" if any(k in msg for k in ("逐个", "逐条", "依次", "每个")) else (
            m_id.group(1) if m_id else "")
        report = twb_items(only)["text"]
        out = {"reply": report[-6000:], "模型": "live_twb", "分析": "逐条需求事项"}
        _append_chat(base, msg, out["reply"], model="live_twb", source="web")
        return out
    if base == "投维宝需求测试探索" and \
            any(k in msg for k in ("执行需求", "运行需求", "判断需求", "运行时", "实时判断")):
        from simple.req_live_twb import run_text as twb_live_text
        mode = ("核心" if "核心" in msg else
                "探索" if "探索" in msg else
                "其它" if "其它" in msg else "全部")
        report = twb_live_text(mode)
        out = {"reply": report[-6000:], "模型": "live_twb", "分析": "投维宝运行时需求闭环"}
        _append_chat(base, msg, out["reply"], model="live_twb", source="web")
        return out
    if base == "投维宝需求测试探索" and \
            any(k in msg for k in ("生成需求", "测试需求", "需求验证", "探索")):
        from simple.req_explore_twb import run_text as twb_explore_text
        mode = ("核心" if "核心" in msg else
                "探索" if "探索" in msg else
                "其它" if any(k in msg for k in ("其它", "其它内容", "调优", "赚钱", "扩展")) else "全部")
        report = twb_explore_text(mode)
        out = {"reply": report[-6000:], "模型": "explore_twb", "分析": "投维宝需求生成与验证"}
        _append_chat(base, msg, out["reply"], model="explore_twb", source="web")
        return out
    if _run_intent(base, msg) == "stop":
        out = _stop_run(base)
        _append_chat(base, msg, out["reply"], model="run", source="run_cmd")
        return out
    if "投诉" in msg:
        from simple.req_interact import complaint_report
        out = {"reply": complaint_report(), "模型": "complaint", "分析": "投诉事项分析"}
        _append_chat(base, msg, out["reply"], model="complaint", source="web")
        return out
    if any(k in msg for k in ("相互作用", "三方交互", "交互模拟", "事项清单")):
        from simple.req_interact import report as interact_report
        out = {"reply": interact_report(DATA / base), "模型": "interact", "分析": "三方交互模拟"}
        _append_chat(base, msg, out["reply"], model="interact", source="web")
        return out
    if any(k in msg for k in ("推导", "推理", "衍生")):
        from simple.req_derive import report as derive_report
        need = re.sub(r"^(请|帮我)?(推导|推理|衍生)[：:，,\s]*", "", msg).strip() or msg
        out = {"reply": derive_report(need), "模型": "derive", "分析": "需求推导"}
        _append_chat(base, msg, out["reply"], model="derive", source="web")
        return out
    # 内部项目生成的需求（O1/O2 调优等）到了项目：新建事项验证，跑完回写该需求
    if base in ("贪吃蛇", "贪吃蛇4"):
        mreq = re.search(r"\b([OXM]\d+)\b", msg)
        if mreq and any(k in msg for k in ("验证", "调优", "事项")):
            rid = mreq.group(1)
            m = re.search(r"(?:吃到|目标|吃)\s*(\d+)|(\d+)\s*(?:颗|个|分)", msg)
            want = int(m.group(1) or m.group(2)) if m else 0
            goal, base_score = 0, 0
            try:
                o = json.loads((DATA / base / "ledger" / "snake_ledger.json")
                               .read_text(encoding="utf-8"))
                best = (o.get("meta") or {}).get("最好成绩") or {}
                base_score = int(best.get("得分") or 0)
                row = next((r for r in o.get("requirements") or []
                            if str(r.get("id")) == rid), {})
                goal = int((row.get("参数") or {}).get("目标") or 0)
            except Exception:                                  # noqa: BLE001
                pass
            target = want or goal or 10
            if base_score and target <= base_score:
                target = base_score + 1       # 有基线就必须超过基线，否则永远判不了“更好”
            out = _start_snake_raw(base, target, mark_id=rid)
            _append_chat(base, msg, out["reply"], model="run", source="web")
            return out
    an = _analyze_chat(base, msg)
    if an.get("相关"):
        out = _project_answer(base, msg, an)
        if out.get("运行"):
            _append_chat(base, msg, out["reply"], model="run", source="run_cmd")
        else:
            _append_chat(base, msg, out["reply"],
                         model=out.get("模型") or "llm", source="web")
        return out
    act = _run_intent(base, msg)
    if act in ("start", "observe", "stop"):
        out = (_stop_run(base) if act == "stop"
               else _start_run(base, observe=(act == "observe")))
        _append_chat(base, msg, out["reply"], model="run", source="run_cmd")
        return out
    # 会话绑定到项目本身；事项路径只用于记录，避免 DSH 工作区嵌套报错
    llm.use_project(base)
    llm.set_mode(MODE)
    system = CHAT_SYSTEM
    if "/items/" in pid:
        _, name = pid.split("/items/", 1)
        text = _read_text(DATA / base / "items" / name / "说明.md")
        if text:
            system = CHAT_SYSTEM + "\n\n【本事项资料】\n" + _clip(text, 4000)
    text, usage = llm.chat(system, msg, temperature=0.7,
                           max_tokens=2000, timeout=300, source="web")
    model = MODEL_NAME or llm.QWEN_MODEL
    if "/items/" in pid:
        _append_item_log(pid, system, msg, text, usage, model)
    return {"reply": text, "usage": usage, "模型": model}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):                               # noqa: D102
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):                                           # noqa: N802
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/":
            return self._send(200, HTML.encode("utf-8"), "text/html; charset=utf-8")
        if u.path == "/api/projects":
            return self._send(200, json.dumps(_projects(), ensure_ascii=False).encode("utf-8"))
        if u.path == "/api/project":
            pid = (q.get("pid") or [""])[0]
            obj = _detail(pid) if pid else None
            if obj is None:
                return self._send(404, b'{"error":"no such project"}')
            return self._send(200, json.dumps(obj, ensure_ascii=False).encode("utf-8"))
        if u.path == "/api/reqs":
            pid = (q.get("pid") or [""])[0]
            if not pid or not (DATA / pid).is_dir():
                return self._send(404, b'{"error":"no such project"}')
            return self._send(200, json.dumps(_req_rows(pid),
                                              ensure_ascii=False).encode("utf-8"))
        if u.path == "/api/settings":
            return self._send(200, json.dumps(_public_settings(_settings()),
                                              ensure_ascii=False).encode("utf-8"))
        return self._send(404, b'{"error":"not found"}')

    def do_POST(self):                                          # noqa: N802
        u = urlparse(self.path)
        if u.path == "/api/settings" or u.path.startswith("/api/settings/"):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
                act = u.path.rsplit("/", 1)[-1]
                if act == "test":
                    out = _test_settings(body)
                elif act == "add":
                    out = {"ok": True, "设置": _public_settings(_add_model(body))}
                elif act == "remove":
                    out = {"ok": True, "设置": _public_settings(_remove_model(body))}
                elif act == "select":
                    out = {"ok": True, "设置": _public_settings(_select_model(body))}
                else:
                    out = {"ok": True, "设置": _public_settings(_settings())}
                return self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"))
            except Exception as e:                              # noqa: BLE001
                return self._send(500, json.dumps(
                    {"ok": False, "error": "%s: %s" % (type(e).__name__, e)},
                    ensure_ascii=False).encode("utf-8"))
        if u.path != "/api/chat":
            return self._send(404, b'{"error":"not found"}')
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            pid = str(body.get("pid") or "").strip()
            msg = str(body.get("message") or "").strip()
            if not pid or not msg:
                return self._send(400, '{"error":"pid / message 不能为空"}'.encode("utf-8"))
            from simple.pipeline import (run as pipeline_run, run_directive,
                                         default_route, exact_project, DEFAULT_PID)
            if pid.startswith("_") or pid in ("新对话", "new") or pid == DEFAULT_PID:
                tgt = run_directive(msg)
                if tgt:
                    # 运行/观察/停止类指令不走编排空转，直接交给该项目自己的对话模板执行
                    out = _send_chat(tgt, msg)
                    out["pid"] = tgt
                    return self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"))
                dflt = default_route(msg)
                if dflt:
                    # 跟任何项目都无关（如「你好」）→ 归到默认项目里正常聊天，不新建项目
                    out = _send_chat(dflt, msg)
                    out["pid"] = dflt
                    return self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"))
                out = pipeline_run(msg)
                return self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"))
            # 任意项目里点名/运行另一个项目 → 转到那个项目执行，避免停错项目里答非所问
            tgt = run_directive(msg) or exact_project(msg)
            if tgt and tgt != pid and not _analyze_chat(pid, msg).get("相关"):
                out = _send_chat(tgt, msg)
                out["pid"] = tgt
                return self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"))
            if "/items/" in pid and not any(
                    k in msg for k in ("执行", "验证", "运行", "跑一下", "试试")):
                out = _item_answer(pid, msg)
                return self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"))
            out = _send_chat(pid, msg)
            return self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"))
        except Exception as e:                                  # noqa: BLE001
            return self._send(500, json.dumps({"error": "%s: %s" % (type(e).__name__, e)},
                                              ensure_ascii=False).encode("utf-8"))


HTML = """<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>cell_speak 对话台</title>
<style>
*{box-sizing:border-box} html,body{height:100%}
body{margin:0;font:14px/1.55 -apple-system,"Segoe UI",sans-serif;color:#1f2328;background:#f6f7f9}
header{display:flex;align-items:center;gap:12px;padding:9px 16px;background:#fff;
  border-bottom:1px solid #e5e7eb;position:sticky;top:0;z-index:6}
header b{font-size:15px}#status{color:#6b7280;font-size:12px}
.mode{margin-left:auto;color:#4c6ef5;font-size:12px;background:#eef2ff;padding:2px 9px;border-radius:20px}
main{display:flex;height:calc(100vh - 45px)}
aside{width:300px;flex:none;display:flex;flex-direction:column;border-right:1px solid #e5e7eb;background:#fff;min-height:0}
#list{flex:1;overflow-y:auto;min-height:0}
.side-foot{flex:none;display:flex;align-items:center;justify-content:space-between;gap:8px;
  padding:9px 12px;border-top:1px solid #e5e7eb;background:#fff}
.proj{padding:10px 14px 8px;border-bottom:1px solid #f1f2f4;cursor:pointer}
.proj:hover{background:#f6f8ff}.proj.on{background:#eaf0ff;box-shadow:inset 3px 0 #4c6ef5}
.proj .t{font-weight:600;word-break:break-all;font-size:13px}
.proj .m{color:#8b949e;font-size:11px;margin-top:1px;word-break:break-all}
.conv{display:flex;justify-content:space-between;gap:8px;margin-top:5px;padding:3px 7px;
  border-radius:6px;font-size:12px;color:#3d4450;background:#f2f4f7;cursor:pointer}
.conv:hover{background:#e8ecf3}
.conv.on{background:#eaf0ff;color:#2f4bd0;box-shadow:inset 2px 0 #4c6ef5}
.conv.main{background:#e9edff;border:1px solid #c7d2fe;font-weight:600;margin-top:6px}
.conv.main.on{background:#dfe6ff}
.conv .q{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.conv .n{flex:none;color:#8b949e}
.more{margin-top:5px;padding:3px 7px;border-radius:6px;font-size:12px;color:#4c6ef5;
  background:#f6f8ff;cursor:pointer;text-align:center}
.more:hover{background:#eaf0ff}
.right{flex:1;display:flex;flex-direction:column;min-width:0}
#reqside{width:330px;flex:none;display:flex;flex-direction:column;border-left:1px solid #e5e7eb;background:#fff;min-height:0}
.reqhead{flex:none;display:flex;align-items:baseline;gap:8px;padding:10px 12px;border-bottom:1px solid #eef0f3}
.reqhead b{font-size:13px}.reqstat{font-size:11px;color:#8b949e;margin-left:auto}
#reqList{flex:1;overflow-y:auto;padding:10px 12px 16px}
.rq{margin-bottom:9px}
.rq .top{display:flex;align-items:center;gap:6px;font-size:11px;color:#475467;margin-bottom:3px}
.rq .rid{flex:none;color:#98a2b3;font:10px/1.4 ui-monospace,Consolas,monospace}
.rq .nm{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.rq .stt{flex:none;font-size:10px;color:#667085}
.track{height:12px;background:#f0f2f5;border-radius:7px;overflow:hidden}
.bar{height:100%;width:0;border-radius:7px;transition:width .35s ease}
.rq.r-idle .bar{background:#c9ced6}.rq.r-run .bar{background:#f5b83d}
.rq.r-ok .bar{background:#2fb344}.rq.r-bad .bar{background:#e5484d}
.rq.r-wait .bar{background:#c9ced6}
.rq.sub{margin-left:12px;padding:5px 10px;border-left:2px solid #e5e7eb}
.rq.sub .nm{font-size:12px}.rq.sub .rid{font-size:10px;color:#8b949e}
.rq.sub .stt{font-size:11px}
.rq.r-neg .nm{color:#b54708}
.rhead{display:flex;align-items:center;gap:10px;padding:11px 18px;background:#fff;
  border-bottom:1px solid #e5e7eb}
.rhead .tt{font-weight:600;word-break:break-all}.rhead .sub{color:#8b949e;font-size:12px}
.rhead .sp{flex:1}
.tab{padding:4px 11px;border:1px solid #d0d7de;border-radius:7px;background:#fff;cursor:pointer;font-size:12px}
.tab.on{background:#4c6ef5;border-color:#4c6ef5;color:#fff}
.thread{flex:1;overflow:auto;padding:16px 22px;scroll-behavior:smooth}
.msg{display:flex;margin-bottom:14px}.msg.user{justify-content:flex-end}
.bub{max-width:82%;border-radius:12px;padding:8px 12px;white-space:pre-wrap;word-break:break-word;
  font-size:13px;box-shadow:0 1px 2px rgba(0,0,0,.04)}
.msg.user .bub{background:#4c6ef5;color:#fff;border-bottom-right-radius:4px}
.msg.bot .bub{background:#fff;border:1px solid #e7e9ee;border-bottom-left-radius:4px}
.meta{font-size:11px;color:#9aa1ab;margin:0 4px 4px}
.msg.user .meta{text-align:right}
.meta .sys{color:#b0b6bf;cursor:pointer}
.composer{border-top:1px solid #e5e7eb;background:#fff;padding:10px 16px 12px}
.composer textarea{width:100%;height:74px;resize:vertical;border:1px solid #d0d7de;border-radius:9px;
  padding:9px 11px;font:13px/1.5 inherit;color:#1f2328;outline:none}
.composer textarea:focus{border-color:#4c6ef5;box-shadow:0 0 0 3px #e0e7ff}
.crow{display:flex;justify-content:flex-end;align-items:center;gap:10px;margin-top:6px}
.hint{color:#9aa1ab;font-size:11px;margin-right:auto}
.send{padding:6px 18px;background:#4c6ef5;color:#fff;border:0;border-radius:8px;cursor:pointer}
.send:disabled{opacity:.5;cursor:default}
.blocks{padding:16px 20px;overflow:auto}
.card{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:10px 12px;margin-bottom:10px}
.card h3{margin:0 0 6px;font-size:13px}
.chip{display:inline-block;padding:1px 8px;border-radius:6px;background:#eef1f6;margin:0 4px 4px 0;font-size:12px}
pre{white-space:pre-wrap;word-break:break-word;background:#fafbfc;border:1px solid #eef0f3;
  border-radius:8px;padding:10px;max-height:430px;overflow:auto;font:12px/1.45 ui-monospace,Consolas,monospace}
details{margin-top:5px}summary{cursor:pointer;color:#4c6ef5;font-size:12px}
.empty{color:#9aa1ab;text-align:center;margin-top:40px}
.err{color:#b42318;font-size:12px;margin-top:6px}
.reqwrap{padding:16px 20px;overflow:auto}
.reqcard{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:10px 12px;margin-bottom:10px}
.reqcard h3{margin:0 0 7px;font-size:13px}
.reqtable{width:100%;border-collapse:collapse;font-size:12px}
.reqtable th,.reqtable td{border-bottom:1px solid #f0f1f3;padding:5px 7px;text-align:left;vertical-align:top}
.reqtable th{color:#667085;font-weight:600;background:#fafbfc}
.st{display:inline-block;padding:1px 7px;border-radius:10px;font-size:11px;background:#eef1f6;color:#475467}
.st.ok{background:#e7f6ec;color:#1a7f37}.st.bad{background:#fdecec;color:#b42318}
.st.warn{background:#fff4e5;color:#b54708}.st.tpl{background:#eef2ff;color:#4c6ef5}
.st.danger{background:#fdecec;color:#b42318}
.inst{border-left:3px solid #d0d7de;padding:4px 8px;margin:5px 0;background:#fafbfc;font-size:12px}
.inst.danger{border-left-color:#f04438}.inst.ok{border-left-color:#12b76a}
.sbtn{border:1px solid #d0d7de;background:#f6f8ff;color:#2f4bd0;font-size:12px;padding:6px 10px;border-radius:8px;cursor:pointer}
.sbtn:hover{border-color:#4c6ef5}
.mnow{font-size:11px;color:#8b949e;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:170px}
.cfgpane{max-width:620px}
.cfgpane h3{margin:0 0 4px;font-size:15px}
.cfgpane p.sub{margin:0 0 16px;font-size:12px;color:#6b7280}
.fld{margin-bottom:12px}.fld>label{display:block;font-size:12px;color:#6b7280;margin-bottom:6px}
.fld input{width:100%;border:1px solid #d0d7de;border-radius:8px;padding:8px 10px;font:13px inherit;outline:none}
.fld input:focus{border-color:#4c6ef5;box-shadow:0 0 0 3px #e0e7ff}
.seg{display:flex;gap:8px}.seg button{flex:1;border:1px solid #d0d7de;background:#f6f7f9;color:#475467;padding:8px;border-radius:8px;font-size:12px;cursor:pointer}
.seg button.on{border-color:#4c6ef5;background:#eef2ff;color:#2f4bd0;font-weight:600}
.cfg-actions{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-top:16px}
.cfg-actions .l{display:flex;align-items:center;gap:8px}
.cfg-actions button{padding:7px 14px;border-radius:8px;border:1px solid #d0d7de;background:#fff;font-size:12px;cursor:pointer}
#saveCfg{background:#4c6ef5;border-color:#4c6ef5;color:#fff}
#cfgState{font-size:11px;color:#6b7280;min-height:14px}.msel{flex:1;min-width:0;border:1px solid #e5e7eb;background:#fff;border-radius:8px;font-size:11px;color:#475467;padding:5px 6px;cursor:pointer}
.mpick{position:relative;flex:1;min-width:0}
.mbtn{border:0;background:none;padding:0;cursor:pointer;text-align:left}
.mbtn:hover{color:#2f4bd0}
.mmenu{display:none;position:absolute;left:0;bottom:30px;min-width:230px;background:#fff;border:1px solid #d0d7de;border-radius:10px;box-shadow:0 12px 30px rgba(0,0,0,.12);padding:6px;z-index:25}
.mmenu.show{display:block}
.mitem{display:flex;justify-content:space-between;gap:10px;padding:7px 9px;border-radius:7px;font-size:12px;cursor:pointer;color:#333}
.mitem:hover{background:#f2f5ff}
.mitem.on{background:#eef2ff;color:#2f4bd0;font-weight:600}
.mtag{font-size:10px;color:#6b7280;border:1px solid #e5e7eb;border-radius:5px;padding:0 4px;flex:none}
.cfg-row{display:flex;justify-content:space-between;align-items:center;gap:10px;border:1px solid #eef0f3;border-radius:10px;padding:10px 12px;margin-bottom:8px}
.cfg-row b{font-size:13px}
.cfg-sub{font-size:11px;color:#8b949e;margin-top:2px;word-break:break-all}
.cfg-row .l{display:flex;align-items:center;gap:6px;flex:none}
.mini{border:1px solid #d0d7de;background:#fff;border-radius:7px;font-size:11px;padding:4px 8px;cursor:pointer}
.cur{font-size:11px;color:#2f4bd0}

</style></head><body>
<header><b>cell_speak 对话台</b><span id="status">读取中…</span><span class="mode" id="mode"></span></header>
<main><aside id="side"><button class="sbtn" id="newChat" style="margin:8px 12px 2px">＋ 新建对话</button><div id="list"></div><div class="side-foot"><select class="msel" id="modelSel" title="切换模型"></select><button class="sbtn" id="openSettings">⚙ 设置</button></div></aside><div class="right" id="right"><p class="empty">左侧选一个项目</p></div><aside id="reqside"><div class="reqhead"><b>需求执行</b><span class="reqstat" id="reqStat"></span><a id="reqPage" target="_blank" rel="noopener" style="display:none;margin-left:8px;font-size:12px;color:#2563eb;text-decoration:none">游戏页 ↗</a></div><div id="reqList"><p class="empty">选择项目后显示每条需求</p></div></aside></main>
<script>
const $=s=>document.querySelector(s);
let cur=null, view="chat", detail=null, lastCount=-1, sending=false, stick=true;
function esc(s){return String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
function ago(t){if(!t)return "";const s=Math.max(0,(Date.now()-t*1000)/1000);
  return s<60?Math.round(s)+" 秒前":s<3600?Math.round(s/60)+" 分钟前":new Date(t*1000).toLocaleString();}
const CFG_SRC={
  online:{base_url:"https://dashscope.aliyuncs.com/compatible-mode/v1",model:"qwen-plus"},
  local:{base_url:"http://127.0.0.1:11434/v1",model:"qwen3:8b-16k"}
};
let cfgOpen=false, cfgList=[], cfgCur="", cfgSrc="online";
function curModel(){return cfgList.find(m=>m.id===cfgCur)||cfgList[0]||null;}
function modelText(){
  const m=curModel(); if(!m)return "未配置模型";
  return (m["模式"]==="local"?"本地 · ":"线上 · ")+m["名称"];
}
function renderPicker(){
  const sel=$("#modelSel");
  sel.innerHTML=cfgList.map(m=>`<option value="${m.id}">${(m["模式"]==="local"?"本地 · ":"线上 · ")+m["名称"]}</option>`).join("");
  if(cfgCur)sel.value=cfgCur;
}
async function loadCfg(){
  try{
    const d=await (await fetch("/api/settings")).json();
    cfgList=d["模型"]||[]; cfgCur=d["当前"]||"";
    renderPicker();
    if($("#cfgList"))renderCfgList();
  }catch(e){$("#modelSel").title="读取失败";}
}
function cfgRows(){
  return cfgList.map(m=>`<div class="cfg-row"><div><b>${m["名称"]}</b>
    <span class="mtag">${m["模式"]==="local"?"本地":"线上"}</span>
    ${m["有密钥"]?'<span class="mtag">已存密钥</span>':''}
    <div class="cfg-sub">${m.model} · ${m.base_url}</div></div><div class="l">`+
    (m.id===cfgCur?'<span class="cur">当前</span>':`<button class="mini" data-use="${m.id}">使用</button>`)+
    `<button class="mini" data-del="${m.id}">删除</button></div></div>`).join("");
}
function renderCfgList(){
  if(!$("#cfgList"))return;
  $("#cfgList").innerHTML=cfgRows()||'<p class="sub">还没有模型</p>';
  $("#cfgList").querySelectorAll("[data-use]").forEach(b=>b.onclick=async()=>{
    const r=await fetch("/api/settings/select",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:b.dataset.use})});
    const d=await r.json();
    if(!r.ok||!d.ok){$("#cfgState").textContent="切换失败："+(d.error||"");return;}
    cfgList=d["设置"]["模型"]; cfgCur=d["设置"]["当前"];
    renderCfgList(); renderPicker();
  });
  $("#cfgList").querySelectorAll("[data-del]").forEach(b=>b.onclick=async()=>{
    const r=await fetch("/api/settings/remove",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:b.dataset.del})});
    const d=await r.json();
    if(!r.ok||!d.ok){$("#cfgState").textContent="删除失败："+(d.error||"");return;}
    cfgList=d["设置"]["模型"]; cfgCur=d["设置"]["当前"];
    renderCfgList(); renderPicker();
  });
}
function cfgBody(){
  return {"名称":$("#cfgName").value.trim(),"模式":cfgSrc,
          base_url:$("#cfgBase").value.trim(),model:$("#cfgModel").value.trim(),
          api_key:$("#cfgKey").value.trim()};
}
function paintSrc(){
  $("#srcOnline").classList.toggle("on",cfgSrc==="online");
  $("#srcLocal").classList.toggle("on",cfgSrc==="local");
  $("#cfgKey").placeholder=cfgSrc==="local"?"本地可留空，需要时可填任意值":"sk-...";
}
function pickSrc(mode){
  cfgSrc=mode;
  const p=CFG_SRC[mode], cur=$("#cfgBase").value.trim();
  if(!cur||Object.values(CFG_SRC).some(x=>x.base_url===cur)){
    $("#cfgBase").value=p.base_url; $("#cfgModel").value=p.model;
  }
  paintSrc();
}
function settingsHtml(){
  return `<div class="thread cfgpane">
  <h3>已添加的模型</h3>
  <p class="sub">左侧底部点模型名可下拉切换；这里负责添加和删除。</p>
  <div id="cfgList"></div>
  <h3 style="margin-top:18px">添加模型</h3>
  <div class="fld"><label>模型来源</label><div class="seg">
    <button type="button" id="srcOnline">线上模型</button>
    <button type="button" id="srcLocal">本地模型</button></div></div>
  <div class="fld"><label>名称（可选）</label><input id="cfgName" placeholder="给这个模型起个名字"></div>
  <div class="fld"><label>接口地址（OpenAI 兼容）</label><input id="cfgBase" placeholder="https://..."></div>
  <div class="fld"><label>模型名</label><input id="cfgModel" placeholder="模型名"></div>
  <div class="fld"><label>API Key（本地可留空）</label><input id="cfgKey" type="password"></div>
  <div class="cfg-actions"><div class="l">
    <button type="button" id="testCfg">测试连接</button><span id="cfgState"></span></div>
    <button type="button" id="addCfg">添加模型</button></div>
  </div>`;
}
function bindCfg(){
  $("#srcOnline").onclick=()=>pickSrc("online");
  $("#srcLocal").onclick=()=>pickSrc("local");
  $("#testCfg").onclick=async()=>{
    $("#cfgState").textContent="测试中…";
    try{
      const d=await (await fetch("/api/settings/test",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(cfgBody())})).json();
      $("#cfgState").textContent=d.ok?"连接正常 · "+(d["模型"]||"")+" · "+d["耗时秒"]+"s":"失败："+(d.error||"");
    }catch(e){$("#cfgState").textContent="失败："+e.message;}
  };
  $("#addCfg").onclick=async()=>{
    $("#cfgState").textContent="添加中…";
    try{
      const r=await fetch("/api/settings/add",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(cfgBody())});
      const d=await r.json(); if(!r.ok||!d.ok)throw new Error(d.error||("HTTP "+r.status));
      cfgList=d["设置"]["模型"]; cfgCur=d["设置"]["当前"];
      $("#cfgName").value=""; $("#cfgKey").value="";
      renderCfgList(); renderPicker();
      $("#cfgState").textContent="已添加";
    }catch(e){$("#cfgState").textContent="添加失败："+e.message;}
  };
}
function showSettings(){
  cfgOpen=true;
  $("#right").innerHTML=`<div class="rhead"><b class="tt">模型设置</b><span class="sp"></span><button class="tab" id="cfgBack">返回</button></div>`+settingsHtml();
  $("#cfgBack").onclick=()=>{
    cfgOpen=false;
    if(cur){view="chat";loadDetail(true);}
    else{$("#right").innerHTML='<p class="empty">左侧选一个项目</p>';}
  };
  bindCfg(); pickSrc("online"); loadCfg();
}
$("#openSettings").onclick=showSettings;
function newChat(){
  cur="_new"; cfgOpen=false; view="chat"; detail=null; lastCount=-1; stick=true;
  $("#right").innerHTML='<div class="thread" id="thread"><p class="empty">描述你要做的事：没有归属项目会自动新建，并按条件调用成本监控 / 现实验证。</p></div>'+composer();
  bindComposer();
  $("#reqStat").textContent="";
  $("#reqList").innerHTML='<p class="empty">新对话尚未归属项目</p>';
  loadProjects();
}
$("#newChat").onclick=newChat;
$("#modelSel").onchange=async ev=>{
  const back=cfgCur;
  try{
    const r=await fetch("/api/settings/select",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:ev.target.value})});
    const d=await r.json();
    if(r.ok&&d.ok){cfgList=d["设置"]["模型"];cfgCur=d["设置"]["当前"];}
    else{alert("切换失败："+(d.error||("HTTP "+r.status)));cfgCur=back;}
  }catch(e){alert("切换失败："+e.message);cfgCur=back;}
  renderPicker();
  if($("#cfgList"))renderCfgList();
};
const ITEM_LIMIT=10;
const expanded=new Set();
async function loadProjects(){
  const rows=await (await fetch("/api/projects")).json();
  const conv=c=>`<div class="conv ${c.kind==="main"?"main":""} ${c.id===cur?"on":""}" data-cid="${esc(c.id)}">
        <span class="q">${esc(c.label)}</span><span class="n">${c.count} 轮</span></div>`;
  $("#list").innerHTML=rows.map(p=>{
    const all=p["对话"]||[{id:p.pid,label:p["对话简称"],count:p["对话数"],kind:"chat"}];
    const chats=all.filter(c=>c.kind!=="item");
    const items=all.filter(c=>c.kind==="item");
    const open=expanded.has(p.pid);
    let show=open?items:items.slice(0,ITEM_LIMIT);
    if(!open&&!show.some(c=>c.id===cur)){
      const hit=items.find(c=>c.id===cur);
      if(hit) show=[hit].concat(items.filter(c=>c.id!==hit.id).slice(0,ITEM_LIMIT-1));
    }
    const more=items.length>ITEM_LIMIT
      ? `<div class="more" data-more="${esc(p.pid)}">${open?"收起事项":`… 更多事项（共 ${items.length} 条）`}</div>` : "";
    return `<div class="proj ${p.pid===cur?"on":""}" data-pid="${esc(p.pid)}">
      <div class="t">${esc(p.标题)}</div>
      ${chats.map(conv).join("")}${show.map(conv).join("")}${more}
    </div>`}).join("");
  const pick=cid=>{if(cur===cid)return;cfgOpen=false;cur=cid;view="chat";lastCount=-1;stick=true;loadDetail(true);loadProjects();loadReqs();};
  $("#list").querySelectorAll(".more").forEach(el=>el.onclick=e=>{
    e.stopPropagation();
    const pid=el.dataset.more;
    expanded.has(pid)?expanded.delete(pid):expanded.add(pid);
    loadProjects();});
  $("#list").querySelectorAll(".conv").forEach(el=>el.onclick=e=>{
    e.stopPropagation(); pick(el.dataset.cid);});
  $("#list").querySelectorAll(".proj").forEach(el=>{
    el.onclick=e=>{
      if(e.target.closest(".conv"))return;
      const p=rows.find(x=>x.pid===el.dataset.pid)||{};
      pick(((p["对话"]||[])[0]||{}).id||el.dataset.pid);
    };
  });
  const total=rows.reduce((n,p)=>n+((p["对话"]||[]).length),0);
  $("#status").textContent="项目 "+rows.length+" 个 · 对话 "+total+" 条 · 刷新 "+new Date().toLocaleTimeString();
  const deep=new URLSearchParams(location.search).get("pid");
  if(deep&&!cur&&(rows.some(p=>p.pid===deep)||
     rows.some(p=>(p["对话"]||[]).some(c=>c.id===deep)))) pick(deep);
}
function reqCls(s){
  s=String(s||"");
  if(s.includes("失败")||s.includes("违规"))return "r-bad";
  if(s.includes("待验证"))return "r-wait";
  if(s.includes("完成")||s.includes("成功")||s==="守住")return "r-ok";
  if(s.includes("执行中")||s.includes("进行中")||s.includes("拦截")||s.includes("触发"))return "r-run";
  return "r-idle";
}
function reqPct(r,c){
  if(c==="r-ok"||c==="r-bad"||c==="r-wait")return 100;
  const p=Number(r["进度"]);
  if(c==="r-run")return Math.min(92,Math.max(28,Math.round((isFinite(p)?p:0)*100)));
  return 6;
}
async function loadReqs(){
  const box=$("#reqList"), st=$("#reqStat");
  if(!cur||cur==="_new"){box.innerHTML='<p class="empty">选择项目后显示每条需求</p>';st.textContent="";return;}
  try{
    const d=await (await fetch("/api/reqs?pid="+encodeURIComponent(cur))).json();
    const rows=d["需求"]||[], c=d["统计"]||{};
    const pg=$("#reqPage");
    if(pg){ if(d["游戏页"]){pg.href=d["游戏页"];pg.style.display="inline";} else {pg.style.display="none";pg.removeAttribute("href");} }
    st.textContent=`完成 ${c["完成"]||0} · 执行中 ${c["执行中"]||0} · 失败 ${c["失败"]||0} · 待验证 ${c["待验证"]||0} · 未执行 ${c["未执行"]||0}`;
    if(!rows.length){box.innerHTML='<p class="empty">等待新一轮需求执行…</p>';return;}
    box.innerHTML=rows.map(r=>{
      const cs=reqCls(r["状态"]), pct=reqPct(r,cs), neg=r["极性"]==="负";
      return `<div class="rq ${cs}${neg?" r-neg":""}${r["子"]?" sub":""}" title="${esc(r["依据"]||"")}">
        <div class="top"><span class="rid">${esc(r.id)}</span>
          <span class="nm">${neg?"负 · ":""}${esc(r["名称"])}</span>
          <span class="stt">${esc(r["状态"])}</span></div>
        <div class="track"><div class="bar" style="width:${pct}%"></div></div></div>`;
    }).join("");
  }catch(e){box.innerHTML=`<p class="err">${esc(e.message)}</p>`}
}
function head(d){
  const m=d["模型"]||""; $("#mode").textContent=(d["模式"]||"")+(m?" · "+m:"");
  return `<div class="rhead"><div><div class="tt">${esc(d["标题"]||d.pid)}</div>
    <div class="sub">${d["事项"]?"事项 · ":""}对话 ${d["对话总数"]} 轮 · 实现块 ${Object.keys(d.blocks).length} 个${d.flow&&d.flow["结论"]?" · "+esc(d.flow["结论"]):""}</div></div>
    <div class="sp"></div>
    <div class="tab ${view==="chat"?"on":""}" data-v="chat">对话</div>
    <div class="tab ${view==="blocks"?"on":""}" data-v="blocks">实现</div>
    <div class="tab ${view==="exec"?"on":""}" data-v="exec">需求执行</div>
    <div class="tab ${view==="create"?"on":""}" data-v="create">需求创建</div></div>`;
}
function threadHtml(d){
  let h="";
  if(d["事项"]&&d["事项"]["说明"])
    h+=`<div class="msg bot"><div><div class="meta">事项说明</div>
      <div class="bub">${esc(d["事项"]["说明"])}</div></div></div>`;
  if(!d.chats.length)return h||`<p class="empty">还没有对话，直接在下面输入框发一条</p>`;
  return h+d.chats.map(c=>c["来源"]==="run"
    ?`<div class="msg bot"><div><div class="meta">运行状态 · ${esc(c.at||"")}</div>
      <div class="bub">${esc(c["回复"])}</div></div></div>`
    :`<div class="msg user"><div><div class="meta">${esc(c.at||"")}</div>
      <div class="bub">${esc(c["提问"])}</div></div></div>
    <div class="msg bot"><div><div class="meta">${esc(c["模型"]||"")} · tokens ${esc((c.usage||{}).total_tokens??"?")}</div>
      <div class="bub">${esc(c["回复"])}</div></div></div>`).join("");
}
function composer(){
  const ph=cur&&cur.includes("/items/")?"针对本事项提问，Enter 发送，Shift+Enter 换行":"输入消息，Enter 发送，Shift+Enter 换行";
  return `<div class="composer"><textarea id="input" placeholder="${ph}"></textarea>
    <div class="crow"><span class="hint" id="hint"></span><button class="send" id="send">发送</button></div>
    <div class="err" id="cerr"></div></div>`;
}
function blocksHtml(d){
  let h=`<div class="blocks">`;
  h+=`<div class="card"><h3>实现块</h3>${Object.keys(d.blocks).map(b=>`<span class="chip">${esc(b)}</span>`).join("")||"（无）"}</div>`;
  h+=Object.entries(d.blocks).map(([b,txt])=>`<details class="card" ${b==="start"?"open":""}>
    <summary><b>${esc(b)}.json</b></summary><pre>${esc(txt)}</pre>
    ${d.md[b]?`<details><summary>${esc(b)}.md</summary><pre>${esc(d.md[b])}</pre></details>`:""}</details>`).join("");
  if(d.md["说明"])h+=`<details class="card" open><summary><b>说明.md</b></summary><pre>${esc(d.md["说明"])}</pre></details>`;
  const o=d["候选执行"]||d["正式执行"];
  if(o)h+=`<div class="card"><h3>run_sim.json</h3><pre>${esc(JSON.stringify(o,null,2))}</pre></div>`;
  if(d.run_md)h+=`<details class="card"><summary><b>run_sim.md</b></summary><pre>${esc(d.run_md)}</pre></details>`;
  return h+`</div>`;
}
function stCls(s){
  s=String(s||"");
  if(s==="完成"||s==="已验证")return "ok";
  if(s==="失败")return "bad";
  if(s==="未完成"||s==="尝试中")return "warn";
  if(s==="模板")return "tpl";
  return "";
}
function stChip(s){return `<span class="st ${stCls(s)}">${esc(s||"未知")}</span>`;}
function vChip(v){
  const s=v||"未验证";
  const c=s==="已验证"?"ok":(s==="验证失败"?"danger":"warn");
  return `<span class="st ${c}">${esc(s)}</span>`;
}
function reqExecHtml(d){
  const q=d["需求"]||{};
  if(!q["有记录"])return `<div class="reqwrap"><p class="empty">暂无需求执行记录</p></div>`;
  const core=q["核心"]||{};
  let h=`<div class="reqwrap">`;
  h+=`<div class="reqcard"><h3>当前信息 · 第 ${esc(q["序号"]||0)} 条</h3><div>${esc(q["信息"]||"")}</div></div>`;
  if(core.id)h+=`<div class="reqcard"><h3>核心需求</h3><b>${esc(core.id)} ${esc(core["名称"]||"")}</b> ${stChip(core["状态"])} ${vChip(core["验证"])}
    <div class="meta">判定：${esc(core["判定"]||"无证据")} · 完成度 ${esc(core["完成度"]??"")} · 验证方式 ${esc(core["验证方式"]||"-")}</div>
    <div>${esc(core["达成标准"]||"")}</div><div class="meta">${esc(core["依据"]||"")}</div></div>`;
  const cal=q["核心校准"]||{};
  if(cal["核心"])h+=`<div class="reqcard"><h3>核心校准</h3>方向：<span class="chip">${esc(cal["方向"]||"")}</span>
    描述方向：<span class="chip">${esc(cal["描述方向"]||"")}</span>
    一致性：${cal["一致"]?'<span class="st ok">一致</span>':'<span class="st danger">不一致</span>'}
    <div class="meta">${esc(cal["依据"]||"")}</div>
    ${(cal["重合词"]||[]).length?`<div class="meta">重合词：${cal["重合词"].map(esc).join("、")}</div>`:""}</div>`;
  const filt=q["筛选"]||{};
  const rm=filt["移除"]||[];
  const uv=filt["未验证"]||[];
  h+=`<div class="reqcard"><h3>需求筛选</h3>本轮移除 <b>${rm.length}</b> 条 · 未验证 <b>${uv.length}</b> 条 · 生成需求 ${esc(filt["生成需求数"]??0)} 条 · 需求总数 ${esc(filt["需求总数"]??0)}
    ${rm.length?`<table class="reqtable"><tr><th>ID</th><th>需求</th><th>原因</th></tr>`+
      rm.map(x=>`<tr><td>${esc(x.id)}</td><td>${esc(x["名称"]||"")}</td><td>${esc(x["原因"]||"")}</td></tr>`).join("")+`</table>`
      :`<div class="meta">本轮没有移除验证失败的需求</div>`}
    ${uv.length?`<table class="reqtable"><tr><th>ID</th><th>未验证需求</th><th>待验证场景</th></tr>`+
      uv.map(x=>`<tr><td>${esc(x.id)}</td><td>${esc(x["名称"]||"")}</td><td>${esc(x["场景"]||"等待实机信息")}</td></tr>`).join("")+`</table>`
      :`<div class="meta">生成需求均已验证</div>`}</div>`;
  const sim=q["模拟验证"]||[];
  if(sim.length)h+=`<div class="reqcard"><h3>模拟验证</h3><div class="meta">用特定场景确认负相关、执行错误修复、需求相互作用</div>
    <table class="reqtable"><tr><th>ID</th><th>需求</th><th>类型</th><th>场景</th><th>命中</th></tr>`+
    sim.map(x=>`<tr><td>${esc(x.id)}</td><td>${esc(x["名称"]||"")}</td><td>${esc(x["类型"]||"")}</td><td>${esc(x["场景"]||"")}</td><td>${(x["命中"]||[]).map(esc).join("、")}</td></tr>`).join("")+`</table></div>`;
  h+=`<div class="reqcard"><h3>需求池</h3><table class="reqtable"><tr><th>ID</th><th>需求</th><th>层级</th><th>相关性</th><th>验证</th><th>状态</th><th>依据</th></tr>`+
    (q["需求"]||[]).map(r=>`<tr><td>${esc(r.id)}</td><td>${esc(r["名称"]||"")}${r["实例化"]?' <span class="st tpl">模板</span>':""}</td>
      <td>${esc(r["层级名"]||"")}</td><td>${esc(r["相关性"]||"")}</td><td title="${esc(r["验证依据"]||"")}">${vChip(r["验证"])}${r["验证方式"]?`<div class="meta">${esc(r["验证方式"])}</div>`:""}</td><td>${stChip(r["状态"])}</td><td>${esc(r["依据"]||"")}</td></tr>`).join("")+
    `</table></div>`;
  const insts=q["实例"]||[];
  if(insts.length){
    h+=`<div class="reqcard"><h3>需求实例</h3>`+insts.slice().reverse().map(x=>{
      const cls=x["状态"]==="完成"?"ok":(x["状态"]==="失败"||x["危险"])?"danger":"";
      return `<div class="inst ${cls}"><b>${esc(x.id)}</b> ${esc(x["名称"]||"")} ${stChip(x["状态"])}
        <div class="meta">目标 ${esc(x["目标"]||"-")} · 尝试 ${esc(x["尝试"]||0)} · ${esc(x["依据"]||"")}</div></div>`;
    }).join("")+`</div>`;
  }
  const nx=q["下一步"]||{};
  if(nx.id)h+=`<div class="reqcard"><h3>下一步</h3><b>${esc(nx.id)}</b> ${esc(nx["名称"]||"")} ${stChip(nx["状态"])}</div>`;
  return h+`</div>`;
}
function reqCreateHtml(d){
  const q=d["需求"]||{};
  if(!q["有记录"])return `<div class="reqwrap"><p class="empty">暂无需求创建记录</p></div>`;
  const c=q["创建"]||{};
  let h=`<div class="reqwrap">`;
  h+=`<div class="reqcard"><h3>创建通道</h3>本次触发：${c["触发"]?'<span class="st warn">是</span>':'<span class="st">否</span>'}
    ${c["场景"]?`<span class="chip">${esc(c["场景"])}</span>`:""}
    <div class="meta">${(c["原因"]||[]).map(esc).join("；")||"暂无触发原因"}</div></div>`;
  const init=c["初始建立"]||[];
  if(init.length)h+=`<div class="reqcard"><h3>项目开始时建立</h3><div>`+init.map(r=>`<span class="chip">${esc(r.id)} ${esc(r["名称"]||"")}</span>`).join("")+`</div></div>`;
  const wait=c["待分析"]||[];
  if(wait.length)h+=`<div class="reqcard"><h3>待分析需求实例</h3>`+wait.map(x=>`<div class="inst"><b>${esc(x.id)}</b> ${esc(x["名称"]||"")}
    <span class="st">${esc(x["状态"]||"")}</span><div class="meta">模板 ${esc(x["模板"]||"-")} · ${esc(x["依据"]||"")}</div></div>`).join("")+`</div>`;
  const news=c["新需求"]||[];
  h+=`<div class="reqcard"><h3>本次生成</h3>`+(news.length?news.map(r=>`<div class="inst"><b>${esc(r.id)}</b> ${esc(r["名称"]||"")}
    <div class="meta">${esc(r["说明"]||r["依据"]||"")}</div></div>`).join(""):`<div class="meta">无</div>`)+`</div>`;
  const ok=c["通过"]||[], bad=c["淘汰"]||[];
  h+=`<div class="reqcard"><h3>校验</h3>`+
    (ok.length?`<div>通过：${ok.map(r=>`<span class="chip">${esc(r.id)} ${esc(r["名称"])}</span>`).join("")}</div>`:"")+
    (bad.length?`<div>淘汰：${bad.map(r=>`<span class="chip">${esc(r.id)} ${esc(r["名称"])}</span>`).join("")}</div>`:"")+
    (!ok.length&&!bad.length?`<div class="meta">暂无</div>`:"")+`</div>`;
  const cross=c["跨项目"]||[];
  if(cross.length)h+=`<div class="reqcard"><h3>跨项目需求匹配</h3>`+cross.map(x=>`<div class="inst"><b>${esc(x["项目"]||"")}</b> ${esc(x["需求"]||"")}
    <div class="meta">重合：${esc(x["重合"]||"")}</div></div>`).join("")+`</div>`;
  const gen=q["生成需求"]||[];
  if(gen.length)h+=`<div class="reqcard"><h3>内部 / 生成需求</h3>`+gen.map(r=>`<div class="inst"><b>${esc(r.id)}</b> ${esc(r["名称"]||"")}
    <span class="st">${esc(r["标注"]||r["相关性"]||"")}</span>
    <div class="meta">上级 ${esc(r["上级需求"]||"-")} · ${esc(r["说明"]||"")}</div></div>`).join("")+`</div>`;
  const hist=q["历史"]||[];
  if(hist.length)h+=`<div class="reqcard"><h3>创建记录</h3><table class="reqtable"><tr><th>序号</th><th>信息</th><th>触发</th><th>场景</th><th>生成</th></tr>`+
    hist.map(x=>{const cc=x["创建"]||{};return `<tr><td>${esc(x["序号"]||"")}</td><td>${esc((x["信息"]||"").slice(0,90))}</td>
      <td>${cc["触发"]?"是":"否"}</td><td>${esc(cc["场景"]||"-")}</td><td>${(cc["新需求"]||[]).map(r=>esc(r.id)).join("、")||"-"}</td></tr>`}).join("")+
    `</table></div>`;
  return h+`</div>`;
}
function reqHtml(d,kind){return kind==="exec"?reqExecHtml(d):reqCreateHtml(d);}
function mount(){
  if(!detail)return;
  const body=view==="chat"?`<div class="thread" id="thread">${threadHtml(detail)}</div>${composer()}`
    :view==="blocks"?`<div class="thread blocks" id="thread">${blocksHtml(detail)}</div>`
    :`<div class="thread" id="thread">${reqHtml(detail,view)}</div>`;
  const r=$("#right"); r.innerHTML=head(detail)+body;
  r.querySelectorAll(".tab").forEach(el=>el.onclick=()=>{
    view=el.dataset.v; lastCount=detail["对话总数"]; mount();});
  if(view==="chat")bindComposer();
  if(view==="chat"&&stick){const t=$("#thread"); t.scrollTop=t.scrollHeight;}
}
function bindComposer(){
  const ta=$("#input"), btn=$("#send");
  btn.onclick=send; ta.onkeydown=e=>{if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();send();}};
  ta.focus();
}
async function send(){
  const ta=$("#input"); if(!ta||sending)return;
  const msg=ta.value.trim(); if(!msg)return;
  sending=true; ta.value=""; ta.disabled=true; $("#send").disabled=true;
  $("#hint").textContent="发送中…"; $("#cerr").textContent="";
  try{
    const r=await fetch("/api/chat",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({pid:cur,message:msg})});
    const o=await r.json();
    if(!r.ok)throw new Error(o.error||"发送失败");
    if(o.pid&&o.pid!==cur){cur=o.pid;detail=null;await loadProjects();await loadDetail(true);await loadReqs();}
    else await loadDetail(true);
  }catch(e){$("#cerr").textContent=e.message; $("#hint").textContent="";}
  sending=false;
  if($("#input")){$("#input").disabled=false; $("#send").disabled=false; $("#input").focus();}
}
async function loadDetail(force){
  if(!cur||cur==="_new"||(cfgOpen&&!force))return;
  try{
    const d=await (await fetch("/api/project?pid="+encodeURIComponent(cur))).json();
    const changed=!detail||detail["对话总数"]!==d["对话总数"]||
      ((detail["需求"]||{})["更新时间"]||"")!==((d["需求"]||{})["更新时间"]||"");
    detail=d;
    if(force||!$("#thread")){mount();return;}
    if(changed){
      if(view==="chat")$("#thread").innerHTML=threadHtml(detail); else {mount();return;}
      const t=$("#thread");
      if(stick||t.scrollHeight-t.scrollTop-t.clientHeight<120)t.scrollTop=t.scrollHeight;
    }
  }catch(e){$("#right").innerHTML=`<p class="err">${esc(e.message)}</p>`}
}
document.addEventListener("scroll",()=>{},true);
setInterval(async()=>{await loadProjects(); if(cur&&!sending&&!cfgOpen) await loadDetail(false); if(cur) await loadReqs();},3000);
loadProjects();
loadCfg();
</script></body></html>"""


def _info_ticker() -> None:
    """后台巡检：信息获取到期才重采；有更新的项目逐个交给项目调配（一次一个）。"""
    from simple.req_info import collect as info_collect
    from simple.req_dispatch import next_one
    while True:
        try:
            info_collect()
        except Exception:                                      # noqa: BLE001
            pass
        try:
            next_one()
        except Exception:                                      # noqa: BLE001
            pass
        time.sleep(5)


def main() -> int:
    global MODE, MODEL_NAME
    ap = argparse.ArgumentParser(description="cell_speak 本地对话台")
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--mode", default="gpt_api", choices=("dsh", "gpt_api", "local"))
    a = ap.parse_args()
    MODE = a.mode
    try:
        llm = _llm()
        llm.set_mode(MODE)
        MODEL_NAME = llm._gpt_cfg()[2] if MODE == "gpt_api" else llm.QWEN_MODEL
    except Exception as e:                                      # noqa: BLE001
        print("模型通道初始化失败：%s: %s" % (type(e).__name__, e))
    try:
        _apply_settings(_settings())
    except Exception as e:                                      # noqa: BLE001
        print("读取模型设置失败：%s: %s" % (type(e).__name__, e))
    threading.Thread(target=_info_ticker, daemon=True).start()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print("cell_speak 对话台: http://%s:%d  模式=%s 模型=%s  (Ctrl+C 退出)"
          % (a.host, a.port, MODE, MODEL_NAME or "?"))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
