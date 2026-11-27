# -*- coding: utf-8 -*-
"""项目调配（探索分发）：把一个项目的探索包，匹配到能承接的项目，
并产出「需求增强 / 赚钱方向 / 项目衔接」三类可执行建议。

用法::

    python simple/project_dispatch.py -p word_to_image
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATA = ROOT / "data"
OUT = DATA / "项目调配" / "出件箱"

SYSTEM = ("你是项目调配台。只根据给定项目信息和能力做匹配，输出可执行建议，"
          "不编造已完成结果，不写空话。")

# 能力关键词 → 适合承接的项目特征
RULES = {
    "高质量": ("图片", "图像", "出图", "提示词", "生成"),
    "提示词": ("图片", "图像", "出图", "提示词", "生成"),
    "文字转图片": ("图片", "图像", "出图", "提示词", "生成"),
    "文生图": ("图片", "图像", "出图", "提示词", "生成"),
    "生成图片": ("图片", "图像", "出图", "提示词", "生成"),
    "视频": ("视频", "镜头", "成片"),
    "音乐": ("音频", "音乐", "配音", "tts"),
    "成本": ("成本", "计费", "用量"),
    "验证": ("验证", "核对", "现实"),
}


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


def _projects() -> list:
    rows = []
    for d in sorted(DATA.iterdir()):
        pj = d / "project.json"
        if not pj.exists() or d.name == "项目调配":
            continue
        if d.name.startswith("_") or "已并入" in d.name:
            continue
        p = _load(pj)
        if str(p.get("类型") or "") == "需求调优项目":
            continue
        rows.append({"项目": d.name,
                     "类型": p.get("类型") or "",
                     "名称": p.get("名称") or p.get("name") or "",
                     "能力": [str(x) for x in (p.get("能力") or [])]})
    return rows


def _txt(x) -> str:
    if isinstance(x, str):
        return x
    if isinstance(x, list):
        return " ".join(_txt(i) for i in x)
    if isinstance(x, dict):
        return str(x.get("名称") or x.get("name") or "")
    return str(x or "")


def _match(pid: str, info: dict, projects: list) -> list:
    need = " ".join([pid, _txt(info.get("名称")),
                     " ".join(_txt(x) for x in (info.get("能力") or [])),
                     " ".join(_txt(x) for x in (info.get("完善度缺口") or []))])
    keys = set()
    for k, words in RULES.items():
        if k in need:
            keys.update(words)
    if not keys:
        keys = {"图片", "图像", "视频", "音频", "成本", "验证"}
    out = []
    for p in projects:
        if p["项目"] == pid:
            continue
        pool = set(p["能力"]) | {p["类型"]}
        hit = [k for k in keys if any(k in x for x in pool)]
        if not hit:
            continue
        out.append({"项目": p["项目"], "为什么匹配": "能力命中：" + "、".join(hit[:4]),
                    "可承接": [k for k in p["能力"]][:6]})
    return out


def _ask(pid: str, prompt: str) -> tuple:
    try:
        from simple import req_heartbeat as hb
        return hb.ask_web(pid, prompt)
    except Exception as e:                                     # noqa: BLE001
        return "", "规则(%s)" % e


def dispatch(pid: str, info: dict = None) -> Path:
    info = info or {}
    projects = _projects()
    matched = _match(pid, info, projects)
    pj = _load(DATA / pid / "project.json")
    if not info:
        info = {"名称": pj.get("名称") or pj.get("name") or pid,
                "能力": pj.get("能力") or [],
                "需求执行情况": {}, "完善度缺口": []}
    prompt = (
        "项目：%s\n能力：%s\n需求执行情况：%s\n已知缺口：%s\n可对接项目：%s\n"
        "请给出三类建议，只输出 JSON：\n"
        '{"需求类":[{"标题":"","做什么":"","验收":""}],'
        '"赚钱类":[{"方向":"","做法":"","产出":"","变现":""}],'
        '"衔接":[{"从":"","到":"","接什么":""}]}\n'
        "需求类例如：如何生成更高质量图片、文字提示怎么写更好；"
        "赚钱类例如：生成某主题系列图放到应用上卖、美图配音乐做成静态视频；"
        "结合可对接项目写，最多各 4 条。"
        % (info.get("名称") or pid,
           "、".join(_txt(x) for x in (info.get("能力") or [])),
           json.dumps(info.get("需求执行情况") or {}, ensure_ascii=False),
           "；".join(_txt(x) for x in (info.get("完善度缺口") or [])) or "无",
           "、".join(x["项目"] for x in matched) or "无"))
    text, model = _ask(pid, prompt)
    got = {}
    m = re.search(r"\{[\s\S]*\}", text or "")
    if m:
        try:
            got = json.loads(m.group(0))
        except Exception:                                      # noqa: BLE001
            got = {}
    report = {"时间": _now(), "来源项目": pid, "项目信息": info,
              "匹配项目": matched, "模型": model,
              "需求类": got.get("需求类") or [],
              "赚钱类": got.get("赚钱类") or [],
              "衔接": got.get("衔接") or [],
              "状态": "待调配处理"}
    out = OUT / ("探索调配_%s.json" % pid)
    _write(out, report)
    return out


TUNE_TYPE = "需求调优项目"


def _safe(name: str, n: int = 18) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', "", str(name or ""))
    return (s or "未命名")[:n]


def _tune_pid(item: dict) -> str:
    return "调优_" + _safe(item.get("标题") or item.get("名称") or item.get("方向"))


def _target_now(target: str) -> dict:
    fin = _load(DATA / target / "finish.json")
    core = fin.get("核心需求")
    if isinstance(core, list):
        core = core[0] if core else {}
    state = str((core or {}).get("状态") or "").strip() if isinstance(core, dict) else ""
    subs = fin.get("分需求")
    n = 0
    if isinstance(subs, dict):
        n = sum(len(v) for v in subs.values() if isinstance(v, list))
    elif isinstance(subs, list):
        n = len(subs)
    return {"核心需求": state, "分需求数": n}


def _baseline(target: str) -> dict:
    """记录目标项目当前产物的可比对基线（分辨率为主），用于判断是否真的优化。"""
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


def _land_demand(target: str, tune_pid: str, item: dict, base: dict) -> tuple:
    """把一条调优需求写成目标项目 finish.json 的分需求，走目标项目自己的心跳链路。"""
    f = DATA / target / "finish.json"
    if not f.exists():
        return "", False
    fin = _load(f)
    subs = fin.get("分需求")
    if isinstance(subs, list):
        subs = {"正相关": subs, "负相关": []}
    if not isinstance(subs, dict):
        subs = {}
    pos = subs.setdefault("正相关", [])
    name = str(item.get("标题") or item.get("名称") or "")
    for r in pos:
        if not isinstance(r, dict):
            continue
        if str(r.get("名称")) == name and r.get("调优项目") == tune_pid:
            return str(r.get("id") or ""), False
    used = {str(r.get("id")) for r in pos if isinstance(r, dict)}
    i = 1
    while "T%d" % i in used:
        i += 1
    tid = "T%d" % i
    pos.append({"id": tid, "标注": "正相关", "名称": name,
                "说明": item.get("做什么") or "",
                "判据": item.get("验收") or "目标项目执行后确有改进证据",
                "达成标准": item.get("验收") or "确有改进证据",
                "失败标准": "目标项目未执行、无改进证据、或执行后主需求不再成立",
                "状态": "待执行", "来源": "项目调配", "调优项目": tune_pid,
                "基线": base or {}, "投递时间": _now()})
    fin["分需求"] = subs
    _write(f, fin)
    return tid, True


def make_tune_project(tune_pid: str, source: str, target: str,
                      item: dict, report: dict) -> Path:
    """每条调优建议立一个自己的项目：start/action/finish/data + 独立心跳配置。"""
    d = DATA / tune_pid
    (d / "heartbeat").mkdir(parents=True, exist_ok=True)
    title = str(item.get("标题") or item.get("名称") or tune_pid)
    todo = str(item.get("做什么") or "")
    accept = str(item.get("验收") or "目标项目执行后确有可核验的改进")
    if not (d / "project.json").exists():
        _write(d / "project.json", {
            "pid": tune_pid, "name": "%s：调优项目" % title,
            "类型": TUNE_TYPE, "utterance":
                "为 %s 生成并投递调优需求「%s」，再持续确认它是否真的优化。"
                % (target, title),
            "来源": "项目调配", "来源项目": source, "目标项目": target,
            "说明": "data 是项目调配给到的目标项目信息；action 是如何生成并投递需求；"
                    "finish 是目标项目该需求是否真的优化、且不损害主需求。",
            "能力": ["需求生成", "需求投递", "效果验证"],
            "判定入口": '"%s" "%s" -p "%s"' % (
                sys.executable, ROOT / "simple" / "tune_verify.py", tune_pid),
            "状态": "进行中", "created_at": _now(), "updated_at": _now()})
    if not (d / "start.json").exists():
        _write(d / "start.json", {
            "title": "%s：开始判断" % title,
            "说明": "生成与投递之前，先判断目标项目可读、需求可落地、投递不丢、验证有依据。",
            "判断": [
                {"id": "J1", "名称": "目标项目是否可读",
                 "判断什么": "data/<目标>/finish.json 存在且可解析",
                 "满足时怎么做": "继续生成与投递", "缺数据时": "记失败，不投递"},
                {"id": "J2", "名称": "需求是否已投递",
                 "判断什么": "目标 finish.json 的 分需求 中存在 调优项目=本项目的条目",
                 "满足时怎么做": "进入观察", "缺数据时": "补投递"},
                {"id": "J3", "名称": "目标是否真的执行",
                 "判断什么": "该分需求状态是否为 完成/失败",
                 "满足时怎么做": "判定优化是否成立", "缺数据时": "继续等待并缩短间隔"},
                {"id": "J4", "名称": "是否有改进证据",
                 "判断什么": "证据非空、非占位；有分辨率等指标时与基线比对",
                 "满足时怎么做": "记成功", "缺数据时": "记待验证，超时转失败"}],
            "判断顺序": ["J1 → J2 → J3 → J4"],
            "note": "调优项目只判断，不替目标项目执行，也不改目标项目源码。"})
    if not (d / "action.json").exists():
        _write(d / "action.json", {
            "title": "%s：操作" % title,
            "说明": "A1→A4 只写 data/<本项目>/ 与目标项目的需求清单。",
            "操作": [
                {"id": "A1", "名称": "读取调配信息",
                 "做什么": "从 data.json 取目标项目信息、建议与基线",
                 "对应需求": "C1"},
                {"id": "A2", "名称": "生成调优需求",
                 "做什么": "按「%s」产出名称/做法/验收，验收必须可核验" % title,
                 "对应需求": "C1"},
                {"id": "A3", "名称": "投递到目标项目",
                 "做什么": "写入 data/%s/finish.json 的分需求（状态待执行，来源=项目调配）" % target,
                 "对应需求": "C1"},
                {"id": "A4", "名称": "观察并判定",
                 "做什么": "由本项目心跳周期性调用 tune_verify，比对基线，回写成功/失败",
                 "对应需求": "C1"}],
            "边界": ["不改目标项目源码", "不替目标项目执行",
                     "无证据不算优化", "超时未取得证据记失败并报警"]})
    if not (d / "finish.json").exists():
        _write(d / "finish.json", {
            "title": "%s：结束判据" % title,
            "总目标": "确认 %s 的调优需求「%s」已投递、被目标项目执行，并有真实改进证据，"
                      "且不损害目标项目主需求与内部项目主目标。" % (target, title),
            "核心需求": {"id": "C1", "名称": "目标项目该需求是否真的优化",
                         "说明": todo, "判据": accept,
                         "失败判据": "目标未执行、无改进证据、证据为占位，或执行后主需求不再成立",
                         "状态": "待执行", "证据": "", "验证时间": ""},
            "分需求": {
                "正相关": [
                    {"id": "P1", "名称": "需求已投递到目标项目",
                     "判据": "目标 finish.json 中存在 调优项目=本项目 的分需求",
                     "状态": "待执行"},
                    {"id": "P2", "名称": "目标项目已执行并留下证据",
                     "判据": "目标分需求状态=完成，证据非空且非占位",
                     "状态": "待执行"},
                    {"id": "P3", "名称": "优化服务目标项目主需求",
                     "判据": "目标项目核心需求仍为完成，未因本需求回退",
                     "状态": "待执行"}],
                "负相关": [
                    {"id": "N1", "名称": "不以占位/假证据充当优化",
                     "判据": "证据含真实产物或数值；出现占位即判不成立",
                     "状态": "待执行"},
                    {"id": "N2", "名称": "不修改目标项目源码",
                     "判据": "只写 data/<目标>/finish.json 的需求条目",
                     "状态": "守住"}]},
            "完成条件": ["C1 完成：目标已执行且改进证据真实可比",
                        "P1~P3 完成，N1~N2 守住"],
            "失败条件": ["超时未取得改进证据", "目标主需求因该需求回退",
                        "证据为占位或假成功"]})
    if not (d / "heartbeat_config.json").exists():
        _write(d / "heartbeat_config.json", {
            "执行周期秒": 300, "成功间隔秒": 3600, "深睡间隔秒": 86400,
            "完善度周期秒": 86400, "最大历史": 50, "动态计划": False,
            "待验证超时秒": 604800, "C盘下限GB": 2.0, "提交内存下限GB": 6.0})
    data = _load(d / "data.json")
    if not data:
        data = {"来源": "项目调配", "调优项目": tune_pid, "目标项目": target,
                "来源项目": source, "需求": item,
                "项目信息": report.get("项目信息") or {},
                "匹配项目": report.get("匹配项目") or [],
                "基线": _baseline(target), "目标现状": _target_now(target),
                "投递记录": {}}
        _write(d / "data.json", data)
    return d


def _land_money(source: str, item: dict) -> str:
    """赚钱方向落成 赚钱计划 下的独立事项（project/finish/data 三件套）。"""
    holder = "赚钱计划" if (DATA / "赚钱计划" / "project.json").exists() else source
    name = _safe(item.get("方向") or "赚钱方向", 20)
    d = DATA / holder / "items" / (name + "_赚钱")
    if not (d / "project.json").exists():
        _write(d / "project.json", {
            "name": "%s 赚钱事项" % name, "项目名": name, "type": "赚钱事项",
            "utterance": "按项目调配产生的赚钱方向，验证能否产出并变现",
            "阶段": "待验证", "来源": "项目调配/探索调配_%s" % source})
    if not (d / "finish.json").exists():
        _write(d / "finish.json", {
            "title": "%s 赚钱验证" % name,
            "总目标": "验证「%s」能否产出可交付物并形成真实收入。" % name,
            "核心需求": [{"id": "M1", "名称": "产生可核验的变现结果",
                          "达成标准": item.get("产出") or "有可交付产物",
                          "失败标准": "没有产物、没有收入或无法核验",
                          "状态": "待执行"}],
            "分需求": {
                "正相关": [{"id": "M1P1", "名称": "产出成型",
                            "达成标准": item.get("产出") or "可交付物",
                            "状态": "待执行"},
                           {"id": "M1P2", "名称": "完成变现动作",
                            "达成标准": item.get("变现") or "有收入记录",
                            "状态": "待执行"}],
                "负相关": [{"id": "M1N1", "名称": "不以假数据充当收入",
                            "失败标准": "无流水/无凭证",
                            "状态": "待执行"}]},
            "说明": "先产出，再变现；两步都要有可核验凭证。"})
    if not (d / "data.json").exists():
        _write(d / "data.json", {"来源项目": source, "方向": item.get("方向"),
                                 "做法": item.get("做法"), "产出": item.get("产出"),
                                 "变现": item.get("变现"), "时间": _now()})
    return str(d)


def _wake_target(target: str) -> None:
    """投递后叫醒目标项目心跳：清掉完善度缓存，让它尽快重新审计并执行新需求。"""
    sp = DATA / target / "heartbeat" / "state.json"
    if not sp.exists():
        return
    st = _load(sp)
    st["下次检查"] = time.strftime(
        "%Y-%m-%d %H:%M:%S", time.localtime(time.time() + 30))
    st["上次完善度"] = ""
    st["连续空闲"] = 0
    st["完善度"] = {}
    _write(sp, st)


def land(pid: str, report: dict = None) -> dict:
    """把探索建议落地：每条需求→独立调优项目+投递目标项目；赚钱→赚钱事项。"""
    report = report or _load(OUT / ("探索调配_%s.json" % pid))
    if not report:
        return {"错误": "没有探索调配报告，先运行 dispatch"}
    tunes, money = [], []
    touched = set()
    for item in report.get("需求类") or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("标题") or item.get("名称") or "").strip()
        if not title:
            continue
        tune_pid = _tune_pid(item)
        target = str(item.get("目标项目") or item.get("归属项目") or pid)
        d = make_tune_project(tune_pid, pid, target, item, report)
        data = _load(d / "data.json")
        base = data.get("基线") or _baseline(target)
        tid, fresh = _land_demand(target, tune_pid, item, base)
        if tid:
            try:
                from simple import req_package
                req_package.create(target, {"id": tid, "名称": title,
                                            "状态": "待执行",
                                            "判据": item.get("验收") or ""},
                                   {"来源": tune_pid, "基线": base,
                                    "目标项目": target})
            except Exception as e:                             # noqa: BLE001
                tunes.append({"需求包错误": str(e), "需求id": tid})
        data.update({"基线": base, "目标现状": _target_now(target),
                     "投递记录": {"目标需求id": tid, "新投递": fresh,
                                  "时间": _now(),
                                  "状态": "已投递" if tid else "投递失败：目标无 finish.json"}})
        _write(d / "data.json", data)
        tunes.append({"调优项目": tune_pid, "目标项目": target,
                      "需求": title, "需求id": tid, "新投递": fresh})
        touched.add(target)
    for item in report.get("赚钱类") or []:
        if not isinstance(item, dict):
            continue
        direction = str(item.get("方向") or "").strip()
        if not direction:
            continue
        money.append({"方向": direction, "事项": _land_money(pid, item)})
    for target in touched:
        _wake_target(target)
    report["落地"] = {"时间": _now(), "调优项目": tunes,
                      "赚钱事项": money, "衔接": report.get("衔接") or []}
    report["状态"] = "已落地"
    _write(OUT / ("探索调配_%s.json" % pid), report)
    _write(DATA / pid / "outbox" / "调配落地.json", report["落地"])
    return report["落地"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-p", "--project", required=True)
    ap.add_argument("--land", action="store_true", help="分发后立即落地")
    ap.add_argument("--land-only", action="store_true", help="只落地已有报告，不再调模型")
    a = ap.parse_args()
    if not a.land_only:
        pkg = _load(DATA / a.project / "outbox" / "项目探索.json")
        p = dispatch(a.project, {
            "名称": pkg.get("能力") or a.project,
            "能力": [pkg.get("能力")] if isinstance(pkg.get("能力"), str) else (pkg.get("能力") or []),
            "需求执行情况": pkg.get("需求执行情况") or {},
            "完善度缺口": pkg.get("完善度缺口") or []})
        print(p)
    if a.land or a.land_only:
        got = land(a.project)
        print(json.dumps(got, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
