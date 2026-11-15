# -*- coding: utf-8 -*-
"""cellkit.llm —— cell_speak 的公共设施（只依赖标准库）。

提供：
* ``chat`` / ``ask_json``：调 qwen；``CELL_LLM_MODE=dsh`` 走 DSH Agent 会话，
  ``gpt_api`` 直接连 OpenAI 兼容接口（默认 DashScope Qwen，不经过 DSH）；
* 项目目录口径：``data/<pid>/project.json`` + 五块（可放 ``模拟模式/`` /
  ``操作模式/`` 子目录，未分模式时在项目根目录，形如 ``data/<pid>/<block>.json|.md``）；
* ``context_text``：把已生成的上游块摊成「键：值」，给下游块的提示词当上下文；
* ``save_block``：把某块结果落成 ``.json``（结构化）与 ``.md``（文字说明）。

约定：这里只做**文字描述**的生成与存取，不生成、不校验可执行代码。
"""
from __future__ import annotations

import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: 仓库根 / 产物根（本文件在 cell_speak/cellkit/ 下）
ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

#: 模型通道：默认走本地 DSH（dsh-web-service 的 OpenAI 兼容端点，免费用；
#: 设 QWEN_BASE_URL / QWEN_MODEL / DASHSCOPE_API_KEY 可切回云端）
QWEN_API_KEY = os.environ.get("DASHSCOPE_API_KEY") or "ollama"
QWEN_BASE_URL = os.environ.get("QWEN_BASE_URL") or "http://127.0.0.1:3080/api/v1"
QWEN_MODEL = os.environ.get("QWEN_MODEL") or "qwen3:8b-16k"
#: 本地模型的思考过程会把正文挤空，默认让它别思考；云端不传这个字段
QWEN_REASONING = os.environ.get("QWEN_REASONING") or (
    "none" if ("127.0.0.1" in QWEN_BASE_URL or "localhost" in QWEN_BASE_URL) else "")
QWEN_TIMEOUT = 600

#: DSH 真会话通道：设了 ``DSH_PROJECT`` 就走 /api/session.create + /api/v1/sessions/<id>/prompt，
#: 对话会真实出现在 Web DSH 对应项目下；失败自动回落到 OpenAI 兼容通道。
DSH_BASE = os.environ.get("DSH_BASE") or "http://127.0.0.1:3080"
DSH_PROJECT = os.environ.get("DSH_PROJECT") or ""
DSH_TITLE = os.environ.get("DSH_TITLE") or ""
DSH_PRESET = os.environ.get("DSH_PRESET") or "minimal"
DSH_SESSIONS: Dict[Tuple[str, str], str] = {}

#: 通道开关：``dsh`` = 走 DSH Agent 会话（/sessions/<id>/prompt）；
#: ``gpt_api`` = 直接连 OpenAI 兼容接口（默认 DashScope Qwen），不经过 DSH、不起 Agent；
#: 该模式的对话记在 data/<pid>/tmp/llm_chats.jsonl。
LLM_MODE = os.environ.get("CELL_LLM_MODE") or "dsh"
#: ``set_mode("local")`` 打开的进程内本地开关；切回 ``gpt_api`` / ``dsh`` 会自动关闭，
#: 不会污染同进程里的线上 Qwen 调用。外部环境变量 ``CELL_LLM_LOCAL=1`` 仍然优先。
LOCAL_MODE = False


def set_mode(mode: str = "dsh") -> str:
    """切模型通道：``dsh`` / ``gpt_api``（线上 Qwen）/ ``local``（本地 Ollama）。

    ``local`` 等价于 ``gpt_api`` + 本地端点，不需要云端 key；
    再切回 ``gpt_api`` 或 ``dsh`` 就恢复线上配置，两套互不影响。
    """
    global LLM_MODE, LOCAL_MODE
    m = str(mode or "").strip().lower()
    if m in ("local", "ollama", "gpt_api_local"):
        LOCAL_MODE = True
        LLM_MODE = "gpt_api"
    else:
        LOCAL_MODE = False
        LLM_MODE = "gpt_api" if m in ("gpt_api", "gpt-api", "api") else "dsh"
    return LLM_MODE


def use_project(pid: str, title: str = "") -> None:
    """后续 ``chat/ask_json`` 都挂到 ``pid`` 对应的 DSH 项目会话下。

    设 ``CELL_NO_DSH=1`` 时不挂会话，直接走 ``QWEN_BASE_URL`` 的 OpenAI 兼容端点
    （例如本地 Ollama），避免会话模型仍指向云端付费模型。
    """
    if os.environ.get("CELL_NO_DSH"):
        return
    global DSH_PROJECT, DSH_TITLE
    DSH_PROJECT = str(pid or "").strip()
    DSH_TITLE = str(title or "").strip()


def set_title(title: str = "") -> None:
    """只换当前 DSH 会话标题（同一项目内按块 / 按步骤分会话，Web 端不混成一锅）。"""
    global DSH_TITLE
    DSH_TITLE = str(title or "").strip()


def _post_json(url: str, payload: Dict[str, Any], timeout: int = 30) -> Dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        obj = json.loads(r.read().decode("utf-8"))
    return obj if isinstance(obj, dict) else {}


def _dsh_rpc(method: str, payload: Dict[str, Any], timeout: int = 30) -> Dict[str, Any]:
    obj = _post_json(DSH_BASE.rstrip("/") + "/api/" + method,
                     {"type": "client-request", "rpcId": uuid.uuid4().hex,
                      "method": method, "payload": payload}, timeout)
    res = obj.get("result") or {}
    if not res.get("ok", True):
        raise RuntimeError("DSH %s 失败：%s" % (method, res.get("error")))
    return res.get("value") or {}


def _dsh_workspace(pid: str) -> Dict[str, Any]:
    with urllib.request.urlopen(DSH_BASE.rstrip("/") + "/api/v1/workspaces",
                                timeout=15) as r:
        got = json.loads(r.read().decode("utf-8"))
    rows = (got if isinstance(got, dict) else {}).get("data") or {}
    rows = rows.get("workspaces") if isinstance(rows, dict) else rows
    for w in rows or []:
        if str(w.get("title") or "").strip() == pid:
            return w
    # 新项目还没有 workspace：按项目目录自动建一个，Web DSH 里就能看到这个项目
    d = project_dir(pid)
    d.mkdir(parents=True, exist_ok=True)
    ws = _dsh_rpc("workspace.create", {"title": pid, "path": str(d)})
    obj = ws.get("workspace") if isinstance(ws.get("workspace"), dict) else ws
    if isinstance(obj, dict) and not obj.get("id") and obj.get("workspaceId"):
        obj["id"] = obj.get("workspaceId")
    if isinstance(obj, dict) and obj.get("id"):
        return obj
    raise RuntimeError("DSH 里没有项目 %s 的 workspace" % pid)


def _dsh_session(pid: str, title: str, fresh: bool = False) -> str:
    # 一个项目固定复用同一个 DSH 会话：标题只决定首次创建时的显示名，
    # 避免每次换标题都新建一个 Agent（会话太多时旧会话会变成 not active）。
    key = (pid, "")
    cache = project_dir(pid) / "tmp" / "dsh_session.json"
    if fresh:
        DSH_SESSIONS.pop(key, None)
        try:
            cache.unlink()
        except Exception:                                       # noqa: BLE001
            pass
    elif key in DSH_SESSIONS:
        return DSH_SESSIONS[key]
    else:
        old = str((read_json(cache) or {}).get("id") or "")
        if old:
            DSH_SESSIONS[key] = old
            return old
    ws = _dsh_workspace(pid)
    # 优先复用该项目下已有的空闲会话；fresh 时跳过（旧会话可能已被 DSH 回收）
    if not fresh:
        try:
            items = (_dsh_rpc("session.list", {"workspaceId": ws.get("id")}) or {}).get("items") or []
            want = str(project_dir(pid)).replace("\\", "/").lower().rstrip("/")
            cand = [i for i in items
                    if str(i.get("cwd") or "").replace("\\", "/").lower().rstrip("/") == want
                    and not i.get("running")]
            if cand:
                latest = max(cand, key=lambda x: float(x.get("updatedAt") or 0))
                sid = str(latest.get("sessionId") or "")
                if sid:
                    DSH_SESSIONS[key] = sid
                    try:
                        write_json(cache, {"id": sid, "at": now()})
                    except Exception:                           # noqa: BLE001
                        pass
                    return sid
        except Exception:                                       # noqa: BLE001
            pass
    sid = str(_dsh_rpc("session.create", {"workspaceId": ws.get("id"),
                                          "agentPreset": DSH_PRESET}).get("sessionId") or "")
    if not sid:
        raise RuntimeError("DSH 创建会话没返回 sessionId")
    if title:
        try:
            _dsh_rpc("session.rename", {"sessionId": sid, "title": title})
        except Exception:                                       # noqa: BLE001
            pass
    DSH_SESSIONS[key] = sid
    try:
        write_json(cache, {"id": sid, "at": now()})
    except Exception:                                           # noqa: BLE001
        pass
    return sid


def _dsh_chat(system: str, user: str, *, title: str = "",
              timeout: int = QWEN_TIMEOUT, fresh: bool = False) -> Tuple[str, Dict[str, Any]]:
    pid = DSH_PROJECT
    sid = _dsh_session(pid, title or DSH_TITLE or "LLM调用", fresh=fresh)
    prompt = (str(system or "").strip() + "\n\n" + str(user or "").strip()).strip()
    # 刚建好的会话 Agent 启动要 30 秒上下：`not active` 一直等到 90 秒为止
    deadline = time.time() + 90
    attempt = 0
    while True:
        try:
            obj = _post_json(DSH_BASE.rstrip("/") + "/api/v1/sessions/%s/prompt" % sid,
                             {"prompt": prompt, "timeoutMs": max(60000, int(timeout) * 1000)},
                             timeout=int(timeout) + 30)
            break
        except Exception as e:                                   # noqa: BLE001
            msg = str(e)
            if "not active" in msg and time.time() < deadline:
                attempt += 1
                time.sleep(6)
                continue
            raise
    data = obj.get("data") or {}
    text = str(data.get("content") or "").strip()
    if not text:
        raise RuntimeError("DSH 会话 %s 没有返回正文" % sid)
    return text, (data.get("usage") or {})


#: 块的显示名（渲染与上下文里用）
LABELS = {
    "environment": "环境描述",
    "finish": "目标与需求",
    "start": "判断",
    "action": "操作",
    "data": "模拟信息",
    "data_spec": "模拟数据规格",
    "real_check": "真实性校验",
    "repair": "需求补齐记录",
    "gap": "缺口评估",
    "get_data": "模拟数据（随机生成）",
    "run_sim": "模拟执行",
    "start_action_finish": "开始·动作·结束总览",
    "harness": "失败兜底",
    "monitor": "跨项目监控",
    "expansion": "模块扩展",
    "dispatch": "项目调配",
    "real_exec": "现实执行",
    "subreq": "分需求执行",
}

#: 当前记账项目：读写项目文件时自动绑定；调模型后按它记 tokens
CURRENT_PID = ""
#: 最近一次模型调用的用量（save_block 会写进该块 _meta.tokens）
LAST_USAGE: Dict[str, Any] = {}
LAST_PID = ""


def bind(pid: str) -> str:
    """显式指定当前项目（跨项目操作时用，避免把 token 记到别的项目）。"""
    global CURRENT_PID
    CURRENT_PID = str(pid or "")
    return CURRENT_PID


def stamp_tokens(obj: Dict[str, Any]) -> Dict[str, Any]:
    """把最近一次调用的 token 用量盖到 ``_meta.tokens``（扩展合并后落盘时用）。"""
    if LAST_USAGE and isinstance(obj.get("_meta"), dict):
        obj["_meta"]["tokens"] = dict(LAST_USAGE)
    return obj


def _log(usage: Dict[str, Any], model: str, search: bool) -> None:
    """把一次模型调用的 token 用量记进 ``data/<pid>/tokens.json``。"""
    global LAST_USAGE, LAST_PID
    tok = {"提示": int(usage.get("prompt_tokens") or 0),
           "生成": int(usage.get("completion_tokens") or 0),
           "总": int(usage.get("total_tokens") or 0)}
    LAST_USAGE = {**tok, "model": str(model or QWEN_MODEL),
                  "search": bool(search), "at": now()}
    pid = CURRENT_PID
    LAST_PID = pid
    if not pid:
        return
    p = project_dir(pid) / "tokens.json"
    obj = read_json(p) or {}
    rows = obj.get("记录") if isinstance(obj.get("记录"), list) else []
    rows.append({"序号": len(rows) + 1, **LAST_USAGE})
    total = obj.get("合计") if isinstance(obj.get("合计"), dict) else {}
    obj["_meta"] = {"pid": pid, "updated_at": now()}
    obj["合计"] = {"调用": int(total.get("调用") or 0) + 1,
                   "提示": int(total.get("提示") or 0) + tok["提示"],
                   "生成": int(total.get("生成") or 0) + tok["生成"],
                   "总": int(total.get("总") or 0) + tok["总"]}
    obj["记录"] = rows
    write_json(p, obj)


# ------------------------------------------------------------------ 小工具
def now() -> str:
    """当前时间（本地时区，秒级）。"""
    return time.strftime("%Y-%m-%d %H:%M:%S")


def slug(text: str) -> str:
    """把输入的一句话变成可做目录名的 pid（保留中文，去掉 Windows 非法字符）。"""
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(text or "").strip())
    s = re.sub(r"\s+", "_", s)
    s = s.strip("._ ")
    if not s:
        s = "project_" + time.strftime("%Y%m%d_%H%M%S")
    return s[:60]


def read_json(path: Any) -> Dict[str, Any]:
    """读 JSON 对象；读不到 / 不是对象回 {}。"""
    try:
        obj = json.loads(Path(path).read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:                                            # noqa: BLE001
        return {}


def write_json(path: Any, obj: Any) -> Path:
    """写 JSON（UTF-8、缩进 2、中文不转义）。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def write_text(path: Any, text: str) -> Path:
    """写 UTF-8 文本（自动建目录）。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(str(text), encoding="utf-8")
    return p


def parse_args(argv: List[str]) -> Tuple[List[str], Dict[str, str]]:
    """极简参数解析：位置参数 + ``--key value`` / ``--key=value`` / ``--flag``。"""
    pos: List[str] = []
    opts: Dict[str, str] = {}
    i = 1
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            if "=" in a:
                k, v = a.split("=", 1)
                opts[k] = v
            elif i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                opts[a] = argv[i + 1]
                i += 1
            else:
                opts[a] = "1"
        else:
            pos.append(a)
        i += 1
    return pos, opts


def require(obj: Dict[str, Any], keys: Sequence[str]) -> List[str]:
    """检查必需键（返回问题清单，空 = 合格）。"""
    return ["缺字段 %s" % k for k in keys if k not in obj]


# ------------------------------------------------------------------ 项目目录
def project_dir(pid: str) -> Path:
    bind(pid)
    return DATA / str(pid)


def project_json(pid: str) -> Path:
    return project_dir(pid) / "project.json"


# 五块可以分模式存放：模拟模式（environment / data）、操作模式（start / action / finish）。
# 模式目录存在时优先用它；不存在就仍然读写项目根目录（兼容旧项目）。
MODE_DIRS = {"模拟模式": ("environment", "data"),
             "操作模式": ("start", "action", "finish")}


def _block_dir(pid: str, block: str) -> Path:
    root = project_dir(pid)
    for name, blocks in MODE_DIRS.items():
        if block in blocks and (root / name).is_dir():
            return root / name
    return root


def block_json(pid: str, block: str) -> Path:
    return _block_dir(pid, block) / ("%s.json" % block)


def block_md(pid: str, block: str) -> Path:
    return _block_dir(pid, block) / ("%s.md" % block)


def block_of_file(name: str) -> str:
    """把 ``finish.json`` / ``finish.md`` 这类文件名映射回块名；不是块返回空串。"""
    s = str(name or "").strip().replace("\\", "/").rsplit("/", 1)[-1]
    for ext in (".json", ".md"):
        if s.lower().endswith(ext):
            s = s[: -len(ext)]
            break
    for blocks in MODE_DIRS.values():
        if s in blocks:
            return s
    return ""


def ensure_project(pid: str, utterance: str = "") -> Dict[str, Any]:
    """确保 ``data/<pid>/project.json`` 存在，返回项目对象。

    ``utterance`` 是用户输入（一句话或一段对话）；为空时沿用已存的那句。
    第一次创建会写入 ``created_at``；每次都更新 ``updated_at``。
    """
    pid = str(pid or "").strip()
    if not pid:
        raise ValueError("没有 pid")
    p = project_json(pid)
    old = read_json(p)
    utt = str(utterance or "").strip()
    if not utt:
        utt = str(old.get("utterance") or "").strip()
    if not utt:
        raise ValueError("项目 %s 还没有输入：请传一句话/一段对话" % pid)
    obj: Dict[str, Any] = dict(old)
    obj.update({"pid": pid, "utterance": utt})
    if not obj.get("name"):
        obj["name"] = utt
    if not obj.get("created_at"):
        obj["created_at"] = now()
    obj["updated_at"] = now()
    write_json(p, obj)
    return obj


# ------------------------------------------------------------------ 模型通道
def _local_forced() -> bool:
    """进程内 local 开关或外部环境变量，任一打开就算强制本地。"""
    return LOCAL_MODE or os.environ.get("CELL_LLM_LOCAL") == "1"


def _is_local(base: str) -> bool:
    """端点是否在本机（本地 Ollama / DSH 都没有云端联网检索参数）。"""
    if _local_forced():
        return True
    b = str(base or "").lower()
    return any(h in b for h in ("127.0.0.1", "localhost", "0.0.0.0", "[::1]"))


def active_base() -> str:
    """当前实际会请求的端点（探活 / 展示用）。"""
    if LLM_MODE == "gpt_api":
        return _gpt_cfg()[0]
    return DSH_BASE if DSH_PROJECT else QWEN_BASE_URL


def _gpt_cfg() -> Tuple[str, str, str]:
    """直连 gpt_api 的配置：环境变量优先，其次读本机 ``finish_check/config.local.json``。

    ``set_mode("local")`` 或 ``CELL_LLM_LOCAL=1`` 时强制走本地 OpenAI 兼容端点
    （默认 Ollama ``http://127.0.0.1:11434/v1``），不需要云端 key；
    没开本地开关时仍按原来的 DashScope 配置走，两套兼容。
    """
    base = os.environ.get("GPT_API_BASE") or ""
    key = os.environ.get("DASHSCOPE_API_KEY") or os.environ.get("GPT_API_KEY") or ""
    model = os.environ.get("CELL_GPT_MODEL") or ""
    if _local_forced():
        base = base or os.environ.get("CELL_LOCAL_BASE") or "http://127.0.0.1:11434/v1"
        return (base, key or "ollama", model or QWEN_MODEL)
    if _is_local(base):
        # GPT_API_BASE 显式指到本机：不读云端配置，模型默认用本地写法
        return (base, key or "ollama", model or QWEN_MODEL)
    for p in (ROOT / "finish_check" / "config.local.json",
              ROOT.parent / "cells" / "finish_check" / "config.local.json"):
        if base and key and model:
            break
        if not p.exists():
            continue
        try:
            llm = (read_json(p) or {}).get("llm") or {}
        except Exception:                                       # noqa: BLE001
            continue
        base = base or str(llm.get("base_url") or "")
        key = key or str(llm.get("api_key") or "")
        model = model or str(llm.get("model") or "")
    return (base or "https://dashscope.aliyuncs.com/compatible-mode/v1",
            key, model or "qwen-plus")


def _direct_model(model: str = "", base: str = "") -> str:
    """直连可用的模型名：本地端点保留原名；云端去掉带 ``:`` / ``/`` 的本地写法。"""
    m = str(model or "").strip()
    if _is_local(base):
        return m
    return "" if (":" in m or "/" in m) else m


#: 本地联网：直接抓公开搜索结果页，把摘要注入提示词（不依赖模型的 enable_search）
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
_SEARCH_TIMEOUT = 12
_SEARCH_LIMIT = 4


def _plain(s: Any) -> str:
    s = re.sub(r"<[^>]+>", "", str(s or ""))
    s = html.unescape(s)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _fetch_text(url: str) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": _UA,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    with urllib.request.urlopen(req, timeout=_SEARCH_TIMEOUT) as r:
        raw = r.read()
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _search_query(user: str) -> str:
    """从提问里取一句可搜索的查询，避免把整段 JSON / 日志当关键词。"""
    s = str(user or "")
    for line in s.splitlines():
        t = line.strip()
        if len(t) >= 8 and not t.startswith(("{", "[", "}", "]", '"')):
            t = re.split(r"只输出|输出\s*\{|\{", t)[0]
            t = re.sub(r"(是什么|怎么样|怎么|如何|有哪些|为什么|多少|吗|呢|？|\?)", " ", t)
            return _plain(t)[:120]
    return _plain(re.sub(r'[{}"\[\],]', " ", s))[:160]


def _xml_tag(block: str, tag: str) -> str:
    m = re.search(r"<%s>(.*?)</%s>" % (tag, tag), block, re.S)
    s = m.group(1) if m else ""
    return s.replace("<![CDATA[", "").replace("]]>", "")


def _anchor_results(text: str, href_base: str = "",
                    snippet_re: str = "") -> List[Dict[str, str]]:
    """从搜索结果页抽 h3 标题链接，snippet 按页面常见 class 尽量对齐。"""
    anchors = list(re.finditer(
        r'<h3[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
        text, re.S))[:_SEARCH_LIMIT]
    snips = re.findall(snippet_re, text, re.S) if snippet_re else []
    out = []
    for i, m in enumerate(anchors):
        url = html.unescape(m.group(1))
        if url.startswith("//"):
            url = "https:" + url
        elif url.startswith("/") and href_base:
            url = href_base + url
        title = _plain(m.group(2))
        if not title:
            continue
        snip = _plain(snips[i]) if i < len(snips) else ""
        if not snip:
            # 页面 class 变了也有摘要：取标题后面一小段纯文本
            snip = _plain(text[m.end():m.end() + 400])[:160]
        out.append({"title": title, "url": url, "snippet": snip})
    return out


def _search_baidu(query: str) -> List[Dict[str, str]]:
    text = _fetch_text("https://www.baidu.com/s?wd=" + urllib.parse.quote(query))
    return _anchor_results(
        text, "https://www.baidu.com",
        r'class="[^"]*(?:c-abstract|content-right)[^"]*"[^>]*>(.*?)</(?:div|span)>')


def _search_sogou(query: str) -> List[Dict[str, str]]:
    text = _fetch_text("https://www.sogou.com/web?query=" +
                       urllib.parse.quote(query))
    return _anchor_results(
        text, "https://www.sogou.com",
        r'class="[^"]*(?:star-wiki|str_info|text-layout|space-txt)[^"]*"[^>]*>'
        r'(.*?)</(?:div|p|span)>')


def _search_so360(query: str) -> List[Dict[str, str]]:
    text = _fetch_text("https://www.so.com/s?q=" + urllib.parse.quote(query))
    return _anchor_results(
        text, "https://www.so.com",
        r'class="[^"]*(?:res-desc|res-list|summary)[^"]*"[^>]*>(.*?)</(?:p|div|span)>')


def _search_bing(query: str) -> List[Dict[str, str]]:
    """Bing RSS：结构稳定、不需要 key，作为中文搜索源失败后的兜底。"""
    text = _fetch_text("https://www.bing.com/search?q=" +
                       urllib.parse.quote(query) + "&format=rss")
    out = []
    for block in re.findall(r"<item>(.*?)</item>", text, re.S)[:_SEARCH_LIMIT]:
        title = _plain(_xml_tag(block, "title"))
        if not title:
            continue
        out.append({"title": title,
                    "url": _plain(_xml_tag(block, "link")),
                    "snippet": _plain(_xml_tag(block, "description"))})
    return out


def _search_ddg(query: str) -> List[Dict[str, str]]:
    text = _fetch_text("https://html.duckduckgo.com/html/?q=" +
                       urllib.parse.quote(query))
    anchors = list(re.finditer(
        r'<a[^>]+class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
        text, re.S))
    snips = re.findall(
        r'<a[^>]+class="result__snippet"[^>]*>(.*?)</a>', text, re.S)
    out = []
    for i, m in enumerate(anchors[:_SEARCH_LIMIT]):
        url = html.unescape(m.group(1))
        if "uddg=" in url:
            try:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                url = (qs.get("uddg") or [url])[0]
            except Exception:                                   # noqa: BLE001
                pass
        title = _plain(m.group(2))
        if not title:
            continue
        out.append({"title": title,
                    "url": url,
                    "snippet": _plain(snips[i]) if i < len(snips) else ""})
    return out


def _web_search(query: str) -> List[Dict[str, str]]:
    """本地 LLM 的联网兜底：百度 → 搜狗 → 360 → Bing RSS → DDG。"""
    q = re.sub(r"\s+", " ", str(query or "")).strip()
    if not q:
        return []
    for fn in (_search_baidu, _search_sogou, _search_so360,
               _search_bing, _search_ddg):
        try:
            rows = fn(q)
        except Exception:                                       # noqa: BLE001
            rows = []
        if rows:
            return rows
    return []


def _with_search(user: str) -> str:
    """把检索结果注入提问；检索不到就原样返回。"""
    q = _search_query(user)
    rows = _web_search(q)
    if not rows:
        return user
    lines = ["【联网检索结果】查询：%s" % q]
    for i, r in enumerate(rows, 1):
        lines.append("%d. %s\n   %s\n   %s" % (
            i, r["title"], r["snippet"], r["url"]))
    lines.append("引用时注明来源；检索结果不足就直接说明，不要编造。")
    return "\n".join(lines) + "\n\n【原始任务】\n" + user


def _direct_chat(system: str, user: str, *, model: str = "",
                 temperature: float = 0.4, max_tokens: int = 6000,
                 timeout: int = QWEN_TIMEOUT, search: bool = False) -> Tuple[str, Dict[str, Any]]:
    """真·直连 OpenAI 兼容接口（云端 Qwen 或本地 Ollama），不经过 DSH、不起 Agent。"""
    base, key, cfg_model = _gpt_cfg()
    local = _is_local(base)
    if not key:
        raise RuntimeError("gpt_api 需要 DASHSCOPE_API_KEY（或 finish_check/config.local.json 里的 llm.api_key）")
    if search and local:
        user = _with_search(user)
    payload: Dict[str, Any] = {
        "model": _direct_model(model, base) or cfg_model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if local and QWEN_REASONING:
        payload["reasoning_effort"] = QWEN_REASONING
    if search and not local:
        payload["enable_search"] = True

    def _post() -> Dict[str, Any]:
        req = urllib.request.Request(
            base.rstrip("/") + "/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + key}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    try:
        obj = _post()
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")[:600]
        # 通道不支持联网参数（400/422）就退回不联网，不影响调用方
        if search and not local and e.code in (400, 422):
            payload.pop("enable_search", None)
            try:
                obj = _post()
            except urllib.error.HTTPError as e2:
                raise RuntimeError("HTTP %s: %s" % (e2.code,
                                                    e2.read().decode("utf-8", "replace")[:600]))
        else:
            raise RuntimeError("HTTP %s: %s" % (e.code, raw))
    text = str(((obj.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    if not text.strip():
        raise RuntimeError("直连接口没有返回正文：%s" % json.dumps(obj, ensure_ascii=False)[:400])
    return text.strip(), (obj.get("usage") or {})


def _save_chat_log(system: str, user: str, reply: str,
                   usage: Dict[str, Any], model: str, source: str = "llm") -> None:
    """直连没有 DSH 会话记录：把每轮对话记到 data/<pid>/tmp/llm_chats.jsonl，供 Web 展示。"""
    if not DSH_PROJECT:
        return
    try:
        p = project_dir(DSH_PROJECT) / "tmp" / "llm_chats.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": now(), "模式": "gpt_api", "模型": model,
                                "来源": source, "系统": system, "提问": user,
                                "回复": reply, "usage": usage},
                               ensure_ascii=False) + "\n")
    except Exception:                                           # noqa: BLE001
        pass


def chat(system: str, user: str, *, model: Optional[str] = None,
         temperature: float = 0.4, max_tokens: int = 6000,
         timeout: int = QWEN_TIMEOUT, search: bool = False,
         title: str = "", source: str = "") -> Tuple[str, Dict[str, Any]]:
    """调一次 qwen ⇒ (正文, usage)；失败抛异常。

    ``search=True`` 时带上 ``enable_search``，让模型联网检索后再回答；
    通道不支持这个参数（HTTP 400/422）就自动退回不联网，不影响调用方。
    本地端点（Ollama / DSH）没有这个参数，改为抓取公开搜索结果注入提示词。

    设了 ``DSH_PROJECT``（见 ``use_project``）时先走 Web DSH 真会话，失败再回落兼容通道。
    ``CELL_LLM_MODE=gpt_api`` 时不走 DSH：直接连 OpenAI 兼容接口（Qwen），不起 Agent。
    """
    if LLM_MODE == "gpt_api":
        _, _, cfg_model = _gpt_cfg()
        used = _direct_model(model or "") or cfg_model
        text, usage = _direct_chat(system, user, model=model or "",
                                   temperature=temperature,
                                   max_tokens=max_tokens, timeout=timeout,
                                   search=search)
        _log(usage, used, search)
        _save_chat_log(system, user, text, usage, used, source=source or "llm")
        return text, usage
    if DSH_PROJECT:
        pid_now = DSH_PROJECT
        last = ""
        for attempt in (1, 2):
            try:
                text, usage = _dsh_chat(system, user, title=title,
                                        timeout=timeout, fresh=(attempt == 2))
                _log(usage, model or QWEN_MODEL, search)
                return text, usage
            except Exception as e:                               # noqa: BLE001
                last = "%s: %s" % (type(e).__name__, e)
                # 旧会话可能已失效（Agent ... is not active）：丢掉缓存，第二次强制新建
                if attempt == 1 and any(w in last for w in
                                        ("not active", "not available", "没有返回正文")):
                    DSH_SESSIONS.pop((pid_now, ""), None)
                    try:
                        (project_dir(pid_now) / "tmp" / "dsh_session.json").unlink()
                    except Exception:                           # noqa: BLE001
                        pass
                    continue
                print("DSH 通道不可用，回落兼容通道：%s" % last, file=sys.stderr)
                break
    local = _is_local(QWEN_BASE_URL)
    if search and local:
        user = _with_search(user)
    payload: Dict[str, Any] = {
        "model": model or QWEN_MODEL,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if QWEN_REASONING:
        payload["reasoning_effort"] = QWEN_REASONING
    if search and not local:
        payload["enable_search"] = True
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        QWEN_BASE_URL.rstrip("/") + "/chat/completions", data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + QWEN_API_KEY})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            obj = json.loads(r.read().decode("utf-8"))
        obj = obj if isinstance(obj, dict) else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")[:800]
        if search and e.code in (400, 422):
            return chat(system, user, model=model, temperature=temperature,
                        max_tokens=max_tokens, timeout=timeout, search=False)
        raise RuntimeError("模型没回（HTTP %s: %s）" % (e.code, raw))
    text = ((obj.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    if not str(text).strip():
        raise RuntimeError("模型回了空内容：%s" % json.dumps(obj, ensure_ascii=False)[:400])
    _log(obj.get("usage") or {}, model or QWEN_MODEL, search)
    return str(text), obj.get("usage") or {}


COMPRESS_SYSTEM = """你是信息提炼器。把输入压成要点，只保留字段名、条目 id、数值、结论；
不要编造，不要解释，按行输出。"""


def compress(text: Any, *, chunk_chars: int = 4000, model: Optional[str] = None,
             max_tokens: int = 1200) -> str:
    """把长文本分块提炼成要点（塞不进上下文时用）；短文本原样返回。"""
    s = str(text or "")
    if len(s) <= chunk_chars:
        return s
    parts: List[str] = []
    for i in range(0, len(s), chunk_chars):
        out, _ = chat(COMPRESS_SYSTEM, "请提炼以下内容：\n" + s[i:i + chunk_chars],
                      model=model, temperature=0.2, max_tokens=max_tokens)
        parts.append(str(out).strip())
    return "\n".join(parts)


def _quote_unquoted_keys(text: str) -> str:
    """只补对象键的引号；跳过字符串内部，避免把「逗号+冒号」的正文改坏。"""
    pieces = re.split(r'("(?:\\.|[^"\\])*")', text)
    for i in range(0, len(pieces), 2):
        pieces[i] = re.sub(
            r'([{,]\s*)([^"{}\[\],:]+?)\s*:',
            lambda m: m.group(1) + json.dumps(m.group(2).strip(), ensure_ascii=False) + ":",
            pieces[i])
    return "".join(pieces)


def extract_json(text: str) -> Dict[str, Any]:
    """从模型正文里取出 JSON 对象（容忍 ```json 围栏）。"""
    s = str(text or "").strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", s, re.S)
    if m:
        s = m.group(1)
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("模型回的不是 JSON：%s" % s[:180])
    raw = s[i:j + 1]
    # 模型偶尔多写一个收尾的 }，先削掉多余的右括号
    while raw.count("}") > raw.count("{") and raw.rstrip().endswith("}"):
        raw = raw.rstrip()[:-1]
    try:
        obj = json.loads(raw)
    except Exception:                                            # noqa: BLE001
        # 容错：全角冒号/逗号、单引号 / Python 字面量 / 末尾多逗号
        fixed = raw.replace("：", ":").replace("，", ",")
        try:
            obj = json.loads(fixed)
        except Exception:                                        # noqa: BLE001
            # 键没加引号（{场景: [...]}）时补上引号再试一次
            quoted = _quote_unquoted_keys(fixed)
            try:
                obj = json.loads(quoted)
            except Exception:                                    # noqa: BLE001
                import ast
                fixed = re.sub(r",\s*([}\]])", r"\1", quoted)
                fixed = re.sub(r"\btrue\b", "True", fixed)
                fixed = re.sub(r"\bfalse\b", "False", fixed)
                fixed = re.sub(r"\bnull\b", "None", fixed)
                obj = ast.literal_eval(fixed)
    if not isinstance(obj, dict):
        raise ValueError("模型回的不是 JSON 对象")
    return obj


def ask_json(system: str, user: str, *, validate=None, attempts: int = 2,
             model: Optional[str] = None, temperature: float = 0.4,
             max_tokens: int = 6000, search: bool = False,
             timeout: int = QWEN_TIMEOUT, title: str = "") -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """调模型并解析成 JSON 对象；不合格时带反馈重试（默认最多 2 次）。

    ``search=True`` 时让模型联网检索（通道不支持会自动退回）。
    """
    feedback = ""
    last = ""
    for _ in range(max(1, int(attempts))):
        text, usage = chat(system, user + feedback, model=model,
                           temperature=temperature, max_tokens=max_tokens,
                           search=search, timeout=timeout, title=title)
        try:
            obj = extract_json(text)
            bad = list(validate(obj) or []) if validate else []
            if bad:
                raise ValueError("；".join(bad))
            return obj, usage
        except Exception as e:                                   # noqa: BLE001
            last = "%s: %s" % (type(e).__name__, e)
            feedback = ("\n\n【上一版不合格，必须改掉这些再重写】\n%s\n"
                        "仍然只输出一个 JSON 对象，不要解释。" % last[:800])
    raise RuntimeError("模型回复不合格：%s" % last)


# ------------------------------------------------------------------ 上下文 / 落盘
def flatten(obj: Any, prefix: str = "") -> List[str]:
    """把 JSON 摊成「键：值」文本（跳过 ``_`` 开头的内部键）。"""
    lines: List[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).startswith("_"):
                continue
            key = ("%s.%s" % (prefix, k)) if prefix else str(k)
            if isinstance(v, (dict, list)):
                lines.extend(flatten(v, key))
            else:
                lines.append("%s：%s" % (key, v))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            key = "%s[%d]" % (prefix, i + 1)
            if isinstance(v, (dict, list)):
                lines.extend(flatten(v, key))
            else:
                lines.append("%s：%s" % (key, v))
    return lines


def context_text(pid: str, blocks: Sequence[str], *,
                 per_block: int = 3500, total: int = 12000) -> str:
    """把已生成的上游块摊成提示词上下文；没生成就跳过。"""
    out: List[str] = []
    for b in blocks:
        obj = read_json(block_json(pid, b))
        if not obj:
            continue
        t = "\n".join(flatten({k: v for k, v in obj.items()
                              if not str(k).startswith("_") and k != "note"}))
        if len(t) > per_block:
            t = t[:per_block] + "\n…（截断）"
        out.append("【已生成的 %s】\n%s" % (LABELS.get(b, b), t))
    s = "\n\n".join(out)
    if len(s) > total:
        s = s[:total] + "\n…（上下文截断）"
    return s


def save_block(pid: str, block: str, obj: Dict[str, Any], *, model: str = "") -> Dict[str, str]:
    """把一块结果落盘成 ``<block>.json`` + ``<block>.md``（返回路径）。"""
    from cellkit import render                                   # 局部导入，避免循环

    titled: Dict[str, Any] = {"_meta": {
        "pid": str(pid), "block": block, "label": LABELS.get(block, block),
        "model": str(model or QWEN_MODEL), "at": now(),
    }}
    if LAST_USAGE and LAST_PID == str(pid):
        titled["_meta"]["tokens"] = dict(LAST_USAGE)
    for k, v in obj.items():
        if k != "_meta":
            titled[k] = v
    jp = write_json(block_json(pid, block), titled)
    mp = write_text(block_md(pid, block), render.block_md(block, titled))
    return {"json": str(jp), "md": str(mp)}
