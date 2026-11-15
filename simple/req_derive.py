# -*- coding: utf-8 -*-
"""从一条需求推导另外两个核心要做什么（可解释的规则推理）。

用法::

    python simple/req_derive.py --need "下单者要能进入 App"
    python simple/req_derive.py --need "接单方要入驻，提交投放维修范围和地域"
    python simple/req_derive.py --need "下单者要能找到这个区域的师傅"
"""
from __future__ import annotations

import argparse
import sys

ROLES = ("下单者", "维修者", "平台")

#: 关键词 → 另外两个角色要落地的具体需求；原因写清楚，便于追溯
RULES = [
    {"当": ["进入", "打开", "使用"], "理由": "『进入』的前置是身份入口，否则无法识别是谁在下单/接单",
     "推导": {
         "平台": ["登录/注册：手机号一键登录、微信授权",
                  "游客可先浏览，下单前强制登录",
                  "隐私政策与定位授权说明"],
         "维修者": ["需先完成入驻，才会出现在可进入的页面里"]}},
    {"当": ["入驻", "提交", "接单方"], "理由": "接单方入驻必须落成平台可存储、可校验的字段，才能被检索到",
     "推导": {
         "平台": ["入驻表单：姓名、资质、服务类目",
                  "投放维修范围与地域：地图选点 + 服务半径",
                  "审核流程（≤ 1 天）与状态回执"],
         "下单者": ["可按地域与类目看到已入驻师傅"]}},
    {"当": ["找到", "搜索", "附近", "区域", "地域", "范围"],
     "理由": "『找到区域师傅』= 平台按地域检索 + 师傅可服务范围匹配",
     "推导": {
         "平台": ["LBS 定位，按地域/距离筛选师傅",
                  "展示师傅的投放维修范围与可服务半径",
                  "无结果时自动扩大半径或推荐邻近区域"],
         "维修者": ["按入驻提交的投放范围与地域展示，不超范围派单"]}},
    {"当": ["下单", "订单"], "理由": "下单动作需要订单承载，接单方必须有对应的响应动作",
     "推导": {
         "平台": ["订单创建、支付、状态机（待接单/上门/完成）"],
         "维修者": ["接单 / 拒单 / 改派响应"]}},
    {"当": ["联系", "电话", "沟通"], "理由": "双方要联系，平台必须提供联系方式通道并保护隐私",
     "推导": {
         "平台": ["虚拟号 / IM，超时改派", "联系方式收费策略（对下单者免费）"],
         "维修者": ["5 分钟内响应，资料真实"]}},
    {"当": ["完成", "验收", "支付"], "理由": "验收与收款要有平台托管和凭证，才能闭环",
     "推导": {
         "平台": ["完工确认、支付托管、纠纷处理", "评价与订单归档"],
         "维修者": ["上传完工凭证，按报价执行"],
         "下单者": ["验收确认后支付"]}},
    {"当": ["评价", "复购", "口碑"], "理由": "口碑要沉淀成平台评价体系并反哺曝光",
     "推导": {
         "平台": ["评价体系、复购券、评价加权"],
         "维修者": ["引导好评与 48 小时售后"]}},
]


def role_of(text: str) -> str:
    for r in ROLES:
        if r in text:
            return r
    if "接单方" in text:
        return "维修者"
    return ""


def hits(need: str, keys) -> bool:
    """先去掉角色名，避免『下单者』误命中『下单』。"""
    t = need
    for r in ROLES + ("接单方",):
        t = t.replace(r, "")
    return any(k in t for k in keys)


def derive(need: str) -> dict:
    src = role_of(need)
    rows, seen = [], set()
    for rule in RULES:
        if not hits(need, rule["当"]):
            continue
        for role, items in rule["推导"].items():
            if role == src:
                continue
            for it in items:
                key = (role, it)
                if key in seen:
                    continue
                seen.add(key)
                rows.append({"目标": role, "需求": it, "理由": rule["理由"]})
    return {"需求": need, "来源角色": src, "推导": rows}


def report(need: str) -> str:
    r = derive(need)
    L = ["【需求推导】%s" % need]
    if r["来源角色"]:
        L.append("来源角色：%s" % r["来源角色"])
    if not r["推导"]:
        L.append("没有匹配到可推导的规则（可补充关键词或直接评估改动）。")
        return "\n".join(L)
    reason = ""
    for x in r["推导"]:
        if x["理由"] != reason:
            reason = x["理由"]
            L.append(" 规则依据：%s" % reason)
        L.append("   %s ← %s" % (x["目标"], x["需求"]))
    tg = []
    for x in r["推导"]:
        if x["目标"] not in tg:
            tg.append(x["目标"])
    L.append("推导链：%s" % " → ".join([r["来源角色"] or "原需求"] + tg))
    return "\n".join(L)


def main(argv) -> int:
    ap = argparse.ArgumentParser(description="需求推导")
    ap.add_argument("--need", required=True)
    a = ap.parse_args(argv)
    print(report(a.need))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
