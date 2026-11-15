# -*- coding: utf-8 -*-
"""simple/req_checks.py —— 需求探索的「程序验证」脚本集中地。

文字验证跑稳、确认可程序化、脚本兼容后，才把某条需求升级成程序验证：

1. 在本文件注册 ``CHECKS["K08"] = Check(文件=__file__, 方法="check_K08", ...)``
2. 记录里把 ``验证方式`` 改成 ``程序验证``，``验证方法`` 写成
   ``文件 simple/req_checks.py ｜ 方法 check_K08() ｜ 执行 python -m simple.req_checks --only K08 ｜ 数据 ...``
3. 运行 ``python -m simple.req_checks --list`` 查看已注册的检查

当前阶段默认全部走文字验证，本文件只预留结构，尚未注册任何检查。
"""
from __future__ import annotations

import argparse

#: 已注册的程序验证：{需求id: {"文件","方法","执行","数据","函数"}}
CHECKS: dict = {}


def check(rid: str, 方法: str, 数据: str = ""):
    """注册一个程序验证：函数返回 (bool, 依据)。"""
    def deco(fn):
        CHECKS[rid] = {"文件": __file__, "方法": 方法,
                       "执行": "python -m simple.req_checks --only %s" % rid,
                       "数据": 数据, "函数": fn}
        return fn
    return deco


def run(rid: str) -> dict:
    c = CHECKS.get(rid)
    if not c:
        return {"ok": False, "error": "未注册程序验证：%s" % rid}
    ok, why = c["函数"]()
    return {"ok": bool(ok), "依据": why, "文件": c["文件"],
            "方法": c["方法"], "执行": c["执行"], "数据": c["数据"]}


def main() -> int:
    ap = argparse.ArgumentParser(description="需求探索程序验证")
    ap.add_argument("--list", action="store_true", help="列出已注册检查")
    ap.add_argument("--only", default="", help="只跑某条，如 K08")
    a = ap.parse_args()
    if a.list or not a.only:
        for rid, c in CHECKS.items():
            print("%s ｜ %s ｜ %s" % (rid, c["方法"], c["数据"]))
        if not CHECKS:
            print("暂无程序验证（当前全部为文字验证）")
        return 0
    got = run(a.only)
    print(got)
    return 0 if got.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
