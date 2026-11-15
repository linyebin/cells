# -*- coding: utf-8 -*-
"""req_live_twb —— 投维宝「运行时」需求闭环。

和 ``req_explore_twb``（离线的测试探索）不同，这里按“软件正在跑”的方式走一圈：

    ① 读环境/日志/页面/数据 → ② 把每条需求生成为「未执行」实例
    → ③ 选动作（该需求对应的真实验证探针）→ ④ 执行
    → ⑤ finish_check 按真实信息判定 → ⑥ 写回运行状态

判定信号来自真实 HTTP、页面文件、数据文件与服务日志，不伪造结论；
没有可用信号的记「待验证」。

用法::

    python -m simple.req_live_twb                 # 跑全部需求
    python -m simple.req_live_twb --mode 核心
    python -m simple.req_live_twb --only K06,K14
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from simple import req_explore_twb as ex                          # noqa: E402
from simple import req_probe as rp                                # noqa: E402

PID = ex.PID
DATA = ex.DATA
SEQ = {rid: n for n, (rid, _) in enumerate(ex.STAGES)}


# ---------------------------------------------------------------- ① 读信息

def _log_tail(path: Path, n: int = 12) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-n:])
    except Exception:                                            # noqa: BLE001
        return ""


def collect(cfg: dict, idx: dict) -> dict:
    """只读信息：页面、数据文件、服务日志（HTTP 事实由探针补）。"""
    root = Path(cfg.get("项目根") or "")
    pj = ex._read_json(root / "app" / "src" / "pages.json") or {}
    pages = [p.get("path") for p in (pj.get("pages") or [])
             if isinstance(p, dict) and p.get("path")]
    miss = [p for p in pages
            if not (root / "app" / "src" / str(p).replace(".", "/")).with_suffix(".vue").exists()]
    db_path = DATA / PID / "tmp" / "db.json"
    db = ex._read_json(db_path) or {}
    logs = [str(p) for p in (DATA / PID / "tmp").glob("*.log")]
    tail = _log_tail(Path(logs[0])) if logs else ""
    return {
        "页面总数": len(pages),
        "页面缺失": miss,
        "数据文件": str(db_path) if db else "",
        "数据规模": {k: (len(v) if isinstance(v, list) else v)
                     for k, v in (db.get("db") or db or {}).items()
                     if isinstance(v, (list, int, str))},
        "日志文件": logs,
        "日志尾部": tail,
        "代码文件数": len(idx.get("files") or {}),
    }


# ---------------------------------------------------------------- ② 生成未执行需求

def generate(mode: str, only: str) -> list:
    cfg = ex.load()
    idx = ex.index_code(cfg)
    rows = ex.rows_core(cfg, idx) + ex.rows_explore(cfg, idx) + ex.rows_other(cfg, idx)
    rows = ex._pick(mode, only, rows)
    out = []
    for row in rows:
        out.append({
            "id": row["id"],
            "名称": row["名称"],
            "来源": row.get("来源") or ("分需求" if row["模式"] == "核心" else row["模式"]),
            "核心": row.get("服务核心") or "",
            "阶段": ex.STAGE_OF.get(row["id"], ""),
            "判据": row["判据"],
            "判断点": ex.POINTS.get(row["id"], ("", ""))[1],
            "状态": "未执行",
            "依据": "",
            "正例": "",
            "负例": "",
            "实测接口": [],
        })
    return out


# ---------------------------------------------------------------- ④⑤ 执行与判定

def _node(name: str, prev: str, payload: dict) -> dict:
    uid = uuid.uuid4().hex[:12]
    return {"节点": name, "uuid": uid, "prev": prev, "at": time.strftime("%H:%M:%S"),
            "payload": payload}


def _state_of(verdict: str) -> str:
    return {"通过": "完成", "未通过": "未完成",
            "待验证": "待验证", "不可验证": "不可验证"}.get(verdict, "待验证")


def run(mode: str = "全部", only: str = "") -> dict:
    cfg = ex.load()
    idx = ex.index_code(cfg)
    inst = generate(mode, only)
    info = collect(cfg, idx)

    ok, note, started = ex._ensure_service(cfg)
    ctx = {"base": str(cfg.get("服务") or "").rstrip("/"), "idx": idx,
           "事实": {}, "tok": {}, "ok": ok, "启动": note}
    if ok:
        ex._probe(ctx)

    chain = []
    prev = _node("① 输入信息（真机）", "", {
        "服务": ctx["base"] or "未配置", "服务状态": note,
        "页面": info["页面总数"], "页面缺失": len(info["页面缺失"]),
        "数据": info["数据规模"], "日志": len(info["日志文件"]),
        "HTTP 事实": len(ctx["事实"]),
    })["uuid"]
    chain.append({"节点": "① 输入信息（真机）", "uuid": prev, "prev": "",
                  "payload": {"服务状态": note, "页面": info["页面总数"],
                              "HTTP 事实": len(ctx["事实"])}})

    rows_by_id = {}
    for row in (ex.rows_core(cfg, idx) + ex.rows_explore(cfg, idx) + ex.rows_other(cfg, idx)):
        rows_by_id[row["id"]] = row

    for it in inst:
        row = rows_by_id.get(it["id"])
        if not row:
            continue
        sim = ex._verify(row["模拟"], ctx, "模拟")
        real = ex._verify(row["真实"], ctx, "真实")
        dep = ex.MOCK_DEPS.get(it["id"])
        if dep and real.get("状态") == "完成":
            real = dict(real, 状态="待验证", 完成=False,
                        依据="%s ｜ 外部通道未验证：%s" % (real.get("依据") or "", dep))
            it["外部通道"] = dep
        verdict, why = rp.judge(sim.get("状态", ""), real.get("状态", ""))
        it["状态"] = _state_of(verdict)
        it["判定"] = verdict
        it["依据"] = ("%s ｜ %s" % (why, it["外部通道"])) if it.get("外部通道") else why
        it["正例"] = real.get("正例", "")
        it["负例"] = real.get("负例", "")
        it["模拟"] = sim.get("状态", "")
        it["真实"] = real.get("状态", "")
        it["实测接口"] = real.get("请求") or []
        it["服务核心"] = it["核心"]
        sim_mark = re.search(r"[\w./-]+\.\w+:\d+", sim.get("依据") or "")
        sim_ok = ("命中实现 %s" % sim_mark.group(0)) if sim_mark else (sim.get("依据") or "")[:80]
        real_env = "本地服务，真实 HTTP" + (
            " ｜ 外部通道未验证：" + it["外部通道"] if it.get("外部通道") else "")
        real_subs = ex.cases_for(it["id"], ctx) or [
            {"名称": "正常路径", "类别": "正", "执行方式": "真实",
             "环境": real_env, "操作": "见实测接口",
             "期望": row["判据"], "实际": it.get("正例") or "无实测",
             "状态": ("待验证" if it.get("外部通道") else (it.get("正例") or "待验证"))},
            {"名称": "异常路径", "类别": "负", "执行方式": "真实",
             "环境": real_env, "操作": "见实测接口",
             "期望": "应被拒绝", "实际": it.get("负例") or "无实测",
             "状态": "完成" if it.get("负例") == "失败" else
                      ("待验证" if not it.get("负例") else "失败")},
        ]
        sim_state = {"正": sim.get("正例") or "待验证",
                     "负": ("完成" if sim.get("负例") == "失败" else
                            ("待验证" if not sim.get("负例") else "失败"))}
        for c in real_subs:
            if c.get("依赖Mock") and it.get("外部通道"):
                c["状态"] = "待验证"
                c["环境"] = real_env
                c["实际"] = (c.get("实际") or "") + " ｜ Mock 环境，外部通道未验证"
        # 每个真实分需求配一条同名模拟分需求，保证两条通道一一对应
        it["分需求"] = [x for c in real_subs for x in (
            {"名称": c["名称"], "类别": c["类别"], "执行方式": "模拟",
             "环境": "源码静态（未起服务）", "操作": "读源码/规则核对",
             "期望": c.get("期望") or row["判据"], "实际": sim_ok or "无判定",
             "状态": sim_state[c["类别"]]},
            c)]
        status_text = {"完成": "已完成", "未完成": "未完成",
                       "待验证": "待验证", "不可验证": "不可验证"}[it["状态"]]

        items = [
            ("② 选择判断：%s" % it["名称"], {"需求": it["id"], "阶段": it["阶段"],
                                             "判据": it["判据"]}),
            ("③ 选 action：真实验证探针", {"接口": it["实测接口"],
                                            "模拟": sim.get("状态", "")}),
            ("④ 执行：%s" % ("HTTP 请求" if it["实测接口"] else "静态/无请求"),
             {"依据": (real.get("依据") or "")[:200]}),
            ("⑤ finish_check：判 %s" % it["名称"],
             {"正例": it["正例"], "负例": it["负例"], "判定": verdict}),
            ("⑥ 调用判断：%s" % status_text,
             {"状态": it["状态"], "原因": why}),
        ]
        for name, payload in items:
            n = _node(name, prev, payload)
            chain.append({"节点": name, "uuid": n["uuid"], "prev": prev, "payload": payload})
            prev = n["uuid"]

    passed = sum(1 for x in inst if x["状态"] == "完成")
    failed = sum(1 for x in inst if x["状态"] == "未完成")
    pending = sum(1 for x in inst if x["状态"] == "待验证")
    stats = {"需求": len(inst), "完成": passed, "未完成": failed,
             "待验证": pending, "不可验证": len(inst) - passed - failed - pending,
             "完成率": round(passed / len(inst) * 100, 1) if inst else 0.0}

    lines = ["=" * 72,
             "投维宝运行时需求闭环 ｜ %s ｜ %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), mode),
             "信息：页面 %d（缺 %d）｜ HTTP 事实 %d ｜ 日志 %d 个 ｜ 代码文件 %d" % (
                 info["页面总数"], len(info["页面缺失"]), len(ctx["事实"]),
                 len(info["日志文件"]), info["代码文件数"]),
             "需求 %d 条 ｜ 完成 %d ｜ 未完成 %d ｜ 待验证 %d" % (
                 len(inst), passed, failed, pending),
             "=" * 72]
    stage = ""
    for it in inst:
        if it["阶段"] and it["阶段"] != stage:
            stage = it["阶段"]
            lines += ["", "【%s】" % stage]
        lines.append("  %s %-16s %s ｜ %s" % (
            ex.ICON.get(it["判定"], "·"), it["id"] + " " + it["名称"],
            it["状态"], (it["依据"] or "")[:60]))
    if started:
        lines += ["", "服务本次由闭环拉起，跑完保持运行：%s" % ctx["base"]]

    out = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "pid": PID, "模式": mode,
           "只跑": only, "信息": info, "服务状态": note,
           "本次": stats, "需求": inst, "链路": chain,
           "结论": "%d/%d 完成，%d 未完成，%d 待验证" % (
               passed, len(inst), failed, pending)}
    path = DATA / PID / "runtime.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    # 只跑部分需求时与已有记录合并，避免把整轮结果覆盖成一条
    old = {}
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        old = {}
    by = {str(x.get("id")): x for x in (old.get("需求") or []) if isinstance(x, dict)}
    for x in inst:
        by[x["id"]] = x
    merged = sorted(by.values(), key=lambda x: SEQ.get(x["id"], 999))
    out["需求"] = merged
    out["统计"] = {"需求": len(merged),
                   "完成": sum(1 for x in merged if x.get("状态") == "完成"),
                   "未完成": sum(1 for x in merged if x.get("状态") == "未完成"),
                   "待验证": sum(1 for x in merged if x.get("状态") == "待验证")}
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"text": "\n".join(lines), "path": path, "data": out}


def run_text(mode: str = "全部", only: str = "") -> str:
    res = run(mode, only)
    return res["text"] + "\n\n记录：%s" % res["path"]


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:                                            # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="投维宝运行时需求闭环")
    ap.add_argument("--mode", default="全部", choices=["全部", "核心", "探索", "其它"])
    ap.add_argument("--only", default="", help="只跑指定编号，例如 K06,K14")
    args = ap.parse_args(argv)
    print(run_text(args.mode, args.only))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
