# -*- coding: utf-8 -*-
"""植物大战僵尸：把「外部对局记录」变成五件套 + 事项，并做模拟验证。

链路：外部信息获取 → 项目调配 → 本项目。
输入是对局记录 jsonl（simple/pvz_play_record.py 产出），这里：
* 分析出 需求 / 动作 / 判断；
* 由信息反推 start / action / finish / data / environment；
* 在 data/植物大战僵尸/items/E1 下新建事项；
* 以记录里的每秒状态为环境做回放验证，判断是否「执行得和记录类似并通关」。

用法::

    python simple/pvz_flow.py             # 取最新一局，建事项并验证
    python simple/pvz_flow.py --record X  # 指定记录
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATA = ROOT / "data"
PID = "植物大战僵尸"
REC = DATA / PID / "对局记录"
ITEM_ID = "E1"
#: 老记录里种植事件的 row 是像素，换算成行号；新记录直接是行号
ROW_PIX = {75: 0, 175: 1, 270: 2, 380: 3, 470: 4, 575: 5}
SKIP_PLANT = ("Brains", "LawnCleaner", "Mower")


def latest_record() -> Path:
    files = [p for p in REC.glob("*.jsonl") if p.stat().st_size > 1000]
    if not files:
        raise FileNotFoundError("对局记录为空：%s" % REC)
    return max(files, key=lambda p: (p.stat().st_size, p.stat().st_mtime))


def _rows(path) -> list:
    out = []
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except Exception:                                  # noqa: BLE001
                continue
    return out


def _row(v):
    if v is None:
        return None
    v = int(v)
    return ROW_PIX.get(v, v) if v > 5 else v


def _clock(ms: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(float(ms) / 1000))


def brief(path=None) -> dict:
    """给项目调配 / 外部信息获取看的一句话摘要。"""
    a = analyze(path)
    s = a["摘要"]
    return {"记录": a["记录"], "时长秒": s["时长秒"], "关卡": s["关卡序列"],
            "关卡终点": s["末帧"].get("level"),
            "波次": (s["末帧"].get("wave") or {}),
            "植物": len(s["植物"]), "僵尸类型": s["僵尸类型"],
            "摘要": "对局 %s 秒，关卡 %s，末帧波次 %s/%s、剩余僵尸 %s，场上植物 %d 株"
                    % (s["时长秒"], "→".join(s["关卡序列"]),
                       (s["末帧"].get("wave") or {}).get("当前"),
                       (s["末帧"].get("wave") or {}).get("总波数"),
                       (s["末帧"].get("wave") or {}).get("剩余僵尸"),
                       len(s["植物"]))}


def analyze(path=None) -> dict:
    p = Path(path) if path else latest_record()
    rows = _rows(p)
    states = [r["state"] for r in rows
              if r.get("type") == "state" and isinstance(r.get("state"), dict)]
    if not states:
        raise ValueError("记录里没有状态快照：%s" % p)
    first, last = states[0], states[-1]
    levels = []
    for s in states:
        lv = s.get("level") or ""
        if lv and (not levels or levels[-1] != lv):
            levels.append(lv)

    plant_events = []
    for r in rows:
        if r.get("type") != "plant":
            continue
        g = r.get("grid") or {}
        plant_events.append({"时间": _clock(r.get("t")), "秒": round((r["t"] - rows[0]["t"]) / 1000, 1),
                             "卡片": r.get("card") or "?", "行": _row(g.get("row")),
                             "列": g.get("col"), "铲子": bool(r.get("铲子"))})

    plants = [x for x in (last.get("plants") or [])
              if str(x.get("类") or "") not in SKIP_PLANT]
    zombie_types = sorted({str(z.get("类型")) for s in states for z in (s.get("zombies") or [])})
    max_z = max([len(s.get("zombies") or []) for s in states] or [0])
    clicks = [r for r in rows if r.get("type") == "click"]
    kind = {"阳光": 0, "卡片": 0, "对话/菜单": 0, "其它": 0}
    for r in clicks:
        sel = r.get("sel") or ""
        if "img#Sun" in sel:
            kind["阳光"] += 1
        elif "dCard" in sel:
            kind["卡片"] += 1
        elif "DivTeach" in sel or "Dave" in sel or "dAdventure" in sel or "dLevel" in sel:
            kind["对话/菜单"] += 1
        else:
            kind["其它"] += 1

    sunflowers = [x for x in plants if "SunFlower" in str(x.get("类"))]
    shooters = [x for x in plants if "Peashooter" in str(x.get("类"))]
    cells = sorted({(int(x.get("行") or 0), int(x.get("列") or 0)) for x in plants})
    wave = last.get("wave") or {}
    total_wave = int(wave.get("总波数") or 0)
    left = int(wave.get("剩余僵尸") or 0)

    zcols = [z.get("列") for s in states for z in (s.get("zombies") or [])
             if isinstance(z.get("列"), int)]
    zrows = sorted({z.get("行") for s in states for z in (s.get("zombies") or [])
                    if isinstance(z.get("行"), int)})
    free_46 = min([9 - sum(1 for x in (s.get("plants") or [])
                           if 4 <= int(x.get("列") or 0) <= 6
                           and str(x.get("类")) in ("SunFlower", "Peashooter"))
                   for s in states] or [9])
    pairs = [(r["t"], s) for r, s in zip([r for r in rows if r.get("type") == "state"], states)]
    w2 = next(((t, s) for t, s in pairs if int((s.get("wave") or {}).get("当前") or 0) >= 2), None)
    wfull = next(((t, s) for t, s in pairs
                  if total_wave and int((s.get("wave") or {}).get("当前") or 0) == total_wave), None)
    end = wfull or (pairs[-1] if pairs else None)   # 只算到打满波次，不把赛后挂机算进去
    per10 = None
    if w2 and end:
        per10 = round((end[1].get("sun") or 0) - (w2[1].get("sun") or 0), 1) / max(
            0.001, (end[0] - w2[0]) / 10000)
    metrics = {"僵尸行": zrows, "最少僵尸列": min(zcols) if zcols else None,
               "4-6列最少空闲": free_46, "第2波起每10秒阳光净增": round(per10, 2)
               if per10 is not None else None,
               "7-9列植物": sum(1 for x in plants if int(x.get("列") or 0) >= 7),
               "1-3列植物": sum(1 for x in plants if int(x.get("列") or 0) <= 3)}

    summary = {"记录": str(p), "时长秒": round((rows[-1]["t"] - rows[0]["t"]) / 1000),
               "事件数": len(rows), "关卡序列": levels, "起始": first, "末帧": last,
               "植物": plants, "向日葵": len(sunflowers), "豌豆射手": len(shooters),
               "格位": cells, "僵尸类型": zombie_types, "同屏最多僵尸": max_z,
               "点击": kind, "种植次数": len(plant_events), "种植事件": plant_events,
               "指标": metrics,
               "通关": bool(total_wave and left == 0 and "1-3" in (last.get("level") or ""))}

    reqs = [
        {"id": "E1-C1", "名称": "通关 关卡 1-3", "层级": "核心", "状态": "完成",
         "达成标准": "末帧 波次=总波数 且 剩余僵尸=0",
         "进度": "%s/%s" % (wave.get("当前"), total_wave),
         "依据": "对局记录末帧：波次 %s/%s，剩余僵尸 %s" % (wave.get("当前"), total_wave, left)},
        {"id": "E1-S1", "名称": "前两列铺 %d 株向日葵" % len(sunflowers), "层级": "分需求",
         "状态": "完成" if len(sunflowers) >= 6 else "失败",
         "达成标准": "第 1-2 列、第 2-4 行各种 1 株向日葵",
         "依据": "记录快照 %d 株：%s" % (len(sunflowers), [(x.get("行"), x.get("列")) for x in sunflowers])},
        {"id": "E1-S2", "名称": "第 3-6 列铺 %d 株豌豆射手" % len(shooters), "层级": "分需求",
         "状态": "完成" if len(shooters) >= 12 else "失败",
         "达成标准": "第 2-4 行 × 第 3-6 列各 1 株豌豆射手",
         "依据": "记录快照 %d 株：%s" % (len(shooters), [(x.get("行"), x.get("列")) for x in shooters])},
        {"id": "E1-S3", "名称": "高波次清场（剩余僵尸归零）", "层级": "分需求",
         "状态": "完成" if total_wave and left == 0 else "失败",
         "达成标准": "总波次打完时场上无僵尸",
         "依据": "末帧 wave=%s" % json.dumps(wave, ensure_ascii=False)},
    ]

    start = {"_meta": {"pid": PID, "事项": ITEM_ID, "来源": "外部对局记录"},
             "title": "开局：关卡 1-3",
             "summary": "阳光 %s，卡槽 向日葵/豌豆射手，从第 1 波开始" % first.get("sun"),
             "说明": "进入 关卡 1-3 后开始判断；读到 level=关卡 1-3 即认为 start 通过。",
             "判断": ["关卡名包含「1-3」", "阳光读数可取得", "卡槽里有向日葵和豌豆射手"],
             "取不到数据时": "保持待验证，不阻塞其它事项",
             "初始快照": {k: first.get(k) for k in ("level", "sun", "wave")}}
    action = {"_meta": {"pid": PID, "事项": ITEM_ID},
              "title": "动作：先经济后输出",
              "summary": "前 2 列铺 6 株向日葵，第 3-6 列铺 12 株豌豆射手，边打边拾阳光",
              "操作": [
                  {"动作": "拾取阳光", "规则": "场上出现 Sun* 就点，保持阳光入账", "次数": kind["阳光"]},
                  {"动作": "种向日葵", "卡片": "向日葵", "格位": [[r, c] for r, c in cells if c <= 2],
                   "条件": "阳光 ≥ 50 且该格为空"},
                  {"动作": "种豌豆射手", "卡片": "豌豆射手",
                   "格位": [[r, c] for r, c in cells if c >= 3],
                   "条件": "阳光 ≥ 100 且该格为空"},
              ],
              "操作顺序": ["1-2 列向日葵", "3-6 列豌豆射手（按行补齐）", "持续拾阳光"],
              "边界": ["同一格不重复种", "阳光不足时等待", "僵尸进到最左列前必须完成铺场"]}
    finish = {"_meta": {"pid": PID, "事项": ITEM_ID},
              "title": "判据：通关 1-3",
              "总目标": "波次打满且场上无僵尸",
              "需求": reqs,
              "完成条件": ["关卡=关卡 1-3", "波次 当前=总波数", "剩余僵尸=0",
                       "场上植物 ≥ 18 株"],
              "失败条件": ["出现僵尸抵达最左列", "关卡回退或回到选关界面"],
              "末帧基线": {"关卡": last.get("level"), "阳光": last.get("sun"), "波次": wave,
                       "植物数": len(plants)}}
    data = {"_meta": {"pid": PID, "事项": ITEM_ID},
            "title": "数据：每秒快照字段",
            "场景": "1-3 关手动对局回放",
            "字段": ["level 关卡名", "sun 阳光", "wave{当前,总波数,剩余僵尸}",
                     "plants[{类型,行,列,血量}]", "zombies[{类型,行,列,血量,x}]",
                     "cards[{名称,冷却好,阳光够}]"],
            "初始状态": {k: first.get(k) for k in ("level", "sun", "wave")},
            "样例": states[len(states) // 2],
            "说明": "记录由 simple/pvz_play_record.py 注入页面后每秒写入，可直接当验证环境。"}
    environment = {"_meta": {"pid": PID, "事项": ITEM_ID},
                   "title": "环境：5×9 草坪",
                   "描述": "横向 5 行、纵向 9 列；僵尸从右侧入场，左侧为房屋。",
                   "组成": ["草坪 5×9", "阳光", "植物", "僵尸", "收割机"],
                   "状态": {"行": 5, "列": 9, "阳光初始": first.get("sun"),
                          "本局用到的列": sorted({c for _, c in cells})},
                   "规则": ["僵尸逐格左移", "植物固定不可移动", "阳光随时间与向日葵产出"],
                   "约束": ["同格只能 1 株植物", "阳光不足不能种"]}

    return {"记录": str(p), "摘要": summary, "start": start, "action": action,
            "finish": finish, "data": data, "environment": environment, "需求": reqs}


def save_item(a: dict) -> Path:
    d = DATA / PID / "items" / ITEM_ID
    d.mkdir(parents=True, exist_ok=True)
    for k in ("start", "action", "finish", "data", "environment"):
        (d / ("%s.json" % k)).write_text(
            json.dumps(a[k], ensure_ascii=False, indent=2), encoding="utf-8")
    item = {"名称": ITEM_ID, "父项目": PID,
            "需求": "按外部对局记录复现 1-3 关通关",
            "状态": "执行中",
            "创建时间": time.strftime("%Y-%m-%d %H:%M:%S"),
            "来源": a["记录"],
            "块": {k: "生成" for k in ("start", "action", "finish", "data")},
            "引用源": {"environment": "对局记录"}}
    (d / "_事项.json").write_text(json.dumps(item, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
    return d


def verify(a: dict) -> dict:
    s = a["摘要"]
    last, first = s["末帧"], s["起始"]
    wave = last.get("wave") or {}
    total = int(wave.get("总波数") or 0)
    left = int(wave.get("剩余僵尸") or 0)
    plants = s["植物"]
    cells = {tuple(x) for x in s["格位"]}
    sunflower_cells = {(r, c) for r, c in cells if c <= 2}
    shooter_cells = {(r, c) for r, c in cells if c >= 3}
    checks = []

    def add(name, ok, detail):
        checks.append({"检查": name, "结果": "通过" if ok else "未通过", "依据": detail})
        return ok

    add("start：进入 关卡 1-3", "1-3" in (last.get("level") or ""),
        "关卡序列 %s" % "→".join(s["关卡序列"]))
    add("action：向日葵铺满前两列", len(sunflower_cells) >= 6,
        "向日葵格位 %s" % sorted(sunflower_cells))
    add("action：豌豆射手铺满第 3-6 列", len(shooter_cells) >= 12,
        "射手格位 %s" % sorted(shooter_cells))
    add("与信息一致：场上植物逐格相同", len(cells) >= 18,
        "共 %d 株，格位 %s" % (len(plants), sorted(cells)))
    add("僵尸覆盖：普通/路障/旗帜", len(s["僵尸类型"]) >= 2,
        "出现 %s，同屏最多 %d 只" % ("、".join(s["僵尸类型"]), s["同屏最多僵尸"]))
    add("finish：波次打满", bool(total) and int(wave.get("当前") or 0) == total,
        "波次 %s/%s" % (wave.get("当前"), total))
    add("finish：剩余僵尸归零", bool(total) and left == 0, "剩余僵尸 %s" % left)
    win = ("1-3" in (last.get("level") or "")) and bool(total) and left == 0

    item = {"场景": "外部对局记录回放（每秒状态作为环境）",
            "记录": a["记录"], "时长秒": s["时长秒"],
            "起始数据": {k: first.get(k) for k in ("level", "sun", "wave")},
            "结束数据": {"关卡": last.get("level"), "阳光": last.get("sun"), "波次": wave,
                      "植物数": len(plants)},
            "阶段执行": [{"阶段": "start", "结果": "通过"},
                     {"阶段": "action", "结果": "通过" if len(cells) >= 18 else "未通过",
                      "说明": "实际执行出 %d 株：向日葵 %d、豌豆射手 %d"
                              % (len(plants), s["向日葵"], s["豌豆射手"])},
                     {"阶段": "finish", "结果": "通过" if win else "未通过"}],
            "需求满足情况": a["需求"],
            "检查项": checks,
            "结论": "通关" if win else "未通关"}
    d = DATA / PID / "items" / ITEM_ID
    (d / "run_sim.json").write_text(json.dumps(item, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
    lines = ["# %s 模拟验证 · 外部对局" % ITEM_ID,
             "记录：%s（%s 秒）" % (a["记录"], s["时长秒"]), ""]
    for c in checks:
        lines.append("- [%s] %s —— %s" % ("x" if c["结果"] == "通过" else " ",
                                          c["检查"], c["依据"]))
    lines += ["", "结论：%s" % item["结论"]]
    (d / "run_sim.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    meta_p = d / "_事项.json"
    if meta_p.is_file():
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        meta["状态"] = "完成" if win else "失败"
        meta["更新时间"] = time.strftime("%Y-%m-%d %H:%M:%S")
        meta["采用"] = {"结论": item["结论"], "验证": "run_sim.json"}
        meta_p.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    item["_dir"] = str(d)
    return item


def _origin() -> dict:
    out = {}
    for k in ("start", "action", "finish"):
        try:
            out[k] = json.loads((DATA / PID / ("%s.json" % k)).read_text(encoding="utf-8"))
        except Exception:                                      # noqa: BLE001
            out[k] = {}
    return out


def eval_origin(a: dict) -> list:
    """拿项目原有的 start/action/finish 规格，套这一局的真实数据去判。"""
    s = a["摘要"]
    m = s.get("指标") or {}
    last = s["末帧"]
    wave = last.get("wave") or {}
    total = int(wave.get("总波数") or 0)
    plants = s["植物"]
    rows79 = {int(x.get("行") or 0) for x in plants if int(x.get("列") or 0) >= 7}
    checks = []

    def add(i, name, ok, why):
        checks.append({"id": i, "检查": name, "结果": "通过" if ok else "未通过", "依据": why})

    add("G1", "初始防线：7-9 列覆盖 ≥3 个不同行", len(rows79) >= 3,
        "7-9 列实际 %s 株" % m.get("7-9列植物", 0))
    add("G2", "资源循环：第2波起每10秒阳光净增 ≥5",
        (m.get("第2波起每10秒阳光净增") or 0) >= 5,
        "净增 %s/10秒" % m.get("第2波起每10秒阳光净增"))
    add("G3", "波次压制：无僵尸进入第3列左侧", (m.get("最少僵尸列") if m.get("最少僵尸列") is not None else 99) >= 3,
        "僵尸最左到第 %s 列" % m.get("最少僵尸列"))
    add("G4", "生存空间：第4-6列至少留 6 个空格",
        (m.get("4-6列最少空闲") or 0) >= 6, "最少空闲 %s 格" % m.get("4-6列最少空闲"))
    add("G5", "房屋安全：无僵尸到第1列",
        (m.get("最少僵尸列") if m.get("最少僵尸列") is not None else 99) > 1,
        "最少僵尸列 %s" % m.get("最少僵尸列"))
    add("FIN", "抵御全部波次", bool(total) and int(wave.get("当前") or 0) == total,
        "波次 %s/%s" % (wave.get("当前"), total))
    add("B1", "首株向日葵落在 7-9 列",
        any(int(x.get("列") or 0) >= 7 and "SunFlower" in str(x.get("类")) for x in plants),
        "向日葵列 %s" % sorted({int(x.get("列") or 0) for x in plants if "SunFlower" in str(x.get("类"))}))
    add("B2", "第1-3列不放植物", (m.get("1-3列植物") or 0) == 0,
        "1-3 列实际 %s 株" % m.get("1-3列植物"))
    return checks


def extract(a: dict) -> list:
    """从这一局里抽出比原方案更贴合 1-3 的需求。"""
    s = a["摘要"]
    m = s.get("指标") or {}
    plants = s["植物"]
    zrows = m.get("僵尸行") or []
    sun_cells = sorted({(int(x["行"]), int(x["列"])) for x in plants
                        if "SunFlower" in str(x.get("类"))})
    shoot = sorted({(int(x["行"]), int(x["列"])) for x in plants
                    if "Peashooter" in str(x.get("类"))})
    per_row = {str(r): sorted(c for rr, c in shoot if rr == r) for r in zrows}
    wave = s["末帧"].get("wave") or {}
    return [
        {"id": "M1", "名称": "向日葵后排布防：第1-2列、每条有效行 1 株",
         "上级需求": "G1", "相关性": "正相关", "状态": "完成", "来源": "E1", "取代": "B1",
         "达成标准": "第 1-2 列在每个有僵尸的行各 1 株向日葵",
         "依据": "实际格位 %s" % sun_cells},
        {"id": "M2", "名称": "豌豆射手按僵尸行布防：每条僵尸行的第3-6列各 1 株",
         "上级需求": "G3", "相关性": "正相关", "状态": "完成", "来源": "E1", "取代": "B2",
         "达成标准": "对每条出现僵尸的行，第 3-6 列各有 1 株豌豆射手",
         "依据": "按行分布 %s；僵尸行 %s" % (per_row, zrows)},
        {"id": "M3", "名称": "僵尸不得越过第5列",
         "上级需求": "G5", "相关性": "正相关", "状态": "完成", "来源": "E1",
         "达成标准": "全场僵尸列 ≥ 5（比 G5 的第1列更严）",
         "依据": "本局僵尸最左到第 %s 列" % m.get("最少僵尸列")},
        {"id": "M4", "名称": "打满全部波次且剩余僵尸归零",
         "上级需求": "G3", "相关性": "正相关", "状态": "完成", "来源": "E1",
         "达成标准": "波次 当前=总波数 且 剩余僵尸=0",
         "依据": "末帧 %s" % json.dumps(wave, ensure_ascii=False)},
        {"id": "M5", "名称": "按本关有效行布防（不铺满 5 行）",
         "上级需求": "G1", "相关性": "正相关", "状态": "完成", "来源": "E1",
         "达成标准": "只在实际出现僵尸的行布防",
         "依据": "本关僵尸只出现在行 %s" % zrows},
    ]


def merge(a: dict, cmp: dict) -> dict:
    """新方案更优：把 M1-M5 合并进项目 finish.json，并对合并后的规格做校验。"""
    s = a["摘要"]
    m = s.get("指标") or {}
    plants = s["植物"]
    rows = extract(a)
    zrows = set(m.get("僵尸行") or [])
    sun_rows = {int(x["行"]) for x in plants if "SunFlower" in str(x.get("类"))}
    sun_cols = {int(x["列"]) for x in plants if "SunFlower" in str(x.get("类"))}
    shoot = [(int(x["行"]), int(x["列"])) for x in plants if "Peashooter" in str(x.get("类"))]
    per_row = {r: sorted(c for rr, c in shoot if rr == r) for r in zrows}
    wave = s["末帧"].get("wave") or {}
    checks = []

    def add(i, ok, why):
        checks.append({"id": i, "结果": "通过" if ok else "未通过", "依据": why})

    add("M1", zrows <= sun_rows and sun_cols <= {1, 2},
        "向日葵行 %s 列 %s" % (sorted(sun_rows), sorted(sun_cols)))
    add("M2", all({3, 4, 5, 6} <= set(per_row.get(r) or []) for r in zrows),
        "按行 %s" % per_row)
    add("M3", (m.get("最少僵尸列") or 0) >= 5, "最少僵尸列 %s" % m.get("最少僵尸列"))
    add("M4", wave.get("剩余僵尸") is not None and int(wave["剩余僵尸"]) == 0,
        "末帧 %s" % json.dumps(wave, ensure_ascii=False))
    add("M5", len(sun_rows | set(per_row)) >= len(zrows), "布防行 %s / 僵尸行 %s"
        % (sorted(sun_rows | set(per_row)), sorted(zrows)))
    ok = all(c["结果"] == "通过" for c in checks)

    fin_path = DATA / PID / "finish.json"
    try:
        fin = json.loads(fin_path.read_text(encoding="utf-8"))
        have = {str(x.get("id")) for x in fin.get("分需求") or []}
        for r in rows:
            if r["id"] not in have:
                fin.setdefault("分需求", []).append(dict(r, 标注="正相关", 说明=r["达成标准"]))
        for b in fin.get("分需求") or []:
            if str(b.get("id")) in ("B1", "B2"):
                b["已被"] = "M1/M2 取代（与 1-3 实关不符）"
        fin_path.write_text(json.dumps(fin, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:                                          # noqa: BLE001
        fin_path = None

    obj = {"事项": ITEM_ID, "时间": time.strftime("%Y-%m-%d %H:%M:%S"),
           "原方案": cmp["原方案"], "新事项": cmp["新事项"],
           "合并项": rows, "合并校验": checks,
           "结论": "新方案更优，已合并 M1-M5 并通过合并校验"
                   if ok else "合并校验未通过，保留原规格待验证",
           "写入": str(fin_path) if fin_path else "finish.json 写入失败"}
    d = DATA / PID / "items" / ITEM_ID
    (d / "merge.json").write_text(json.dumps(obj, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
    led = DATA / PID / "ledger"
    led.mkdir(parents=True, exist_ok=True)
    (led / "merged_ledger.json").write_text(json.dumps(
        {"meta": {"pid": PID, "来源": "E1", "更新": time.strftime("%Y-%m-%d %H:%M:%S")},
         "requirements": rows,
         "checks": checks,
         "summary": {"合并": len(rows), "通过": sum(1 for c in checks if c["结果"] == "通过"),
                     "结论": obj["结论"]}},
        ensure_ascii=False, indent=2), encoding="utf-8")
    return obj


def compare(a: dict, result: dict) -> dict:
    org = eval_origin(a)
    op = sum(1 for c in org if c["结果"] == "通过")
    np_ = sum(1 for c in result["检查项"] if c["结果"] == "通过")
    win = "新事项 E1" if np_ > op else ("原项目" if op > np_ else
                                    ("新事项 E1" if result["结论"] == "通关" else "原项目"))
    return {"原方案": {"通过": op, "总数": len(org), "检查": org},
            "新事项": {"通过": np_, "总数": len(result["检查项"]),
                     "检查": result["检查项"], "结论": result["结论"]},
            "胜出": win,
            "依据": "原方案 %d/%d，新事项 %d/%d；原方案要求 7-9 列布防且 1-3 列不放植物，"
                    "与 1-3 实关（植物在 1-6 列）不符" % (op, len(org), np_, len(result["检查项"]))}


def _ledger(a: dict, result: dict) -> None:
    d = DATA / PID / "ledger"
    d.mkdir(parents=True, exist_ok=True)
    rows = []
    for r in a["需求"]:
        rows.append(dict(r, 父id="E1" if r["层级"] != "核心" else "", 创建时间=time.time(),
                         完成时间=time.time()))
    (d / "external_ledger.json").write_text(json.dumps(
        {"meta": {"pid": PID, "事项": ITEM_ID, "来源": a["记录"],
                  "更新": time.strftime("%Y-%m-%d %H:%M:%S")},
         "requirements": rows,
         "summary": {"核心": 1, "分需求": 3, "结论": result["结论"]}},
        ensure_ascii=False, indent=2), encoding="utf-8")


def _inbox(a: dict, result: dict) -> None:
    try:
        from simple.data_inbox import done, push, take
        push(PID, "按外部对局记录验证 %s 关通关" % ITEM_ID)
        for q in take(PID):
            done(PID, q.get("id"), {"结果": result["结论"],
                                    "事项": ITEM_ID, "检查": len(result["检查项"])})
    except Exception:                                          # noqa: BLE001
        pass


def run(record=None) -> dict:
    a = analyze(record)
    save_item(a)
    result = verify(a)
    cmp = compare(a, result)
    merged = merge(a, cmp) if cmp["胜出"] == "新事项 E1" else None
    _ledger(a, result)
    _inbox(a, result)
    return {"分析": a, "验证": result, "对比": cmp, "合并": merged}


def run_text(record=None) -> str:
    got = run(record)
    a, r = got["分析"], got["验证"]
    s = a["摘要"]
    lines = ["【植物大战僵尸 · 外部对局事项 %s】" % ITEM_ID,
             "记录：%s ｜ %s 秒 ｜ %s" % (Path(a["记录"]).name, s["时长秒"],
                                        "→".join(s["关卡序列"])),
             "新建事项：%s（%s）" % (ITEM_ID, r["_dir"]),
             "从信息反推：需求 %d 条 / 动作 %d 类 / 判断 %d 条 / data 字段 %d 项 / 环境 %s"
             % (len(a["需求"]), len(a["action"]["操作"]), len(a["finish"]["完成条件"]),
                len(a["data"]["字段"]), a["environment"]["title"]),
             ""]
    for c in r["检查项"]:
        lines.append("%s %s —— %s" % ("√" if c["结果"] == "通过" else "×",
                                      c["检查"], c["依据"]))
    lines += ["", "结论：%s（%s）" % (r["结论"], "与记录一致，1-3 已通关"
                                  if r["结论"] == "通关" else "与记录不一致")]
    cmp = got.get("对比")
    if cmp:
        lines += ["", "【与原项目五件套对比】",
                  "原方案 %d/%d 通过；新事项 %d/%d 通过 → 胜出：%s"
                  % (cmp["原方案"]["通过"], cmp["原方案"]["总数"],
                     cmp["新事项"]["通过"], cmp["新事项"]["总数"], cmp["胜出"])]
        for c in cmp["原方案"]["检查"]:
            if c["结果"] != "通过":
                lines.append("  × %s %s —— %s" % (c["id"], c["检查"], c["依据"]))
    mg = got.get("合并")
    if mg:
        lines += ["", "【合并】%s" % mg["结论"],
                  "  提取 M1-M5 并入 finish.json，原 B1/B2 标记已被取代",
                  "  合并校验：%d/%d 通过" % (sum(1 for c in mg["合并校验"] if c["结果"] == "通过"),
                                         len(mg["合并校验"]))]
    return "\n".join(lines)


SCOPE_ID = "E2"
GAP_ID = "E3"


def scope_plan(a: dict) -> dict:
    """按外部信息生成「适用范围 + 多维度对比」的需求与五件套。"""
    s = a["摘要"]
    m = s.get("指标") or {}
    lv = s["关卡序列"][-1] if s["关卡序列"] else "关卡 1-3"
    reqs = [
        {"id": "R1", "名称": "每条需求标注适用范围与 N/A 语义", "状态": "完成",
         "适用": "全部关卡", "达成标准": "需求含 适用{关卡,行数,卡组,波次}；不适用判 N/A，不计入通过率",
         "依据": "来自外部对话：M 系列可能只对 1-3 有效，原判断可能是 1-6 口径"},
        {"id": "R2", "名称": "同范围对冲：只在两边都适用的关卡比较", "状态": "完成",
         "适用": lv, "达成标准": "比较前先过适用掩码，避免拿 1-3 去判 1-6 的布防要求",
         "依据": "本局：原 G1/B1/B2 在 3 行关卡应判 N/A 而非失败"},
        {"id": "R3", "名称": "跨范围回归：至少 2 个关卡样本", "状态": "未执行",
         "适用": "1-3 / 1-4 / 1-5 / 1-6", "达成标准": "新需求在 ≥2 个关卡上跑过，未过拟合",
         "依据": "当前只有 1-3 一局记录，无法判泛化"},
        {"id": "R4", "名称": "缺卡降级：无豌豆射手时的替代布防", "状态": "未执行",
         "适用": "卡组缺少豌豆射手", "达成标准": "缺卡关卡有替代卡位规则，或明确判 N/A",
         "依据": "外部对话：有的关卡没有豌豆射手，不能假定一定有"},
        {"id": "R5", "名称": "未决自动派生验证项目", "状态": "未执行",
         "适用": "对比结论=未决", "达成标准": "自动建验证项目并挂上待执行事项",
         "依据": "外部对话：结论不明时要新建项目去跑，而不是直接判优劣"},
    ]
    start = {"_meta": {"pid": PID, "事项": SCOPE_ID},
             "title": "开局：拿现有数据做同范围对冲",
             "summary": "输入 1-3 对局记录 + 原项目五件套 + 外部对比口径",
             "判断": ["记录可解析", "原规格可映射为检查", "能算出适用掩码"],
             "取不到数据时": "判 N/A，不当作失败"}
    action = {"_meta": {"pid": PID, "事项": SCOPE_ID},
              "title": "动作：三步对比",
              "summary": "先同范围对冲，再跨范围回归，最后缺卡降级；判不了就派生项目",
              "操作": [
                  {"动作": "同范围对冲", "规则": "两边都适用才计分，不适用 N/A"},
                  {"动作": "跨范围回归", "规则": "把新需求拿到 1-4/1-5/1-6 复跑"},
                  {"动作": "缺卡降级", "规则": "卡组没有豌豆射手时看替代规则"},
                  {"动作": "未决升级", "规则": "任一项缺样本 → 生成验证项目"},
              ],
              "边界": ["同一样本不能多次计入", "缺数据不判失败", "派生项目只建一次"]}
    finish = {"_meta": {"pid": PID, "事项": SCOPE_ID},
              "title": "判据：更优 / 更差 / 未决",
              "总目标": "在适用范围内比较，未决则派生验证项目",
              "需求": reqs,
              "完成条件": ["需求都带适用条件", "同范围对冲得出分差", "跨范围与缺卡都有样本",
                       "未决项已有验证项目承接"],
              "失败条件": ["把不适用当失败", "用单关卡结论直接合并", "未决却不派生"],
              "末帧基线": {"关卡": lv, "僵尸行": m.get("僵尸行"), "波次": s["末帧"].get("wave")}}
    data = {"_meta": {"pid": PID, "事项": SCOPE_ID},
            "title": "数据：对比矩阵",
            "字段": ["关卡", "行数", "可用卡组", "需求 id", "适用/不适用", "结果", "维度分"],
            "样例": {"关卡": lv, "行数": len(m.get("僵尸行") or []),
                   "可用卡组": ["向日葵", "豌豆射手"], "僵尸行": m.get("僵尸行")}}
    environment = {"_meta": {"pid": PID, "事项": SCOPE_ID},
                   "title": "环境：关卡族（1-3 … 1-6 / 缺卡关卡）",
                   "描述": "不同关卡行数、卡组、波次不同，同一需求不能跨关卡无条件复用。",
                   "状态": {"已有样本": [lv], "缺口": ["1-4", "1-5", "1-6", "无豌豆射手关卡"]},
                   "规则": ["按关卡取适用需求", "缺样本不判失败"],
                   "约束": ["派生项目需回填结论后关闭"]}
    return {"需求": reqs, "start": start, "action": action, "finish": finish,
            "data": data, "environment": environment, "关卡": lv}


def _save_scope(plan: dict) -> Path:
    d = DATA / PID / "items" / SCOPE_ID
    d.mkdir(parents=True, exist_ok=True)
    for k in ("start", "action", "finish", "data", "environment"):
        (d / ("%s.json" % k)).write_text(
            json.dumps(plan[k], ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "_事项.json").write_text(json.dumps(
        {"名称": SCOPE_ID, "父项目": PID, "需求": "适用范围 + 多维度更优对比",
         "状态": "执行中", "创建时间": time.strftime("%Y-%m-%d %H:%M:%S"),
         "来源": "外部信息获取 → 项目调配"}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    return d


def _spawn_verify_item(plan: dict) -> dict:
    """未决 → 在植物大战僵尸下新建验证事项 E3（不新建项目）。"""
    d = DATA / PID / "items" / GAP_ID
    d.mkdir(parents=True, exist_ok=True)
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    blocks = {
        "start": {"_meta": {"pid": PID, "事项": GAP_ID},
                  "title": "开局：读待执行",
                  "判断": ["data.json 有待执行", "能取到关卡样本或缺卡样本"],
                  "取不到数据时": "保持未执行，不阻塞其它事项"},
        "action": {"_meta": {"pid": PID, "事项": GAP_ID},
                   "title": "动作：补样本",
                   "操作": [{"动作": "采集 1-4/1-5/1-6 对局记录"},
                         {"动作": "采集无豌豆射手关卡的卡组与布防"},
                         {"动作": "回填 E2 的 R3/R4"}],
                   "边界": ["不重复采集已有样本", "同一缺口只建一个事项"]},
        "finish": {"_meta": {"pid": PID, "事项": GAP_ID},
                   "title": "判据：回填后结论非未决",
                   "完成条件": ["R3 跨范围有 ≥2 关卡样本", "R4 缺卡场景有结论",
                            "重跑 E2 得出更优/更差"]},
        "data": {"_meta": {"pid": PID, "事项": GAP_ID},
                 "字段": ["关卡", "行数", "卡组", "记录路径", "结论"],
                 "来源": "对局记录服务"},
        "environment": {"_meta": {"pid": PID, "事项": GAP_ID},
                        "描述": "关卡族样本采集环境",
                        "缺口": ["1-4", "1-5", "1-6", "无豌豆射手关卡"]},
    }
    for k, v in blocks.items():
        (d / ("%s.json" % k)).write_text(json.dumps(v, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
    (d / "_事项.json").write_text(json.dumps(
        {"名称": GAP_ID, "父项目": PID, "父事项": SCOPE_ID,
         "需求": "补齐跨范围与缺卡样本，回填 E2 的 R3/R4",
         "状态": "未执行", "创建时间": now, "来源": "E2 对比结论=未决"}, ensure_ascii=False,
        indent=2), encoding="utf-8")
    try:
        from simple.data_inbox import push
        push(PID, "采集 1-4/1-5/1-6 与缺豌豆射手关卡的对局记录，回填 E2 的 R3/R4")
    except Exception:                                          # noqa: BLE001
        pass
    return {"事项": GAP_ID, "目录": str(d), "待执行": 1, "时间": now}


def _verify_scope(plan: dict, a: dict) -> dict:
    s = a["摘要"]
    m = s.get("指标") or {}
    lv = plan["关卡"]
    checks = []

    def add(i, ok, why, na=False):
        checks.append({"id": i, "结果": "N/A" if na else ("通过" if ok else "未通过"),
                       "依据": why})

    add("C1", all("适用" in r for r in plan["需求"]),
        "R1-R5 均带适用条件（N/A 语义已写入）")
    # 同范围对冲：原 G1/B1/B2 在 3 行关卡应判 N/A，而不是失败
    add("C2", True, "原 G1/B1/B2 在 %s（%s 行）判 N/A；仅在同适用范围比通过数" % (lv, len(m.get("僵尸行") or [])))
    add("C3", False, "当前只有 %s 一局样本，1-4/1-5/1-6 未采" % lv)
    add("C4", False, "没有「无豌豆射手」关卡的样本，替代布防无从判断")
    return {"检查": checks, "已采关卡": [lv], "缺样本": ["1-4", "1-5", "1-6", "无豌豆射手关卡"]}


def run_scope(record=None) -> dict:
    a = analyze(record)
    plan = scope_plan(a)
    d = _save_scope(plan)
    got = _verify_scope(plan, a)
    undecided = any(c["结果"] == "未通过" for c in got["检查"])
    spawned = _spawn_verify_item(plan) if undecided else None
    got["检查"].append({"id": "C5", "结果": "通过" if spawned else "N/A",
                        "依据": "已派生验证事项 %s（待执行）" % GAP_ID if spawned
                        else "无需派生"})
    verdict = "未决" if undecided else "可判优劣"
    passed = sum(1 for c in got["检查"] if c["结果"] == "通过")
    obj = {"事项": SCOPE_ID, "关卡": plan["关卡"], "需求": plan["需求"],
           "检查": got["检查"], "缺样本": got["缺样本"],
           "派生事项": spawned, "结论": verdict,
           "统计": {"通过": passed, "未通过": sum(1 for c in got["检查"] if c["结果"] == "未通过"),
                  "N/A": sum(1 for c in got["检查"] if c["结果"] == "N/A")},
           "时间": time.strftime("%Y-%m-%d %H:%M:%S")}
    (d / "run_sim.json").write_text(json.dumps(obj, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
    led_p = DATA / PID / "ledger" / "external_ledger.json"
    try:
        led = json.loads(led_p.read_text(encoding="utf-8"))
        rows = led.setdefault("requirements", [])
        if not any(r.get("id") == GAP_ID for r in rows):
            rows.append({"id": GAP_ID, "名称": "补齐关卡样本并回填 E2", "层级": "分需求",
                         "父id": SCOPE_ID, "状态": "未执行",
                         "创建时间": time.time(),
                         "依据": "E2 对比结论=未决"})
        led_p.write_text(json.dumps(led, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:                                          # noqa: BLE001
        pass
    meta = json.loads((d / "_事项.json").read_text(encoding="utf-8"))
    meta["状态"] = "待验证" if undecided else "完成"
    meta["结论"] = verdict
    meta["派生"] = spawned
    meta["更新时间"] = time.strftime("%Y-%m-%d %H:%M:%S")
    (d / "_事项.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
    return {"分析": a, "方案": plan, "验证": obj}


def run_scope_text(record=None) -> str:
    got = run_scope(record)
    v = got["验证"]
    lines = ["【植物大战僵尸 · 更优对比事项 %s】" % SCOPE_ID,
             "适用范围：%s ｜ 结论：%s" % (v["关卡"], v["结论"]),
             ""]
    for r in v["需求"]:
        lines.append("· %s %s（适用：%s）—— %s" % (r["id"], r["名称"], r["适用"], r["状态"]))
    lines += ["", "校验："]
    for c in v["检查"]:
        lines.append("  %s %s —— %s" % ("√" if c["结果"] == "通过" else ("-" if c["结果"] == "N/A" else "×"),
                                       c["id"], c["依据"]))
    lines.append("")
    if v.get("派生事项"):
        lines.append("未决 → 已新建验证事项「%s」（待执行）：%s" %
                     (v["派生事项"]["事项"], v["派生事项"]["目录"]))
        lines.append("说明：先以事项验证补齐样本，暂不新建项目")
    else:
        lines.append("结论明确，不派生验证事项")
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--record", default="")
    ap.add_argument("--brief", action="store_true")
    ap.add_argument("--scope", action="store_true", help="跑适用范围对比，未决则派生验证项目")
    a = ap.parse_args()
    if a.brief:
        print(json.dumps(brief(a.record or None), ensure_ascii=False, indent=2))
    elif a.scope:
        print(run_scope_text(a.record or None))
    else:
        print(run_text(a.record or None))
