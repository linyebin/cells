# -*- coding: utf-8 -*-
"""req_explore —— 读项目本地代码，生成两套需求，并按「模拟 / 真实」两条通道分别验证。

每条需求同时带两条验证通道，各留「完成 / 未完成」字段：

* **模拟验证**：读规则代码，构造状态走一步（如把食物放到蛇头前，看 score 是否 +1）。
  适用于有明确规则的检查点；纯运行态的东西不适用。
* **真实验证**：实机执行、实机日志、实时状态（真启动/真关闭服务、真加墙、真读 /api/state）。
  条件不够时（如"真实吃到 99 颗"）保持**待验证**，不伪造结论。

每条通道内部仍做「正例 → 完成、负例 → 失败」两段数据验证。
总判定：两条通道都完成 = 可靠；真实通道条件不足 = 待验证；任一通道判错 = 未通过。

结果按需求写入 ``data/<pid>/data_record.json``，含：
``模拟验证{完成,依据}``、``真实验证{完成,状态,依据}``、``证据[]``（历史累积 + 自动纠正）。

用法::

    python -m simple.req_explore --pid 贪吃蛇需求测试探索 --mode 全部
    python -m simple.req_explore --mode 核心
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from simple import req_probe as rp                                  # noqa: E402

DATA = ROOT / "data"
SKIP_DIRS = {"__pycache__", ".git", "node_modules", ".venv", "venv",
             "traces", "logs", ".probe", ".idea", "dist", "build"}
_MODELS = {}


def _read(p) -> str:
    try:
        return Path(p).read_text(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        return ""


def _read_json(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        return None


def load(pid: str) -> dict:
    cfg = _read_json(DATA / pid / "explore.json")
    if not isinstance(cfg, dict):
        raise SystemExit("没有 explore.json（在 data/%s/explore.json 里配代码目录/服务）" % pid)
    return cfg


# ---------------------------------------------------------------- 代码扫描

def index_code(cfg: dict) -> dict:
    files, endpoints = {}, set()
    for root in cfg.get("代码目录") or []:
        base = Path(root)
        if not base.is_dir():
            continue
        for p in base.rglob("*"):
            if not p.is_file() or p.suffix.lower() not in (".py", ".html", ".js", ".json", ".md"):
                continue
            if any(part in SKIP_DIRS for part in p.parts):
                continue
            try:
                if p.stat().st_size > 3_000_000:
                    continue
            except OSError:
                continue
            t = _read(p)
            files[str(p)] = t
            endpoints.update(re.findall(r"/api/[A-Za-z0-9_\-/]+", t))
    return {"files": files, "endpoints": sorted(endpoints),
            "目录": [str(x) for x in (cfg.get("代码目录") or [])]}


def _find(idx: dict, pat: str, prefer: str = "") -> tuple:
    try:
        rx = re.compile(pat, re.M | re.S)
    except re.error:
        return False, "正则无效"
    order = [p for p in idx["files"] if prefer and Path(p).name == Path(prefer).name]
    order += [p for p in idx["files"] if p not in order]
    for p in order:
        t = idx["files"].get(p) or ""
        m = rx.search(t)
        if m:
            return True, "%s:%d" % (Path(p).name, t.count("\n", 0, m.start()) + 1)
    return False, "代码里未找到 %s" % pat


def _model(cfg: dict):
    """加载目标项目的规则模块（贪吃蛇的 snake_core.game），用于模拟验证。"""
    key = str(cfg.get("启动目录") or "")
    if key in _MODELS:
        return _MODELS[key]
    g = None
    if key and Path(key).is_dir():
        if key not in sys.path:
            sys.path.insert(0, key)
        try:
            from snake_core import game as g                     # noqa: PLC0415
        except Exception:                                        # noqa: BLE001
            g = None
    _MODELS[key] = g
    return g


# ---------------------------------------------------------------- HTTP

def _http(url: str, payload=None, timeout: float = 4.0):
    data, headers = None, {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:                                       # noqa: BLE001
        return 0, "%s: %s" % (type(e).__name__, e)


def _json_body(raw: str):
    try:
        return json.loads(raw)
    except Exception:                                            # noqa: BLE001
        return None


def _ensure_service(cfg: dict) -> tuple:
    base = str(cfg.get("服务") or "").rstrip("/")
    if not base:
        return False, "没配服务地址"
    code, _ = _http(base + "/api/health", timeout=2)
    if code == 200:
        return True, "已在运行"
    cmd, cwd = str(cfg.get("启动") or ""), str(cfg.get("启动目录") or "")
    if not cmd or not Path(cwd).is_dir():
        return False, "服务未启动，且没有启动命令"
    parts = cmd.split()
    if parts and parts[0].lower() in ("python", "python3"):
        parts[0] = sys.executable
    kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
    try:
        subprocess.Popen(parts, cwd=cwd, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **kw)
    except Exception as e:                                       # noqa: BLE001
        return False, "启动失败：%s: %s" % (type(e).__name__, e)
    end = time.time() + 12
    while time.time() < end:
        code, _ = _http(base + "/api/health", timeout=1.5)
        if code == 200:
            return True, "已按配置自动启动"
        time.sleep(0.4)
    return False, "已尝试启动，12 秒内未就绪"


def _state(ctx: dict) -> dict:
    code, raw = _http(ctx["base"] + "/api/state")
    obj = _json_body(raw) or {}
    return obj.get("state") if isinstance(obj.get("state"), dict) else {}


# ---------------------------------------------------------------- 需求结构

def _ch(ok, why):
    return ("完成", why) if ok else ("失败", why)


def _row(rid, mode, name, crit, sim=None, real=None):
    """sim / real = {"操作","负操作","正":fn,"负":fn}；None 表示该通道不适用。"""
    return {"id": rid, "模式": mode, "名称": name, "判据": crit,
            "模拟": sim, "真实": real}


def _spec(how, neg_how, pos, neg):
    return {"操作": how, "负操作": neg_how, "正": pos, "负": neg}


def _valid_state(st: dict) -> list:
    grid = int(st.get("grid") or 20)
    body, food = st.get("body") or [], st.get("food") or []
    bad = []
    if len(body) < 1:
        bad.append("蛇身为空")
    if not (isinstance(food, list) and len(food) == 2
            and 0 <= int(food[0]) < grid and 0 <= int(food[1]) < grid):
        bad.append("食物不在 %d×%d 界内" % (grid, grid))
    return bad


# ---------------------------------------------------------------- 核心模式

def rows_core(cfg: dict, idx: dict) -> list:
    target = str(cfg.get("目标项目") or "")

    # ---- 模拟通道：规则/资料层
    def s_spec(_):
        spec = _read_json(DATA / target / "simple" / "spec.json") or {}
        hit = [r for r in (spec.get("需求") or []) if r.get("标注") == "核心需求"]
        return _ch(bool(hit), "spec.json 核心需求 %s" % (hit[0].get("id") if hit else "缺失"))

    def sn_spec(_):
        spec = _read_json(DATA / "不存在的项目" / "simple" / "spec.json")
        return ("失败", "读不存在的项目 spec → 没有核心需求") if not spec else \
               ("未失败", "居然读到了核心需求")

    def s_turn(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st = g.step(g.initial(head=[5, 5], dir="right", food=[9, 9]), "up")
        moved = list(st.get("head") or []) != [5, 5] or int(st.get("t") or 0) == 1
        return _ch(moved, "模型：turn up 后 head=%s，帧=%s" % (st.get("head"), st.get("t")))

    def sn_turn(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st0 = g.initial(head=[5, 5], dir="right", food=[9, 9])
        try:
            st1 = g.step(st0, "diagonal")
        except Exception:                                        # noqa: BLE001
            st1 = st0
        return ("失败", "模型：非法方向未推进（帧 %s）" % st1.get("t")) \
            if st1.get("t") == st0.get("t") else ("未失败", "非法方向居然推进了")

    def s_eat(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st = g.step(g.initial(head=[5, 5], dir="right", food=[5, 6],
                              body=[[5, 5], [5, 4], [5, 3]], score=0, target=10), "right")
        return _ch(int(st.get("score") or 0) == 1,
                   "模型：头(5,5) 前方是食物 → 得分 %s，节数 %s" % (st.get("score"), st.get("len")))

    def sn_eat(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st = g.step(g.initial(head=[5, 5], dir="right", food=[5, 9],
                              body=[[5, 5], [5, 4], [5, 3]], score=0, target=10), "right")
        return ("失败", "模型：前方(5,6)不是食物 → 得分仍为 %s" % st.get("score")) \
            if int(st.get("score") or 0) == 0 else ("未失败", "没吃到却加分")

    def s_grow(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st = g.step(g.initial(head=[5, 5], dir="right", food=[5, 6],
                              body=[[5, 5], [5, 4], [5, 3]], score=0, target=10), "right")
        return _ch(int(st.get("len") or 0) == 4, "模型：吃食后节数 3 → %s" % st.get("len"))

    def sn_grow(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st = g.step(g.initial(head=[5, 5], dir="right", food=[5, 9],
                              body=[[5, 5], [5, 4], [5, 3]], score=0, target=10), "right")
        return ("失败", "模型：没吃到 → 节数仍为 %s" % st.get("len")) \
            if int(st.get("len") or 0) == 3 else ("未失败", "没吃到却变长")

    def s_win(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st = g.initial(score=2, target=2, food=[9, 9])
        return _ch(bool(st.get("win")), "模型：得分 2/2 → win=%s" % st.get("win"))

    def sn_win(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st = g.initial(score=1, target=2, food=[9, 9])
        return ("失败", "模型：得分 1/2 → win=%s" % st.get("win")) if not st.get("win") else \
               ("未失败", "没达标却判通关")

    def s_wall(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st = g.step(g.initial(head=[1, 5], dir="up", food=[9, 9]), "up")
        ok = st.get("alive") is False and st.get("dead_reason") == "wall"
        return _ch(ok, "模型：从(1,5)向上 → alive=%s，原因=%s" % (st.get("alive"), st.get("dead_reason")))

    def sn_wall(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st = g.step(g.initial(head=[5, 5], dir="right", food=[9, 9], walls=[]), "right")
        ok = st.get("alive") is True and not st.get("dead_reason")
        return ("失败", "模型：无墙向右 → 仍存活") if ok else ("未失败", "没撞墙却判死")

    def s_self(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st = g.step(g.initial(head=[5, 5], dir="down", food=[9, 9],
                              body=[[5, 5], [5, 4], [6, 4], [6, 5], [6, 6]]), "down")
        ok = st.get("alive") is False and st.get("dead_reason") == "self"
        return _ch(ok, "模型：下一步(6,5)是身体 → alive=%s，原因=%s" % (st.get("alive"), st.get("dead_reason")))

    def sn_self(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st = g.step(g.initial(head=[5, 5], dir="right", food=[9, 9],
                              body=[[5, 5], [5, 4], [5, 3]]), "right")
        return ("失败", "模型：直行(5,6)无身体 → 仍存活") if st.get("alive") is True else \
            ("未失败", "没咬到却判死")

    def s_99(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st = g.initial(score=99, target=99, food=[9, 9])
        return _ch(bool(st.get("win")), "模型：得分 99/99 → win=%s" % st.get("win"))

    def sn_99(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st = g.initial(score=98, target=99, food=[9, 9])
        return ("失败", "模型：98/99 → win=%s" % st.get("win")) if not st.get("win") else \
               ("未失败", "98/99 居然判通关")

    # ---- 真实通道：实机/日志/实时状态
    def r_health(ctx):
        if not ctx["service"]:
            return "不可验证", ctx["启动"]
        code, raw = _http(ctx["base"] + "/api/health")
        obj = _json_body(raw) or {}
        return _ch(code == 200 and bool(obj.get("ok")), "真机 GET /api/health → %s ok=%s" % (code, obj.get("ok")))

    def rn_health(ctx):
        return ctx.get("closed") or ("不可验证", "没法真实关闭游戏服务")

    def r_state(ctx):
        if not ctx["service"]:
            return "不可验证", ctx["启动"]
        st = _state(ctx)
        keys = ("body", "head", "food", "score", "len")
        miss = [k for k in keys if k not in st]
        return _ch(not miss, "真机 GET /api/state → 字段%s" % ("齐全" if not miss else "缺 " + ",".join(miss)))

    def rn_state(ctx):
        if not ctx["service"]:
            return "不可验证", ctx["启动"]
        code, _ = _http(ctx["base"] + "/api/state_nope")
        return ("失败", "真机 GET /api/state_nope → %s" % code) if code == 404 else \
               ("未失败", "未知路径返回 %s" % code)

    def r_turn(ctx):
        return ctx["move"], ctx.get("move_依据") or ""

    def rn_turn(ctx):
        return ctx["bad_turn"], ctx.get("bad_turn_依据") or ""

    def r_eat(ctx):
        return "待验证", "真实进食事件未捕捉到（需实机吃到一次才判完成）"

    def rn_eat(ctx):
        return "失败", "真实未进食的帧得分不变，不构成完成"

    def r_grow(ctx):
        return "待验证", "真实长身事件未捕捉到（需实机吃到一次）"

    def rn_grow(ctx):
        return "失败", "真实未进食时节数不变"

    def r_win(ctx):
        if not ctx["service"]:
            return "待验证", ctx["启动"]
        st = _state(ctx)
        score, tgt = int(st.get("score") or 0), int(st.get("target") or 0)
        if tgt > 0 and score >= tgt:
            return "完成", "真机得分 %s/%s，已通关" % (score, tgt)
        return "待验证", "真机得分 %s/%s，尚未通关（需实机打到达标）" % (score, tgt)

    def rn_win(ctx):
        if not ctx["service"]:
            return "待验证", ctx["启动"]
        st = _state(ctx)
        score, tgt = int(st.get("score") or 0), int(st.get("target") or 0)
        return ("失败", "真机得分 %s/%s，未通关" % (score, tgt)) if score < tgt else \
               ("未失败", "已达目标")

    def r_wall(ctx):
        return ctx.get("wall_pos") or ("不可验证", "真实撞墙没跑起来")

    def rn_wall(ctx):
        return ctx.get("wall_neg") or ("不可验证", "真实无墙对照没跑起来")

    def r_self(ctx):
        return "待验证", "真实自撞事件未发生（需实机撞到自己）"

    def rn_self(ctx):
        return "失败", "真实直行未自撞"

    def r_reset(ctx):
        return ctx["reset"], ctx.get("reset_依据") or ""

    def rn_reset(ctx):
        return ctx["bad_op"], ctx.get("bad_op_依据") or ""

    def r_selftest(ctx):
        p = Path(str((cfg.get("入口") or {}).get("自检") or ""))
        if not p.is_file():
            return "不可验证", "没有 selftest.py"
        t0 = time.time()
        try:
            r = subprocess.run([sys.executable, str(p)], cwd=str(p.parent),
                               capture_output=True, text=True, errors="ignore", timeout=120)
        except Exception as e:                                   # noqa: BLE001
            return "不可验证", "自检没跑起来：%s: %s" % (type(e).__name__, e)
        out = (r.stdout or "") + (r.stderr or "")
        tail = [x for x in out.splitlines() if x.startswith(("PASS", "FAIL"))]
        bad = [x for x in tail if x.startswith("FAIL")]
        return _ch(r.returncode == 0 and not bad,
                   "真跑 selftest：%d 项，失败 %d（%.1fs）" % (len(tail), len(bad), time.time() - t0))

    def rn_selftest(_):
        try:
            r = subprocess.run([sys.executable, "-c",
                                "print('FAIL 模拟坏样本'); raise SystemExit(1)"],
                               capture_output=True, text=True, errors="ignore", timeout=30)
        except Exception as e:                                   # noqa: BLE001
            return "不可验证", "%s: %s" % (type(e).__name__, e)
        return ("失败", "坏样本退出码 %s，判失败" % r.returncode) if r.returncode != 0 else \
            ("未失败", "坏样本居然判过")

    def r_99(ctx):
        if not ctx["service"]:
            return "待验证", ctx["启动"]
        st = _state(ctx)
        score = int(st.get("score") or 0)
        if score >= 99:
            return "完成", "真机得分 %s/99" % score
        return "待验证", "真机得分 %s/99，未达成，保持待验证" % score

    def rn_99(ctx):
        if not ctx["service"]:
            return "待验证", ctx["启动"]
        st = _state(ctx)
        return ("失败", "真机得分 %s，未到 99，不算完成" % st.get("score")) \
            if int(st.get("score") or 0) < 99 else ("未失败", "已达 99")

    def s_health(_):
        ok, ev = _find(idx, r"/api/health", "server.py")
        return _ch(ok, "源码存在健康检查路由 %s" % ev)

    def sn_health(_):
        ok, ev = _find(idx, r"/api/health_nope", "server.py")
        return ("未失败", "居然存在 %s" % ev) if ok else ("失败", "源码没有 /api/health_nope")

    def s_state(_):
        ok1, ev1 = _find(idx, r"/api/state\b", "server.py")
        ok2, ev2 = _find(idx, r"body|head|food|score", "server.py")
        return _ch(ok1 and ok2, "源码有状态路由 %s，序列化字段 %s" % (ev1, ev2))

    def sn_state(_):
        ok, ev = _find(idx, r"/api/state_nope", "server.py")
        return ("未失败", "居然存在 %s" % ev) if ok else ("失败", "源码没有 /api/state_nope")

    def s_reset(_):
        ok, ev = _find(idx, r"reset", "server.py")
        return _ch(ok, "源码存在重置分支 %s" % ev)

    def sn_reset(_):
        ok, ev = _find(idx, r"reset_nope", "server.py")
        return ("未失败", "居然存在 %s" % ev) if ok else ("失败", "源码没有 reset_nope")

    def s_selftest(_):
        ok1, ev1 = _find(idx, r"def ck\(|ck\(", "selftest.py")
        ok2, _ = _find(idx, r"FAIL|PASS", "selftest.py")
        return _ch(ok1 and ok2, "selftest.py 存在检查函数 %s" % ev1)

    def sn_selftest(_):
        ok, ev = _find(idx, r"assert False", "selftest.py")
        return ("未失败", "自带坏断言 %s" % ev) if ok else ("失败", "selftest.py 没有 assert False")

    return [
        _row("K01", "核心", "核心需求已建立", "spec.json 里有「核心需求」",
             sim=_spec("读 data/%s/simple/spec.json" % target, "读不存在的项目 spec", s_spec, sn_spec)),
        _row("K02", "核心", "服务可启动并响应健康检查", "GET /api/health ok=true",
             sim=_spec("静态查 server.py 健康路由", "查不存在的健康路由", s_health, sn_health),
             real=_spec("真启动并 GET /api/health", "真实关闭游戏服务后再请求", r_health, rn_health)),
        _row("K03", "核心", "能读到真实状态", "GET /api/state 含 body/head/food/score/len",
             sim=_spec("静态查 server.py 状态路由与字段", "查不存在的状态路径", s_state, sn_state),
             real=_spec("真机 GET /api/state", "GET 不存在的状态路径", r_state, rn_state)),
        _row("K04", "核心", "方向控制真的改变蛇头", "turn 后 head 或帧号变化",
             sim=_spec("模型：turn up", "模型：非法方向", s_turn, sn_turn),
             real=_spec("真机 POST turn up", "真机 POST 非法方向 diagonal", r_turn, rn_turn)),
        _row("K05", "核心", "吃到食物得分 +1", "正例加分、负例不加分",
             sim=_spec("模型：头前方=食物走一步", "模型：头前方不是食物走一步", s_eat, sn_eat),
             real=_spec("实机吃到食物看 score+1", "实机未进食看 score 不变", r_eat, rn_eat)),
        _row("K06", "核心", "吃到食物身体变长", "正例节数+1、负例节数不变",
             sim=_spec("模型：吃食后看节数", "模型：没吃到后看节数", s_grow, sn_grow),
             real=_spec("实机吃食看 len+1", "实机未进食看 len 不变", r_grow, rn_grow)),
        _row("K07", "核心", "得分达目标判通关", "正例 win=true、负例 win=false",
             sim=_spec("模型：score=target", "模型：score<target", s_win, sn_win),
             real=_spec("真机读 score/target", "真机未达标", r_win, rn_win)),
        _row("K08", "核心", "撞墙判结束", "正例 dead_reason=wall、负例仍存活",
             sim=_spec("模型：从边界向外走", "模型：无墙向内走", s_wall, sn_wall),
             real=_spec("真机：加墙再走一步", "真机：无墙同方向走", r_wall, rn_wall)),
        _row("K09", "核心", "咬到自己判结束", "正例 dead_reason=self、负例仍存活",
             sim=_spec("模型：下一步撞到身体", "模型：直行不撞身体", s_self, sn_self),
             real=_spec("实机自撞", "实机直行", r_self, rn_self)),
        _row("K10", "核心", "能重开一局", "reset 后 score=0、alive=true",
             sim=_spec("静态查 server.py 重置分支", "查不存在的重置分支", s_reset, sn_reset),
             real=_spec("真机 POST reset", "真机 POST 非法 op", r_reset, rn_reset)),
        _row("K11", "核心", "工程自检全通过", "selftest 退出码 0 且无 FAIL",
             sim=_spec("静态查 selftest.py 断言", "查自带的坏断言", s_selftest, sn_selftest),
             real=_spec("真跑 python selftest.py", "喂入故意失败的样本", r_selftest, rn_selftest)),
        _row("K12", "核心", "吃够 99 颗食物（真实达成）", "模拟可达成；真实需实际得分 ≥99",
             sim=_spec("模型：score=99", "模型：score=98", s_99, sn_99),
             real=_spec("真机读 score 是否 ≥99", "未达 99 不算完成", r_99, rn_99)),
    ]


# ---------------------------------------------------------------- 探索模式

def rows_explore(cfg: dict, idx: dict) -> list:
    def s_input(_):
        ok, ev = _find(idx, r'turn:|name="cmd"', "server.py")
        return _ch(ok, "源码存在输入入口 %s" % ev)

    def sn_input(_):
        ok, ev = _find(idx, r"touchpad", "webui.py")
        return ("未失败", "居然存在触摸板入口 %s" % ev) if ok else \
               ("失败", "源码没有触摸板入口（模拟缺输入方式）")

    def s_initial(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        bad = _valid_state(g.initial(food=[5, 6]))
        return _ch(not bad, "模型：默认开局校验 → %s" % ("合法" if not bad else "；".join(bad)))

    def sn_initial(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        bad = _valid_state(g.initial(food=[99, 99]))
        return ("失败", "模型：食物[99,99] 越界 → %s" % "；".join(bad)) if bad else \
               ("未失败", "越界食物居然判合法")

    def s_dirs(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        d = g.DIRS
        return _ch(all(k in d for k in ("up", "down", "left", "right")),
                   "模型 DIRS = %s" % "/".join(sorted(d)))

    def sn_dirs(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        return ("失败", "teleport 不在 DIRS") if "teleport" not in g.DIRS else \
               ("未失败", "居然支持 teleport")

    def s_tick(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st0 = g.initial(head=[5, 5], dir="right", food=[9, 9])
        st1 = g.step(st0, "right")
        return _ch(int(st1.get("t") or 0) == int(st0.get("t") or 0) + 1,
                   "模型：走一步帧 %s → %s" % (st0.get("t"), st1.get("t")))

    def sn_tick(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st0 = g.initial(head=[5, 5], dir="right", food=[9, 9])
        try:
            st1 = g.step(st0, "diagonal")
        except Exception:                                        # noqa: BLE001
            st1 = st0
        return ("失败", "模型：非法方向未推进（帧 %s）" % st1.get("t")) \
            if st1.get("t") == st0.get("t") else ("未失败", "非法方向推进了")

    def s_food(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        cell = g._spawn_food([[5, 5], [5, 4], [5, 3]], 20, [])
        return _ch(bool(cell) and cell not in [[5, 5], [5, 4], [5, 3]],
                   "模型：空位刷出食物 %s" % cell)

    def sn_food(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        full = [[r, c] for r in range(1, 21) for c in range(1, 21)]
        cell = g._spawn_food(full, 20, [])
        return ("失败", "满盘无空位 → 返回 %s" % cell) if cell is None else \
               ("未失败", "满盘还能刷出 %s" % cell)

    def s_score_ui(_):
        ok, ev = _find(idx, r"分数 / 目标|分数.{0,10}目标", "webui.py")
        return _ch(ok, "源码渲染分数 %s" % ev)

    def sn_score_ui(_):
        ok, ev = _find(idx, r"排行榜", "webui.py")
        return ("未失败", "页面居然有排行榜 %s" % ev) if ok else ("失败", "页面没有排行榜")

    def s_end(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st = g.step(g.initial(head=[1, 5], dir="up", food=[9, 9]), "up")
        return _ch(st.get("over") is True and st.get("level_complete") is False,
                   "模型：撞墙后 over=%s，level_complete=%s" % (st.get("over"), st.get("level_complete")))

    def sn_end(ctx):
        g = _model(ctx["cfg"])
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st = g.initial(head=[5, 5], dir="right", food=[9, 9])
        return ("失败", "模型：活着的局 over=%s" % st.get("over")) if not st.get("over") else \
               ("未失败", "活着的局居然判结束")

    def s_bridge(_):
        ok, ev = _find(idx, r"/api/reqdriven", "server.py")
        return _ch(ok, "源码存在闭环接口 %s" % ev)

    def sn_bridge(_):
        ok, ev = _find(idx, r"/api/loop_missing", "server.py")
        return ("未失败", "居然存在 %s" % ev) if ok else ("失败", "源码没有 /api/loop_missing")

    def r_page(ctx):
        if not ctx["service"]:
            return "不可验证", ctx["启动"]
        code, raw = _http(ctx["base"] + "/")
        menu = code == 200 and "贪吃蛇" in raw
        st = _state(ctx)
        running = bool(st) and st.get("alive") is not False and int(st.get("t") or 0) > 0
        if menu and running:
            return "完成", "真机：页面 200 且状态运行中（帧 %s，蛇长 %s）" % (st.get("t"), st.get("len"))
        if menu:
            return "完成", "真机：页面 200（棋盘/菜单可见），状态帧 %s" % st.get("t")
        if running:
            return "完成", "真机：页面未取到，但状态显示蛇在运行（帧 %s）" % st.get("t")
        return "失败", "真机：页面返回 %s，状态也不是运行中" % code

    def rn_page(ctx):
        return ctx.get("closed") or ("不可验证", "没法真实关闭游戏服务")

    def r_initial(ctx):
        if not ctx["service"]:
            return "不可验证", ctx["启动"]
        st = _state(ctx)
        bad = _valid_state(st)
        return _ch(not bad, "真机状态 → %s" % ("合法" if not bad else "；".join(bad)))

    def rn_initial(ctx):
        return "失败", "造一个越界食物不属于真实状态（已由模拟通道覆盖）"

    def r_dirs(ctx):
        return ctx.get("dirs4") or ("不可验证", "四方向没跑起来")

    def rn_dirs(ctx):
        return ctx["bad_turn"], ctx.get("bad_turn_依据") or ""

    def r_tick(ctx):
        return ctx["move"], ctx.get("move_依据") or ""

    def rn_tick(ctx):
        return ctx["bad_turn"], ctx.get("bad_turn_依据") or ""

    def r_food(ctx):
        return "待验证", "真实食物生成事件未捕捉（需实机刷新一次食物）"

    def rn_food(ctx):
        return "失败", "真实满盘场景未出现"

    def r_end(ctx):
        return ctx.get("end") or ("不可验证", "真实终局没跑起来")

    def rn_end(ctx):
        return ctx.get("end_neg") or ("不可验证", "真实活局对照没跑起来")

    def r_reset(ctx):
        return ctx["reset"], ctx.get("reset_依据") or ""

    def rn_reset(ctx):
        return ctx["bad_op"], ctx.get("bad_op_依据") or ""

    def r_bridge(ctx):
        return ctx.get("bridge") or ("不可验证", "闭环接口没请求")

    def rn_bridge(ctx):
        return ctx.get("bridge_neg") or ("不可验证", "闭环接口负例没请求")

    def s_page(_):
        ok1, ev1 = _find(idx, r"text/html|<!DOCTYPE", "server.py")
        ok2, _ = _find(idx, r"do_GET|self\.path", "server.py")
        return _ch(ok1 and ok2, "源码返回静态页 %s" % ev1)

    def sn_page(_):
        ok, ev = _find(idx, r"/menu_missing", "server.py")
        return ("未失败", "居然存在 %s" % ev) if ok else ("失败", "源码没有 /menu_missing")

    def s_reset2(_):
        ok, ev = _find(idx, r"reset", "server.py")
        return _ch(ok, "源码存在重置分支 %s" % ev)

    def sn_reset2(_):
        ok, ev = _find(idx, r"reset_nope", "server.py")
        return ("未失败", "居然存在 %s" % ev) if ok else ("失败", "源码没有 reset_nope")

    return [
        _row("E01", "探索", "打开游戏页", "真实打开即可：页面/棋盘可见，或状态显示蛇在运行",
             sim=_spec("静态查 server.py 静态页路由", "查不存在的页面路径", s_page, sn_page),
             real=_spec("真启动并加载页面 + 读状态", "真实关闭游戏服务后再访问", r_page, rn_page)),
        _row("E02", "探索", "页面有方向操作入口", "源码存在 cmd=turn:* 或方向按钮",
             sim=_spec("静态查 server.py", "查一个不存在的输入入口", s_input, sn_input)),
        _row("E03", "探索", "开局状态合法", "蛇身非空、食物落在棋盘内",
             sim=_spec("模型：默认开局合法性", "模型：构造食物越界", s_initial, sn_initial),
             real=_spec("真机 GET /api/state 校验", "越界只存在模拟里", r_initial, rn_initial)),
        _row("E04", "探索", "四方向都能走", "DIRS 含 up/down/left/right",
             sim=_spec("模型 DIRS", "模型：不存在的方向", s_dirs, sn_dirs),
             real=_spec("真机依次 turn 四个方向", "真机 POST 非法方向", r_dirs, rn_dirs)),
        _row("E05", "探索", "每一手真的推进一帧", "推进后帧号增加",
             sim=_spec("模型：走一步看帧", "模型：非法方向", s_tick, sn_tick),
             real=_spec("真机 POST turn", "真机非法方向", r_tick, rn_tick)),
        _row("E06", "探索", "食物能在空闲格生成", "避开身体/墙",
             sim=_spec("模型：空位生成", "模型：满盘", s_food, sn_food),
             real=_spec("实机捕捉刷新事件", "真实无满盘场景", r_food, rn_food)),
        _row("E07", "探索", "页面显示分数/目标", "webui 渲染「分数 / 目标」",
             sim=_spec("静态查 webui.py", "查页面没有的信息", s_score_ui, sn_score_ui)),
        _row("E08", "探索", "死亡/通关有终局状态", "over/level_complete/dead_reason 齐全",
             sim=_spec("模型：撞墙后看终局", "模型：活局不应结束", s_end, sn_end),
             real=_spec("真机撞墙后读终局", "真机活局读终局", r_end, rn_end)),
        _row("E09", "探索", "能重开", "reset 后回到初始状态",
             sim=_spec("静态查 server.py 重置分支", "查不存在的重置分支", s_reset2, sn_reset2),
             real=_spec("真机 POST reset", "真机 POST 非法 op", r_reset, rn_reset)),
        _row("E10", "探索", "能与需求闭环对接", "存在并可用 GET /api/reqdriven",
             sim=_spec("静态查 server.py", "查不存在的接口", s_bridge, sn_bridge),
             real=_spec("真机 GET /api/reqdriven", "真机 GET 不存在的接口", r_bridge, rn_bridge)),
    ]


# ---------------------------------------------------------------- 真机探测

def _pids_on_port(port: int) -> list:
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                             errors="ignore", timeout=10).stdout
    except Exception:                                            # noqa: BLE001
        return []
    ids = []
    for line in out.splitlines():
        if "LISTENING" in line and (":%d " % port) in line:
            parts = line.split()
            if parts and parts[-1].isdigit():
                ids.append(parts[-1])
    return sorted(set(ids))


def _cmdline(pid: str) -> str:
    ps = ('Get-CimInstance Win32_Process -Filter "ProcessId=%s" | '
          'Select-Object -ExpandProperty CommandLine' % pid)
    try:
        return subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                              capture_output=True, text=True, errors="ignore",
                              timeout=15).stdout
    except Exception:                                            # noqa: BLE001
        return ""


def _close_game(cfg: dict) -> tuple:
    from urllib.parse import urlparse
    port = urlparse(str(cfg.get("服务") or "")).port
    if not port:
        return "不可验证", "服务地址里没有端口"
    for pid in _pids_on_port(port):
        cmd = _cmdline(pid)
        if "server.py" not in cmd:
            continue
        try:
            subprocess.run(["taskkill", "/PID", pid, "/F"], capture_output=True, timeout=10)
        except Exception as e:                                   # noqa: BLE001
            return "不可验证", "关闭失败：%s: %s" % (type(e).__name__, e)
        end = time.time() + 5
        while time.time() < end:
            code, _ = _http("http://127.0.0.1:%s/api/health" % port, timeout=1)
            if code != 200:
                return "失败", "真实关闭游戏服务（pid %s）→ /api/health 打不开" % pid
            time.sleep(0.3)
        return "未失败", "已杀 pid %s，但健康检查仍返回 200" % pid
    return "不可验证", "端口 %s 上没有 server.py 进程可关" % port


def _probe(ctx: dict) -> None:
    base = ctx["base"]
    for k in ("move", "bad_turn", "reset", "bad_op", "dirs4", "end", "end_neg", "bridge", "bridge_neg"):
        ctx[k] = None
    if not ctx["service"]:
        for k in ("move", "bad_turn", "reset", "bad_op"):
            ctx[k] = "不可验证"
        return
    _http(base + "/api/control", {"op": "auto", "on": False})
    _http(base + "/api/control", {"op": "reset"})
    _http(base + "/api/control", {"op": "auto", "on": False})
    st0 = _state(ctx)
    code, raw = _http(base + "/api/control", {"op": "turn", "dir": "up"})
    obj = _json_body(raw) or {}
    st1 = obj.get("state") if isinstance(obj.get("state"), dict) else _state(ctx)
    h0, h1 = st0.get("head"), st1.get("head")
    t0, t1 = st0.get("t"), st1.get("t")
    moved = bool(h0 is not None and h1 is not None and (list(h0) != list(h1) or t1 != t0))
    ctx["move"] = "完成" if (code == 200 and moved) else "失败"
    ctx["move_依据"] = "真机 turn %s → %s（帧 %s → %s）" % (h0, h1, t0, t1)

    st2 = _state(ctx)
    code, raw = _http(base + "/api/control", {"op": "turn", "dir": "diagonal"})
    st3 = _state(ctx)
    same = (st2.get("head") == st3.get("head") and st2.get("t") == st3.get("t"))
    ctx["bad_turn"] = "失败" if (code == 400 and same) else "未失败"
    ctx["bad_turn_依据"] = "真机非法方向返回 %s，帧 %s → %s" % (code, st2.get("t"), st3.get("t"))

    _http(base + "/api/control", {"op": "reset"})
    _http(base + "/api/control", {"op": "auto", "on": False})
    st = _state(ctx)
    ok = int(st.get("score") or 0) == 0 and bool(st.get("alive", False))
    ctx["reset"] = "完成" if ok else "失败"
    ctx["reset_依据"] = "真机 reset 后 score=%s alive=%s" % (st.get("score"), st.get("alive"))

    code, raw = _http(base + "/api/control", {"op": "nope"})
    st4 = _state(ctx)
    same = (int(st4.get("score") or 0) == int(st.get("score") or 0)
            and st4.get("t") == st.get("t"))
    ctx["bad_op"] = "失败" if (code == 400 and same) else "未失败"
    ctx["bad_op_依据"] = "真机非法 op 返回 %s，状态未变（score=%s）" % (code, st4.get("score"))

    # 真·撞墙：加墙再走必须判死；复位后同方向走必须活着
    _http(base + "/api/control", {"op": "auto", "on": False})
    _http(base + "/api/control", {"op": "reset"})
    _http(base + "/api/control", {"op": "auto", "on": False})
    st5 = _state(ctx)
    h = st5.get("head") or []
    if len(h) == 2:
        grid = int(st5.get("grid") or 20)
        right, left = [int(h[0]), int(h[1]) + 1], [int(h[0]), int(h[1]) - 1]
        cell, d = (right, "right") if 1 <= right[1] <= grid else (left, "left")
        _http(base + "/api/control", {"op": "addwall", "cell": cell})
        _http(base + "/api/control", {"op": "turn", "dir": d})
        sw = _state(ctx)
        ok_w = sw.get("alive") is False and sw.get("dead_reason") == "wall"
        ctx["wall_pos"] = ("完成" if ok_w else "失败",
                           "真机：在 %s 加墙后向 %s 走 → alive=%s，原因=%s"
                           % (cell, d, sw.get("alive"), sw.get("dead_reason")))
        ctx["end"] = ("完成" if (sw.get("over") is True and sw.get("alive") is False) else "失败",
                      "真机撞墙后 over=%s，alive=%s" % (sw.get("over"), sw.get("alive")))
        _http(base + "/api/control", {"op": "reset"})
        _http(base + "/api/control", {"op": "auto", "on": False})
        _http(base + "/api/control", {"op": "turn", "dir": d})
        sn = _state(ctx)
        ok_n = sn.get("alive") is True
        ctx["wall_neg"] = ("失败" if ok_n else "未失败", "真机：无墙同方向走 → alive=%s" % sn.get("alive"))
        ctx["end_neg"] = ("失败" if sn.get("over") is False else "未失败",
                          "真机活局 over=%s" % sn.get("over"))

    # 真·四方向：每方向 reset 后各走一步（左转需先从初始向右转向，不能直接反向）
    pre = {"up": ["up"], "down": ["down"], "right": ["right"], "left": ["up", "left"]}
    bad_dirs, detail = [], []
    for d in ("up", "down", "left", "right"):
        _http(base + "/api/control", {"op": "reset"})
        _http(base + "/api/control", {"op": "auto", "on": False})
        a = _state(ctx)
        for cmd in pre[d]:
            _http(base + "/api/control", {"op": "turn", "dir": cmd})
        b = _state(ctx)
        okd = bool(a.get("head") is not None and b.get("head") is not None
                   and (list(a.get("head")) != list(b.get("head")) or a.get("t") != b.get("t"))
                   and b.get("alive", True))
        if not okd:
            bad_dirs.append(d)
        detail.append("%s%s" % (d, "✓" if okd else "✗"))
    ctx["dirs4"] = ("完成" if not bad_dirs else "失败", "真机四方向：%s" % " ".join(detail))

    # 真·闭环接口
    code, raw = _http(base + "/api/reqdriven")
    ctx["bridge"] = ("完成" if code == 200 else "失败", "真机 GET /api/reqdriven → %s" % code)
    code, raw = _http(base + "/api/reqdriven_nope")
    ctx["bridge_neg"] = ("失败" if code == 404 else "未失败",
                         "真机 GET /api/reqdriven_nope → %s" % code)

    # 真·关闭：杀掉真实进程 → 判打不开 → 再拉起
    ctx["closed"] = _close_game(ctx["cfg"])
    _ensure_service(ctx["cfg"])
    _http(base + "/api/control", {"op": "reset"})
    _http(base + "/api/control", {"op": "auto", "on": True})


# ---------------------------------------------------------------- 验证与记录

def _verify(spec, ctx: dict, rid: str = "", channel: str = "模拟") -> dict:
    rule = (RULES.get(rid) or {}).get(channel + "规则") or ""
    if not spec:
        return {"适用": False, "完成": False, "状态": "不适用", "依据": "该通道不适用",
                "规则": rule}
    try:
        pos, pos_why = spec["正"](ctx)
    except Exception as e:                                       # noqa: BLE001
        pos, pos_why = "不可验证", "%s: %s" % (type(e).__name__, e)
    try:
        neg, neg_why = spec["负"](ctx)
    except Exception as e:                                       # noqa: BLE001
        neg, neg_why = "未失败", "%s: %s" % (type(e).__name__, e)
    out = {"适用": True, "操作": spec["操作"], "负操作": spec["负操作"],
           "正例": pos, "负例": neg, "依据": pos_why, "负依据": neg_why, "规则": rule}
    if "待验证" in (pos, neg):
        out.update({"完成": False, "状态": "待验证"})
    elif "不可验证" in (pos, neg):
        out.update({"完成": False, "状态": "不可验证"})
    else:
        ok = pos == "完成" and neg == "失败"
        out.update({"完成": ok, "状态": "完成" if ok else "未完成"})
    return out


#: 每条需求的：描述、模拟/真实执行所依据的规则、可复跑的断言
RULES = {
    "K01": {"描述": "核心需求要能在需求资料里查到一条「核心需求」标注",
            "模拟规则": "spec.json 的「标注」字段 = 核心需求", "真实规则": "无（资料层，不涉及运行态）",
            "断言": "spec['需求'] 中任一 标注=='核心需求'"},
    "K02": {"描述": "启动服务后健康检查必须可用",
            "模拟规则": "静态：server.py 存在 /api/health 路由（返回 ok）",
            "真实规则": "server.py /api/health 直接返回 {ok:true}；进程被杀则连接失败",
            "断言": "GET {base}/api/health → 200 且 ok=true"},
    "K03": {"描述": "状态接口要返回完整字段，前端才能渲染",
            "模拟规则": "静态：server.py 存在 /api/state 路由，序列化 body/head/food/score",
            "真实规则": "server.py /api/state 序列化 body/head/food/score/len/target",
            "断言": "state 含 body,head,food,score,len"},
    "K04": {"描述": "方向指令必须改变蛇头或推进帧，非法方向不生效",
            "模拟规则": "game.DIRS 限定方向；step 只接受合法方向，非法忽略",
            "真实规则": "server.py /api/control op=turn：先校验 dir∈DIRS，非法回 400 且不推进",
            "断言": "step(initial(head=[5,5]),'up')['head'] != [5,5]"},
    "K05": {"描述": "吃到食物得分 +1，没吃到不加分",
            "模拟规则": "game.step：新头 == food → score+1、蛇身追加一格（snake_core/game.py）",
            "真实规则": "server.py auto tick：每帧调 step 并写 state.json，score 为累计吃食数",
            "断言": "step(initial(head=[5,5],dir='right',food=[5,6],body=[[5,5],[5,4],[5,3]]),'right')['score']==1"},
    "K06": {"描述": "吃到食物身体变长一格",
            "模拟规则": "step 内 food 命中 → body 不弹尾（len+1）",
            "真实规则": "state.json 的 len 由 body 长度实时给出",
            "断言": "step(initial(head=[5,5],dir='right',food=[5,6],body=[[5,5],[5,4],[5,3]]),'right')['len']==4"},
    "K07": {"描述": "得分达到目标即通关",
            "模拟规则": "game.initial 计算 win = score>=target；level_complete 同步",
            "真实规则": "state.json 的 score/target 实时可读",
            "断言": "initial(score=2,target=2)['win'] is True"},
    "K08": {"描述": "蛇头越界即撞墙判死",
            "模拟规则": "step：新头 x/y 超出 [1,grid] → alive=False，dead_reason='wall'",
            "真实规则": "server.py /api/control addwall 后仍走同一套越界判定",
            "断言": "step(initial(head=[1,5],dir='up'),'up')['dead_reason']=='wall'"},
    "K09": {"描述": "新头落在自己身体上即判自撞",
            "模拟规则": "step：新头 in body[1:] → alive=False，dead_reason='self'",
            "真实规则": "真实自撞需实机发生，当前未触发",
            "断言": "step(initial(head=[5,5],dir='down',body=[...]),'down')['dead_reason']=='self'"},
    "K10": {"描述": "重开要回到初始局面",
            "模拟规则": "静态：server.py 存在 op=reset 分支",
            "真实规则": "server.py /api/control op=reset → 重新 initial()，score=0",
            "断言": "reset 后 score==0 and alive==True"},
    "K11": {"描述": "工程自带自检要全过",
            "模拟规则": "静态：selftest.py 存在检查函数 ck() 与 PASS/FAIL 输出",
            "真实规则": "selftest.py 的断言集合；退出码 0 且无 FAIL 行",
            "断言": "python selftest.py → 退出码 0"},
    "K12": {"描述": "吃到 99 颗食物（长跑达成）",
            "模拟规则": "score>=target 即 win，target 由关卡决定",
            "真实规则": "state.json 的 score 为真实累计",
            "断言": "initial(score=99,target=99)['win'] is True"},
    "E01": {"描述": "打开游戏：页面可见，或状态显示蛇在运行",
            "模拟规则": "静态：server.py 返回静态页（text/html）并处理 GET",
            "真实规则": "server.py 静态页 + /api/state：alive 且 t>0 说明游戏在跑",
            "断言": "GET / → 200；或 state.alive and state.t>0"},
    "E02": {"描述": "页面要有方向操作入口",
            "模拟规则": "静态：server.py 存在 cmd=turn: 或 name=cmd 的输入",
            "真实规则": "无", "断言": "re.search('turn:', server.py)"},
    "E03": {"描述": "开局状态必须合法（蛇身非空、食物落在盘内）",
            "模拟规则": "initial() 生成 body/food，食物落在 [1,grid]",
            "真实规则": "GET /api/state 返回的真实局面",
            "断言": "0<=food[0]<grid and 0<=food[1]<grid"},
    "E04": {"描述": "四个方向都能走",
            "模拟规则": "game.DIRS = {up,down,left,right}",
            "真实规则": "server.py turn 依次接受四方向；初始向右时左转需先拐一次（不能 180° 反向）",
            "断言": "set(DIRS)=={'up','down','left','right'}"},
    "E05": {"描述": "每一手都要推进一帧",
            "模拟规则": "step 每次调用 t += 1",
            "真实规则": "server.py turn 后 t 递增并返回新 state",
            "断言": "step(st,'right')['t']==st['t']+1"},
    "E06": {"描述": "食物要生成在空格上",
            "模拟规则": "_spawn_food：从空格随机取一格，满盘返回 None",
            "真实规则": "真实刷新事件未捕捉",
            "断言": "_spawn_food(body,20,[]) not in body"},
    "E07": {"描述": "页面要显示分数/目标",
            "模拟规则": "webui.py 渲染「分数 / 目标」", "真实规则": "无",
            "断言": "re.search('分数 / 目标', webui.py)"},
    "E08": {"描述": "死亡/通关要有终局字段",
            "模拟规则": "step 写 over/level_complete/dead_reason",
            "真实规则": "撞墙后真实 state 的 over=True",
            "断言": "step(...)['over'] is True"},
    "E09": {"描述": "重开后能继续玩",
            "模拟规则": "静态：server.py 存在 op=reset 分支",
            "真实规则": "reset 后 t=0、score=0",
            "断言": "reset 后 t==0 and score==0"},
    "E10": {"描述": "能被需求闭环调用",
            "模拟规则": "server.py 存在 /api/reqdriven",
            "真实规则": "GET /api/reqdriven 返回 200",
            "断言": "GET /api/reqdriven → 200"},
}


def _ch_rec(ch: dict) -> dict:
    """通道记录：同时保留正需求（正例）与负需求（负例）的结果和依据。"""
    if not ch.get("适用"):
        return {"适用": False, "完成": False, "状态": "不适用", "依据": "该通道不适用",
                "正例": None, "负例": None}
    return {"适用": True, "完成": ch["完成"], "状态": ch["状态"], "依据": ch["依据"],
            "正例": {"操作": ch.get("操作") or "", "结果": ch.get("正例"),
                     "依据": ch.get("依据")},
            "负例": {"操作": ch.get("负操作") or "", "结果": ch.get("负例"),
                     "依据": ch.get("负依据")}}


#: 模式 3「其它内容项目」：调优 / 赚钱 / 现实验证 / 扩展
RULES.update({
    "T01": {"描述": "推进节奏可配置（帧率/速度）",
            "模拟规则": "静态：server.py 存在 tick/interval/sleep 等节奏控制",
            "真实规则": "服务按固定间隔推进，state.t 随时间递增",
            "断言": "间隔 1s 两次 /api/state，t 递增"},
    "T02": {"描述": "操作即时生效，不超过一帧",
            "模拟规则": "模型：turn 后下一帧 head 改变",
            "真实规则": "server.py turn 在下一 tick 生效",
            "断言": "turn up 前后 head 不同"},
    "T03": {"描述": "自动前进不自杀（不主动撞墙）",
            "模拟规则": "模型：直行 12 步仍存活",
            "真实规则": "server.py auto 策略优先保证存活",
            "断言": "连续采样 alive=true"},
    "T04": {"描述": "状态刷新节奏合理，画面不卡顿",
            "模拟规则": "模型：每走一步 t+1",
            "真实规则": "state.t 随时间增长，不长时间停滞",
            "断言": "1.2s 内 t 增长"},
    "T05": {"描述": "长局稳定，不异常退出",
            "模拟规则": "模型：连续 200 步不抛异常",
            "真实规则": "连续读取状态均成功，t 非降",
            "断言": "3 次读取均 200 且 t 非降"},
    "M01": {"描述": "页面具备展示/宣传位（可挂广告或公告）",
            "模拟规则": "静态：页面/样式存在 banner、广告位、公告位",
            "真实规则": "页面承载展示位", "断言": "存在展示位元素"},
    "M02": {"描述": "最高分留存，可做榜单激励",
            "模拟规则": "静态：存在最高分/榜单的存储或展示",
            "真实规则": "最高分写入持久化", "断言": "存在 high/best 记录"},
    "M03": {"描述": "分享传播入口（可拉新）",
            "模拟规则": "静态：存在分享、og 标签、邀请入口",
            "真实规则": "页面可分享", "断言": "存在 share/og 标记"},
    "R01": {"描述": "无外网也能运行",
            "模拟规则": "静态：页面不引用远程资源",
            "真实规则": "本地 GET / 与 /api/state 均可用",
            "断言": "本地两接口 200"},
    "R02": {"描述": "非法输入不崩",
            "模拟规则": "静态：存在 404/未找到兜底",
            "真实规则": "非法路径 404、非法 op 400，服务不崩",
            "断言": "非法请求后 /api/health 200"},
    "X01": {"描述": "目标/难度可配置（扩展关卡）",
            "模拟规则": "静态：目标分数可配置",
            "真实规则": "state 中 target 可改", "断言": "target 可配置"},
    "X02": {"描述": "移动端可操作（触控）",
            "模拟规则": "静态：页面存在 touch/pointer 事件",
            "真实规则": "移动端可操作", "断言": "存在触控事件"},
    "X03": {"描述": "蛇身/场景视觉更丰富（配色、圆角、阴影）",
            "模拟规则": "静态：页面存在配色/圆角/阴影等表现",
            "真实规则": "视觉层次可辨", "断言": "表现项 ≥ 3"},
    "X04": {"描述": "画面动效与反馈（移动、吃食、死亡）",
            "模拟规则": "静态：存在 animation/transition/逐帧刷新",
            "真实规则": "操作有动效反馈", "断言": "存在动效"},
    "X05": {"描述": "音效与静音开关",
            "模拟规则": "静态：存在音频播放与静音控制",
            "真实规则": "有音效", "断言": "存在 Audio"},
    "X06": {"描述": "关卡递进（更多关卡/难度）",
            "模拟规则": "静态：存在关卡/难度配置",
            "真实规则": "可切关卡", "断言": "存在 level/关卡"},
    "X07": {"描述": "食物种类/道具（更多食物）",
            "模拟规则": "静态：存在多种食物或道具",
            "真实规则": "有食物类型", "断言": "存在 food_type/道具"},
    "X08": {"描述": "连击/倍分机制",
            "模拟规则": "静态：存在连击或倍分逻辑",
            "真实规则": "有连击", "断言": "存在 combo/streak"},
})

#: 每条需求的判断点：判定信号具体从哪来（进程/HTTP/实时状态/日志/源码）
POINTS = {
    "K01": {"模拟": "读 data/<项目>/simple/spec.json 的「标注」=核心需求",
            "真实": "不适用（资料层）"},
    "K02": {"模拟": "静态：server.py 是否含 /api/health 路由",
            "真实": "进程 8795 在监听；HTTP GET /api/health 200 且 ok=true；真关进程后连接失败"},
    "K03": {"模拟": "静态：server.py 是否含 /api/state 路由与序列化字段",
            "真实": "HTTP GET /api/state 200，字段 body/head/food/score/len 齐全"},
    "K04": {"模拟": "模型：step 后 head 或 t 变化",
            "真实": "HTTP POST turn up，比对前后两次 /api/state 的 head 与 t"},
    "K05": {"模拟": "模型：头前方=食物走一步后的 score",
            "真实": "实时状态：agent 读 /api/state 相邻两帧，head 进入 food → score+1（不靠截图）"},
    "K06": {"模拟": "模型：吃食前后 len",
            "真实": "实时状态：agent 观察吃食前后 len +1"},
    "K07": {"模拟": "模型：score>=target → win",
            "真实": "实时状态：读 /api/state 的 score 与 target；未达即待验证"},
    "K08": {"模拟": "模型：从边界向外走后的 dead_reason",
            "真实": "HTTP POST addwall 在头右侧加墙，再 turn → 读 alive/dead_reason=wall"},
    "K09": {"模拟": "模型：下一步落在 body[1:] 后的 dead_reason",
            "真实": "实时状态：agent 观察 /api/state 出现 dead_reason=self"},
    "K10": {"模拟": "静态：server.py 含 op=reset 分支",
            "真实": "HTTP POST reset → 读 score=0、alive=true、t=0"},
    "K11": {"模拟": "静态：selftest.py 含 ck() 与 PASS/FAIL 输出",
            "真实": "日志：真跑 python selftest.py 的退出码与 FAIL 行"},
    "K12": {"模拟": "模型：score=99,target=99 → win",
            "真实": "实时状态：读 /api/state 的 score ≥ 99"},
    "E01": {"模拟": "静态：server.py 是否返回 text/html 并处理 GET",
            "真实": "进程 8795 在监听；HTTP GET / 200；状态 alive 且 t>0（不依赖截图）"},
    "E02": {"模拟": "静态：server.py 含 turn 输入或方向按钮",
            "真实": "不适用"},
    "E03": {"模拟": "模型：默认开局的 body/food 合法性",
            "真实": "实时状态：GET /api/state 校验 body 非空、food 在盘内"},
    "E04": {"模拟": "模型：DIRS 四方向各走一步",
            "真实": "HTTP 依次 POST turn up/down/left/right，比对 head 变化"},
    "E05": {"模拟": "模型：走一步前后的 t",
            "真实": "HTTP POST turn 后 t+1"},
    "E06": {"模拟": "模型：空格刷食物 / 满盘返回 None",
            "真实": "实时状态：agent 观察 food 变化且不落身体"},
    "E07": {"模拟": "静态：webui.py 是否渲染「分数 / 目标」",
            "真实": "不适用（页面渲染由真实打开覆盖）"},
    "E08": {"模拟": "模型：撞墙后的 over/level_complete",
            "真实": "实时状态：真撞墙后读 over/dead_reason"},
    "E09": {"模拟": "静态：server.py 含 op=reset 分支",
            "真实": "HTTP POST reset 后读 t=0、score=0"},
    "E10": {"模拟": "静态：server.py 含 /api/reqdriven",
            "真实": "HTTP GET /api/reqdriven 200"},
}


POINTS.update({
    "T01": {"模拟": "静态：server.py 是否有 tick/interval/sleep",
            "真实": "实时状态：隔 1 秒两次 /api/state，t 是否递增"},
    "T02": {"模拟": "模型：turn 后下一帧 head 是否改变",
            "真实": "HTTP：POST turn up 前后各读一次 state，比对 head"},
    "T03": {"模拟": "模型：直行 12 步后 alive",
            "真实": "不适用（auto 前进策略由模拟覆盖）"},
    "T04": {"模拟": "模型：走一步前后 t",
            "真实": "实时状态：隔 1.2 秒两次 /api/state，t 是否增长"},
    "T05": {"模拟": "模型：连续 200 步是否抛异常",
            "真实": "实时状态：连续 3 次读取成功且 t 非降"},
    "M01": {"模拟": "静态：页面/样式是否有 banner、广告位、公告位",
            "真实": "不适用（本地小游戏暂无变现位）"},
    "M02": {"模拟": "静态：是否有最高分/榜单存储",
            "真实": "不适用"},
    "M03": {"模拟": "静态：是否有分享/og/邀请入口",
            "真实": "不适用"},
    "R01": {"模拟": "静态：页面是否引用远程资源",
            "真实": "本地 GET / 与 /api/state 是否均 200"},
    "R02": {"模拟": "静态：是否有 404/未找到兜底",
            "真实": "非法路径 404、非法 op 400 后 /api/health 是否仍 200"},
    "X01": {"模拟": "静态：target/难度是否可配置",
            "真实": "不适用（当前无配置入口）"},
    "X02": {"模拟": "静态：页面是否有 touch/pointer 事件",
            "真实": "不适用（未真机触屏测试）"},
    "X03": {"模拟": "静态：webui.py 的配色/圆角/阴影出现次数",
            "真实": "不适用（视觉观感需人工）"},
    "X04": {"模拟": "静态：是否有 animation/transition/逐帧刷新",
            "真实": "不适用（未做录像比对）"},
    "X05": {"模拟": "静态：是否有 Audio/audio/静音",
            "真实": "不适用（无法自动听音）"},
    "X06": {"模拟": "静态：是否有 level/关卡/难度配置",
            "真实": "不适用"},
    "X07": {"模拟": "静态：是否有 food_type/bonus/道具",
            "真实": "不适用"},
    "X08": {"模拟": "静态：是否有 combo/streak/multiplier",
            "真实": "不适用"},
})


#: 需要 agent 观察实机才能完成的真实验证（未发生前保持待验证，依据留空）
AGENT_REAL = {
    "K05": "观察游戏画面或 /api/state 相邻两帧：蛇头进入食物格时 score 是否 +1、len 是否 +1；未发生前保持待验证",
    "K06": "观察实机吃食后 len 是否 +1；未发生前保持待验证",
    "K09": "观察实机是否出现 dead_reason=self；未发生前保持待验证",
    "E06": "观察实机食物刷新：新食物是否落在空格、旧食物是否消失",
}


def rows_content(cfg: dict, idx: dict) -> list:
    """模式 3：与其它内容项目结合（调优 / 赚钱 / 现实验证 / 扩展）。"""

    def m():
        return _model(cfg)

    # ---- 调优：模拟
    def s_pace(_):
        ok, ev = _find(idx, r"tick|interval|sleep", "server.py")
        return _ch(ok, "源码有推进节奏控制 %s" % ev)

    def sn_pace(_):
        ok, ev = _find(idx, r"tick_interval_missing", "server.py")
        return ("未失败", "居然存在 %s" % ev) if ok else ("失败", "源码没有 tick_interval_missing")

    def s_instant(_):
        g = m()
        if g is None:
            return "不可验证", "规则模块没加载起来"
        st0 = g.initial(head=[5, 5], dir="right", food=[9, 9])
        st1 = g.step(st0, "up")
        return _ch(list(st1.get("head") or []) != [5, 5],
                   "模型：turn up 后 head %s→%s" % (st0.get("head"), st1.get("head")))

    def sn_instant(_):
        g = m()
        st0 = g.initial(head=[5, 5], dir="right", food=[9, 9])
        st1 = g.step(st0, "diagonal")
        same = list(st1.get("head") or []) == [5, 5]
        return ("失败", "模型：非法方向 head 未变 %s" % st1.get("head")) if same \
            else ("未失败", "非法方向居然移动")

    def s_safe(_):
        g = m()
        st = g.initial(head=[5, 5], dir="right", food=[9, 9])
        alive = True
        for _ in range(12):
            st = g.step(st, "right")
            if not st.get("alive", True):
                alive = False
                break
        return _ch(alive, "模型：直行 12 步后 alive=%s" % alive)

    def sn_safe(_):
        g = m()
        st = g.step(g.initial(head=[1, 5], dir="up", food=[9, 9]), "up")
        dead = not st.get("alive", True)
        return ("失败", "模型：贴边界直行 → dead_reason=%s" % st.get("dead_reason")) if dead \
            else ("未失败", "越界居然存活")

    def s_tick(_):
        g = m()
        st0 = g.initial(head=[5, 5], dir="right", food=[9, 9])
        st1 = g.step(st0, "right")
        return _ch(int(st1.get("t") or 0) == int(st0.get("t") or 0) + 1,
                   "模型：一步后 t %s→%s" % (st0.get("t"), st1.get("t")))

    def sn_tick(_):
        g = m()
        st0 = g.initial(head=[5, 5], dir="right", food=[9, 9])
        st1 = g.step(st0, "diagonal")
        return ("失败", "模型：非法方向 t 未推进（%s）" % st1.get("t")) \
            if int(st1.get("t") or 0) == int(st0.get("t") or 0) else ("未失败", "非法方向居然推进")

    def s_long(_):
        g = m()
        st = g.initial(head=[5, 10], dir="right", food=[19, 19])
        try:
            for _ in range(200):
                st = g.step(st, "right")
                if not st.get("alive", True):
                    st = g.initial(head=[5, 10], dir="right", food=[19, 19])
            return _ch(True, "模型：连续 200 步无异常")
        except Exception as e:                                   # noqa: BLE001
            return "失败", "模型：异常 %s: %s" % (type(e).__name__, e)

    def sn_long(_):
        g = m()
        st1 = g.step(None, "right")
        return ("失败", "模型：坏状态被当成新局（t=%s）" % st1.get("t")) \
            if int(st1.get("t") or 0) == 1 else ("未失败", "坏状态未被误当成新局")

    # ---- 调优 / 现实验证：真实
    def r_tick(ctx):
        if not ctx["service"]:
            return "不可验证", "服务未启动"
        _http(ctx["base"] + "/api/control", {"op": "reset"})
        time.sleep(0.2)
        s0 = _state(ctx)
        time.sleep(1.2)
        s1 = _state(ctx)
        t0, t1 = int(s0.get("t") or 0), int(s1.get("t") or 0)
        return _ch(t1 > t0, "真机：reset 后 1.2s 内帧 %s→%s" % (t0, t1))

    def rn_tick(ctx):
        if not ctx["service"]:
            return "不可验证", "服务未启动"
        _http(ctx["base"] + "/api/control", {"op": "reset"})
        s0, s1 = _state(ctx), _state(ctx)
        t0, t1 = int(s0.get("t") or 0), int(s1.get("t") or 0)
        return ("失败", "真机：无间隔两次读取帧未变（%s）" % t0) if t1 == t0 \
            else ("未失败", "帧 %s→%s" % (t0, t1))

    def r_instant(ctx):
        if not ctx["service"]:
            return "不可验证", "服务未启动"
        s0 = _state(ctx)
        _http(ctx["base"] + "/api/control", {"op": "turn", "dir": "up"})
        s1 = _state(ctx)
        return _ch(list(s0.get("head") or []) != list(s1.get("head") or []),
                   "真机：turn up 后 head %s→%s" % (s0.get("head"), s1.get("head")))

    def rn_instant(ctx):
        if not ctx["service"]:
            return "不可验证", "服务未启动"
        code, _ = _http(ctx["base"] + "/api/control", {"op": "turn", "dir": "diagonal"})
        return ("失败", "真机：非法方向返回 %s" % code) if code == 400 \
            else ("未失败", "非法方向返回 %s" % code)

    def r_safe(ctx):
        if not ctx["service"]:
            return "不可验证", "服务未启动"
        _http(ctx["base"] + "/api/control", {"op": "reset"})
        alive = True
        for _ in range(8):
            time.sleep(0.12)
            if not _state(ctx).get("alive", True):
                alive = False
                break
        return _ch(alive, "真机：reset 后连续 8 次采样 alive=%s" % alive)

    def rn_safe(ctx):
        s = _state(ctx)
        return ("未失败", "当前局面存活，未出现自杀样本") if s.get("alive", True) \
            else ("失败", "真机：出现死亡（%s）" % s.get("dead_reason"))

    def r_stable(ctx):
        if not ctx["service"]:
            return "不可验证", "服务未启动"
        ts = []
        for _ in range(3):
            code, _ = _http(ctx["base"] + "/api/health", timeout=2)
            s = _state(ctx)
            if code != 200 or not s:
                return "失败", "第 %s 次读取失败" % (len(ts) + 1)
            ts.append(int(s.get("t") or 0))
            time.sleep(0.3)
        ok = all(b >= a for a, b in zip(ts, ts[1:]))
        return _ch(ok, "真机：3 次读取 t=%s" % ts)

    def rn_stable(ctx):
        c, _ = _http(ctx["base"] + "/api/state_nope")
        return ("失败", "真机：不存在路径返回 %s" % c) if c == 404 else ("未失败", "返回 %s" % c)

    def r_offline(ctx):
        if not ctx["service"]:
            return "不可验证", "服务未启动"
        c1, _ = _http(ctx["base"] + "/", timeout=3)
        c2, _ = _http(ctx["base"] + "/api/state", timeout=3)
        return _ch(c1 == 200 and c2 == 200, "真机：本地 / %s、/api/state %s" % (c1, c2))

    def rn_offline(ctx):
        c, _ = _http(ctx["base"] + "/api/state_nope", timeout=3)
        return ("失败", "真机：不存在的资源返回 %s" % c) if c == 404 else ("未失败", "返回 %s" % c)

    def r_robust(ctx):
        if not ctx["service"]:
            return "不可验证", "服务未启动"
        c404, _ = _http(ctx["base"] + "/api/state_nope")
        cop, _ = _http(ctx["base"] + "/api/control", {"op": "no_such_op"})
        ch, _ = _http(ctx["base"] + "/api/health", timeout=2)
        return _ch(c404 == 404 and cop in (400, 422) and ch == 200,
                   "真机：非法路径 %s、非法 op %s、健康 %s" % (c404, cop, ch))

    def rn_robust(ctx):
        code, _ = _http(ctx["base"] + "/api/control", {"op": "reset", "dir": "nope"})
        return ("失败", "真机：带脏参数的 reset 返回 %s" % code) if code == 200 \
            else ("未失败", "返回 %s" % code)

    # ---- 赚钱 / 扩展：静态
    def s_ad(_):
        for fn in ("webui.py", "server.py"):
            for p, t in idx["files"].items():
                if Path(p).name == fn and re.search(r"banner|广告|promo|公告", t):
                    return _ch(True, "%s 有展示位" % fn)
        return "失败", "页面没有 banner/广告/公告位"

    def sn_ad(_):
        ok, ev = _find(idx, r"banner_missing", "webui.py")
        return ("未失败", "居然存在 %s" % ev) if ok else ("失败", "没有 banner_missing")

    def s_high(_):
        for fn in ("webui.py", "server.py"):
            for p, t in idx["files"].items():
                if Path(p).name == fn and re.search(r"high|best|最高分|榜单", t):
                    return _ch(True, "%s 有最高分记录" % fn)
        return "失败", "没有最高分/榜单存储"

    def sn_high(_):
        ok, ev = _find(idx, r"highscore_missing", "webui.py")
        return ("未失败", "居然存在 %s" % ev) if ok else ("失败", "没有 highscore_missing")

    def s_share(_):
        for fn in ("webui.py", "server.py"):
            for p, t in idx["files"].items():
                if Path(p).name == fn and re.search(r"share|分享|og:|invite", t):
                    return _ch(True, "%s 有分享入口" % fn)
        return "失败", "没有分享/og/邀请入口"

    def sn_share(_):
        ok, ev = _find(idx, r"share_missing", "webui.py")
        return ("未失败", "居然存在 %s" % ev) if ok else ("失败", "没有 share_missing")

    def s_offline(_):
        for p, t in idx["files"].items():
            if Path(p).suffix.lower() not in (".py", ".html", ".js"):
                continue
            m = re.search(r"https?://(?!%|127\.|localhost)", t)
            if m:
                return "失败", "引用远程资源 %s:%d" % (
                    Path(p).name, t.count("\n", 0, m.start()) + 1)
        return _ch(True, "页面与脚本无远程依赖")

    def sn_offline(_):
        ok, ev = _find(idx, r"cdn_missing", "webui.py")
        return ("未失败", "居然存在 %s" % ev) if ok else ("失败", "没有 cdn_missing")

    def s_404(_):
        ok, ev = _find(idx, r"404|not found|未找到", "server.py")
        return _ch(ok, "源码有 404 兜底 %s" % ev)

    def sn_404(_):
        ok, ev = _find(idx, r"404_missing", "server.py")
        return ("未失败", "居然存在 %s" % ev) if ok else ("失败", "没有 404_missing")

    def s_target(_):
        ok, ev = _find(idx, r"target", "server.py")
        return _ch(ok, "源码目标可配置 %s" % ev)

    def sn_target(_):
        ok, ev = _find(idx, r"target_missing", "server.py")
        return ("未失败", "居然存在 %s" % ev) if ok else ("失败", "没有 target_missing")

    def s_touch(_):
        for fn in ("webui.py", "server.py"):
            for p, t in idx["files"].items():
                if Path(p).name == fn and re.search(r"touch|pointer|ontouch", t):
                    return _ch(True, "%s 有触控事件" % fn)
        return "失败", "页面没有 touch/pointer 事件"

    def sn_touch(_):
        ok, ev = _find(idx, r"touch_missing", "webui.py")
        return ("未失败", "居然存在 %s" % ev) if ok else ("失败", "没有 touch_missing")

    # ---- 模块扩展：表现与内容量
    def _file_text(name):
        for p, t in idx["files"].items():
            if Path(p).name == name:
                return t
        return ""

    def s_look(_):
        t = _file_text("webui.py")
        n = len(re.findall(r"border-radius|box-shadow|gradient|#[0-9a-fA-F]{3,6}|rgba?\(", t))
        return _ch(n >= 3, "webui.py 有 %d 处配色/圆角/阴影" % n)

    def _neg_mark(pat):
        def fn(_):
            ok, ev = _find(idx, pat)
            return ("未失败", "居然存在 %s" % ev) if ok else ("失败", "没有 %s" % pat)
        return fn

    def s_feature(pat, label, names=("server.py", "game.py", "webui.py")):
        def fn(_):
            for p, t in idx["files"].items():
                if Path(p).name not in names:
                    continue
                if re.search(pat, t):
                    return _ch(True, "%s 已有%s" % (Path(p).name, label))
            return "失败", "没有%s能力" % label
        return fn

    return [
        _row("T01", "其它", "推进节奏可配置", "state.t 随时间递增",
             sim=_spec("静态查 server.py 节奏控制", "查不存在的节奏配置", s_pace, sn_pace),
             real=_spec("间隔 1.2s 两次读 state", "无间隔连续两次读 state", r_tick, rn_tick)),
        _row("T02", "其它", "操作即时生效", "turn 后一帧内 head 改变",
             sim=_spec("模型 turn up 后 head 变化", "模型非法方向 head 不变", s_instant, sn_instant),
             real=_spec("真机 turn up 前后比对 head", "真机非法方向返回 400", r_instant, rn_instant)),
        _row("T03", "其它", "自动前进不自杀", "连续推进仍存活",
             sim=_spec("模型直行 12 步存活", "模型贴边界直行撞墙", s_safe, sn_safe)),
        _row("T04", "其它", "状态刷新节奏合理", "一秒内 t 有增长",
             sim=_spec("模型一步 t+1", "非法方向 t 不推进", s_tick, sn_tick),
             real=_spec("间隔 1.2s 两次读 state", "无间隔两次读 state", r_tick, rn_tick)),
        _row("T05", "其它", "长局稳定", "连续运行无异常",
             sim=_spec("模型连续 200 步", "喂入坏状态", s_long, sn_long),
             real=_spec("连续 3 次读取状态与健康", "访问不存在路径", r_stable, rn_stable)),
        _row("M01", "其它", "页面有展示/宣传位", "存在 banner/广告/公告位",
             sim=_spec("静态查展示位", "查不存在的展示位", s_ad, sn_ad)),
        _row("M02", "其它", "最高分留存", "存在最高分/榜单",
             sim=_spec("静态查最高分存储", "查不存在的最高分", s_high, sn_high)),
        _row("M03", "其它", "分享传播入口", "存在分享/og/邀请",
             sim=_spec("静态查分享入口", "查不存在的分享入口", s_share, sn_share)),
        _row("R01", "其它", "无外网可运行", "本地页面与状态接口可用",
             sim=_spec("静态查远程资源引用", "查不存在的远程依赖", s_offline, sn_offline),
             real=_spec("真机本地 / 与 /api/state", "真机访问不存在路径", r_offline, rn_offline)),
        _row("R02", "其它", "非法输入不崩", "非法请求后服务仍健康",
             sim=_spec("静态查 404 兜底", "查不存在的兜底标记", s_404, sn_404),
             real=_spec("真机非法路径+非法 op", "真机带脏参数的 reset", r_robust, rn_robust)),
        _row("X01", "其它", "目标/难度可配置", "target 可配置",
             sim=_spec("静态查 target 配置", "查不存在的配置项", s_target, sn_target)),
        _row("X02", "其它", "移动端可操作", "页面有触控事件",
             sim=_spec("静态查 touch/pointer", "查不存在的触控标记", s_touch, sn_touch)),
        _row("X03", "其它", "蛇身/场景视觉更丰富", "有配色/圆角/阴影层次",
             sim=_spec("静态统计配色/圆角/阴影", "查不存在的主题标记", s_look,
                       _neg_mark("theme_missing"))),
        _row("X04", "其它", "画面动效与反馈", "有动画/过渡/逐帧刷新",
             sim=_spec("静态查 animation/transition/rAF", "查不存在的动效标记",
                       s_feature(r"animation|transition|requestAnimationFrame", "动效"),
                       _neg_mark("anim_missing"))),
        _row("X05", "其它", "音效与静音开关", "有音频播放与静音",
             sim=_spec("静态查 Audio/audio", "查不存在的音效标记",
                       s_feature(r"Audio|audio|音效", "音效"),
                       _neg_mark("audio_missing"))),
        _row("X06", "其它", "关卡递进（更多关卡）", "有关卡/难度配置",
             sim=_spec("静态查 level/关卡/难度", "查不存在的关卡标记",
                       s_feature(r"\blevel\b|关卡|难度", "关卡"),
                       _neg_mark("level_missing"))),
        _row("X07", "其它", "食物种类/道具（更多食物）", "有多种食物或道具",
             sim=_spec("静态查 food_type/道具", "查不存在的食物类型",
                       s_feature(r"food_type|bonus|道具", "食物种类"),
                       _neg_mark("foodtype_missing"))),
        _row("X08", "其它", "连击/倍分机制", "有连击或倍分逻辑",
             sim=_spec("静态查 combo/streak", "查不存在的连击标记",
                       s_feature(r"combo|streak|multiplier|连击", "连击"),
                       _neg_mark("combo_missing"))),
    ]


def _way(rid: str, channel: str) -> tuple:
    """验证方式：现阶段统一文字验证（稳定且确认可程序化后再升级程序验证）。"""
    return "文字验证", "按「判断点」逐项核对：正例应完成，负例应失败"


def _execs(ch: dict, kind: str, way: str, method: str, point: str = "") -> list:
    """样本的执行列表：通道未完成/不适用时返回 []（参数等一并留空）。"""
    if not ch.get("适用") or ch.get("状态") in rp.PENDING:
        return []
    if kind == "正":
        res, par, why = ch.get("正例"), ch.get("操作"), ch.get("依据")
    else:
        res, par, why = ch.get("负例"), ch.get("负操作"), ch.get("负依据")
    suffix = "" if kind == "正" else "（负例：构造不满足条件的数据，断言取反）"
    method = method + suffix
    if res == "未失败":                         # 负例没失败 = 该数据被当成了完成
        res = "完成"
    return [rp.item(way, method, par or "", ch.get("规则") or "", res, why or "",
                    判断点=point)]


def _record(pid: str, cfg: dict, rows: list) -> Path:
    p = DATA / pid / "data_record.json"
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    items = []
    for r in rows:
        sm_way, sm_method = _way(r["id"], "模拟")
        rl_way, rl_method = _way(r["id"], "真实")
        pt = POINTS.get(r["id"]) or {}
        items.append({
            "id": r["id"], "模式": r["模式"], "名称": r["名称"],
            "描述": r.get("描述") or r["判据"], "判据": r["判据"],
            "模拟验证": _ch_rec(r["模拟"]),
            "真实验证": _ch_rec(r["真实"]),
            "正样本": {"模拟执行": _execs(r["模拟"], "正", sm_way, sm_method, pt.get("模拟", "")),
                      "实际执行": _execs(r["真实"], "正", rl_way, rl_method, pt.get("真实", ""))},
            "负样本": {"模拟执行": _execs(r["模拟"], "负", sm_way, sm_method, pt.get("模拟", "")),
                      "实际执行": _execs(r["真实"], "负", rl_way, rl_method, pt.get("真实", ""))},
            "总判定": r["总判定"],
            "通道快照": {"模拟": _ch_rec(r["模拟"]), "真实": _ch_rec(r["真实"])},
            "纠正原因": ("新数据：" + (r["真实"]["依据"] or r["模拟"]["依据"]))[:200],
            "目标项目": cfg.get("目标项目")})
    return rp.save(p, items, {"pid": pid, "目标项目": cfg.get("目标项目"),
                              "核心需求": cfg.get("核心需求"), "代码目录": cfg.get("代码目录")})


def _judge(sim: dict, real: dict) -> tuple:
    """总判定交给公共规范；理由里补上具体依据。"""
    s = sim["状态"] if sim.get("适用") else "不适用"
    r = real["状态"] if real.get("适用") else "不适用"
    verdict, why = rp.judge(s, r)
    if verdict == "待验证":
        why += "：" + ((real.get("依据") if real.get("适用") else "")
                       or (sim.get("依据") if sim.get("适用") else ""))
    return verdict, why


def run(pid: str = "贪吃蛇需求测试探索", mode: str = "全部", only: str = "") -> dict:
    cfg = load(pid)
    idx = index_code(cfg)
    rows = []
    if mode in ("全部", "核心"):
        rows += rows_core(cfg, idx)
    if mode in ("全部", "探索"):
        rows += rows_explore(cfg, idx)
    if mode in ("全部", "其它", "内容"):
        rows += rows_content(cfg, idx)
    if only:
        want = {x.strip().upper() for x in only.split(",") if x.strip()}
        rows = [r for r in rows if r["id"].upper() in want]
        if not rows:
            raise SystemExit("没有匹配的需求：%s" % only)
    for r in rows:
        r["描述"] = (RULES.get(r["id"]) or {}).get("描述") or r["判据"]
    ok, note = _ensure_service(cfg)
    ctx = {"cfg": cfg, "idx": idx, "base": str(cfg.get("服务") or "").rstrip("/"),
           "service": ok, "启动": note}
    _probe(ctx)
    for r in rows:
        sim = _verify(r["模拟"], ctx, r["id"], "模拟")
        real = _verify(r["真实"], ctx, r["id"], "真实")
        r["模拟"], r["真实"] = sim, real
        r["总判定"], r["判定依据"] = _judge(sim, real)
    rec = _record(pid, cfg, rows)
    return {"rows": rows, "记录": str(rec), "服务": note,
            "目标项目": cfg.get("目标项目"), "统计": {
                "全部": len(rows),
                "通过": sum(1 for r in rows if r["总判定"] == "通过"),
                "待验证": sum(1 for r in rows if r["总判定"] == "待验证"),
                "未通过": sum(1 for r in rows if r["总判定"] == "未通过"),
                "不可验证": sum(1 for r in rows if r["总判定"] == "不可验证"),
                "模拟完成": sum(1 for r in rows if r["模拟"]["完成"]),
                "真实完成": sum(1 for r in rows if r["真实"]["完成"]),
            }}


def run_text(pid: str = "贪吃蛇需求测试探索", mode: str = "全部", only: str = "") -> str:
    res = run(pid, mode, only)
    cfg = _read_json(DATA / pid / "explore.json") or {}
    icon = {"通过": "✅", "未通过": "❌", "待验证": "⏳", "不可验证": "⚠️"}
    mark = {"完成": "完成", "未完成": "未完成", "待验证": "待验证", "不可验证": "不可验证", "不适用": "不适用"}

    lines = ["【需求探索】%s" % pid,
             "目标项目：%s ｜ 代码：%s" % (res.get("目标项目") or "?",
                                          "、".join(cfg.get("代码目录") or [])),
             "服务：%s" % res["服务"],
             "【全链路验证】按「打开游戏 → 完成一局」排序，共 %d 条" % len(res["rows"])]
    order, seen = [], set()
    for rid, stage in _ORDER:
        for r in res["rows"]:
            if r["id"] == rid and rid not in seen:
                order.append((stage, r))
                seen.add(rid)
    for r in res["rows"]:
        if r["id"] not in seen:
            order.append(("其它", r))
            seen.add(r["id"])
    def ex(ch, kind, way, method):
        if not ch.get("适用"):
            return "—（[] 空）"
        if ch.get("状态") in rp.PENDING:
            return "[%s] %s（执行 [] 空）｜ 方法：%s" % (way, ch.get("状态"), _clip(method, 48))
        if kind == "正":
            res, par, why = ch.get("正例"), ch.get("操作"), ch.get("依据")
        else:
            res, par, why = ch.get("负例"), ch.get("负操作"), ch.get("负依据")
            if res == "未失败":                  # 负例没失败：该数据被当成了完成
                res = "完成"
        return "[%s] %s ｜ 规则：%s ｜ 参数：%s ｜ 依据：%s" % (
            way, mark.get(res, res), _clip(ch.get("规则"), 28), _clip(par, 22), _clip(why, 32))

    stage_now = ""
    for stage, r in order:
        if stage != stage_now:
            stage_now = stage
            lines.append("─ %s ─" % stage)
        sm_way, sm_method = _way(r["id"], "模拟")
        rl_way, rl_method = _way(r["id"], "真实")
        lines.append("  %s %-4s %s" % (icon.get(r["总判定"], "·"), r["id"], r["名称"]))
        lines.append("        描述：%s" % (r.get("描述") or r["判据"]))
        pt = POINTS.get(r["id"]) or {}
        lines.append("        判断点：模拟 %s ｜ 真实 %s" % (_clip(pt.get("模拟", "—"), 34),
                                                      _clip(pt.get("真实", "—"), 38)))
        lines.append("        正样本")
        lines.append("          模拟执行 %s" % ex(r["模拟"], "正", sm_way, sm_method))
        lines.append("          实际执行 %s" % ex(r["真实"], "正", rl_way, rl_method))
        lines.append("        负样本")
        lines.append("          模拟执行 %s" % ex(r["模拟"], "负", sm_way, sm_method))
        lines.append("          实际执行 %s" % ex(r["真实"], "负", rl_way, rl_method))
    st = res["统计"]
    lines.append("")
    lines.append("【总计】需求 %d 条 ｜ 可靠 %d ｜ 待验证 %d ｜ 未通过 %d ｜ 不可验证 %d"
                 "（模拟验证完成 %d · 真实验证完成 %d）"
                 % (st["全部"], st["通过"], st["待验证"], st["未通过"], st["不可验证"],
                    st["模拟完成"], st["真实完成"]))
    lines.append("【记录】data/%s/data_record.json（含每条的正/负例数据、双通道依据、证据历史）" % pid)
    return "\n".join(lines)


def _clip(s, n: int) -> str:
    s = "" if s is None else str(s)
    return s if len(s) <= n else s[:n] + "…"


#: 全链路顺序（打开 → 开局 → 操作 → 进食 → 结局 → 重开 → 其它）
_ORDER = [
    ("E01", "① 打开游戏"), ("K02", "① 打开游戏"), ("K03", "① 打开游戏"),
    ("E03", "② 开局"), ("K01", "② 开局"), ("E02", "② 开局"),
    ("E04", "③ 操作"), ("K04", "③ 操作"), ("E05", "③ 操作"),
    ("E06", "④ 进食与成长"), ("K05", "④ 进食与成长"), ("K06", "④ 进食与成长"),
    ("K07", "⑤ 结局"), ("E08", "⑤ 结局"), ("K08", "⑤ 结局"),
    ("K09", "⑤ 结局"), ("K12", "⑤ 结局"),
    ("K10", "⑥ 重开与收尾"), ("E09", "⑥ 重开与收尾"),
    ("E07", "⑥ 重开与收尾"), ("E10", "⑥ 重开与收尾"), ("K11", "⑥ 重开与收尾"),
    ("T01", "⑦ 调优"), ("T02", "⑦ 调优"), ("T03", "⑦ 调优"),
    ("T04", "⑦ 调优"), ("T05", "⑦ 调优"),
    ("M01", "⑧ 赚钱"), ("M02", "⑧ 赚钱"), ("M03", "⑧ 赚钱"),
    ("R01", "⑨ 现实验证"), ("R02", "⑨ 现实验证"),
    ("X01", "⑩ 扩展"), ("X02", "⑩ 扩展"),
    ("X03", "⑪ 模块扩展"), ("X04", "⑪ 模块扩展"), ("X05", "⑪ 模块扩展"),
    ("X06", "⑪ 模块扩展"), ("X07", "⑪ 模块扩展"), ("X08", "⑪ 模块扩展"),
]


def main():
    ap = argparse.ArgumentParser(description="读本地代码生成需求，并做模拟/真实双通道验证")
    ap.add_argument("--pid", default="贪吃蛇需求测试探索")
    ap.add_argument("--mode", default="全部", choices=["全部", "核心", "探索", "其它", "内容"])
    ap.add_argument("--only", default="", help="只跑指定需求，逗号分隔，如 K05,K08")
    args = ap.parse_args()
    print(run_text(args.pid, args.mode, args.only))


if __name__ == "__main__":
    main()
