# -*- coding: utf-8 -*-
"""外部信息获取：读内部项目信息，判断是否需要向外检索，再把结果交给项目调配。

和「内部项目信息获取」的区别：
* 内部：读本地 data/<项目> 里已有的账本/运行/对话；
* 外部：主动上网搜索（或其它渠道），拿到新做法后再统一交给调配。

用法::

    python simple/req_web_info.py                      # 按规则自动判断
    python simple/req_web_info.py --project 贪吃蛇 --force
    python simple/req_web_info.py --list
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATA = ROOT / "data"
PID = "外部信息获取"
OUT = DATA / PID
DISPATCH = DATA / "项目调配"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def _get(url: str, timeout: float = 12.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept-Language": "zh-CN,zh;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _titles(html: str, pattern: str, limit: int) -> list:
    rows = []
    for m in re.finditer(pattern, html, re.S):
        link, title = m.group(1), re.sub(r"<[^>]+>", "", m.group(2)).strip()
        if not link.startswith("http") or not title:
            continue
        rows.append({"标题": title, "摘要": "", "链接": link})
        if len(rows) >= limit:
            break
    return rows


def _wiki(query: str, limit: int) -> list:
    """维基百科开放搜索：算法/概念类主题最稳，不需要 key。"""
    url = ("https://zh.wikipedia.org/w/api.php?action=opensearch&format=json&limit=%d&search="
           % limit) + urllib.parse.quote(query)
    obj = json.loads(_get(url))
    rows = []
    for title, desc, link in zip(obj[1] or [], obj[2] or [], obj[3] or []):
        rows.append({"标题": title, "摘要": (desc or "")[:160], "链接": link})
    return rows


def llm_search(query: str, timeout: float = 45.0) -> list:
    """仅本项目的试验通道：线上 qwen + enable_search 联网检索。

    只在「外部信息获取」里调用；其它项目、默认模型都不改。
    """
    try:
        cfg = json.loads((DATA / "llm_settings.json").read_text(encoding="utf-8"))
        # 只用配置里带密钥的线上 DashScope 模型，不动“当前模型”
        cur = next((m for m in cfg.get("模型") or []
                    if m.get("api_key") and "dashscope" in str(m.get("base_url") or "")), {})
        base = str(cur.get("base_url") or "").rstrip("/")
        key = str(cur.get("api_key") or "")
        model = str(cur.get("model") or "")
    except Exception:                                          # noqa: BLE001
        return []
    if not key or "dashscope" not in base or not model:
        return []
    body = {"model": model,
            "messages": [{"role": "user", "content":
                          "请联网搜索并回答，给出 3 条可执行要点，每条后面标注来源标题：%s" % query}],
            "enable_search": True, "extra_body": {"enable_search": True}}
    req = urllib.request.Request(
        base + "/chat/completions", data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + key})
    try:
        obj = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8"))
    except Exception as e:                                     # noqa: BLE001
        return [{"标题": "qwen 联网失败", "摘要": "%s: %s" % (type(e).__name__, e),
                 "链接": "", "来源": "qwen"}]
    msg = ((obj.get("choices") or [{}])[0].get("message") or {})
    text = str(msg.get("content") or "").strip()
    if not text:
        return []
    return [{"标题": "qwen 联网：%s" % query, "摘要": text[:800],
             "链接": "", "来源": "qwen 联网"}]


def search(query: str, limit: int = 5) -> list:
    """维基百科 → 百度 → Bing，依次尝试。"""
    try:
        rows = _wiki(query, limit)
        if rows:
            return rows
    except Exception:                                          # noqa: BLE001
        pass
    try:
        rows = _titles(_get("https://www.baidu.com/s?wd=" + urllib.parse.quote(query)),
                       r'<h3[^>]*>.*?<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', limit)
        if rows:
            return rows
    except Exception:                                          # noqa: BLE001
        pass
    try:
        rows = _titles(_get("https://cn.bing.com/search?q=" + urllib.parse.quote(query)),
                       r'<h2><a[^>]+href="(http[^"]+)"[^>]*>(.*?)</a></h2>', limit)
        if rows:
            return rows
        return []
    except Exception as e:                                     # noqa: BLE001
        return [{"标题": "搜索失败", "摘要": "%s: %s" % (type(e).__name__, e), "链接": ""}]


def _scan() -> list:
    """扫描各项目：失败/待验证多的，判定需要外部检索。"""
    from simple.req_info import _load_reqs, _counts
    out = []
    for d in sorted(DATA.iterdir()):
        if not d.is_dir() or d.name.startswith(("_", ".")) or d.name in (
                PID, "内部项目信息获取"):
            continue
        rows, src, run = _load_reqs(d)
        if not rows:
            continue
        c = _counts(rows)
        fails = [r for r in rows if r.get("状态") == "失败" and not r.get("已修正")]
        pend = [r for r in rows if r.get("状态") == "待验证"]
        if c["失败"] >= 3 or (c["失败"] >= 1 and c["待验证"] >= 1):
            need, why = True, "失败 %d 条 + 待验证 %d 条" % (c["失败"], len(pend))
        else:
            need, why = False, "失败 %d 条，未达阈值" % c["失败"]
        out.append({"项目": d.name, "来源": src, "统计": c, "需要": need,
                    "原因": why, "失败": fails[:3], "待验证": pend[:3],
                    "运行摘要": run})
    return out


DEAD_HINT = {"trap": "避免死角 flood fill 算法 贪吃蛇 AI",
             "self": "避免自咬 路径规划 贪吃蛇 AI",
             "wall": "边界处理 贪吃蛇 AI 算法",
             "生存": "贪吃蛇 AI 生存策略"}


def _query(item: dict) -> str:
    """按失败原因组检索词。"""
    run = item.get("运行摘要") or {}
    dead = str(run.get("结束原因") or "")
    hint = DEAD_HINT.get(dead, "优化 策略")
    if "蛇" in item["项目"]:
        return hint
    return "%s %s" % (item["项目"], hint)


def collect(project: str = "", force: bool = False, write: bool = True) -> dict:
    items = _scan()
    todo = [i for i in items if i["需要"]]
    if project:
        todo = [i for i in items if i["项目"] == project]
        if todo:
            todo[0]["需要"], todo[0]["原因"] = True, "手动指定"
    lines = ["【外部信息获取】%s" % time.strftime("%Y-%m-%d %H:%M:%S")]
    led = []
    for i, it in enumerate(todo, 1):
        if not (it["需要"] or force):
            continue
        q = _query(it)
        res = llm_search(q) or search(q)
        ok = [r for r in res if r.get("链接") or (r.get("摘要") and "失败" not in r.get("标题", ""))]
        lines.append("%d) %s ｜ 触发：%s" % (i, it["项目"], it["原因"]))
        lines.append("   检索：%s" % q)
        for r in ok[:3]:
            lines.append("   · %s" % (r["标题"] or r["链接"]))
            if r["摘要"]:
                lines.append("     %s" % r["摘要"][:100])
        if not ok:
            lines.append("   · 没有拿到可用结果（%s）" % (res[0]["摘要"] if res else "空"))
        basis = ("外部检索 %d 条：%s" % (len(ok), (ok[0]["标题"] if ok else "无结果")))
        led.append({"id": "W%d" % i, "名称": "外部检索：%s" % it["项目"],
                    "状态": "完成" if ok else "失败", "层级": "分需求",
                    "依据": basis, "来源": (ok[0].get("来源") if ok else "网页搜索"), "查询": q,
                    "结果": ok[:3], "创建时间": time.time(), "完成时间": None})
        if write and ok:
            _to_dispatch(it, q, ok)
    if not led:
        lines.append("没有项目达到外部检索条件（失败≥3 或 失败+待验证）。")
    text = "\n".join(lines)
    if write:
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / "report.md").write_text(text + "\n", encoding="utf-8")
        (OUT / "project.json").write_text(json.dumps(
            {"pid": PID, "名称": "外部信息获取", "说明": "主动检索外部信息，交给项目调配统一派发",
             "更新": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        (OUT / "ledger").mkdir(exist_ok=True)
        (OUT / "ledger" / "snake_ledger.json").write_text(json.dumps(
            {"meta": {"pid": PID, "更新": time.strftime("%Y-%m-%d %H:%M:%S")},
             "requirements": led,
             "summary": {"项目数": len(todo), "检索": len(led),
                         "结果": "完成" if led else "无触发"}},
            ensure_ascii=False, indent=2), encoding="utf-8")
    return {"text": text, "结果": led}


def ingest_play(record: str = "") -> dict:
    """把一局人工对局记录当作外部信息，交给项目调配。"""
    from simple import pvz_flow
    info = pvz_flow.brief(record or None)
    item = {"项目": "植物大战僵尸",
            "原因": "用户手动对局 1-3 通关，作为可复现的外部做法"}
    results = [{"标题": "对局记录：%s 通关" % info.get("关卡终点"),
                "摘要": info["摘要"], "链接": info["记录"], "来源": "人工对局记录"}]
    q = "按对局记录生成 start/action/finish/data/environment 并模拟验证"
    _to_dispatch(item, q, results, suggest=q)
    led = [{"id": "W1", "名称": "外部对局记录：植物大战僵尸 1-3",
            "状态": "完成", "层级": "分需求", "依据": info["摘要"],
            "来源": "人工对局记录", "查询": q, "结果": results,
            "创建时间": time.time(), "完成时间": time.time()}]
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "ledger").mkdir(exist_ok=True)
    (OUT / "ledger" / "snake_ledger.json").write_text(json.dumps(
        {"meta": {"pid": PID, "更新": time.strftime("%Y-%m-%d %H:%M:%S")},
         "requirements": led, "summary": {"项目数": 1, "检索": 1, "结果": "完成"}},
        ensure_ascii=False, indent=2), encoding="utf-8")
    text = "\n".join(["【外部信息获取】%s" % time.strftime("%Y-%m-%d %H:%M:%S"),
                      "1) 植物大战僵尸 ｜ 触发：%s" % item["原因"],
                      "   来源：%s" % info["记录"],
                      "   摘要：%s" % info["摘要"],
                      "   建议需求：%s" % q,
                      "   已写入 项目调配/收件箱",
                      ])
    (OUT / "report.md").write_text(text + "\n", encoding="utf-8")
    return {"text": text, "记录": info["记录"], "摘要": info["摘要"]}


def ingest_text(text: str, project: str = "植物大战僵尸", title: str = "外部做法",
                suggest: str = "") -> dict:
    """把一段外部对话/方法当作外部信息，交给项目调配。"""
    msg = (text or "").strip()
    results = [{"标题": "外部做法：%s" % (title or msg[:24]), "摘要": msg[:1200],
                "链接": "", "来源": "对话输入"}]
    q = suggest or msg[:120] or "按外部做法验证"
    _to_dispatch({"项目": project, "原因": "外部对话指出验证口径问题"}, msg, results, suggest=q)
    led = [{"id": "W1", "名称": "外部做法：%s" % title,
            "状态": "完成", "层级": "分需求", "依据": msg[:300],
            "来源": "对话输入", "查询": q, "结果": results,
            "创建时间": time.time(), "完成时间": time.time()}]
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "ledger").mkdir(exist_ok=True)
    (OUT / "ledger" / "snake_ledger.json").write_text(json.dumps(
        {"meta": {"pid": PID, "更新": time.strftime("%Y-%m-%d %H:%M:%S")},
         "requirements": led, "summary": {"项目数": 1, "检索": 1, "结果": "完成"}},
        ensure_ascii=False, indent=2), encoding="utf-8")
    text_out = "\n".join(["【外部信息获取】%s" % time.strftime("%Y-%m-%d %H:%M:%S"),
                          "1) %s ｜ 触发：外部对话" % project,
                          "   做法：%s" % title,
                          "   摘要：%s" % msg[:300],
                          "   建议需求：%s" % q,
                          "   已写入 项目调配/收件箱"])
    (OUT / "report.md").write_text(text_out + "\n", encoding="utf-8")
    return {"text": text_out, "建议需求": q}


def _to_dispatch(item: dict, query: str, results: list, suggest: str = "") -> None:
    """把外部信息交给项目调配（只写收件箱，不直接找项目）。"""
    DISPATCH.mkdir(parents=True, exist_ok=True)
    box = DISPATCH / "收件箱"
    box.mkdir(exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    obj = {"来源": "外部信息获取", "项目": item["项目"], "查询": query,
           "触发依据": item["原因"], "结果": results,
           "建议需求": suggest or "参考外部做法：%s" % (results[0]["标题"] if results else query),
           "时间": time.strftime("%Y-%m-%d %H:%M:%S")}
    (box / ("外部信息_%s_%s.json" % (item["项目"], ts))).write_text(
        json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    with (DISPATCH / "外部信息.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default="")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--ingest-play", nargs="?", const="", default=None,
                    help="把一局人工对局记录当作外部信息交给项目调配")
    ap.add_argument("--ingest-text", default=None,
                    help="把一段外部对话/方法当作外部信息交给项目调配")
    ap.add_argument("--title", default="外部做法")
    ap.add_argument("--suggest", default="")
    a = ap.parse_args()
    if a.ingest_text is not None:
        print(ingest_text(a.ingest_text, a.project or "植物大战僵尸",
                          a.title, a.suggest)["text"])
        return 0
    if a.ingest_play is not None:
        print(ingest_play(a.ingest_play)["text"])
        return 0
    if a.list:
        for it in _scan():
            print("%s ｜ 需要=%s ｜ %s" % (it["项目"], it["需要"], it["原因"]))
        return 0
    r = collect(a.project, a.force)
    print(r["text"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
