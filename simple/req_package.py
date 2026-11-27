# -*- coding: utf-8 -*-
"""需求包：每条需求都有自己的 data / start / action / finish。

目录：data/<项目>/requirements/<需求id>/
"""
from __future__ import annotations

import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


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


def create(pid: str, row: dict, info: dict = None) -> Path:
    """为一条需求建独立包；已存在则只补缺失文件。"""
    info = info or {}
    rid = str(row.get("id") or "").strip() or "R%s" % int(time.time())
    name = str(row.get("名称") or row.get("标题") or rid)
    base = DATA / pid / "requirements" / rid
    base.mkdir(parents=True, exist_ok=True)
    if not (base / "data.json").exists():
        _write(base / "data.json", {
            "项目": pid, "需求id": rid, "需求": name,
            "来源": info.get("来源") or "项目",
            "目标项目": info.get("目标项目") or pid,
            "输入数据": info.get("输入数据") or {},
            "基线": info.get("基线") or {},
            "时间": _now()})
    if not (base / "start.json").exists():
        _write(base / "start.json", {
            "title": "%s：开始判断" % name,
            "前置条件": ["目标项目存在", "需求有输入数据",
                         "有专属执行入口（没有则先补入口）"],
            "状态": row.get("状态") or "待执行"})
    if not (base / "action.json").exists():
        _write(base / "action.json", {
            "title": "%s：执行" % name,
            "入口": info.get("入口") or "",
            "操作": ["读取 data.json 的输入", "调用专属入口执行",
                     "把结果与证据写入 finish.json"],
            "验收": row.get("判据") or row.get("达成标准") or "产出真实证据"})
    if not (base / "finish.json").exists():
        _write(base / "finish.json", {
            "title": "%s：结束判据" % name,
            "核心需求": {"id": rid, "名称": name,
                         "判据": row.get("判据") or row.get("达成标准")
                         or "入口退出码 0 且产出真实证据",
                         "状态": row.get("状态") or "待执行",
                         "证据": row.get("证据") or ""}})
    # 公共约定：需求一建包就带上正向/负向/边界测试数据
    try:
        try:
            import req_cases as _rc
        except ImportError:
            from simple import req_cases as _rc
        _rc.ensure(pid, rid, _rc.find_game(pid))
    except Exception:                                          # noqa: BLE001
        pass
    return base


def migrate(pid: str, limit: int = 300) -> int:
    """把项目 finish.json 里的分需求逐条迁成需求包。"""
    f = DATA / pid / "finish.json"
    d = _load(f)
    if not d:
        return 0
    n = 0
    subs = d.get("分需求") or {}
    arrays = subs.values() if isinstance(subs, dict) else [subs]
    for arr in arrays:
        for r in arr or []:
            if not isinstance(r, dict) or not r.get("id"):
                continue
            base = DATA / pid / "requirements" / str(r.get("id"))
            if (base / "data.json").exists():
                continue
            create(pid, r, {"来源": "项目finish", "目标项目": pid})
            n += 1
            if n >= limit:
                return n
    return n


def migrate_all(limit: int = 300) -> dict:
    out = {}
    for d in sorted(DATA.iterdir()):
        if not d.is_dir() or d.name == "项目调配" or d.name.startswith("_"):
            continue
        if not (d / "finish.json").exists():
            continue
        n = migrate(d.name, limit)
        if n:
            out[d.name] = n
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps({"迁移": migrate_all(int(sys.argv[1]) if len(sys.argv) > 1 else 300)},
                     ensure_ascii=False, indent=2))
