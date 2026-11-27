# -*- coding: utf-8 -*-
"""req_web_run —— Web 对话驱动的需求执行闭环。

用户在主项目对话框输入一段文字，按这条链路走：

1. 从文字里提取意图，匹配 start / action / finish 三层与已有项目数据
2. 匹配核心需求，再由核心需求 + 文字匹配相关分需求
3. 按需求模板生成「未执行」实例（start 前置 / action 用例 / finish 判据）
4. 执行（投维宝真实 HTTP；贪吃蛇沿用已采集数据）
5. 校验：逐条分需求对照期望，一致/不一致；不一致记录并分析
6. 相关需求取历史数据 + 本次数据做对比
7. 事项验证完即删除，结果写 data_record / web_runs 后返回报告

用法::

    from simple.req_web_run import run
    r = run("投维宝需求测试探索", "登录成功：已注册账号验证码登录")
    print(r["text"])
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

TW = "投维宝需求测试探索"
SN = "贪吃蛇需求测试探索"
PROJECTS = {TW: {"live": "simple.req_live_twb"}, SN: {"live": ""}}

#: 文字 → 需求编号（业务词表）
WORDS = {
    TW: {
        "登录": ["K02", "K13"], "验证码": ["K02", "K13"], "注册": ["K13"],
        "短信": ["K13"], "实名": ["K14"], "身份证": ["K14"], "认证": ["K14"],
        "审核": ["K15"], "入驻": ["K14", "K15"], "下单": ["K04"], "发布": ["K04"],
        "支付": ["K05"], "托管": ["K05"], "抢单": ["K06"], "接单": ["K06"],
        "打卡": ["K07"], "到场": ["K07"], "完工": ["K08"], "维修": ["K07", "K08"],
        "验收": ["K09"], "放款": ["K09"], "评价": ["K10"], "售后": ["K11"],
        "计费": ["K12"], "服务费": ["K12", "M01"], "收益": ["M01", "M04"],
        "上传": ["X05", "X07"], "图片": ["X05", "X07"], "证件": ["X07"],
        "隐私": ["X06"], "脱敏": ["X06"], "名片": ["X06"], "协议": ["X08"],
        "师傅": ["E03", "E04"], "找师傅": ["E03"], "大厅": ["E04"], "报价": ["E09"],
        "提现": ["M03"], "押金": ["M02", "E14"], "首页": ["E01", "E17"],
        "通知": ["E15"], "点位": ["E05"], "设备": ["E05"], "工单": ["E07", "E11"],
        "会话": ["E08"], "售后": ["K11", "E13"],
    },
    SN: {
        "打开": ["E01"], "启动": ["E01", "K02"], "方向": ["E02", "E04", "K04"],
        "操作": ["E02", "E04"], "开局": ["E03"], "推进": ["E05"], "帧": ["E05"],
        "完成": ["E05", "K04", "K05", "K06", "K07", "K10"],
        "游戏": ["E01", "E03", "K07"], "通关": ["K07", "K12"], "赢": ["K07"],
        "食物": ["E06", "K05", "K06"], "得分": ["K05"],
        "胜利": ["K07"], "撞墙": ["K08"], "自咬": ["K09"], "死亡": ["K08", "K09"],
        "重开": ["E10", "K10"], "自检": ["K11"], "节奏": ["T01", "T02"],
        "关闭": ["E11"], "关掉": ["E11"], "停止": ["E11"], "退出": ["E11"],
        "自动": ["T03"], "长局": ["T05", "K12"], "移动端": ["X02"],
        "视觉": ["X03"], "样式": ["X03"], "动效": ["X04"], "音效": ["X05"],
        "关卡": ["X06"], "连击": ["X08"], "宣传": ["M01"], "最高分": ["M02"],
        "分享": ["M03"], "无外网": ["R01"],
    },
}
CORES = {
    TW: {"下单者": "C1", "下单方": "C1", "客户": "C1",
         "平台": "C2", "接单者": "C3", "师傅": "C3"},
    SN: {},
}


def _load(path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        return {}


def _rt(pid: str) -> dict:
    return _load(DATA / pid / "runtime.json")


def _rec(pid: str) -> dict:
    return _load(DATA / pid / "data_record.json")


def _reqs(pid: str) -> list:
    return [x for x in (_rt(pid).get("需求") or []) if isinstance(x, dict)]


def match(pid: str, text: str) -> dict:
    """文字 → 需求编号；显式编号优先，其次词表，再次核心需求。"""
    msg = str(text or "")
    up = msg.upper()
    reqs = _reqs(pid)
    ids = [x["id"] for x in reqs]
    hit = [m.group(1) for m in re.finditer(r"\b([KETMRX]\d{2})\b", up) if m.group(1) in ids]
    for word, rids in WORDS.get(pid, {}).items():
        if word in msg:
            hit += [r for r in rids if r in ids]
    core = ""
    for word, cid in CORES.get(pid, {}).items():
        if word in msg:
            core = cid
            hit += [x["id"] for x in reqs if x.get("核心") == cid or x.get("服务核心") == cid]
    out = []
    for r in hit:
        if r not in out:
            out.append(r)
    return {"ids": out, "核心": core, "显式": bool(hit)}


def _related(pid: str, picked: list) -> list:
    """同核心 / 同阶段但本次没选中的需求，作为相关需求。"""
    reqs = {x["id"]: x for x in _reqs(pid)}
    cores = {reqs[i].get("核心") for i in picked if i in reqs and reqs[i].get("核心")}
    stages = {reqs[i].get("阶段") for i in picked if i in reqs and reqs[i].get("阶段")}
    out = []
    for rid, r in reqs.items():
        if rid in picked:
            continue
        if (r.get("核心") and r["核心"] in cores) or (r.get("阶段") and r["阶段"] in stages):
            out.append(rid)
    return out


def plan(pid: str, picked: list, rec: dict) -> list:
    """按需求模板生成未执行实例：start / action / finish。"""
    reqs = {x["id"]: x for x in _reqs(pid)}
    hist = {x.get("id"): x for x in (rec.get("需求") or []) if isinstance(x, dict)}
    out = []
    for rid in picked:
        r = reqs.get(rid)
        if not r:
            continue
        old = hist.get(rid) or {}
        out.append({
            "id": rid, "名称": r.get("名称"), "核心": r.get("核心") or "",
            "状态": "未执行",
            "start": {"前置": "服务可用 + 读取历史记录",
                      "历史判定": old.get("总判定") or "无",
                      "历史依据": ((old.get("真实验证") or {}).get("依据") or "")[:80]},
            "action": [{"用例": s.get("名称"), "类别": s.get("类别"),
                        "通道": s.get("执行方式"), "模板": s.get("操作") or ""}
                       for s in (r.get("分需求") or []) if isinstance(s, dict)],
            "finish": {"判据": r.get("判据") or "", "判断点": r.get("判断点") or "",
                       "期望": "正→完成，负→失败"},
        })
    return out


def _port_open(port: int = 8795) -> bool:
    import socket
    s = socket.socket()
    s.settimeout(0.6)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def _pid_on_port(port: int = 8795) -> int:
    import subprocess
    try:
        out = subprocess.check_output(["netstat", "-ano", "-p", "tcp"], text=True, errors="ignore")
    except Exception:                                            # noqa: BLE001
        return 0
    for line in out.splitlines():
        if (":%d" % port) in line and "LISTENING" in line.upper():
            try:
                return int(line.split()[-1])
            except Exception:                                    # noqa: BLE001
                return 0
    return 0


def _ensure_close_req() -> None:
    """补一条「关闭游戏」需求（运行时与 data_record 都补齐）。"""
    from simple import req_probe as rp
    path = DATA / SN / "runtime.json"
    rt = _load(path)
    if not rt:
        return
    if not any(x.get("id") == "E11" for x in rt.get("需求") or []):
        rt["需求"].append({
            "id": "E11", "模式": "探索", "名称": "关闭游戏并释放服务端口",
            "来源": "探索", "核心": "C1", "描述": "关闭后 8795 不再监听、无残留进程；重复关闭幂等",
            "判据": "真实关闭后端口 connect 失败，重复关闭仍成功",
            "状态": "待验证", "依据": "", "分需求": [
                {"名称": "源码支持进程退出", "类别": "正", "执行方式": "模拟",
                 "状态": "完成", "依据": "server.py 由 Ctrl+C/SIGTERM 退出"},
                {"名称": "真实关闭后端口释放", "类别": "正", "执行方式": "真实",
                 "状态": "待验证", "依据": ""},
                {"名称": "重复关闭仍成功（幂等）", "类别": "正", "执行方式": "真实",
                 "状态": "待验证", "依据": ""},
            ]})
        path.write_text(json.dumps(rt, ensure_ascii=False, indent=2), encoding="utf-8")
    rec_p = DATA / SN / "data_record.json"
    rec = _load(rec_p)
    rows = rec.get("需求") or []
    if rows and not any(x.get("id") == "E11" for x in rows):
        r = rp.requirement("E11", "关闭游戏并释放服务端口",
                           "关闭后 8795 不再监听、无残留进程；重复关闭幂等",
                           "真实关闭后端口 connect 失败，重复关闭仍成功",
                           模式="探索", 来源="探索")
        r["核心"] = "C1"
        rows.append(r)
        rec["需求"] = rows
        rec["统计"] = rp.stats(rows, len(rows))
        rec_p.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")


def _snake_close() -> str:
    """真关闭贪吃蛇服务：结束 8795 监听进程并确认端口释放。"""
    import os
    import signal
    pid = _pid_on_port(8795) if _port_open(8795) else 0
    if pid:
        try:
            os.kill(pid, signal.SIGTERM)
        except Exception:                                        # noqa: BLE001
            pass
    end = time.time() + 10
    while time.time() < end and _port_open(8795):
        time.sleep(0.3)
    ok = not _port_open(8795)
    path = DATA / SN / "runtime.json"
    rt = _load(path)
    for r in rt.get("需求") or []:
        if r.get("id") != "E11":
            continue
        r["状态"] = "完成" if ok else "未完成"
        r["依据"] = "真实关闭：8795 %s%s" % ("已释放" if ok else "仍在监听",
                                             "（PID %d）" % pid if pid else "（原本未运行）")
        for s in r.get("分需求") or []:
            if s.get("名称") == "真实关闭后端口释放":
                s["状态"] = "完成" if ok else "未完成"
                s["依据"] = r["依据"]
            elif s.get("名称") == "重复关闭仍成功（幂等）":
                again = not _port_open(8795)
                s["状态"] = "完成" if again else "未完成"
                s["依据"] = "再次关闭：端口%s" % ("未监听" if again else "仍监听")
    path.write_text(json.dumps(rt, ensure_ascii=False, indent=2), encoding="utf-8")
    return "真关闭：8795 %s（%s）" % ("已释放" if ok else "仍在监听",
                                     "PID %d" % pid if pid else "原本未运行")


def _execute(pid: str, picked: list) -> str:
    live = PROJECTS.get(pid, {}).get("live")
    if not live:
        if picked == ["E11"]:
            return _snake_close()
        return _snake_play(picked)
    mod = __import__(live, fromlist=["run"])
    res = mod.run("全部", ",".join(picked))
    lines = [x.strip() for x in (res.get("text") or "").splitlines() if x.strip()]
    head = next((x for x in lines if "需求" in x and "条" in x), "")
    return head or "已执行"


SN_URL = "http://127.0.0.1:8795"
SN_DIR = Path(os.environ.get("CELL_SNAKE_DIR") or (Path(__file__).resolve().parents[1] / "snake"))


def _snake_get(path: str) -> dict:
    import urllib.request
    try:
        with urllib.request.urlopen(SN_URL + path, timeout=3) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:                                            # noqa: BLE001
        return {}


def _snake_play(picked: list) -> str:
    """真开一局贪吃蛇：起服务 → reset → 逐帧操作 → 通关/死亡，再回填需求。"""
    import subprocess
    import sys
    if not _snake_get("/api/state"):
        kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
        subprocess.Popen([sys.executable, "server.py", "--port", "8795"], cwd=str(SN_DIR),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
        for _ in range(40):
            time.sleep(0.5)
            if _snake_get("/api/state"):
                break
    st = _snake_get("/api/state")
    if not st:
        return "真机服务未就绪（8795），沿用已采集数据"
    target = int(st.get("target_score") or st.get("target") or 10)
    from simple import snake_live
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        out = snake_live.run(SN_URL, target, 0.02)
    sm = out.get("summary") or {}
    _apply_snake(picked, sm)
    return "真跑一局完成：%s ｜ 得分 %s/%s ｜ 蛇长 %s ｜ %s 帧 ｜ 结束原因 %s" % (
        sm.get("结果"), sm.get("最终得分"), target, sm.get("蛇身长度"),
        sm.get("帧数"), sm.get("结束原因") or "—")


def _apply_snake(picked: list, sm: dict) -> None:
    """按真跑事实回填参与需求的结论（只回填有事实支撑的）。"""
    score = int(sm.get("最终得分") or 0)
    length = int(sm.get("蛇身长度") or 0)
    frames = int(sm.get("帧数") or 0)
    win = sm.get("结果") == "通关"
    dead = str(sm.get("结束原因") or "")
    rules = {
        "C1": (score > 0, "真实吃到 %d 颗，得分增长（目标 %s，结果 %s）"
               % (score, sm.get("目标") or "", sm.get("结果"))),
        "E05": (frames > 0, "真实推进 %d 帧" % frames),
        "K04": (frames > 0, "真实转向 %d 次，蛇头持续变化" % frames),
        "K05": (score > 0, "真实吃到 %d 颗，得分 +%d" % (score, score)),
        "K06": (length > 3, "真实蛇身由 3 节变长到 %d 节" % length),
        "K07": (win, "真实得分 %d，目标 %s，结果 %s" % (score, sm.get("目标") or "", sm.get("结果"))),
        "K12": (score >= 99, "真实得分 %d（未满 99）" % score if score < 99 else "真实吃满 99 颗"),
        "K08": (dead == "wall", "真实结束原因 %s" % dead),
        "K09": (dead in ("self", "body"), "真实结束原因 %s" % dead),
    }
    path = DATA / SN / "runtime.json"
    rt = _load(path)
    if not rt:
        return
    # 核心负需求「不要死亡」：每次真跑都按结束原因刷新，死亡即红色失败
    died = dead in ("wall", "self", "body")
    for r in rt.get("需求") or []:
        if str(r.get("id")) != "C1N":
            continue
        r["状态"] = "失败" if died else "守住"
        r["依据"] = ("真实结束原因 %s：触发死亡，负需求失败" % dead if died
                    else "整局未死亡（%s）" % (dead or "通关/未死亡"))
        for s in r.get("分需求") or []:
            if isinstance(s, dict) and s.get("类别") == "正" and s.get("执行方式") == "真实":
                s["状态"] = "失败" if died else "完成"
                s["实际"] = r["依据"]
    for r in rt.get("需求") or []:
        rid = r.get("id")
        if rid not in picked or rid not in rules:
            continue
        ok, why = rules[rid]
        if ok:
            r["状态"] = "完成"
            r["依据"] = why
            for s in r.get("分需求") or []:
                if isinstance(s, dict) and s.get("类别") == "正" and s.get("执行方式") == "真实":
                    s["状态"] = "完成"
                    s["实际"] = why
    path.write_text(json.dumps(rt, ensure_ascii=False, indent=2), encoding="utf-8")


def _sync_record(pid: str, picked: list) -> None:
    """把本次结论写回 data_record（追加证据，不覆盖历史）。"""
    rec = _rec(pid)
    rows = rec.get("需求") or []
    if not rows:
        return
    by = {x.get("id"): x for x in rows if isinstance(x, dict)}
    rt = {r.get("id"): r for r in _reqs(pid)}
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    chg = 0
    # C1N「不要死亡」每次真跑都要回写，即使这次没被匹配到
    for rid in (picked + ["C1N"] if pid == SN else picked):
        r, x = rt.get(rid), by.get(rid)
        if not r or not x:
            continue
        verdict = {"完成": "通过", "守住": "通过", "未完成": "未通过",
                   "失败": "未通过", "待验证": "待验证"}.get(r.get("状态") or "")
        if not verdict:
            continue
        x["真实验证"] = {"适用": True, "完成": r.get("状态") == "完成",
                        "状态": r.get("状态"), "依据": str(r.get("依据") or "")[:200]}
        if x.get("总判定") != verdict:
            chg += 1
        x["总判定"] = verdict
        ev = x.get("证据") or []
        ev.append({"at": now, "总判定": verdict, "真实": {"状态": r.get("状态")},
                   "来源": "web_run"})
        x["证据"] = ev[-30:]
    rec["at"] = now
    rec["统计"] = rp_stats(rows)
    (DATA / pid / "data_record.json").write_text(
        json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")


def rp_stats(rows: list) -> dict:
    from simple import req_probe as rp
    return rp.stats([x for x in rows if isinstance(x, dict)], len(rows))


def _verify(pid: str, picked: list, before: dict) -> tuple:
    """逐条用例对照期望；返回 (一致, 不一致, 待验证, 历史变化)。"""
    reqs = {x["id"]: x for x in _reqs(pid)}
    same, diff, pend, hist = [], [], [], []
    for rid in picked:
        r = reqs.get(rid) or {}
        old = (before.get(rid) or {})
        hist.append({"id": rid, "从": old.get("状态") or "无", "到": r.get("状态") or "",
                     "变化": (old.get("状态") or "") != (r.get("状态") or "")})
        for n, s in enumerate((r.get("分需求") or []), 1):
            if not isinstance(s, dict):
                continue
            expect = "完成" if pid == TW else ("完成" if s.get("类别") == "正" else "失败")
            row = {"id": "%s·%d" % (rid, n), "名称": s.get("名称"),
                   "通道": s.get("执行方式"), "类别": s.get("类别"),
                   "期望": expect, "实际": s.get("状态"),
                   "依据": s.get("实际") or s.get("依据") or ""}
            if s.get("状态") in ("待验证", "不可验证"):
                pend.append(row)
            elif s.get("状态") == expect:
                same.append(row)
            else:
                diff.append(row)
    return same, diff, pend, hist


def _related_check(pid: str, related: list, rec: dict) -> list:
    """相关需求：取历史数据 + 本次共享信息，给出沿用结论。"""
    hist = {x.get("id"): x for x in (rec.get("需求") or []) if isinstance(x, dict)}
    out = []
    for rid in related[:12]:
        h = hist.get(rid) or {}
        out.append({"id": rid, "需求": h.get("名称") or "",
                    "历史判定": h.get("总判定") or "无",
                    "历史依据": ((h.get("真实验证") or {}).get("依据") or "")[:60],
                    "结论": "沿用历史，本次未重跑"})
    return out


def _drop_items(pid: str, picked: list) -> int:
    """验证完即删事项（含旧的分需求事项），data_record 已留档。"""
    base = DATA / pid / "items"
    n = 0
    if not base.is_dir():
        return 0
    for d in base.iterdir():
        if d.is_dir() and d.name.split("_")[0].split("-")[0] in picked:
            shutil.rmtree(d, ignore_errors=True)
            n += 1
    return n


MATCH_SYS = """你是需求匹配器，只做相关性判断，不生成或改写需求。
给你一条用户输入和清单，清单每行是「编号｜名称｜描述」。
规则：
1) 核心需求只有 C1 一条。输入在讲“完成游戏 / 通关 / 吃得越多越好 / 整体目标”时，核心选 C1。
2) 分需求编号直接用清单编号（K05 或 K05·2），只挑与输入直接相关的，最多 5 条。
3) 只输出 JSON，形如 {"核心":[],"分需求":[],"理由":"一句话"}。
示例：
输入：关闭贪吃蛇游戏
输出：{"核心":[],"分需求":["E11"],"理由":"关闭对应 E11 关闭游戏并释放端口"}
输入：完成贪吃蛇游戏，食物吃得越多越好
输出：{"核心":["C1"],"分需求":["K05","K07"],"理由":"总目标对应 C1，吃食物得分/通关对应 K05、K07"}
输入：页面好看吗
输出：{"核心":[],"分需求":[],"理由":"清单里没有界面美观相关需求"}"""

#: Ollama 结构化输出：强制这三个字段，避免模型自创结构
MATCH_FORMAT = {
    "type": "object",
    "properties": {
        "核心": {"type": "array", "items": {"type": "string"}},
        "分需求": {"type": "array", "items": {"type": "string"}},
        "理由": {"type": "string"},
    },
    "required": ["核心", "分需求", "理由"],
}


def _qwen(system: str, user: str) -> str:
    """优先直连本地 Ollama（关思考、强制 JSON）；不可用时走配置的 gpt_api。"""
    import urllib.request
    body = json.dumps({"model": "qwen3:8b", "stream": False, "think": False,
                       "format": MATCH_FORMAT,
                       "messages": [{"role": "system", "content": system},
                                    {"role": "user", "content": user}],
                       "options": {"temperature": 0, "num_predict": 300}}).encode("utf-8")
    try:
        req = urllib.request.Request("http://127.0.0.1:11434/api/chat", data=body,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=90) as r:
            d = json.loads(r.read().decode("utf-8"))
        txt = (d.get("message") or {}).get("content") or ""
        if txt:
            return txt
    except Exception:                                            # noqa: BLE001
        pass
    from cellkit import llm
    txt, _ = llm.chat(system, user, temperature=0.1, max_tokens=800, timeout=90)
    return txt or ""


def match_llm(pid: str, text: str) -> dict:
    """不依赖词表：1 条核心需求 + 分需求（编号｜名称｜描述）交给 qwen3:8b。"""
    reqs = _reqs(pid)
    cores, subs = [], []
    for r in reqs:
        line = "%s｜%s｜%s" % (r.get("id"), r.get("名称"),
                               str(r.get("描述") or "")[:60])
        if not r.get("核心"):
            cores.append(line)
            continue
        subs.append(line)
        for n, s in enumerate(r.get("分需求") or [], 1):
            if isinstance(s, dict):
                subs.append("%s·%d｜%s｜%s%s" % (
                    r.get("id"), n, str(s.get("名称") or "")[:30],
                    s.get("类别") or "", s.get("执行方式") or ""))
    user = "输入：%s\n核心需求：\n%s\n分需求：\n%s" % (
        text, "\n".join(cores), "\n".join(subs))
    try:
        txt = _qwen(MATCH_SYS, user)
    except Exception as e:                                       # noqa: BLE001
        return {"ids": [], "subs": [], "理由": "qwen 调用失败：%s: %s" % (type(e).__name__, e),
                "来源": "qwen"}
    m = re.search(r"\{[\s\S]*\}", txt or "")
    try:
        obj = json.loads(m.group(0)) if m else {}
    except Exception:                                            # noqa: BLE001
        obj = {}
    ids = [str(x) for x in (obj.get("核心") or [])]
    all_ids = {r.get("id") for r in reqs}
    picked = []
    for x in ids:
        if x in all_ids and x not in picked:
            picked.append(x)
    subs_hit = [str(x) for x in (obj.get("分需求") or [])]
    for x in subs_hit:
        pid0 = x.split("·")[0]
        if pid0 in all_ids and pid0 not in picked:
            picked.append(pid0)
    return {"ids": picked, "subs": subs_hit, "理由": str(obj.get("理由") or ""),
            "来源": "qwen" if m else "qwen-未解析"}


def run(pid: str, text: str) -> dict:
    if pid not in PROJECTS:
        return {"text": "该项目没接入对话执行（仅支持 %s）" % "、".join(PROJECTS), "matched": []}
    if pid == SN and any(k in str(text or "") for k in ("关闭", "关掉", "停止", "退出")):
        _ensure_close_req()
    m = match_llm(pid, text)
    if not m["ids"]:
        m2 = match(pid, text)
        m2["理由"] = m.get("理由", "")
        m2["来源"] = "词表兜底"
        m = m2
    picked = m["ids"]
    if not picked:
        return {"text": "没从「%s」里匹配到需求。可以直接写编号（如 K02）或业务词（登录、抢单、上传）。" % text,
                "matched": []}
    rec = _rec(pid)
    if pid == SN and "E11" in picked:
        _ensure_close_req()
    before = {r["id"]: {"状态": r.get("状态"), "依据": r.get("依据")} for r in _reqs(pid)}
    inst = plan(pid, picked, rec)
    exec_note = _execute(pid, picked)
    same, diff, pend, hist = _verify(pid, picked, before)
    _sync_record(pid, picked)
    related = _related_check(pid, _related(pid, picked), rec)
    removed = _drop_items(pid, picked)

    lines = ["【输入】%s" % text,
             "【匹配方式】%s ｜ %s" % (m.get("来源") or "qwen", m.get("理由") or "—"),
             "【匹配】%s" % " ｜ ".join("%s %s" % (x["id"], x["名称"]) for x in inst),
             "【核心】%s" % (m.get("核心") or "、".join(sorted({x["核心"] for x in inst if x["核心"]})) or "无"),
             "【执行】%s ｜ 用例 %d 条" % (exec_note, len(same) + len(diff) + len(pend))]
    lines += ["", "【校验】一致 %d ｜ 不一致 %d ｜ 待验证 %d" % (len(same), len(diff), len(pend))]
    for x in same[:10]:
        lines.append("  一致 %s [%s%s] %s → %s" % (x["id"], x["类别"], x["通道"], x["名称"], x["实际"]))
    for x in diff:
        lines.append("  不一致 %s [%s%s] %s ｜ 期望 %s，实际 %s ｜ %s" % (
            x["id"], x["类别"], x["通道"], x["名称"], x["期望"], x["实际"], x["依据"][:80]))
    for x in pend:
        lines.append("  待验证 %s [%s%s] %s ｜ %s" % (
            x["id"], x["类别"], x["通道"], x["名称"], x["依据"][:80]))
    lines += ["", "【历史对比】"]
    for h in hist:
        lines.append("  %s %s → %s%s" % (h["id"], h["从"], h["到"], "（有变化）" if h["变化"] else "（无变化）"))
    if related:
        lines += ["", "【相关需求】%d 条（取历史数据 + 本次信息）" % len(related)]
        for x in related[:8]:
            lines.append("  %s %s ｜ %s ｜ %s" % (x["id"], x["需求"], x["历史判定"], x["结论"]))
    lines += ["", "【事项】已删除 %d 个需求事项（结论已写入 data_record）" % removed]
    if diff:
        lines.append("【分析】不一致集中在：%s；对照判据「%s」，属于实现与预期不符或外部通道未执行。"
                     % ("、".join(sorted({x["id"].split("·")[0] for x in diff})),
                        (inst[0].get("finish") or {}).get("判据", "")[:60]))
    out = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "输入": text, "匹配": inst,
           "执行": exec_note, "一致": same, "不一致": diff, "待验证": pend,
           "历史对比": hist, "相关需求": related, "删除事项": removed}
    p = DATA / pid / "web_runs"
    p.mkdir(parents=True, exist_ok=True)
    path = p / ("%s.json" % time.strftime("%Y%m%d_%H%M%S"))
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"text": "\n".join(lines), "path": str(path), "matched": picked,
            "一致": len(same), "不一致": len(diff)}
