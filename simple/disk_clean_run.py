# -*- coding: utf-8 -*-
"""C 盘查看/清理入口。

默认只扫描，不删除任何文件：
  python simple/disk_clean_run.py --scan --path C:\\
  python simple/disk_clean_run.py --scan --path Z:\\不存在
  python simple/disk_clean_run.py --apply --root <限定目录>   # 只清理该目录下的旧临时文件
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "C盘清理项目"
RESULT = DATA / "tmp" / "运行结果.json"


def _dir_size(p: Path, limit: int = 5000) -> int:
    total = 0
    n = 0
    try:
        for f in p.rglob("*"):
            if n >= limit:
                break
            if f.is_file():
                try:
                    total += f.stat().st_size
                    n += 1
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _scan(path: Path) -> dict:
    if not path.exists():
        return {"成功": False, "错误": "路径不存在：%s" % path}
    try:
        usage = shutil.disk_usage(str(path))
    except OSError as e:
        return {"成功": False, "错误": "无法读取磁盘信息：%s" % e}
    items = 0
    try:
        for x in path.iterdir():
            items += 1
    except OSError:
        pass
    temp = Path(os.environ.get("TEMP") or "")
    cand = 0
    if temp and temp.exists():
        cut = time.time() - 7 * 86400
        try:
            for f in temp.iterdir():
                try:
                    if f.is_file() and f.stat().st_mtime < cut:
                        cand += f.stat().st_size
                except OSError:
                    pass
        except OSError:
            pass
    return {"成功": True, "总字节": usage.total, "可用字节": usage.free,
            "已用字节": usage.used, "扫描项": items, "候选清理字节": cand,
            "临时目录": str(temp)}


def _apply(root: Path) -> tuple:
    if not root.exists() or not root.is_dir():
        return 0, 0, "清理目录不存在：%s" % root
    freed = n = 0
    cut = time.time() - 7 * 86400
    try:
        for f in root.rglob("*"):
            if not f.is_file():
                continue
            if f.suffix.lower() not in (".tmp", ".log", ".bak"):
                continue
            try:
                if f.stat().st_mtime >= cut:
                    continue
                sz = f.stat().st_size
                f.unlink()
                freed += sz
                n += 1
            except OSError:
                pass
    except OSError as e:
        return freed, n, str(e)
    return freed, n, ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scan", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--path", default="C:\\")
    ap.add_argument("--root", default="")
    ap.add_argument("--result", default=str(RESULT))
    args = ap.parse_args()
    path = Path(args.path)
    obs = {"路径": str(path), "模式": "apply" if args.apply else "scan"}
    err = ""
    if args.apply:
        freed, n, err = _apply(Path(args.root) if args.root else path)
        obs.update({"已清理字节": freed, "已清理文件": n, "错误": err})
        ok = not err
    else:
        got = _scan(path)
        obs.update(got)
        ok = bool(got.get("成功"))
        err = str(got.get("错误") or "")
    out = {"判定": {"C1": ok}, "观测": obs,
           "退出码": 0 if ok else 2, "错误": err,
           "时间": time.strftime("%Y-%m-%d %H:%M:%S")}
    Result = Path(args.result)
    Result.parent.mkdir(parents=True, exist_ok=True)
    Result.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False))
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
