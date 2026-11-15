# -*- coding: utf-8 -*-
"""req_probe —— 需求测试探索的公共方法。

把「每条需求 → 正/负样本 → 模拟执行/实际执行 → 验证方式/方法/参数/规则/结果/依据」
这套 JSON 规范抽成公共模块，供任何项目的需求探索复用：

* 验证方式：``文字验证``（默认，先文字判断）/ ``程序验证``（文件+方法+执行+数据）/ ``api验证``（gpt_api）/ ``agent验证``（Trae、DSH 等）
* 文字验证成功率高、确认可程序化、脚本兼容后再升级为程序验证
* 结果：``完成`` / ``失败`` / ``待验证`` / ``不可验证`` / ``不适用``
* 待验证：参数 / 规则 / 依据一律留空，执行列表直接 ``[]``
* 总判定：两条通道都完成 = 通过；真实条件不足 = 待验证；任一判错 = 未通过

标准结构::

    {
      "id": "K05",
      "名称": "吃到食物得分 +1",
      "描述": "吃到食物得分 +1，没吃到不加分",
      "判据": "正例加分、负例不加分",
      "模拟验证": {"适用": true, "完成": true, "状态": "完成", "依据": "..."},
      "真实验证": {"适用": true, "完成": false, "状态": "待验证", "依据": "..."},
      "正样本": {
        "模拟执行": [{"验证方式": "程序验证", "验证方法": "python -m ... --only K05",
                      "参数": "...", "规则": "...", "结果": "完成", "依据": "..."}],
        "实际执行": []
      },
      "负样本": {
        "模拟执行": [{"验证方式": "程序验证", "验证方法": "...",
                      "参数": "...", "规则": "...", "结果": "失败", "依据": "..."}],
        "实际执行": []
      },
      "总判定": "待验证",
      "证据": [{"at": "...", "总判定": "待验证", "模拟": {...}, "真实": {...}}]
    }

用法::

    from simple import req_probe as rp
    e = rp.item("程序验证", "python -m ...", 参数="...", 规则="...", 结果="完成", 依据="...")
    req = rp.requirement("K05", "吃到食物得分 +1", "描述", "判据")
    req["正样本"]["模拟执行"].append(e)
    req["总判定"], req["纠正原因"] = rp.judge("完成", "待验证")
    req["通道快照"] = {"模拟": {...}, "真实": {...}}
    rp.save("data/<pid>/data_record.json", [req], {"pid": "<pid>"})

    python -m simple.req_probe --schema      # 打印格式规范
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

#: 需求来源：核心需求 / 核心下的分需求 / 从零探索 / 其它内容项目（调优、赚钱、现实验证、扩展）
SOURCES = ("核心", "分需求", "探索", "其它")
#: 验证方式（默认先用文字验证；稳定且确认可程序化后再升级为程序验证）
WAYS = ("文字验证", "程序验证", "api验证", "agent验证")
#: 单条执行的结果
RESULTS = ("完成", "失败", "待验证", "不可验证", "不适用")
#: 未完成、需要留空的执行结果
PENDING = ("待验证", "不可验证", "不适用")
#: 总判定
VERDICTS = ("通过", "待验证", "未通过", "不可验证")

#: 字段规范（给人和模型看的说明）
SCHEMA = {
    "id": "需求编号，如 K05 / E01",
    "名称": "一句话需求名",
    "来源": "核心 / 分需求 / 探索 / 其它（核心需求本身 or 由核心派生的分需求 or 代码探索 or 调优赚钱等）",
    "核心": "服务哪个核心需求（多核心项目填 C1/C2/C3，单核心留空）",
    "描述": "需求要做什么",
    "判据": "怎么算完成（正例/负例分别看什么）",
    "模拟验证": "通道汇总：{适用, 完成, 状态, 依据}",
    "真实验证": "通道汇总：{适用, 完成, 状态, 依据}",
    "正样本": {
        "模拟执行": "[执行项] 应发生的数据/操作，期望判完成",
        "实际执行": "[执行项] 实机上应发生，期望判完成；未验证时 []",
    },
    "负样本": {
        "模拟执行": "[执行项] 不应发生的数据/操作，期望判失败",
        "实际执行": "[执行项] 实机上不应发生，期望判失败；未验证时 []",
    },
    "总判定": "通过 / 待验证 / 未通过 / 不可验证",
    "实测接口": "真实验证时实际请求过的 METHOD /path，用于接口覆盖统计",
    "证据": "[{at, 总判定, 模拟, 真实}] 历史累积，判定变化自动记纠正",
    "执行项": {
        "状态": "完成 / 失败 / 待验证 / 不可验证 / 不适用",
        "验证方式": "文字验证 / 程序验证 / api验证 / agent验证；默认文字验证",
        "验证方法": "文字验证写判断说明；程序验证必须写 文件、方法、执行命令、数据；api/agent 填提示词",
        "判断点": "判定信号从哪来：进程 / HTTP / 页面 / 实时状态 / 日志 / 截图 / 源码静态",
        "参数": "本次数据参数（待验证时留空）",
        "规则": "依据的游戏/系统规则（待验证时留空）",
        "依据": "该条数据自己的判定依据（待验证时留空）",
    },
}


def item(way: str, method: str, 参数: str = "", 规则: str = "",
         结果: str = "完成", 依据: str = "", 判断点: str = "") -> dict:
    """构造一个执行项；未完成的结果一律清空 参数/规则/依据。

    每条数据只保留 ``状态``（即结果），不再重复 适用/完成。
    """
    if way not in WAYS:
        raise ValueError("验证方式必须是 %s" % "/".join(WAYS))
    if 结果 not in RESULTS:
        raise ValueError("结果必须是 %s" % "/".join(RESULTS))
    if 结果 in PENDING:
        参数 = 规则 = 依据 = ""
    return {"状态": 结果,
            "验证方式": way, "验证方法": method, "判断点": 判断点,
            "参数": 参数, "规则": 规则, "依据": 依据}


def sample(模拟: list | None = None, 实际: list | None = None) -> dict:
    """正/负样本骨架；没有执行数据时给空列表。"""
    return {"模拟执行": list(模拟 or []), "实际执行": list(实际 or [])}


def requirement(rid: str, 名称: str, 描述: str, 判据: str, 模式: str = "探索",
                来源: str = "", 核心: str = "") -> dict:
    """一条需求的空记录（正/负样本各两条执行列表，初始为空）。"""
    if 来源 and 来源 not in SOURCES:
        raise ValueError("来源必须是 %s" % "/".join(SOURCES))
    return {"id": rid, "模式": 模式, "名称": 名称,
            "来源": 来源 or ("探索" if 模式 in ("探索", "其它") else "分需求"),
            "核心": 核心, "描述": 描述, "判据": 判据,
            "模拟验证": {}, "真实验证": {},
            "正样本": sample(), "负样本": sample(),
            "总判定": "", "证据": []}


def judge(模拟状态: str, 真实状态: str) -> tuple:
    """总判定：两条通道都完成 = 通过；真实条件不足 = 待验证；任一判错 = 未通过。"""
    if "未完成" in (模拟状态, 真实状态):
        return "未通过", "有通道判定不符（正/负例没对上）"
    if 真实状态 == "待验证":
        return "待验证", "真实条件不足"
    if 模拟状态 == "待验证":
        return "待验证", "模拟条件不足"
    if 模拟状态 in ("不适用", "") and 真实状态 in ("不适用", ""):
        return "不可验证", "没有可用的验证通道"
    if 模拟状态 == "完成" and 真实状态 in ("完成", "不适用", ""):
        return "通过", "真实完成" if 真实状态 == "完成" else "模拟完成"
    if 真实状态 == "完成" and 模拟状态 in ("不适用", ""):
        return "通过", "真实完成"
    if "不可验证" in (模拟状态, 真实状态):
        return "不可验证", "通道不可验证"
    return "待验证", "还有通道没完成"


def load(path) -> dict:
    try:
        obj = json.loads(Path(path).read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:                                            # noqa: BLE001
        return {}


def stats(items: list, total: int | None = None) -> dict:
    """按总判定与通道完成数汇总。"""
    return {"本次验证": len(items),
            "总判定可靠": sum(1 for r in items if r.get("总判定") == "通过"),
            "待验证": sum(1 for r in items if r.get("总判定") == "待验证"),
            "未通过": sum(1 for r in items if r.get("总判定") == "未通过"),
            "不可验证": sum(1 for r in items if r.get("总判定") == "不可验证"),
            "模拟验证完成": sum(1 for r in items if (r.get("模拟验证") or {}).get("完成")),
            "真实验证完成": sum(1 for r in items if (r.get("真实验证") or {}).get("完成")),
            "累计记录": total if total is not None else len(items)}


def save(path, items: list, meta: dict | None = None) -> Path:
    """合并写入 data_record.json：追加证据，判定变化记「最近纠正」。"""
    p = Path(path)
    old = load(p)
    by = {str(x.get("id")): x for x in (old.get("需求") or []) if isinstance(x, dict)}
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    for it in items:
        prev = by.get(it["id"]) or {}
        snap = it.pop("通道快照", None)
        ev = prev.get("证据") or []
        if snap is not None:
            ev.append({"at": now, "总判定": it.get("总判定"), **snap})
        it["证据"] = ev[-30:]
        if prev.get("总判定") and prev["总判定"] != it.get("总判定"):
            it["最近纠正"] = {"从": prev["总判定"], "到": it.get("总判定"), "at": now,
                              "原因": it.pop("纠正原因", "") or ""}
        else:
            it.pop("纠正原因", None)
            if prev.get("最近纠正"):
                it["最近纠正"] = prev["最近纠正"]
        it["记录时间"] = now
        by[it["id"]] = it
    rows = sorted(by.values(), key=lambda x: str(x.get("id")))
    out = {"at": now, **(meta or {}), "统计": stats(items, len(rows)), "需求": rows}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def scan_routes(text: str, pattern: str = r"define\('(GET|POST|PUT|PATCH|DELETE)',\s*'(/api/[^']+)'") -> list:
    """项目分析探索：从源码里扫已实现接口（默认适配 define('GET','/api/...') 写法）。

    其它框架只需传自己的正则（两/三个分组：方法、路径），或自行构造同结构列表。
    """
    rows = []
    for i, line in enumerate(str(text or "").splitlines(), 1):
        m = re.search(pattern, line)
        if not m:
            continue
        rows.append({"方法": m.group(1), "路径": m.group(2), "行": i})
    return rows


def route_re(path: str):
    """把 ``/api/orders/:oid/grab`` 转成正则：``:param`` 段匹配任意一段实际值。"""
    segs = [re.escape(s) if not s.startswith(":") else r"[^/\s'\"?]+"
            for s in str(path or "").split("/")]
    return re.compile("/".join(segs) + r"(?:[?#\s'\",;\\]|$)")


def coverage(records: list, routes: list) -> dict:
    """需求点覆盖分析：哪些已实现接口被需求覆盖，哪些还没建需求。

    按占位符正则比对（``:oid`` 与真实 ``ORD-...`` 视为同一路由，``:id`` 写法也能对上），
    并要求路径后有边界，避免 ``/api/orders`` 被 ``/api/orders/:oid/grab`` 误算覆盖。
    """
    covered, uncovered = [], []
    for r in routes:
        rx = route_re(r.get("路径") or "")
        ids = [x.get("id") for x in records
               if r.get("路径") and rx.search(json.dumps(x, ensure_ascii=False))]
        row = {**r, "需求": ids}
        (covered if ids else uncovered).append(row)
    return {"总数": len(routes), "已覆盖": covered, "未覆盖": uncovered}


def summary(items: list, 标题: str = "", cores: list | None = None,
            routes: list | None = None, pages: list | None = None) -> dict:
    """需求点总结：每条需求一行（编号/需求点/实现位置/判定）+ 接口覆盖缺口。"""
    records = [x for x in items if isinstance(x, dict)]
    points = []
    for x in records:
        blob = json.dumps(x, ensure_ascii=False)
        m = re.search(r"([\w./-]+\.(?:js|json|css|html|py):\d+)", blob)
        why = (x.get("真实验证") or {}).get("依据") or (x.get("模拟验证") or {}).get("依据") or ""
        points.append({"id": x.get("id"), "需求点": x.get("名称") or "",
                       "来源": x.get("来源") or x.get("模式") or "", "核心": x.get("核心") or "",
                       "判定": x.get("总判定") or "", "实现位置": blob and (m.group(1) if m else ""),
                       "依据": why[:160]})
    cov = coverage(records, routes or [])
    lines = ["=" * 72,
             "需求点总结 ｜ %s" % (标题 or "项目"),
             "已建需求点 %d 条 ｜ 已实现接口 %d 个（已覆盖 %d / 未覆盖 %d）｜ 页面 %d 个" % (
                 len(points), cov["总数"], len(cov["已覆盖"]), len(cov["未覆盖"]),
                 len(pages or [])),
             "=" * 72]
    core_list = cores or []
    for c in core_list:
        subs = [p for p in points if p["id"] in (c.get("分需求") or [])]
        lines += ["", "【%s %s】%s" % (c.get("id"), c.get("角色"), c.get("核心需求"))]
        for p in subs:
            lines.append("  %s %s ｜ %s ｜ %s" % (p["id"], p["需求点"], p["实现位置"] or "—", p["判定"]))
    core_ids = {rid for c in core_list for rid in (c.get("分需求") or [])}
    for mode, title in (("探索", "探索需求点"), ("其它", "其它需求点")):
        group = [p for p in points if p["id"] not in core_ids and p["来源"] in (mode, "探索" if mode == "探索" else "其它")]
        if not group:
            continue
        lines += ["", "【%s】%d 条" % (title, len(group))]
        for p in group:
            lines.append("  %s %s ｜ %s ｜ %s" % (p["id"], p["需求点"], p["实现位置"] or "—", p["判定"]))
    if cov["未覆盖"]:
        lines += ["", "【已实现但未建需求的接口】%d 个" % len(cov["未覆盖"])]
        for r in cov["未覆盖"][:60]:
            lines.append("  %s %s ｜ %s" % (r.get("方法"), r.get("路径"), r.get("位置") or "第%s行" % r.get("行")))
    data = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "标题": 标题,
            "核心需求": core_list, "需求点": points,
            "已实现接口": cov, "页面": list(pages or [])}
    return {"文本": "\n".join(lines), "数据": data}


def save_summary(path, data: dict) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def schema_text() -> str:
    lines = ["【需求验证 JSON 规范】", "验证方式：%s" % " / ".join(WAYS),
             "结果：%s" % " / ".join(RESULTS), "总判定：%s" % " / ".join(VERDICTS), ""]
    for k, v in SCHEMA.items():
        if isinstance(v, dict):
            lines.append("%s：" % k)
            for k2, v2 in v.items():
                lines.append("  - %s：%s" % (k2, v2))
        else:
            lines.append("%s：%s" % (k, v))
    lines += ["", "待验证规则：参数/规则/依据留空，执行列表给 []。"]
    return "\n".join(lines)


def main():
    import argparse
    ap = argparse.ArgumentParser(description="需求测试探索的公共规范")
    ap.add_argument("--schema", action="store_true", help="打印 JSON 规范")
    args = ap.parse_args()
    print(schema_text())


if __name__ == "__main__":
    main()
