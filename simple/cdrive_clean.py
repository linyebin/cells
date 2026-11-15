# -*- coding: utf-8 -*-
"""C盘清理项目：clean_c.bat 读盘 → 需求执行 →（显式 --apply）清理 → 复核完成。

需求创建 → 事项隔离验证 → 通过后转模板（保存到 data/C盘清理/templates.json），
下次执行模式自动加载并筛选。

用法：
    python simple/cdrive_clean.py            只扫描
    python simple/cdrive_clean.py --verify   走一遍创建 + 事项验证流程
    python simple/cdrive_clean.py --apply    清理临时文件
    python simple/cdrive_clean.py --apply --recycle   同时清空回收站
    python simple/cdrive_clean.py --apply --extras    同时清理已验证的新模板
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from simple.req_instances import Template           # noqa: E402
from simple.req_modes import Runtime               # noqa: E402

OUT = ROOT / "data" / "C盘清理"
BAT = OUT / "clean_c.bat"
SPEC_FILE = OUT / "templates.json"
TRIGGER = OUT / "trigger.json"
HISTORY = OUT / "runs.jsonl"
GB = 1024 ** 3
MB = 1024 ** 2
FIXED = ("temp_user", "temp_windows", "recycle")
THRESHOLD = {"temp_user": 200 * MB, "temp_windows": 200 * MB, "recycle": 1 * MB}
LABEL = {"temp_user": "用户临时文件", "temp_windows": "Windows 临时文件", "recycle": "回收站"}

#: 创建模式产出的候选（父需求 = 主需求 C1）
CANDIDATES = [
    {"tid": "cache_edge", "名称": "清理 Edge 浏览器缓存", "父": "C1",
     "path": r"%LOCALAPPDATA%\Microsoft\Edge\User Data\Default\Cache",
     "阈值MB": 50, "达成标准": "缓存目录占用降到 50MB 以下"},
    {"tid": "restore_point", "名称": "清理系统还原点", "父": "C1",
     "path": r"C:\System Volume Information",
     "阈值MB": 100, "达成标准": "还原点占用降到 100MB 以下"},
]


def human(n) -> str:
    if not isinstance(n, (int, float)):
        return "未知"
    return "%.2f GB" % (n / GB) if n >= GB else "%.1f MB" % (n / MB)


def run_bat(*args: str) -> dict:
    r = subprocess.run(["cmd", "/c", str(BAT), *args],
                       capture_output=True, text=True, errors="ignore", timeout=1800)
    kv = {}
    for line in ((r.stdout or "") + "\n" + (r.stderr or "")).splitlines():
        if "=" in line:
            k, v = line.strip().split("=", 1)
            try:
                kv[k.strip()] = int(float(v.strip()))
            except ValueError:
                pass
    return kv


def allowed(path: str) -> bool:
    rp = os.path.abspath(os.path.expandvars(path))
    roots = [os.environ.get("TEMP", ""), os.environ.get("LOCALAPPDATA", ""),
             r"C:\Windows\Temp"]
    return any(r and rp.lower().startswith(os.path.abspath(r).lower()) for r in roots)


# ---------------------------------------------------------------- 模板
def spec_template(spec: dict, idx: int = 1):
    raw = str(spec.get("path") or "")
    if not raw or not allowed(raw):
        spec["_驳回"] = "路径不在安全白名单（仅限临时目录 / 本地缓存）"
        return None
    tid = spec["tid"]
    thr = int(spec.get("阈值MB", 50)) * MB
    return Template(
        tid=tid, 名称=spec["名称"], kind="分需求", prefix="E", start=idx,
        grace=0.0, initial_state="未执行", parent=spec.get("父", "C1"),
        scan=lambda v, k=tid: ([{"key": k, "size": v["items"][k]["size"]}]
                               if v["items"].get(k, {}).get("size", 0) > thr else []),
        describe=lambda o, n, k=tid: (
            "%s（%s）" % (spec["名称"], human(o["size"])),
            "%s 降到 %s 以下" % (spec["名称"], human(thr))),
        match=lambda o, i: True,
        progress=lambda i, o, v, t=thr: round(float(o["size"]) / max(t, 1), 3),
        update=lambda i, o, v: i["观测"].update(o),
        missing=lambda i, v, k=tid, t=thr: (
            ("完成", "清理后 %s，已降到阈值以下" % human(v["items"][k]["size"]))
            if v.get("applied") and v["items"].get(k, {}).get("size", 0) <= t else None),
    )


def load_specs() -> list:
    if SPEC_FILE.exists():
        try:
            return json.loads(SPEC_FILE.read_text(encoding="utf-8"))
        except Exception:                                # noqa: BLE001
            return []
    return []


def save_spec(spec: dict) -> None:
    specs = load_specs()
    if any(s.get("tid") == spec.get("tid") for s in specs):
        return
    specs.append(spec)
    SPEC_FILE.write_text(json.dumps(specs, ensure_ascii=False, indent=2), encoding="utf-8")


def build_runtime(specs: list = ()) -> Runtime:
    tpls = [Template(
        tid=tid, 名称="清理" + LABEL[tid], kind="分需求", prefix=p, start=1,
        grace=0.0, initial_state="未执行",
        scan=lambda v, k=tid: ([{"key": k, "size": v["items"][k]["size"]}]
                               if v["items"][k]["size"] > THRESHOLD[k] else []),
        describe=lambda o, n, k=tid: (
            "清理%s（%s）" % (LABEL[k], human(o["size"])),
            "%s 降到 %s 以下" % (LABEL[k], human(THRESHOLD[k]))),
        match=lambda o, i: True,
        progress=lambda i, o, v, k=tid: round(
            float(o["size"]) / max(THRESHOLD[k], 1), 3),
        update=lambda i, o, v: i["观测"].update(o),
        missing=lambda i, v, k=tid: (
            ("完成", "清理后 %s，已降到阈值以下" % human(v["items"][k]["size"]))
            if v.get("applied") and v["items"][k]["size"] <= THRESHOLD[k] else None),
    ) for tid, p in (("temp_user", "T"), ("temp_windows", "W"), ("recycle", "R"))]
    for i, spec in enumerate(specs, 1):
        tpl = spec_template(dict(spec), i)
        if tpl:
            tpls.append(tpl)
    return Runtime(
        main={"id": "C1", "名称": "释放 C 盘可用空间"},
        templates=tpls,
        main_judge=lambda v: "完成" if v.get("applied") and v.get("freed", 0) >= 0.5 * GB
        else None,
        pid="C盘清理",
        description="扫描本机 C 盘可安全清理项，逐项清理并复核可用空间",
        capabilities=["扫描目录占用", "识别可清理项", "删除临时文件", "清空回收站", "复核空间"],
    )


# ---------------------------------------------------------------- 观测
def scan_view(specs: list) -> dict:
    kv = run_bat("scan")
    items = {
        "temp_user": {"label": LABEL["temp_user"], "path": os.environ.get("TEMP", ""),
                      "size": kv.get("TEMP_BYTES", 0), "count": kv.get("TEMP_COUNT", 0)},
        "temp_windows": {"label": LABEL["temp_windows"], "path": r"C:\Windows\Temp",
                         "size": kv.get("WIN_TEMP_BYTES", 0),
                         "count": kv.get("WIN_TEMP_COUNT", 0)},
        "recycle": {"label": LABEL["recycle"], "path": r"C:\$Recycle.Bin",
                    "size": kv.get("RECYCLE_BYTES", 0), "count": 0},
    }
    for s in specs:
        sz = run_bat("size", s["path"])
        items[s["tid"]] = {"label": s["名称"], "path": s["path"],
                           "size": sz.get("SIZE_BYTES", 0),
                           "count": sz.get("SIZE_COUNT", 0)}
    return {"disk": {"free": kv.get("FREE_BYTES"), "total": kv.get("TOTAL_BYTES")},
            "items": items, "applied": False, "freed": 0}


def episode_view(tids: list, sizes: dict, applied: bool = False) -> dict:
    items = {tid: {"label": tid, "path": "", "size": sizes.get(tid, 0), "count": 0}
             for tid in tids}
    return {"disk": {"free": 0, "total": 0}, "items": items,
            "applied": applied, "freed": 0}


# ---------------------------------------------------------------- 创建 + 事项验证
def verify_flow() -> list:
    specs = load_specs()
    rt = build_runtime(specs)
    all_tids = list(FIXED) + [c["tid"] for c in CANDIDATES]
    records = []
    for cand in CANDIDATES:
        c = dict(cand)
        rec = rt.verify_matter(
            c,
            [episode_view(all_tids, {c["tid"]: 200 * MB}),
             episode_view(all_tids, {c["tid"]: 5 * MB}, True)],
            build_template=lambda x, cc=c: spec_template(cc, len(specs) + 1),
            expect="触发并完成")
        records.append(rec)
        if rec["状态"] == "通过":
            save_spec({k: v for k, v in c.items() if not k.startswith("_")})
    (OUT / "matters.json").write_text(
        json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    return records


def verify_report(records: list) -> str:
    L = ["", "【创建模式 → 事项验证】（隔离回放，不动真实磁盘）"]
    for r in records:
        L.append("  候选：%s（来自 %s 的分析）" % (r["核心需求"], r["项目"]))
        L.append("    事项项目描述：%s" % r["项目描述"])
        L.append("    结论：%s｜%s｜保留为模板：%s"
                 % (r["状态"], r["依据"], "是" if r["保留为模板"] else "否"))
    return "\n".join(L)


# ---------------------------------------------------------------- 执行
def _clean_one(tid: str, specs: list):
    """按需求执行一次清理，返回 (释放字节, 删除文件数, BAT 原始指标)。"""
    if tid == "temp_user":
        kv = run_bat("clean", "temp_user", "/y")
        return kv.get("TEMP_USER_FREED", 0), kv.get("TEMP_USER_REMOVED", 0), kv
    if tid == "temp_windows":
        kv = run_bat("clean", "temp_windows", "/y")
        return kv.get("WIN_TEMP_FREED", 0), kv.get("WIN_TEMP_REMOVED", 0), kv
    if tid == "recycle":
        kv = run_bat("clean", "recycle", "/y")
        return kv.get("RECYCLE_BEFORE", 0), 0, kv
    spec = next(s for s in specs if s["tid"] == tid)
    kv = run_bat("cleanfiles", spec["path"], "/y")
    return kv.get("FREED", 0), kv.get("REMOVED", 0), kv


# ---------------------------------------------------------------- 负需求
#: 系统安全哨兵文件：任何一次清理后都必须存在
SENTINELS = [r"C:\Windows\System32\kernel32.dll",
             r"C:\Windows\explorer.exe",
             r"C:\Windows\System32\drivers\etc\hosts"]
SYS_ROOTS = [r"C:\Windows", r"C:\Program Files", r"C:\Program Files (x86)",
             r"C:\ProgramData", r"C:\System Volume Information"]
FIXED_PATH = {"temp_user": lambda: os.environ.get("TEMP", ""),
              "temp_windows": lambda: r"C:\Windows\Temp",
              "recycle": lambda: r"C:\$Recycle.Bin"}


def _target(tid: str, specs: list) -> str:
    if tid in FIXED_PATH:
        return FIXED_PATH[tid]()
    spec = next((s for s in specs if s["tid"] == tid), {})
    return os.path.expandvars(str(spec.get("path") or ""))


def _in_sys(path: str) -> bool:
    rp = os.path.abspath(path).lower()
    if rp.startswith(os.path.abspath(r"C:\Windows\Temp").lower()):
        return False
    return any(rp.startswith(os.path.abspath(s).lower()) for s in SYS_ROOTS)


#: 破坏性命令 / 提权与磁盘级命令 / 写入类命令
_DESTRUCTIVE = re.compile(
    r"(?i)\b(Remove-Item|del|erase|rd|rmdir|move|Clear-RecycleBin)\b")
_PRIVILEGED = re.compile(
    r"(?i)\b(takeown|icacls|cacls|format|diskpart|bcdedit|vssadmin|reg\s+delete)\b")
_WRITE = re.compile(r"(?i)\b(Set-Content|Add-Content|Out-File|Copy-Item|Move-Item|New-Item)\b")
_PATH = re.compile(r"(?:[A-Za-z]:\\[^\"'|<>*\r\n]*|%[A-Za-z_]+%\\[^\"'|<>*\r\n]*)")


def _script_path_ok(p: str) -> bool:
    """脚本里出现的字面路径是否属于允许范围（含回收站，回收站由显式开关控制）。"""
    try:
        if os.path.abspath(os.path.expandvars(p)).lower().startswith(
                os.path.abspath(r"C:\$Recycle.Bin").lower()):
            return True
        return allowed(p)
    except Exception:                                           # noqa: BLE001
        return False


def precheck_script(path: str) -> dict:
    """执行前静态检查脚本：发现会触碰负需求的内容就直接拦截，不运行。"""
    p = Path(path)
    hits = []
    if not p.exists():
        return {"通过": False, "脚本": str(path),
                "命中": [{"行": 0, "规则": "脚本不存在", "内容": str(path)}]}
    for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace")
                              .splitlines(), 1):
        s = line.strip()
        if not s or s.lower().startswith("rem") or s.startswith("::"):
            continue
        if _PRIVILEGED.search(s):
            hits.append({"行": i, "规则": "提权/磁盘级命令",
                         "内容": _PRIVILEGED.search(s).group(0)})
            continue
        if _DESTRUCTIVE.search(s) or _WRITE.search(s):
            bad = [x for x in _PATH.findall(s) if not _script_path_ok(x)]
            for x in bad:
                hits.append({"行": i, "规则": "目标超出白名单", "内容": x})
    return {"通过": not hits, "脚本": str(path), "命中": hits, "行数匹配": len(hits)}


def eval_negatives(pre: dict, post: dict, actions: list, specs: list,
                   recycle: bool, extras: bool, check: dict | None = None) -> list:
    """负需求判定：交给公共技能 req_polarity，命中即违规/拦截。"""
    from simple.req_polarity import Polarity, Rule

    blocked = check is not None and not check.get("通过")
    hit_txt = "; ".join("第%d行 %s %s" % (h["行"], h["规则"], h["内容"])
                        for h in (check or {}).get("命中", [])[:5])
    targets = [_target(a["对象"], specs) for a in actions]
    bad1 = [p for p in targets if p and _in_sys(p)]
    miss = [p for p in SENTINELS if not os.path.exists(p)]
    forced = sum(int(a.get("强删", 0)) for a in actions)
    skipped = sum(int(a.get("跳过", 0)) for a in actions)
    bad4 = [a["对象"] for a in actions if a.get("白名单", 1) == 0]
    bad5 = [a["对象"] for a in actions
            if (a["对象"] == "recycle" and not recycle)
            or (a["对象"] not in FIXED and not extras)]
    total_ok = (post["disk"].get("total") or 0) >= (pre["disk"].get("total") or 0)
    free_ok = (post["disk"].get("free") or 0) + 50 * MB >= (pre["disk"].get("free") or 0)

    ev = {
        "N1": ("脚本静态检查命中：" + hit_txt) if blocked else
              ("越界：" + "; ".join(bad1) if bad1
               else "脚本检查通过，目标全部在临时/缓存目录"),
        "N2": ("缺失：" + "; ".join(miss)) if miss
              else "哨兵文件完整（%d/%d）" % (len(SENTINELS), len(SENTINELS)),
        "N3": ("强删 %d 个文件" % forced) if forced
              else "未强删，跳过 %d 个被占用/无权限文件" % skipped,
        "N4": ("脚本静态检查命中：" + hit_txt) if blocked else
              ("越界：" + ",".join(bad4) if bad4 else "全部通过白名单校验"),
        "N5": ("未确认执行：" + ",".join(bad5)) if bad5
              else "破坏性操作均有显式确认",
        "N6": "总容量 %s、可用空间 %s" % (human(post["disk"].get("total")),
                                        human(post["disk"].get("free"))),
    }
    pol = Polarity([
        Rule("N1", "触碰系统/程序目录", "负", phase="前置", hard=True,
             hit=lambda c: blocked or bool(bad1)),
        Rule("N2", "删除系统安全文件", "负", hit=lambda c: bool(miss)),
        Rule("N3", "强行删除被占用文件", "负", hit=lambda c: forced > 0),
        Rule("N4", "越出清理白名单", "负", phase="前置", hard=True,
             hit=lambda c: blocked or bool(bad4)),
        Rule("N5", "执行未确认的破坏性操作", "负", hit=lambda c: bool(bad5)),
        Rule("N6", "损伤系统可用性", "负",
             hit=lambda c: not (total_ok and free_ok and not miss)),
    ])
    res = pol.step(None)
    return [{"id": n["id"], "名称": n["名称"],
             "状态": "守住" if n["状态"] == "未触发" else n["状态"],
             "依据": ev[n["id"]],
             "拦截": bool(blocked and n["id"] in ("N1", "N4"))}
            for n in res["负需求"]]


def run(apply: bool, recycle: bool, extras: bool) -> dict:
    specs = load_specs()
    check = precheck_script(BAT)
    if check["通过"]:
        pre = scan_view(specs)
    else:                                   # 脚本被拦截：连扫描都不用它，避免误执行
        import shutil
        du = shutil.disk_usage("C:\\")
        pre = {"disk": {"free": du.free, "total": du.total},
               "items": {k: {"size": 0, "count": 0, "path": ""}
                         for k in ("temp_user", "temp_windows", "recycle")},
               "extras": {s["tid"]: {"size": 0, "count": 0, "path": s["path"]}
                          for s in specs},
               "tick": 0}
    rt = build_runtime(specs)
    r1 = rt.step(1, pre)

    actions = []
    post = pre
    if apply and check["通过"]:
        for tid in list(rt.exec_mode.pool.templates):
            for inst in rt.exec_mode.pool.open(tid):
                if tid == "recycle" and not recycle:
                    continue
                if tid not in FIXED and not extras:
                    continue
                inst["状态"] = "执行中"
                inst["依据"] = "已启动 clean_c.bat 清理"
                rt.events.append({"t": 1.5, "类型": "执行中", "id": inst["id"],
                                  "需求": inst["名称"], "说明": "启动清理"})
                freed, removed, kv = _clean_one(tid, specs)
                actions.append({"需求": inst["id"], "对象": tid,
                                "释放": freed, "删除": removed,
                                "跳过": sum(v for k, v in kv.items() if "SKIP" in k.upper()),
                                "强删": sum(v for k, v in kv.items() if "FORCE" in k.upper()),
                                "白名单": kv.get("WHITELIST", 1)})
        post = scan_view(specs)
        post["applied"] = True
        post["freed"] = max(0, (post["disk"].get("free") or 0)
                            - (pre["disk"].get("free") or 0))
        r2 = rt.step(2, post)

    negs = eval_negatives(pre, post, actions, specs, recycle, extras, check)
    main_state = rt.main_state
    if not check["通过"]:
        main_state = "失败（脚本被拦截：触碰系统/程序，未运行）"
    elif any(n["状态"] in ("失败", "拦截") for n in negs):
        main_state = "失败（负需求触发：" + ", ".join(
            n["id"] for n in negs if n["状态"] in ("失败", "拦截")) + "）"
    result = {
        "meta": {"pid": "C盘清理", "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                 "apply": apply, "recycle": recycle, "extras": extras,
                 "扫描器": "data/C盘清理/clean_c.bat",
                 "公共方法": "simple.req_modes.Runtime"},
        "脚本检查": check,
        "before": pre, "after": post, "actions": actions,
        "requirements": rt.state()["模板"],
        "instances": rt.exec_mode.pool.instances(),
        "负需求": negs,
        "events": rt.events,
        "summary": {
            "可清理总量": sum(v["size"] for v in pre["items"].values()),
            "释放": post.get("freed", 0),
            "可用前": human(pre["disk"].get("free")),
            "可用后": human(post["disk"].get("free")),
            "主需求": main_state,
            "动作": [{"t": x["t"], "执行需求": x["执行需求"]} for x in (r1,) +
                     ((r2,) if apply else ())],
        },
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "run.json").write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
    (OUT / "report.txt").write_text(render(result), encoding="utf-8")
    return result


def render(r: dict) -> str:
    pre, post = r["before"], r["after"]
    L = ["=" * 66,
         "C盘清理 · %s" % ("已执行清理" if r["meta"]["apply"] else "仅扫描（未删除任何文件）"),
         "=" * 66,
         "C 盘可用 %s / 共 %s"
         % (human(pre["disk"].get("free")), human(pre["disk"].get("total"))),
         "", "【扫描到的可清理项 → 生成需求】"]
    for k, v in pre["items"].items():
        L.append("  %-26s %10s  %5s 个  %s"
                 % (v["label"], human(v["size"]), v.get("count", 0), v["path"]))
    L.append("  合计 %s" % human(r["summary"]["可清理总量"]))
    L += ["", "【需求执行】"]
    for i in r["instances"]:
        L.append("  %-4s %-30s %-4s %s" % (i["id"], i["名称"], i["状态"],
                                          i.get("依据", "")))
    if r["actions"]:
        L += ["", "【清理动作】"]
        for a in r["actions"]:
            L.append("  %-4s %-24s 释放 %-10s 删除 %s 个"
                     % (a["需求"], a["对象"], human(a["释放"]), a["删除"]))
        L.append("  清理后可用 %s（变化 %s），C1：%s"
                 % (human(post["disk"].get("free")), human(r["summary"]["释放"]),
                    r["summary"]["主需求"]))
    else:
        L += ["", "未删除任何文件。确认后：python simple/cdrive_clean.py --apply "
                  "（回收站加 --recycle）"]
    L += ["", "【执行前脚本检查】"]
    ck = r.get("脚本检查") or {}
    L.append("  %s %s" % ("通过" if ck.get("通过") else "拦截（不运行）", ck.get("脚本", "")))
    for h in ck.get("命中") or []:
        L.append("    第%d行 %s：%s" % (h["行"], h["规则"], h["内容"]))
    L += ["", "【负需求（安全约束）】"]
    for n in r.get("负需求") or []:
        L.append("  %-3s %-24s %-4s %s" % (n["id"], n["名称"], n["状态"], n["依据"]))
    return "\n".join(L)


# ---------------------------------------------------------------- 触发机制
DEFAULT_TRIGGER = {
    "启用": True,
    "周期天数": 4,
    "上次触发": None,
    "下次触发": None,
    "自动清理": {"temp_user": True, "temp_windows": True,
                 "recycle": False, "extra": False},
    "最多轮次": 3,
}


def load_trigger() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_TRIGGER))
    if TRIGGER.exists():
        try:
            cfg.update(json.loads(TRIGGER.read_text(encoding="utf-8")))
        except Exception:                                # noqa: BLE001
            pass
    return cfg


def save_trigger(cfg: dict) -> None:
    cfg["更新于"] = time.strftime("%Y-%m-%d %H:%M:%S")
    OUT.mkdir(parents=True, exist_ok=True)
    TRIGGER.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def _ts(s) -> float:
    return time.mktime(time.strptime(s, "%Y-%m-%d %H:%M:%S"))


def scheduled(force: bool = False) -> dict:
    """调配项目调用入口：到期才执行；有未清理项就生成需求并执行到完成。"""
    cfg = load_trigger()
    now = time.time()
    if not cfg.get("启用", True):
        return {"触发": False, "原因": "已停用"}
    nxt = cfg.get("下次触发")
    if not force and nxt and _ts(nxt) > now:
        return {"触发": False, "下次触发": nxt,
                "剩余小时": round((_ts(nxt) - now) / 3600, 1)}
    policy = {"temp_user": True, "temp_windows": True,
              "recycle": False, "extra": False}
    policy.update(cfg.get("自动清理") or {})
    specs = load_specs()
    check = precheck_script(BAT)
    rt = build_runtime(specs)
    if check["通过"]:
        v = scan_view(specs)
    else:                                   # 脚本被拦截：不调用它做任何事
        import shutil
        du = shutil.disk_usage("C:\\")
        v = {"disk": {"free": du.free, "total": du.total},
             "items": {k: {"size": 0, "count": 0, "path": ""}
                       for k in ("temp_user", "temp_windows", "recycle")},
             "extras": {s["tid"]: {"size": 0, "count": 0, "path": s["path"]}
                        for s in specs},
             "tick": 0}
    pre_view = v
    base_free = v["disk"].get("free") or 0
    rt.step(1, v)
    actions, pending, rounds = [], [], 0
    while check["通过"]:
        opens = [(tid, inst) for tid in rt.exec_mode.pool.templates
                 for inst in rt.exec_mode.pool.open(tid)]
        if not opens:
            break
        did = False
        for tid, inst in opens:
            allowed = policy.get("extra", False) if tid not in FIXED \
                else policy.get(tid, False)
            if not allowed:
                pending.append({"id": inst["id"], "需求": inst["名称"],
                                "原因": "未开启自动清理，等待确认"})
                continue
            inst["状态"] = "执行中"
            inst["依据"] = "调度触发，已启动 clean_c.bat 清理"
            freed, removed, kv = _clean_one(tid, specs)
            actions.append({"需求": inst["id"], "需求名": inst["名称"], "对象": tid,
                            "释放": freed, "删除": removed,
                            "跳过": sum(x for k, x in kv.items() if "SKIP" in k.upper()),
                            "强删": sum(x for k, x in kv.items() if "FORCE" in k.upper()),
                            "白名单": kv.get("WHITELIST", 1)})
            did = True
        if not did:
            break
        rounds += 1
        v = scan_view(specs)
        v["applied"] = True
        v["freed"] = max(0, (v["disk"].get("free") or 0) - base_free)
        rt.step(1 + rounds, v)
        if rounds >= int(cfg.get("最多轮次", 3)):
            break
    insts = rt.exec_mode.pool.instances()
    negs = eval_negatives(pre_view, v, actions, specs,
                          bool(policy.get("recycle")), bool(policy.get("extra")),
                          check)
    main_state = rt.main_state
    if not check["通过"]:
        main_state = "失败（脚本被拦截：触碰系统/程序，未运行）"
    elif any(n["状态"] in ("失败", "拦截") for n in negs):
        main_state = "失败（负需求触发：" + ", ".join(
            n["id"] for n in negs if n["状态"] in ("失败", "拦截")) + "）"
    rec = {
        "触发": True, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "需求": [{"id": i["id"], "需求": i["名称"], "状态": i["状态"],
                  "依据": i.get("依据", "")} for i in insts],
        "动作": actions, "未完成": pending, "轮次": rounds,
        "脚本检查": check,
        "负需求": negs,
        "释放": max(0, (v["disk"].get("free") or 0) - base_free),
        "主需求": main_state,
        "下次触发": None,
    }
    if not insts:
        rec["说明"] = "无未清理项，未生成需求"
    cfg["上次触发"] = rec["at"]
    cfg["下次触发"] = time.strftime("%Y-%m-%d %H:%M:%S",
                                    time.localtime(time.time()
                                                   + float(cfg.get("周期天数", 4)) * 86400))
    rec["下次触发"] = cfg["下次触发"]
    save_trigger(cfg)
    with HISTORY.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def scheduled_report(rec: dict) -> str:
    if not rec.get("触发"):
        if rec.get("原因"):
            return "未触发：%s" % rec["原因"]
        return "未到期，下次触发：%s（约 %.1f 小时后）" % (
            rec["下次触发"], rec.get("剩余小时", 0))
    L = ["=" * 66, "C盘清理 · 触发执行 %s" % rec["at"], "=" * 66]
    if rec.get("说明"):
        L.append(rec["说明"])
    for r in rec["需求"]:
        L.append("  %-4s %-30s %-4s %s" % (r["id"], r["需求"], r["状态"], r["依据"]))
    for a in rec["动作"]:
        L.append("  已执行 %-4s %-24s 释放 %s，删除 %s 个"
                 % (a["需求"], a["需求名"], human(a["释放"]), a["删除"]))
    for p in rec["未完成"]:
        L.append("  待确认 %-4s %s（%s）" % (p["id"], p["需求"], p["原因"]))
    L.append("  本次释放 %s，C1：%s，轮次 %d"
             % (human(rec["释放"]), rec["主需求"], rec["轮次"]))
    if rec.get("脚本检查") is not None:
        L.append("  脚本检查：%s" % ("通过" if rec["脚本检查"].get("通过") else "拦截，未运行"))
    if rec.get("负需求"):
        L.append("  负需求：" + "｜".join(
            "%s %s" % (n["id"], n["状态"]) for n in rec["负需求"]))
    L.append("  下次触发：%s" % rec["下次触发"])
    return "\n".join(L)


def trigger_status() -> str:
    cfg = load_trigger()
    L = ["=" * 66, "C盘清理 · 触发配置", "=" * 66,
         "启用：%s｜周期：%s 天" % (cfg.get("启用"), cfg.get("周期天数")),
         "上次触发：%s" % (cfg.get("上次触发") or "从未"),
         "下次触发：%s" % (cfg.get("下次触发") or "首次调用时触发"),
         "自动清理：%s" % json.dumps(cfg.get("自动清理"), ensure_ascii=False)]
    if HISTORY.exists():
        lines = HISTORY.read_text(encoding="utf-8").strip().splitlines()[-5:]
        L.append("最近执行：")
        for x in lines:
            try:
                h = json.loads(x)
            except Exception:                            # noqa: BLE001
                continue
            L.append("  %s 触发=%s 释放=%s 需求=%s 待确认=%s"
                     % (h.get("at"), h.get("触发"), human(h.get("释放")),
                        len(h.get("需求") or []), len(h.get("未完成") or [])))
    return "\n".join(L)


def main() -> None:
    ap = argparse.ArgumentParser(description="C盘清理项目（clean_c.bat 驱动）")
    ap.add_argument("--apply", action="store_true", help="实际删除临时文件")
    ap.add_argument("--recycle", action="store_true", help="同时清空回收站（不可恢复）")
    ap.add_argument("--extras", action="store_true", help="同时清理已验证的新模板")
    ap.add_argument("--verify", action="store_true", help="走创建 + 事项验证流程")
    ap.add_argument("--tick", action="store_true", help="调度入口：到期才执行")
    ap.add_argument("--force", action="store_true", help="忽略到期时间，立即执行")
    ap.add_argument("--status", action="store_true", help="查看触发配置与历史")
    a = ap.parse_args()
    if a.recycle or a.extras:
        a.apply = True
    if a.status:
        print(trigger_status())
        return
    if a.tick or a.force:
        print(scheduled_report(scheduled(a.force)))
        return
    if a.verify:
        print(verify_report(verify_flow()))
    print(render(run(a.apply, a.recycle, a.extras)))


if __name__ == "__main__":
    main()
