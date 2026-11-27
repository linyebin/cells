# -*- coding: utf-8 -*-
"""调优项目自检：目标项目该需求是否真的优化了。

一个调优项目（project.json 里 类型=需求调优项目）承载：
  data.json    项目调配给到的目标项目信息、匹配项目、基线与投递记录
  start.json   判断：目标可读 → 需求已投递 → 目标已执行 → 有改进证据
  action.json  操作：读信息 → 生成需求 → 投递 → 观察判定
  finish.json  判据：目标项目该需求是否真的优化（C1），以及是否服务主需求

只用目标项目 finish.json 里的分需求状态和产物基线做判定，不改目标源码。

用法::

    python simple/tune_verify.py -p 调优_提升图片清晰度
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATA = ROOT / "data"
DONE = {"完成", "已完成", "通过", "成立"}
FAIL = {"失败", "不成立", "未完成", "阻塞"}
PLACEHOLDER = ("占位", "placeholder", "offline://", "manifest", "假图", "todo")


def _load(p: Path) -> dict:
    try:
        got = json.loads(Path(p).read_text(encoding="utf-8-sig"))
        return got if isinstance(got, dict) else {}
    except Exception:                                          # noqa: BLE001
        return {}


def _write(p: Path, obj: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _subs(fin: dict) -> list:
    subs = fin.get("分需求")
    if isinstance(subs, list):
        return [r for r in subs if isinstance(r, dict)]
    if isinstance(subs, dict):
        return [r for v in subs.values() if isinstance(v, list)
                for r in v if isinstance(r, dict)]
    return []


def _newest_image(target: str) -> dict:
    pj = _load(DATA / target / "project.json")
    loc = pj.get("本地") or {}
    root = loc.get("工程") or pj.get("来源") or ""
    sub = loc.get("产物") or ""
    m = re.match(r"[^\s（(]+", str(sub))
    sub = m.group(0) if m else ""
    if not root:
        return {}
    base = Path(root) / sub if sub else Path(root)
    if not base.exists():
        return {}
    files = [p for p in base.rglob("*")
             if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}]
    if not files:
        return {}
    f = max(files, key=lambda p: p.stat().st_mtime)
    st = f.stat()
    out = {"文件": str(f), "字节": st.st_size,
           "时间": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime))}
    try:
        from PIL import Image
        with Image.open(f) as im:
            out["宽"], out["高"] = im.size
    except Exception:                                          # noqa: BLE001
        pass
    return out


def _internal_goal() -> dict:
    out = {}
    try:
        out["C盘可用GB"] = round(shutil.disk_usage("C:/").free / 1024 ** 3, 1)
    except OSError:
        pass
    try:
        import psutil
        out["内存占用"] = round(psutil.virtual_memory().percent, 1)
        out["提交占用"] = round(psutil.swap_memory().percent, 1)
    except Exception:                                          # noqa: BLE001
        pass
    tight = bool(out.get("C盘可用GB", 99) < 2.0
                 or out.get("提交占用", 0) > 90
                 or out.get("内存占用", 0) > 90)
    out["判定"] = "紧张" if tight else "良好"
    return out


def _core_status(fin: dict) -> str:
    core = fin.get("核心需求")
    if isinstance(core, list):
        core = core[0] if core else {}
    if not isinstance(core, dict):
        return ""
    return str(core.get("状态") or "").strip()


def check(pid: str) -> dict:
    d = DATA / pid
    pj, data = _load(d / "project.json"), _load(d / "data.json")
    target = str(pj.get("目标项目") or data.get("目标项目") or "")
    item = data.get("需求") or {}
    title = str(item.get("标题") or item.get("名称") or "")
    out = {"调优项目": pid, "目标项目": target, "需求": title, "时间": _now(),
           "判定": "待执行", "原因": "", "证据": "", "指标": {},
           "内部目标": _internal_goal()}
    if not target or not (DATA / target / "finish.json").exists():
        out.update({"判定": "失败", "原因": "目标项目不存在或没有 finish.json"})
        return out
    fin = _load(DATA / target / "finish.json")
    demand = None
    for r in _subs(fin):
        if str(r.get("调优项目") or "") == pid:
            demand = r
            break
    if demand is None and title:
        for r in _subs(fin):
            if str(r.get("名称") or "") == title:
                demand = r
                break
    if demand is None:
        out.update({"判定": "失败", "原因": "目标项目里找不到该调优需求（投递丢失）"})
        return out

    st = str(demand.get("状态") or "").strip()
    ev = str(demand.get("证据") or "")
    out["目标需求状态"] = st
    out["目标需求id"] = demand.get("id") or ""
    out["证据"] = ev
    base = data.get("基线") or {}
    cur = _newest_image(target)
    out["指标"] = {"基线": base, "当前": cur, "变化": ""}
    core_st = _core_status(fin)
    out["目标主需求状态"] = core_st
    base_core = str((data.get("目标现状") or {}).get("核心需求") or "")
    if base_core in DONE and core_st and core_st not in DONE:
        out.update({"判定": "失败", "原因": "执行该需求后目标项目主需求不再成立"})
        return out
    if st in FAIL:
        out.update({"判定": "失败", "原因": "目标项目执行该需求失败"})
        return out
    if st not in DONE:
        out.update({"判定": "待执行", "原因": "目标项目尚未执行该调优需求"})
        return out
    if "模拟执行数据" in ev:
        out.update({"判定": "待执行",
                    "原因": "目标只有模拟执行数据，未达到真实功能"})
        return out
    if not ev.strip():
        out.update({"判定": "待执行", "原因": "目标已标记完成但没有证据"})
        return out
    low = ev.lower()
    if any(k.lower() in low for k in PLACEHOLDER):
        out.update({"判定": "失败", "原因": "证据疑似占位/假成功"})
        return out

    if any(k in title for k in ("清晰", "分辨率", "画质", "高清")):
        bw, bh = base.get("宽"), base.get("高")
        cw, ch = cur.get("宽"), cur.get("高")
        if not (bw and bh and cw and ch):
            out.update({"判定": "待执行", "原因": "缺少可比对的分辨率基线或当前产物"})
            return out
        if int(cw) * int(ch) <= int(bw) * int(bh):
            out.update({"判定": "待执行",
                        "原因": "目标已执行但分辨率未超过基线 %s×%s" % (bw, bh)})
            return out
        out["指标"]["变化"] = "%s×%s → %s×%s" % (bw, bh, cw, ch)

    t0 = str(demand.get("投递时间") or "")
    if t0:
        try:
            age = time.time() - time.mktime(time.strptime(t0, "%Y-%m-%d %H:%M:%S"))
            limit = float((_load(d / "heartbeat_config.json") or {})
                          .get("待验证超时秒") or 604800)
            if age > limit:
                out.update({"判定": "失败",
                            "原因": "超时未取得改进证据（%.1f 天）" % (age / 86400)})
                return out
        except Exception:                                      # noqa: BLE001
            pass
    out.update({"判定": "完成", "原因": "目标项目执行完成且有改进证据"})
    return out


def _feedback(got: dict) -> None:
    """目标执行了但没达到验收/判定失败时，把结论回灌给目标项目，触发失败分析。"""
    reason = str(got.get("原因") or "")
    verdict = str(got.get("判定") or "")
    if verdict not in ("待执行", "失败"):
        return
    if verdict == "待执行" and not any(
            k in reason for k in ("未超过基线", "没有证据", "缺少可比对")):
        return
    if verdict == "失败" and not any(
            k in reason for k in ("未改善", "未超过基线", "没有证据", "缺少可比对")):
        return
    target = str(got.get("目标项目") or "")
    tune = str(got.get("调优项目") or "")
    if not target or not tune:
        return
    p = DATA / target / "heartbeat" / "调优反馈.json"
    box = _load(p) or {"反馈": []}
    rows = box.setdefault("反馈", [])
    key = "%s|%s|%s" % (tune, got.get("目标需求id") or got.get("需求"),
                        verdict)
    for r in rows:
        if isinstance(r, dict) and r.get("键") == key:
            r.update({"时间": _now(), "原因": reason, "判定": verdict,
                      "基线": got.get("指标", {}).get("基线"),
                      "当前": got.get("指标", {}).get("当前")})
            _write(p, box)
            return
    rows.append({"键": key, "时间": _now(), "调优项目": tune,
                 "目标需求id": got.get("目标需求id") or "",
                 "需求": got.get("需求") or "", "原因": reason,
                 "判定": verdict,
                 "基线": got.get("指标", {}).get("基线"),
                 "当前": got.get("指标", {}).get("当前"),
                 "已处理": False})
    _write(p, box)


def apply(pid: str, got: dict) -> None:
    """把判定回写到调优项目的 finish.json，并留一份验证结果。"""
    f = DATA / pid / "finish.json"
    fin = _load(f)
    if not fin:
        return
    core = fin.get("核心需求")
    if isinstance(core, list):
        core = core[0] if core else {}
    if isinstance(core, dict):
        core["状态"] = {"完成": "完成", "失败": "失败"}.get(got["判定"], "待执行")
        core["证据"] = str(got.get("证据") or got.get("原因") or "")[-400:]
        core["验证时间"] = _now()
    subs = fin.get("分需求") or {}
    if isinstance(subs, dict):
        for r in subs.get("正相关") or []:
            if not isinstance(r, dict):
                continue
            sid = str(r.get("id") or "")
            target_st = str(got.get("目标需求状态") or "")
            if sid == "P1":
                r["状态"] = "完成" if target_st else "失败"
            elif sid == "P2":
                r["状态"] = "完成" if target_st in DONE else (
                    "失败" if target_st in FAIL else "待执行")
            elif sid == "P3":
                r["状态"] = ("完成" if str(got.get("目标主需求状态") or "") in DONE
                             else "待执行")
        for r in subs.get("负相关") or []:
            if not isinstance(r, dict):
                continue
            sid = str(r.get("id") or "")
            if sid == "N1":
                r["状态"] = "不成立" if "假" in str(got.get("原因") or "") else "守住"
            elif sid == "N2":
                r["状态"] = "守住"
    _write(f, fin)
    _feedback(got)
    hp = DATA / pid / "heartbeat"
    _write(hp / "验证结果.json", got)
    _write(DATA / "项目调配" / "收件箱" / ("调优结果_%s.json" % pid), got)
    if got.get("判定") == "失败":
        hp.mkdir(parents=True, exist_ok=True)
        with (hp / "alerts.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"时间": _now(),
                                 "提示": "调优验证失败：" + str(got.get("原因") or "")},
                                ensure_ascii=False) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-p", "--project", required=True)
    ap.add_argument("--dry", action="store_true", help="只判定，不回写")
    a = ap.parse_args()
    got = check(a.project)
    if not a.dry:
        apply(a.project, got)
    print(json.dumps(got, ensure_ascii=False, indent=2))
    return 0 if got.get("判定") == "完成" else 2 if got.get("判定") == "待执行" else 1


if __name__ == "__main__":
    raise SystemExit(main())
