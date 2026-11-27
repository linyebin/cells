# -*- coding: utf-8 -*-
"""按需求包里的测试数据执行正向 / 负向 / 边界用例。

测试数据只写「起始数据」和「结束数据」，不写动作；动作由需求自己的
action.json 里的「测试驱动」决定（默认 自动对局）。

起始 / 结束都支持两种写法：
  结构化数据  {"长度": 3, "得分": 0}
  文字描述    "初始状态：蛇长 3 节，得分 0" / "得分>=99、长度>=102、胜利"

结束数据是结构化时按子集比对；是文字时逐条解析常见条件判断。

用法::

    python simple/req_cases.py --project 贪吃蛇项目 --req C1
    python simple/req_cases.py --project 贪吃蛇项目 --req C1 --json
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATA = ROOT / "data"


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


def _match(exp, got) -> bool:
    if isinstance(exp, dict):
        if not isinstance(got, dict):
            return False
        return all(_match(v, got.get(k)) for k, v in exp.items())
    if isinstance(exp, list):
        if not isinstance(got, list) or len(exp) != len(got):
            return False
        return all(_match(a, b) for a, b in zip(exp, got))
    return exp == got


def _judge_text(text: str, got: dict) -> tuple:
    """把「得分>=99、长度>=102、胜利」这类文字结束条件逐条判定。"""
    bad = []
    for clause in re.split(r"[，,、；;]|并且|且", str(text or "")):
        c = clause.strip()
        if not c:
            continue
        if c == "胜利":
            ok = got.get("胜利") is True
        elif c == "未胜利":
            ok = got.get("胜利") is False
        elif c == "未死亡":
            ok = got.get("死亡") is False
        elif c == "死亡":
            ok = got.get("死亡") is True
        elif c == "无报错":
            ok = got.get("无报错") is True
        elif c == "食物不在蛇身":
            ok = got.get("食物在蛇身") is False
        elif c == "食物为空":
            ok = got.get("食物") is None
        elif c == "计时器在跑":
            ok = got.get("计时器") is True
        elif c == "生成成功":
            ok = got.get("生成成功") is True
        elif c == "生成失败":
            ok = got.get("生成成功") is False
        elif c == "文件存在":
            ok = got.get("文件存在") is True
        elif c == "文件不存在":
            ok = got.get("文件存在") is False
        elif c == "源码未变":
            ok = got.get("源码未变") is True
        elif c == "无占位":
            ok = got.get("无占位") is True
        elif c == "格式一致":
            ok = got.get("格式一致") is True
        elif c == "服务已关闭":
            ok = got.get("服务已关闭") is True
        elif re.match(r"退出码\s*(!=|≠|不等于)\s*\d+", c):
            n = int(re.search(r"\d+", c).group())
            v = got.get("退出码")
            try:
                v = int(v)
            except Exception:                              # noqa: BLE001
                v = None
            ok = v is not None and v != n
        else:
            m = re.match(r"(退出码|长度|得分|最高分|宽|高|字节|耗时|条目|HTTP|文件大小)\s*(>=|≥|>|<=|≤|=|超过|至少|最多)\s*(-?\d+)", c)
            m2 = re.match(r"(退出码|长度|得分|最高分|宽|高|字节|耗时|条目|HTTP|文件大小)\s*(\d+)\s*以上", c)
            if m:
                key, op, n = m.group(1), m.group(2), int(m.group(3))
                key = {"耗时": "耗时秒", "文件大小": "字节"}.get(key, key)
                v = got.get(key)
                try:
                    v = float(v)
                except Exception:                              # noqa: BLE001
                    v = None
                ok = v is not None and {
                    ">=": v >= n, "≥": v >= n, ">": v > n, "<=": v <= n,
                    "≤": v <= n, "=": v == n, "超过": v > n,
                    "至少": v >= n, "最多": v <= n}.get(op, False)
            elif m2:
                key, n = m2.group(1), int(m2.group(2))
                key = {"耗时": "耗时秒", "文件大小": "字节"}.get(key, key)
                try:
                    ok = float(got.get(key)) >= n
                except Exception:                              # noqa: BLE001
                    ok = False
            else:
                ok = False
        if not ok:
            bad.append(c)
    return (not bad), bad


def _check_end(exp, got: dict) -> tuple:
    if isinstance(exp, str):
        return _judge_text(exp, got)
    return _match(exp or {}, got), []


def _resolve_game(game: str) -> Path:
    """把「演示包装页」解析成真正的游戏页：有 id=cv 的页面，或 iframe 指向的页面。"""
    p = Path(str(game))
    if not p.is_absolute():
        p = ROOT / p
    cands = [p] if p.is_file() else []
    if p.is_file():
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            text = ""
        if 'id="cv"' in text or "id='cv'" in text:
            return p
        m = re.search(r"<iframe[^>]+src=[\"']([^\"']+\.html?)[\"']", text, re.I)
        if m:
            q = p.parent / m.group(1)
            if q.is_file():
                return q
    if p.parent.is_dir():
        cands += sorted(p.parent.glob("*.html"))
    for f in cands:
        try:
            t = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if 'id="cv"' in t or "id='cv'" in t:
            return f
    return p


def _split_cmd(text) -> list:
    """按 Windows 习惯切命令：保留反斜杠路径，去掉外层引号。"""
    s = str(text or "").strip()
    if not s:
        return []
    try:
        parts = shlex.split(s, posix=False)
    except ValueError:
        parts = s.split()
    return [p.strip('"').strip("'") for p in parts]


def _cmd_list(inp: dict, action: dict) -> list:
    cmd = inp.get("命令")
    if isinstance(cmd, str):
        cmd = _split_cmd(cmd)
    if not cmd:
        cmd = _split_cmd(action.get("入口"))
    out = []
    for x in cmd or []:
        out.append(str(x).replace("{python}", sys.executable).replace("{root}", str(ROOT)))
    return out


def _sniff_kind(p: Path) -> str:
    try:
        head = p.open("rb").read(16)
    except OSError:
        return ""
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if head[:3] == b"\xff\xd8\xff":
        return "jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:2] == b"BM":
        return "bmp"
    return ""


def _image_actual(res: dict, code: int, out: str) -> dict:
    obs = res.get("观测") or {}
    judge = res.get("判定") or {}
    svc = res.get("服务") or {}
    resp = res.get("响应") or {}
    path = str(obs.get("成图") or "")
    p = Path(path) if path else None
    exists = bool(p and p.is_file())
    size = p.stat().st_size if exists else 0
    w = h = 0
    kind = ""
    if exists:
        try:
            from PIL import Image
            with Image.open(p) as im:
                w, h = im.size
        except Exception:                                      # noqa: BLE001
            pass
        kind = _sniff_kind(p)
    ext = p.suffix.lower().lstrip(".") if exists else ""
    fmt_ok = bool(kind) and (ext == kind or (kind == "jpg" and ext in ("jpg", "jpeg")))
    port = svc.get("端口")
    closed = True
    if port:
        s = socket.socket()
        s.settimeout(0.5)
        try:
            s.connect(("127.0.0.1", int(port)))
            closed = False
        except OSError:
            closed = True
        finally:
            s.close()
    success = bool(judge.get("C1"))
    return {
        "退出码": code,
        "生成成功": success,
        "健康": bool(svc.get("健康")),
        "HTTP": resp.get("HTTP"),
        "ok": resp.get("ok"),
        "供应商": obs.get("供应商"),
        "条目": int(obs.get("条目") or 0),
        "成图": path,
        "文件存在": exists,
        "字节": size,
        "宽": w,
        "高": h,
        "格式": kind or ext,
        "格式一致": fmt_ok,
        "请求尺寸": obs.get("请求尺寸"),
        "耗时秒": obs.get("耗时秒"),
        "源码未变": not (res.get("源码变化") or []),
        "无占位": success and size >= 1024,
        "服务已关闭": closed,
        "错误": resp.get("error") or obs.get("错误") or "",
        "输出": out[-300:],
    }


def _command_cases(pid: str, base: Path, data: dict, cases: list) -> tuple:
    """按起始数据拼命令行参数，真实跑一条，再用结果文件生成实际结束数据。"""
    inp = data.get("输入数据") or {}
    action = _load(base / "action.json")
    cmd = _cmd_list(inp, action)
    if not cmd:
        return [], len(cases)
    cwd = str(inp.get("工作目录") or ROOT)
    cwd = cwd.replace("{root}", str(ROOT)).replace("{python}", sys.executable)
    rf = Path(str(inp.get("结果文件") or (DATA / pid / "tmp" / "运行结果.json")))
    rf = Path(str(rf).replace("{root}", str(ROOT)))
    if not rf.is_absolute():
        rf = ROOT / rf
    default_to = int(inp.get("超时") or 300)
    known = (bool(inp.get("命令"))
             or str(inp.get("类型") or "") in ("图片生成", "命令行"))
    rows, fail = [], 0
    for c in cases:
        start = c.get("起始数据")
        if not isinstance(start, dict):
            start = {}
        args = list(cmd)
        if "文本" in start:
            args += ["--text", str(start.get("文本") or "")]
        elif "提示词" in start:
            args += ["--text", str(start.get("提示词") or "")]
        if start.get("尺寸"):
            args += ["--size", str(start["尺寸"])]
        if start.get("供应商"):
            args += ["--provider", str(start["供应商"])]
        if start.get("路径"):
            args += ["--path", str(start["路径"])]
        if start.get("数量"):
            args += ["--n", str(start["数量"])]
        to = int(start.get("超时") or default_to)
        if known:
            args += ["--timeout", str(to)]
        got = {}
        for attempt in range(5):
            before = rf.stat().st_mtime_ns if rf.exists() else 0
            try:
                pr = subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=to + 90)
                code, out = pr.returncode, (pr.stdout or "") + (pr.stderr or "")
            except Exception as e:                             # noqa: BLE001
                code, out = -1, "执行异常：%s" % e
            fresh = rf.exists() and rf.stat().st_mtime_ns != before
            res = _load(rf) if fresh else {}
            got = _image_actual(res, code, out) if res else {
                "退出码": code, "生成成功": False, "文件存在": False,
                "错误": out[-300:], "输出": out[-300:]}
            # 上游内容审核 1301 是随机误判，不是能力问题，重试而不是直接判失败
            if "1301" not in str(got.get("错误") or ""):
                break
            got["重试次数"] = attempt + 1
            time.sleep(5)
        good, miss = _check_end(c.get("结束数据"), got)
        if not good:
            fail += 1
        rows.append({"id": str(c.get("id") or ""), "类型": c.get("类型"),
                     "名称": c.get("名称"),
                     "起始数据": c.get("起始数据") or {},
                     "结束数据": c.get("结束数据") or {},
                     "实际结束": got, "未通过条款": miss,
                     "结果": "通过" if good else "失败"})
    return rows, fail


def find_game(pid: str) -> str:
    """项目 game 目录里优先返回真实游戏页（含 id=cv），跳过演示包装页。"""
    g = DATA / pid / "game"
    if not g.is_dir():
        return ""
    fallback = ""
    for f in sorted(g.glob("*.html")):
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if 'id="cv"' in text or "id='cv'" in text:
            return str(f)
        if not fallback and "<iframe" not in text.lower():
            fallback = str(f)
    return fallback


def _game_cases(pid: str, rid: str, data: dict) -> dict:
    """按需求名称补一套可执行的页面用例：正向、负向、边界。"""
    name = str(data.get("需求") or "")
    edge = {"蛇": [{"x": 19, "y": 10}, {"x": 18, "y": 10}, {"x": 17, "y": 10}],
            "方向": {"x": 1, "y": 0}, "食物": {"x": 0, "y": 0}, "得分": 0}
    if "越多" in name or "连续" in name:
        return {"正向": [
            {"id": "P1", "名称": "从初始状态连续吃到 99 个以上",
             "起始数据": {}, "结束数据": "得分>=99、长度>=102、无报错"}],
            "边界": [
            {"id": "B1", "名称": "铺满最后一格判胜利",
             "起始数据": "铺满差一格",
             "结束数据": "得分=397、长度=400、胜利"}]}
    if "吃到" in name or "食物" in name:
        return {"正向": [
            {"id": "P1", "名称": "自动对局能吃到食物",
             "起始数据": {}, "结束数据": "得分>=1、长度>=4"}],
            "负向": [
            {"id": "N1", "名称": "撞墙不增加得分",
             "起始数据": edge, "结束数据": "死亡、得分=0"}]}
    if "控制" in name:
        return {"正向": [
            {"id": "P1", "名称": "页面运行中方向键可控制",
             "起始数据": {}, "结束数据": "无报错、计时器在跑"}],
            "边界": [
            {"id": "B1", "名称": "贴边时仍可控且不越界",
             "起始数据": edge, "结束数据": "无报错"}]}
    if "打开" in name or "启动" in name:
        return {"正向": [
            {"id": "P1", "名称": "页面正常加载并初始化",
             "起始数据": {}, "结束数据": "无报错"}],
            "负向": [
            {"id": "N1", "名称": "边界位置启动也不报错",
             "起始数据": edge, "结束数据": "无报错、死亡"}]}
    return {"正向": [
        {"id": "P1", "名称": "页面正常运行",
         "起始数据": {}, "结束数据": "无报错"}]}


def _image_cases(pid: str, data: dict) -> dict:
    _ = pid
    return {"正向": [
        {"id": "P1", "名称": "默认提示词能生成图片",
         "起始数据": {"文本": "一只赛博朋克风格的橘猫，霓虹灯背景，高清细节",
                      "尺寸": "1024x1024"},
         "结束数据": "生成成功、文件存在、字节>=1024、宽=1024、高=1024"}],
        "负向": [
        {"id": "N1", "名称": "空文本不生成图片",
         "起始数据": {"文本": ""},
         "结束数据": "生成失败、文件不存在"}],
        "边界": [
        {"id": "B1", "名称": "非法尺寸回退默认尺寸",
         "起始数据": {"文本": "一只小猫", "尺寸": "999x999"},
         "结束数据": "生成成功、宽=1024、高=1024"}]}


def _entry_cases() -> dict:
    """需求自带命令行入口时：正向 + 边界（时限内可完成）。"""
    return {"正向": [
        {"id": "P1", "名称": "正常执行入口",
         "起始数据": {}, "结束数据": "退出码=0"}],
        "边界": [
        {"id": "B1", "名称": "限定时间内完成",
         "起始数据": {"超时": 120}, "结束数据": "退出码=0"}]}


def _text_cases(base: Path, data: dict) -> dict:
    """没有可执行驱动时，按需求判据生成文字化的正向/负向/边界用例。"""
    fin = _load(base / "finish.json")
    core = fin.get("核心需求")
    core = core if isinstance(core, dict) else {}
    crit = str(core.get("判据") or data.get("判据") or "达成需求目标")
    start = "按输入数据准备" if data.get("输入数据") else "前置条件满足、输入齐备"
    return {
        "正向": [{"id": "P1", "名称": "正常路径", "起始数据": start,
                  "结束数据": crit}],
        "负向": [{"id": "N1", "名称": "缺少输入或输入非法",
                  "起始数据": "缺少必需输入或输入非法",
                  "结束数据": "给出明确错误、不崩溃"}],
        "边界": [{"id": "B1", "名称": "边界值输入",
                  "起始数据": "取需求允许的最小值/最大值等边界",
                  "结束数据": "%s；且无异常" % crit}],
    }


def ensure(pid: str, rid: str, game: str = "") -> int:
    """公共：需求缺测试数据时补一套（正向/负向/边界）。返回补了几条。"""
    base = DATA / pid / "requirements" / rid
    data = _load(base / "data.json")
    if not data or data.get("测试数据"):
        return 0
    action = _load(base / "action.json")
    inp = data.get("输入数据") or {}
    if not inp.get("游戏") and game:
        inp["游戏"] = str(_resolve_game(game))
        data["输入数据"] = inp
    known = (bool(inp.get("命令"))
             or str(inp.get("类型") or "") in ("图片生成", "命令行"))
    entry = str(action.get("入口") or "")
    force_cmd = "tetris_run" in entry or "disk_clean_run" in entry
    if inp.get("游戏") and not force_cmd:
        cases = _game_cases(pid, rid, data)
        driver = "自动对局"
    elif known:
        cases = _image_cases(pid, data)
        driver = "图片生成"
    elif str(action.get("入口") or ""):
        cases = _entry_cases()
        driver = "命令行"
    else:
        cases = _text_cases(base, data)
        driver = "待补入口"
    if not any(cases.get(k) for k in ("正向", "负向", "边界")):
        return 0
    data["测试数据"] = cases
    data.setdefault("测试驱动", driver)
    _write(base / "data.json", data)
    return sum(len(v or []) for v in cases.values())


def run(pid: str, rid: str) -> dict:
    base = DATA / pid / "requirements" / rid
    data = _load(base / "data.json")
    action = _load(base / "action.json")
    inp = data.get("输入数据") or {}
    game = str(inp.get("游戏") or "")
    entry = str(action.get("入口") or "")
    if "tetris_run" in entry or "disk_clean_run" in entry:
        game = ""
    use_cmd = (bool(inp.get("命令"))
               or str(inp.get("类型") or "") in ("图片生成", "命令行")
               or bool(str(action.get("入口") or "")))
    if not game and not use_cmd:
        return {"ok": False, "why": "缺执行入口", "缺入口": True, "用例": []}
    fp = _resolve_game(game) if game else None
    driver = str(action.get("测试驱动") or data.get("测试驱动") or
                 ("命令行" if use_cmd and not game else "自动对局"))
    cases = []
    for kind in ("正向", "负向", "边界"):
        for c in (data.get("测试数据") or {}).get(kind) or []:
            if not isinstance(c, dict):
                continue
            c = dict(c)
            c["类型"] = kind
            c["驱动"] = driver
            cases.append(c)
    if not cases:
        return {"ok": False, "why": "需求包没有测试数据"}

    if game:
        from simple import page_check
        res = page_check.check(fp, "all", cases=cases)
        if res.get("why"):
            return {"ok": False, "why": res["why"], "用例": []}
        actual = {str(r.get("id")): r.get("实际结束") for r in res.get("用例") or []}
        errors = {str(r.get("id")): r.get("错误")
                  for r in res.get("用例") or [] if r.get("错误")}
        rows, fail = [], 0
        for c in cases:
            cid = str(c.get("id") or "")
            if cid in errors:
                got, good, miss = {"错误": errors[cid]}, False, []
            else:
                got = actual.get(cid) or {}
                good, miss = _check_end(c.get("结束数据"), got)
            if not good:
                fail += 1
            rows.append({"id": cid, "类型": c.get("类型"), "名称": c.get("名称"),
                         "起始数据": c.get("起始数据") or {},
                         "结束数据": c.get("结束数据") or {},
                         "实际结束": got, "未通过条款": miss,
                         "结果": "通过" if good else "失败"})
    else:
        rows, fail = _command_cases(pid, base, data, cases)
        if not rows:
            return {"ok": False, "why": "需求包缺少可执行命令入口", "用例": []}
    ok = fail == 0 and len(rows) == len(cases)
    by = {}
    for r in rows:
        b = by.setdefault(r["类型"], [0, 0, 0])
        b[0] += 1
        b[1 if r["结果"] == "通过" else 2] += 1
    ev = "；".join("%s %d 条（通过 %d，失败 %d）" % (k, v[0], v[1], v[2])
                  for k, v in by.items())
    ev = "测试数据 %d 条：通过 %d，失败 %d；驱动=%s。%s" % (
        len(rows), len(rows) - fail, fail, driver, ev)
    ts = _now()
    fin = _load(base / "finish.json")
    fin["状态"] = "完成" if ok else "失败"
    fin["用例结果"] = rows
    fin["证据"] = ev
    fin["验证时间"] = ts
    core = fin.get("核心需求")
    if isinstance(core, dict):
        core["状态"] = fin["状态"]
        core["证据"] = ev
        core["验证时间"] = ts
    _write(base / "finish.json", fin)

    pf = DATA / pid / "finish.json"
    pj = _load(pf)
    hit = False

    def sync(row) -> None:
        nonlocal hit
        if isinstance(row, dict) and str(row.get("id")) == rid:
            row["状态"] = fin["状态"]
            row["证据"] = ev
            row["用例结果"] = rows
            row["验证时间"] = ts
            hit = True

    core = pj.get("核心需求")
    if isinstance(core, dict):
        sync(core)
    elif isinstance(core, list):
        for x in core:
            sync(x)
    subs = pj.get("分需求")
    if isinstance(subs, dict):
        for arr in subs.values():
            for x in arr or []:
                sync(x)
    elif isinstance(subs, list):
        for x in subs:
            sync(x)
    if hit:
        _write(pf, pj)
    return {"ok": ok, "用例": rows, "驱动": driver, "证据": ev}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--req", required=True)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    res = run(a.project, a.req)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        for r in res.get("用例") or []:
            print("%s %s %s：%s" % (r["id"], r["类型"], r["名称"], r["结果"]))
            if r["结果"] != "通过":
                print("  起始 %s" % json.dumps(r["起始数据"], ensure_ascii=False))
                print("  期望结束 %s" % json.dumps(r["结束数据"], ensure_ascii=False))
                print("  实际结束 %s" % json.dumps(r["实际结束"], ensure_ascii=False))
        print("汇总：%s" % (res.get("证据") or res.get("why")))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
