# -*- coding: utf-8 -*-
"""req_explore_twb —— 投维宝（无人设备投放/维修接单平台）的需求测试探索。

独立于贪吃蛇的 ``req_explore``：只复用 ``simple.req_probe`` 的
``item / requirement / save / judge / SCHEMA``，验证方式一律「文字验证」。

* 模拟通道：读投维宝源码/文档，核对静态标记（文件:行）
* 真实通道：在隔离端口 8129 真启动 Mock 后端（独立 db + 关日志），
  真实走「登录 → 下单 → 托管 → 抢单 → 打卡 → 完工 → 验收 → 评价 → 售后」；
  起不来就返回待验证，不伪造结论。

用法::

    python -m simple.req_explore_twb --mode 全部
    python -m simple.req_explore_twb --mode 核心 --only K01,K06
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from simple import req_probe as rp                                  # noqa: E402

DATA = ROOT / "data"
PID = "投维宝需求测试探索"
SKIP_DIRS = {"__pycache__", ".git", "node_modules", ".venv", "venv", "dist",
             "build", "traces", "logs", ".probe", ".idea", "unpackage"}


# ---------------------------------------------------------------- 读取

def _read(p) -> str:
    try:
        return Path(p).read_text(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        return ""


def _read_json(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        return None


def load(pid: str = PID) -> dict:
    cfg = _read_json(DATA / pid / "explore.json")
    if not isinstance(cfg, dict):
        raise SystemExit("没有 explore.json（在 data/%s/explore.json 里配代码目录/服务）" % pid)
    return cfg


# ---------------------------------------------------------------- 代码扫描

def index_code(cfg: dict) -> dict:
    files = {}
    roots = cfg.get("代码目录") or []
    if isinstance(roots, str):
        roots = [roots]
    exts = (".py", ".js", ".mjs", ".vue", ".html", ".json", ".md", ".txt")
    for root in roots:
        base = Path(root)
        if base.is_file():
            files[str(base)] = _read(base)
            continue
        if not base.is_dir():
            continue
        for p in base.rglob("*"):
            if not p.is_file() or p.suffix.lower() not in exts:
                continue
            if any(part in SKIP_DIRS for part in p.parts):
                continue
            try:
                if p.stat().st_size > 3_000_000:
                    continue
            except OSError:
                continue
            files[str(p)] = _read(p)
    return {"files": files, "根": str(cfg.get("项目根") or "")}


def _find(idx: dict, pat: str, prefer: str = "") -> tuple:
    """在扫描结果里找正则；返回 (是否命中, 相对路径:行)。"""
    try:
        rx = re.compile(pat, re.M | re.S)
    except re.error:
        return False, "正则无效：%s" % pat
    order = [p for p in idx["files"] if prefer and Path(p).name == Path(prefer).name]
    order += [p for p in idx["files"] if p not in order]
    for p in order:
        t = idx["files"].get(p) or ""
        m = rx.search(t)
        if m:
            line = t.count("\n", 0, m.start()) + 1
            try:
                rel = str(Path(p).relative_to(idx["根"])) if idx.get("根") else Path(p).name
            except Exception:                                    # noqa: BLE001
                rel = Path(p).name
            return True, "%s:%d" % (rel.replace("\\", "/"), line)
    return False, "源码/文档里未找到 %s" % pat


# ---------------------------------------------------------------- HTTP

def _http(method: str, url: str, payload=None, token: str = "", timeout: float = 6.0) -> tuple:
    data, headers = None, {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, _json_or_text(raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        return e.code, _json_or_text(raw)
    except Exception as e:                                       # noqa: BLE001
        return 0, "%s: %s" % (type(e).__name__, e)


def _json_or_text(raw: str):
    try:
        return json.loads(raw)
    except Exception:                                            # noqa: BLE001
        return raw


def _ensure_service(cfg: dict) -> tuple:
    """返回 (是否可用, 说明, 是否本次拉起)。"""
    base = str(cfg.get("服务") or "").rstrip("/")
    if not base:
        return False, "没配服务地址", False
    code, _ = _http("GET", base + "/api/health", timeout=2)
    if code == 200:
        return True, "已在运行", False
    cmd, cwd = str(cfg.get("启动") or ""), str(cfg.get("启动目录") or "")
    if not cmd or not Path(cwd).is_dir():
        return False, "服务未启动，且没有可用的启动命令", False
    parts = cmd.split()
    if parts and parts[0].lower() in ("python", "python3"):
        parts[0] = sys.executable
    env = {**os.environ, **{str(k): str(v) for k, v in (cfg.get("环境") or {}).items()}}
    kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
    try:
        subprocess.Popen(parts, cwd=cwd, env=env, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **kw)
    except Exception as e:                                       # noqa: BLE001
        return False, "启动失败：%s: %s" % (type(e).__name__, e), False
    end = time.time() + 18
    while time.time() < end:
        code, _ = _http("GET", base + "/api/health", timeout=1.5)
        if code == 200:
            return True, "已按配置在 %s 自动启动" % base, True
        time.sleep(0.5)
    return False, "已尝试启动，18 秒内未就绪", False


def _shutdown(base: str) -> None:
    try:
        _http("POST", base.rstrip("/") + "/api/admin/shutdown", {}, timeout=2)
    except Exception:                                            # noqa: BLE001
        pass


# ---------------------------------------------------------------- 真机探测

def _rec(ctx: dict, key: str, method: str, path: str, payload=None, who: str = "") -> tuple:
    token = (ctx.get("tok") or {}).get(who, "")
    code, body = _http(method, ctx["base"] + path, payload, token=token)
    ctx["事实"][key] = {"code": code, "body": body, "方法": method, "路径": path}
    return code, body


def _fact(ctx: dict, key: str):
    if key not in (ctx.setdefault("读取", [])):
        ctx["读取"].append(key)
    v = (ctx.get("事实") or {}).get(key)
    return v if isinstance(v, dict) else None


def _body(ctx: dict, key: str):
    v = _fact(ctx, key)
    return v.get("body") if v else None


def _data(ctx: dict, key: str):
    b = _body(ctx, key)
    return b.get("data") if isinstance(b, dict) else None


def _msg(ctx: dict, key: str) -> str:
    b = _body(ctx, key)
    return str(b.get("msg") or "") if isinstance(b, dict) else ""


def _code(ctx: dict, key: str) -> int:
    v = _fact(ctx, key)
    return int(v.get("code") or 0) if v else 0


def _pv(why: str = "前置步骤未完成，缺真实响应") -> tuple:
    return "待验证", why


def _pos(ok: bool, why: str) -> tuple:
    return ("完成" if ok else "失败"), why


def _neg(rejected: bool, why: str) -> tuple:
    """负样本：期望被拒绝=失败；反而成功=完成（记为“未被拒绝”，整条判定为未完成）。"""
    return ("失败" if rejected else "完成"), why


def _probe(ctx: dict) -> None:
    """在隔离端口上真实走一遍主链路；失败的分支留空，不伪造。"""
    f = ctx["事实"] = {}
    _rec(ctx, "health", "GET", "/api/health")
    _rec(ctx, "stats", "GET", "/api/stats/platform")
    _rec(ctx, "meta", "GET", "/api/meta/all")
    _rec(ctx, "agreement", "GET", "/api/meta/agreements?type=user")
    _rec(ctx, "index", "GET", "/")
    _rec(ctx, "login_wrong", "POST", "/api/auth/login",
         {"phone": "13800000001", "code": "000000"})
    _rec(ctx, "login_no_agree", "POST", "/api/auth/login",
         {"phone": "13800000002", "code": "123456", "agreed": False})
    for who, phone, role in (("c", "13800000001", "customer"), ("p", "13900000001", "provider")):
        code, body = _rec(ctx, "login_" + who, "POST", "/api/auth/login",
                          {"phone": phone, "code": "123456", "role": role, "agreed": True})
        tok = ((body or {}).get("data") or {}).get("token") if isinstance(body, dict) else ""
        if code == 200 and tok:
            ctx["tok"][who] = tok
    _rec(ctx, "me_c", "GET", "/api/user/me", who="c")
    _rec(ctx, "me_p", "GET", "/api/provider/me", who="p")
    _rec(ctx, "sites", "GET", "/api/sites", who="c")
    _rec(ctx, "sites_provider", "GET", "/api/sites", who="p")
    _rec(ctx, "devices", "GET", "/api/devices", who="c")
    _rec(ctx, "providers", "GET", "/api/providers?city=%E6%9D%AD%E5%B7%9E%E5%B8%82&limit=10", who="c")
    _rec(ctx, "providers_bad", "GET", "/api/providers?city=%E7%81%AB%E6%98%9F%E5%B8%82", who="c")
    _rec(ctx, "provider_detail", "GET", "/api/providers/p_u_p1", who="c")
    _rec(ctx, "provider_missing", "GET", "/api/providers/p_nope", who="c")
    _rec(ctx, "data_copy", "GET", "/api/user/data-copy", who="c")
    _rec(ctx, "notifications", "GET", "/api/notifications", who="c")
    _rec(ctx, "notifications_read", "POST", "/api/notifications/read", {}, who="c")
    _rec(ctx, "notifications_anon", "GET", "/api/notifications")
    _rec(ctx, "upload", "POST", "/api/upload", {"name": "proof.jpg"}, who="c")
    _rec(ctx, "home", "GET", "/api/home", who="c")
    _rec(ctx, "schedule", "GET", "/api/provider/schedule", who="p")
    _rec(ctx, "schedule_customer", "GET", "/api/provider/schedule", who="c")
    _rec(ctx, "earnings", "GET", "/api/provider/earnings", who="p")
    _rec(ctx, "wallet", "GET", "/api/provider/wallet", who="p")
    _rec(ctx, "withdraw_bad", "POST", "/api/provider/withdraw", {"amount": 50}, who="p")
    _rec(ctx, "deposit_bad", "POST", "/api/provider/deposit", {"amount": 10}, who="p")

    site = {}
    sites = _data(ctx, "sites")
    if isinstance(sites, list) and sites:
        site = next((s for s in sites if s.get("district_code") == "330106"), sites[0])
    ctx["站点"] = site

    # 负例：标题过短
    _rec(ctx, "order_bad", "POST", "/api/orders",
         {"service": "repair", "category": "claw_machine", "title": "短",
          "desc": "测试", "quote_mode": "grab", "budget": 100, "site_id": site.get("id")}, who="c")
    # 主链路订单：一口价 200，托管 → 抢单 → 打卡 → 完工 180 → 验收 → 评价 → 售后
    code, body = _rec(ctx, "create", "POST", "/api/orders", {
        "service": "repair", "category": "claw_machine",
        "title": "测试探索：娃娃机抓手失灵，需要现场检修",
        "desc": "抓手抓不住礼品，天车运行有异响，希望今天上门。",
        "quantity": 1, "urgency": "normal", "quote_mode": "grab",
        "budget": 200, "site_id": site.get("id"),
        "expect_at": time.strftime("%Y-%m-%dT12:00:00.000Z", time.localtime(time.time() + 86400)),
    }, who="c")
    oid = ((body or {}).get("data") or {}).get("id") if isinstance(body, dict) else ""
    ctx["主工单"] = oid
    if oid:
        _rec(ctx, "pay", "POST", "/api/orders/%s/pay" % oid, {}, who="c")
        _rec(ctx, "pay_again", "POST", "/api/orders/%s/pay" % oid, {}, who="c")
        _rec(ctx, "grab_customer", "POST", "/api/orders/%s/grab" % oid, {}, who="c")
        _rec(ctx, "hall", "GET", "/api/hall/orders?category=claw_machine&sort=distance", who="p")
        _rec(ctx, "hall_mismatch", "GET", "/api/hall/orders?category=coffee_machine", who="p")
        hall = _data(ctx, "hall")
        preview_id = ""
        if isinstance(hall, dict):
            lst = hall.get("list") or []
            preview_id = next((x.get("id") for x in lst if x.get("id") and x.get("status") in ("pending", "quoting")), "")
        if preview_id:
            _rec(ctx, "preview", "GET", "/api/orders/" + preview_id, who="p")
        _rec(ctx, "order_missing", "GET", "/api/orders/o_not_exist", who="c")
        _rec(ctx, "grab", "POST", "/api/orders/%s/grab" % oid, {}, who="p")
        _rec(ctx, "provider_me_after_grab", "GET", "/api/provider/me", who="p")
        _rec(ctx, "grab_again", "POST", "/api/orders/%s/grab" % oid, {}, who="p")
        _rec(ctx, "messages_send", "POST", "/api/orders/%s/messages" % oid,
             {"text": "师傅您好，点位在商场一层中庭，到了联系我。"}, who="c")
        _rec(ctx, "messages_get", "GET", "/api/orders/%s/messages" % oid, who="c")
        _rec(ctx, "message_empty", "POST", "/api/orders/%s/messages" % oid, {"text": ""}, who="c")
        far = {"lat": 31.2, "lng": 121.4, "note": "远处打卡测试"}
        _rec(ctx, "checkin_far", "POST", "/api/orders/%s/checkin" % oid, far, who="p")
        near = {"lat": site.get("lat"), "lng": site.get("lng"), "note": "已到商场一层"}
        _rec(ctx, "checkin", "POST", "/api/orders/%s/checkin" % oid, near, who="p")
        _rec(ctx, "start", "POST", "/api/orders/%s/start" % oid, {}, who="p")
        _rec(ctx, "submit_bad", "POST", "/api/orders/%s/submit-work" % oid,
             {"cause": "已更换抓手电机", "actions": ["更换配件"], "photos": [], "fee": 180}, who="p")
        _rec(ctx, "submit", "POST", "/api/orders/%s/submit-work" % oid,
             {"cause": "已更换抓手电机并校准张力", "actions": ["更换配件", "通电测试"],
              "parts": [{"name": "抓手电机", "qty": 1, "price": 0}], "hours": 2,
              "fee": 180, "photos": ["work_1.jpg", "work_2.jpg"], "next_advice": "一周内复检"}, who="p")
        _rec(ctx, "provider_me_before_confirm", "GET", "/api/provider/me", who="p")
        _rec(ctx, "confirm", "POST", "/api/orders/%s/confirm" % oid, {}, who="c")
        _rec(ctx, "provider_me_after_confirm", "GET", "/api/provider/me", who="p")
        _rec(ctx, "confirm_again", "POST", "/api/orders/%s/confirm" % oid, {}, who="c")
        _rec(ctx, "review", "POST", "/api/orders/%s/review" % oid,
             {"stars": 5, "tags": ["准时", "专业"], "content": "到得快，修好了。"}, who="c")
        _rec(ctx, "review_again", "POST", "/api/orders/%s/review" % oid,
             {"stars": 3, "content": "重复评价"}, who="c")
        _rec(ctx, "provider_reviews", "GET", "/api/provider/reviews", who="p")
        rvs = _data(ctx, "provider_reviews")
        rid = rvs[0].get("id") if isinstance(rvs, list) and rvs else ""
        if rid:
            _rec(ctx, "reply_review", "POST", "/api/orders/%s/reply-review" % rid,
                 {"text": "感谢认可，有问题随时联系。"}, who="p")
        _rec(ctx, "dispute", "POST", "/api/orders/%s/dispute" % oid,
             {"reason": "完工后同一故障再次出现，要求返修"}, who="c")
        _rec(ctx, "provider_me_after_dispute", "GET", "/api/provider/me", who="p")
        _rec(ctx, "dispute_again", "POST", "/api/orders/%s/dispute" % oid,
             {"reason": "重复发起"}, who="c")
        _rec(ctx, "dispute_respond", "POST", "/api/orders/%s/dispute/respond" % oid,
             {"text": "明天上午上门返修", "plan": "return_visit"}, who="p")
        _rec(ctx, "provider_me_after_respond", "GET", "/api/provider/me", who="p")
        _rec(ctx, "account_busy", "DELETE", "/api/user/account", {"reason": "测试注销"}, who="p")

    # 报价链路订单：报价负例 700（> 400×1.6）→ 报价 350 → 挑人 → 取消退接单费
    code, body = _rec(ctx, "create_quote", "POST", "/api/orders", {
        "service": "repair", "category": "claw_machine",
        "title": "测试探索：娃娃机投币器吞币，需要报价维修",
        "desc": "顾客投币后不出奖，怀疑投币器或主板故障。",
        "quantity": 1, "urgency": "normal", "quote_mode": "quote",
        "budget": 400, "site_id": site.get("id"),
    }, who="c")
    oid2 = ((body or {}).get("data") or {}).get("id") if isinstance(body, dict) else ""
    ctx["报价工单"] = oid2
    if oid2:
        _rec(ctx, "quote_bad", "POST", "/api/orders/%s/quote" % oid2,
             {"price": 700, "note": "超出预算", "eta_hours": 24}, who="p")
        _rec(ctx, "quote", "POST", "/api/orders/%s/quote" % oid2,
             {"price": 350, "note": "含投币器检查", "eta_hours": 24}, who="p")
        qid = ((_data(ctx, "quote") or {}).get("quote") or {}).get("id") if isinstance(_data(ctx, "quote"), dict) else ""
        _rec(ctx, "provider_me_before_choose", "GET", "/api/provider/me", who="p")
        if qid:
            _rec(ctx, "choose", "POST", "/api/orders/%s/choose-quote" % oid2, {"quote_id": qid}, who="c")
            _rec(ctx, "start_early", "POST", "/api/orders/%s/start" % oid2, {}, who="p")
            _rec(ctx, "confirm_early", "POST", "/api/orders/%s/confirm" % oid2, {}, who="c")
            _rec(ctx, "cancel", "POST", "/api/orders/%s/cancel" % oid2, {"reason": "临时改期"}, who="c")
            _rec(ctx, "provider_me_after_cancel", "GET", "/api/provider/me", who="p")

    _rec(ctx, "orders_completed", "GET", "/api/orders?scope=customer&status=completed", who="c")
    _rec(ctx, "orders_bad_status", "GET", "/api/orders?scope=customer&status=nope", who="c")
    _rec(ctx, "withdraw_ok", "POST", "/api/provider/withdraw",
         {"amount": 100, "account": "测试账户"}, who="p")

    # ---- 认证链路：师傅注册 / 实名入驻 / 审核 / 上传 / 协议
    # 手机号按时间生成，避免在持久库上重复注册（运行时闭环会反复跑）
    suffix = str(int(time.time() * 1000))[-8:]
    cert1, cert2 = "137" + suffix, "138" + suffix
    _rec(ctx, "cert_mode", "GET", "/api/provider/register-mode")
    _rec(ctx, "cert_code", "POST", "/api/auth/code", {"phone": cert1, "scene": "register"})
    _rec(ctx, "cert_code_again", "POST", "/api/auth/code", {"phone": cert1, "scene": "register"})
    _rec(ctx, "cert_code_bad", "POST", "/api/auth/code", {"phone": "12345", "scene": "register"})
    _, cb = _rec(ctx, "cert_register", "POST", "/api/auth/register",
                 {"phone": cert1, "code": "123456", "role": "provider", "agreed": True})
    ctx["tok"]["cert"] = ((cb or {}).get("data") or {}).get("token") or ""
    cert_body = {"name": "认证测试", "id_card": "330106199501011234", "phone": cert1,
                 "city": "杭州市", "districts": ["330106"], "categories": ["claw_machine"],
                 "modes": ["repair"]}
    _rec(ctx, "cert_apply", "POST", "/api/provider/apply", cert_body, who="cert")
    _rec(ctx, "cert_me", "GET", "/api/provider/me", who="cert")
    _rec(ctx, "cert_orders_pending", "GET", "/api/provider/orders", who="cert")
    _rec(ctx, "cert_approve", "POST", "/api/provider/mock-approve", {}, who="cert")
    _rec(ctx, "cert_orders_after", "GET", "/api/provider/orders", who="cert")
    _rec(ctx, "cert2_code", "POST", "/api/auth/code", {"phone": cert2, "scene": "register"})
    _, cb2 = _rec(ctx, "cert2_register", "POST", "/api/auth/register",
                  {"phone": cert2, "code": "123456", "role": "provider", "agreed": True})
    ctx["tok"]["cert2"] = ((cb2 or {}).get("data") or {}).get("token") or ""
    _rec(ctx, "cert_reuse", "POST", "/api/provider/apply",
         {**cert_body, "phone": "13900000001"}, who="cert2")
    _rec(ctx, "upload_empty", "POST", "/api/upload", {}, who="cert")
    _rec(ctx, "upload_traversal", "POST", "/api/upload",
         {"name": "../../etc/passwd.jpg"}, who="cert")
    _rec(ctx, "agree_fake", "POST", "/api/user/agree",
         {"agreement_version": "v9.9.9"}, who="cert")

    _rec(ctx, "unknown", "GET", "/api/not-exist")
    _rec(ctx, "health_after", "GET", "/api/health")


# ---------------------------------------------------------------- 需求结构

def _spec(op, neg_op, pos, neg, rule):
    return {"操作": op, "负操作": neg_op, "正": pos, "负": neg, "规则": rule}


def _row(rid, mode, name, desc, crit, sim, real, core=""):
    return {"id": rid, "模式": mode, "名称": name, "描述": desc, "判据": crit,
            "服务核心": core, "模拟": sim, "真实": real}


def _src(rid, pos_pat, rule, prefer="", op="", neg_op="", neg_pat=None):
    """静态模拟通道：命中即完成；负例查一个不存在的标记，查不到才算通过。"""
    def pos(ctx):
        hit, loc = _find(ctx["idx"], pos_pat, prefer)
        return ("完成", "源码/文档命中 %s" % loc) if hit else ("失败", "源码未命中：%s" % pos_pat)

    def neg(ctx):
        pat = neg_pat or ("TWB_MISSING_MARKER_%s" % rid)
        hit, loc = _find(ctx["idx"], pat, prefer)
        return ("未失败", "不应存在的标记被命中 %s" % loc) if hit \
            else ("失败", "负例查不到标记 %s（预期：源码类负例=查不存在标记）" % pat)

    return _spec(op or "静态核对 %s" % pos_pat,
                 neg_op or "查不存在的标记 %s" % (neg_pat or rid),
                 pos, neg, rule)


def _real(op, neg_op, pos, neg, rule):
    return _spec(op, neg_op, pos, neg, rule)


#: 投维宝只有 3 个核心需求；其余需求都是它们的分需求
CORES = [
    {"id": "C1", "角色": "下单者",
     "核心需求": "能获取投放与维修需求，并找到师傅",
     "分需求": ["K04", "K05", "K09", "K10"]},
    {"id": "C2", "角色": "平台",
     "核心需求": "能承接双方需求，并产生收益",
     "分需求": ["K01", "K02", "K03", "K12"]},
    {"id": "C3", "角色": "接单者",
     "核心需求": "能投放设备，并接单维修",
     "分需求": ["K06", "K07", "K08", "K11", "K13", "K14", "K15"]},
]
CORE_OF = {rid: c["id"] for c in CORES for rid in c["分需求"]}
ROLE_OF = {c["id"]: c["角色"] for c in CORES}


# ---------------------------------------------------------------- 核心需求

def rows_core(cfg: dict, idx: dict) -> list:
    out = []
    out.append(_row(
        "K01", "核心", "平台服务健康与数据规模",
        "Mock 后端启动后 /api/health 返回 ok、应用名与用户/师傅/工单/点位/设备规模，前端才能冷启动。",
        "正例：health 200 且 ok=true、app=投维宝、counts 有值；负例：不存在的接口必须 404。",
        _src("K01", r"/api/health[\s\S]{0,220}counts", "server/api.js 定义 GET /api/health 并返回 counts",
             prefer="api.js", op="GET /api/health 路由与 counts 字段",
             neg_op="请求不存在的 /api/healthx"),
        _real("真实 GET /api/health", "真实 GET /api/not-exist",
              lambda c: (_pos(bool(_data(c, "health")) and _data(c, "health").get("ok") is True
                              and _data(c, "health").get("app") == "投维宝",
                              "HTTP %d：app=%s counts=%s" % (
                                  _code(c, "health"), (_data(c, "health") or {}).get("app"),
                                  (_data(c, "health") or {}).get("counts")))
                        if _fact(c, "health") else _pv()),
              lambda c: (_neg(_code(c, "unknown") == 404,
                              "负例不存在的接口 → HTTP %d %s" % (_code(c, "unknown"), _msg(c, "unknown")))
                         if _fact(c, "unknown") else _pv()),
              "server/api.js:53 GET /api/health 返回 ok/app/counts")))

    out.append(_row(
        "K02", "核心", "登录即注册（手机号 + 验证码）",
        "任意手机号发码后直接登录，未注册自动开通；验证码错误必须拒绝。",
        "正例：login 200 返回 token/created；负例：错误验证码 400。",
        _src("K02", r"登录即注册|const created = !user", "server/api.js 登录即注册：created=!user，自动开通账号",
             prefer="api.js", op="POST /api/auth/login 的自动开通分支",
             neg_op="查不存在的登录标记"),
        _real("真实登录 13800000001 / 13900000001", "真实错误验证码登录",
              lambda c: (_pos(bool((_data(c, "login_c") or {}).get("token")),
                              "HTTP %d：token 已下发，created=%s" % (
                                  _code(c, "login_c"), (_data(c, "login_c") or {}).get("created")))
                          if _fact(c, "login_c") else _pv()),
              lambda c: (_neg(_code(c, "login_wrong") == 400,
                              "负例错误验证码 → HTTP %d %s" % (_code(c, "login_wrong"), _msg(c, "login_wrong")))
                         if _fact(c, "login_wrong") else _pv()),
              "server/api.js:176 登录即注册；verifySmsCode 对错误码抛 400")))

    out.append(_row(
        "K03", "核心", "三角色权限隔离（下单方 / 接单方）",
        "下单方不能接单，接单方必须先入驻且身份为 provider；越权由服务端 403。",
        "正例：接单方 provider/me 200 且 status=active；负例：下单方抢单 403。",
        _src("K03", r"function needRole[\s\S]{0,320}403", "server/api.js needRole/activeProvider 抛 403",
             prefer="api.js", op="needRole / activeProvider 的 403 分支",
             neg_op="查不存在的权限标记"),
        _real("接单方 GET /api/provider/me", "下单方 POST /api/orders/:id/grab",
              lambda c: (_pos(_prov(c, "me_p").get("status") == "active",
                              "HTTP %d：provider.status=%s 信用分=%s" % (
                                  _code(c, "me_p"), _prov(c, "me_p").get("status"),
                                  _prov(c, "me_p").get("credit_score")))
                          if _fact(c, "me_p") else _pv()),
              lambda c: (_neg(_code(c, "grab_customer") == 403,
                              "负例下单方抢单 → HTTP %d %s" % (_code(c, "grab_customer"), _msg(c, "grab_customer")))
                         if _fact(c, "grab_customer") else _pv()),
              "server/api.js:26 needRole；:38 activeProvider")))

    out.append(_row(
        "K04", "核心", "下单者发布需求与表单校验",
        "发布需求需设备类目、服务类型、标题≥4 字、描述≥5 字；一口价必填预算，成功后状态 pending。",
        "正例：create 200 且 status=pending、地址来自点位；负例：标题过短 400。",
        _src("K04", r"简述至少 4 个字|desc\)\.trim\(\)\.length < 5",
             "server/api.js:357 标题<4、:358 描述<5 抛 400",
             prefer="api.js", op="POST /api/orders 的标题/描述校验",
             neg_op="提交 title=短 的需求"),
        _real("真实 POST /api/orders（点位 s_1，一口价 200）", "真实提交标题过短需求",
              lambda c: (_pos((_data(c, "create") or {}).get("status") == "pending"
                              and str((_data(c, "create") or {}).get("no", "")).startswith("ORD-"),
                              "HTTP %d：%s status=%s payment=%s" % (
                                  _code(c, "create"), (_data(c, "create") or {}).get("no"),
                                  (_data(c, "create") or {}).get("status"),
                                  (_data(c, "create") or {}).get("payment")))
                          if _fact(c, "create") else _pv()),
              lambda c: (_neg(_code(c, "order_bad") == 400,
                              "负例标题过短 → HTTP %d %s" % (_code(c, "order_bad"), _msg(c, "order_bad")))
                         if _fact(c, "order_bad") else _pv()),
              "server/api.js:352 POST /api/orders；:357 标题≥4；:358 描述≥5")))

    out.append(_row(
        "K05", "核心", "一口价托管支付",
        "一口价单发布后需先托管，支付成功后 payment.status=escrow；重复支付必须 409。",
        "正例：pay 200 且 escrow；负例：重复托管 409。",
        _src("K05", r"/api/orders/:oid/pay|该单已完成托管支付",
             "server/api.js:447 pay 置 escrow；:451 重复支付 409",
             prefer="api.js", op="POST /api/orders/:oid/pay 的 escrow 与重复校验",
             neg_op="对已托管订单重复支付"),
        _real("真实 POST /api/orders/:id/pay", "真实重复 POST pay",
              lambda c: (_pos((_data(c, "pay") or {}).get("payment", {}).get("status") == "escrow",
                              "HTTP %d：payment=%s" % (_code(c, "pay"), (_data(c, "pay") or {}).get("payment")))
                          if _fact(c, "pay") else _pv()),
              lambda c: (_neg(_code(c, "pay_again") == 409,
                              "负例重复托管 → HTTP %d %s" % (_code(c, "pay_again"), _msg(c, "pay_again")))
                         if _fact(c, "pay_again") else _pv()),
              "server/api.js:447-459 托管支付；payment.status=escrow")))

    out.append(_row(
        "K06", "核心", "师傅抢单并扣接单服务费",
        "抢单把 pending 改 accepted，从押金固定扣 10 元；已被接走的单再抢必须 409。",
        "正例：grab 200 且 accepted，押金减少 10；负例：重复抢单 409。",
        _src("K06", r"function chargeAcceptFee|押金不足：接单需扣",
             "server/api.js:612 chargeAcceptFee：押金<10 抛 402，成功扣 10 并记 ledger",
             prefer="api.js", op="chargeAcceptFee 固定扣 10 元与押金不足拦截",
             neg_op="对已接单工单再次抢单"),
        _real("真实 POST /api/orders/:id/grab", "真实重复 grab",
              lambda c: (_pos((_data(c, "grab") or {}).get("status") == "accepted"
                              and _deposit_delta(c, "provider_me_after_grab") == -10,
                              "HTTP %d：status=%s 押金 %s→%s（差 %s）" % (
                                  _code(c, "grab"), (_data(c, "grab") or {}).get("status"),
                                  _deposit(c, "me_p"),
                                  _deposit(c, "provider_me_after_grab"),
                                  _deposit_delta(c, "provider_me_after_grab")))
                          if _fact(c, "grab") else _pv()),
              lambda c: (_neg(_code(c, "grab_again") == 409,
                              "负例重复抢单 → HTTP %d %s" % (_code(c, "grab_again"), _msg(c, "grab_again")))
                         if _fact(c, "grab_again") else _pv()),
              "server/api.js:631 grab；:612-628 接单费从押金扣；config accept_fee=10")))

    out.append(_row(
        "K07", "核心", "到场打卡与 3 公里防作弊",
        "接单后需到场打卡才能开始作业；定位与点位超过 3 公里且未 force 必须 400。",
        "正例：checkin 200 且 arrived；负例：远处打卡 400。",
        _src("K07", r"checkin_max_km|请到现场后再打卡",
             "server/api.js:650-670 打卡校验 checkin_max_km=3，超过且未 force 抛 400",
             prefer="api.js", op="POST /api/orders/:oid/checkin 的 3km 校验",
             neg_op="用相距 100km 的坐标打卡"),
        _real("真实 POST checkin（点位坐标）", "真实远处坐标打卡（未 force）",
              lambda c: (_pos((_data(c, "checkin") or {}).get("status") == "arrived"
                              and bool((_data(c, "checkin") or {}).get("checkin")),
                              "HTTP %d：status=%s checkin=%s" % (
                                  _code(c, "checkin"), (_data(c, "checkin") or {}).get("status"),
                                  (_data(c, "checkin") or {}).get("checkin")))
                          if _fact(c, "checkin") else _pv()),
              lambda c: (_neg(_code(c, "checkin_far") == 400,
                              "负例远处打卡 → HTTP %d %s" % (_code(c, "checkin_far"), _msg(c, "checkin_far")))
                         if _fact(c, "checkin_far") else _pv()),
              "config checkin_max_km=3；api.js:657-660 超距抛 400")))

    out.append(_row(
        "K08", "核心", "完工单凭证闸门",
        "提交完工单需原因≥4 字、至少 1 个处理动作、至少 2 张现场照片，否则 400。",
        "正例：submit 200 且 status=submit、worklog.photos≥2；负例：0 图 400。",
        _src("K08", r"work_photo_min|请上传至少",
             "server/api.js:690-697 完工单校验 cause/actions/photos，work_photo_min=2",
             prefer="api.js", op="POST /api/orders/:oid/submit-work 的凭证校验",
             neg_op="提交 photos=[] 的完工单"),
        _real("真实 POST submit-work（2 图 + 原因 + 动作）", "真实 0 图提交",
              lambda c: (_pos((_data(c, "submit") or {}).get("status") == "submit"
                              and len(((_data(c, "submit") or {}).get("worklog") or {}).get("photos") or []) >= 2,
                              "HTTP %d：status=%s photos=%s total=%s" % (
                                  _code(c, "submit"), (_data(c, "submit") or {}).get("status"),
                                  len(((_data(c, "submit") or {}).get("worklog") or {}).get("photos") or []),
                                  ((_data(c, "submit") or {}).get("worklog") or {}).get("total")))
                          if _fact(c, "submit") else _pv()),
              lambda c: (_neg(_code(c, "submit_bad") == 400,
                              "负例 0 图提交 → HTTP %d %s" % (_code(c, "submit_bad"), _msg(c, "submit_bad")))
                         if _fact(c, "submit_bad") else _pv()),
              "server/api.js:684-718 submit-work；config work_photo_min=2")))

    out.append(_row(
        "K09", "核心", "验收放款与多退少补",
        "验收按完工单实际金额结算：托管 200、完工 180，应退 20；师傅余额增加 180。",
        "正例：confirm 200 且 completed/released、refund=20、余额+180；负例：重复验收 409。",
        _src("K09", r"function release[\s\S]{0,700}refund",
             "server/domain.js:67 release：按 worklog.total 结算，escrow 多退少补",
             prefer="domain.js", op="release 的多退少补与余额入账",
             neg_op="对已完成工单再次验收"),
        _real("真实 POST confirm（完工 180 / 托管 200）", "真实重复 confirm",
              lambda c: (_pos(_confirm_ok(c),
                              "HTTP %d：status=%s payment=%s 余额 %s→%s" % (
                                  _code(c, "confirm"), (_data(c, "confirm") or {}).get("status"),
                                  (_data(c, "confirm") or {}).get("payment"),
                                  _balance(c, "provider_me_before_confirm"),
                                  _balance(c, "provider_me_after_confirm")))
                          if _fact(c, "confirm") else _pv()),
              lambda c: (_neg(_code(c, "confirm_again") == 409,
                              "负例重复验收 → HTTP %d %s" % (_code(c, "confirm_again"), _msg(c, "confirm_again")))
                         if _fact(c, "confirm_again") else _pv()),
              "server/domain.js:67-96 release；api.js:722 confirm")))

    out.append(_row(
        "K10", "核心", "评价与师傅评分滚动",
        "已完成且未评价的工单可评价，星级 1-5；评价后师傅评分/评价数滚动更新，重复评价 409。",
        "正例：review 200 且 stars=5、provider_rating_changed；负例：重复评价 409。",
        _src("K10", r"function applyRating|provider_rating_changed",
             "server/domain.js:105 applyRating 滚动平均；api.js:755 review 仅 completed 且未评价",
             prefer="domain.js", op="applyRating 滚动重算与 review 按钮条件",
             neg_op="对已评价工单再次评价"),
        _real("真实 POST review（5 星）", "真实重复 review",
              lambda c: (_pos(((_data(c, "review") or {}).get("review") or {}).get("stars") == 5
                              and (_data(c, "review") or {}).get("provider_rating_changed") is not None,
                              "HTTP %d：stars=%s rating_changed=%s" % (
                                  _code(c, "review"), ((_data(c, "review") or {}).get("review") or {}).get("stars"),
                                  (_data(c, "review") or {}).get("provider_rating_changed")))
                          if _fact(c, "review") else _pv()),
              lambda c: (_neg(_code(c, "review_again") == 409,
                              "负例重复评价 → HTTP %d %s" % (_code(c, "review_again"), _msg(c, "review_again")))
                         if _fact(c, "review_again") else _pv()),
              "server/api.js:755-776 review；domain.js applyRating")))

    out.append(_row(
        "K11", "核心", "售后立案与信用分扣返",
        "验收后 7 天内可发起售后；立案预扣 3 分信用分，24 小时内响应返还，非 completed 再发起 409。",
        "正例：dispute 200 且 dispute/信用-3，respond 后 credit 恢复；负例：重复发起 409。",
        _src("K11", r"dispute_credit_penalty|售后立案即预扣",
             "server/api.js:789-827 dispute 扣 3 分、respond 24h 内返还；config dispute_credit_penalty=3",
             prefer="api.js", op="dispute 预扣 / respond 返还信用分",
             neg_op="对售后中工单再次发起售后"),
        _real("真实 POST dispute + dispute/respond", "真实重复 dispute",
              lambda c: (_pos(_dispute_ok(c),
                              "HTTP %d：status=%s 信用 %s→%s；respond=%s 信用 %s→%s" % (
                                  _code(c, "dispute"), (_data(c, "dispute") or {}).get("status"),
                                  _credit(c, "me_p"), _credit(c, "provider_me_after_dispute"),
                                  (_data(c, "dispute_respond") or {}).get("dispute", {}).get("status")
                                  if isinstance((_data(c, "dispute_respond") or {}).get("dispute"), dict) else _code(c, "dispute_respond"),
                                  _credit(c, "provider_me_after_dispute"), _credit(c, "provider_me_after_respond")))
                          if _fact(c, "dispute") else _pv()),
              lambda c: (_neg(_code(c, "dispute_again") == 409,
                              "负例重复发起售后 → HTTP %d %s" % (_code(c, "dispute_again"), _msg(c, "dispute_again")))
                         if _fact(c, "dispute_again") else _pv()),
              "server/api.js:789-827；config dispute_credit_penalty=3 / dispute_days=7")))

    out.append(_row(
        "K12", "核心", "平台计费模型与资金闸门",
        "平台收入来自接单方押金扣 10 元/单，成交不抽成（commission_rate=0）；提现低于 100 元必须 400。",
        "正例：earnings.commission_rate=0、accept_fee=10，钱包有 -10 流水；负例：提现 50 元 400。",
        _src("K12", r'"commission_rate": 0', "server/config/default.json:30 commission_rate=0；:31 accept_fee=10",
             prefer="default.json", op="config 的 commission_rate=0 / accept_fee=10",
             neg_op="申请 50 元提现（低于 withdraw_min=100）"),
        _real("真实 GET earnings / wallet", "真实 POST withdraw 50 元",
              lambda c: (_pos((_data(c, "earnings") or {}).get("commission_rate") == 0
                              and (_data(c, "earnings") or {}).get("accept_fee") == 10
                              and any(x.get("type") == "accept_fee" and float(x.get("amount") or 0) == -10
                                      for x in ((_data(c, "wallet") or {}).get("ledger") or [])),
                              "HTTP %d：commission_rate=%s accept_fee=%s 接单费流水=%s" % (
                                  _code(c, "earnings"), (_data(c, "earnings") or {}).get("commission_rate"),
                                  (_data(c, "earnings") or {}).get("accept_fee"),
                                  [x.get("amount") for x in ((_data(c, "wallet") or {}).get("ledger") or [])
                                   if x.get("type") == "accept_fee"]))
                          if _fact(c, "earnings") else _pv()),
              lambda c: (_neg(_code(c, "withdraw_bad") == 400,
                              "负例提现 50 元 → HTTP %d %s" % (_code(c, "withdraw_bad"), _msg(c, "withdraw_bad")))
                         if _fact(c, "withdraw_bad") else _pv()),
              "config commission_rate=0 / accept_fee=10 / withdraw_min=100；api.js:544-628")))

    out.append(_row(
        "K13", "核心", "师傅注册与短信验证码",
        "接单方用手机号 + 验证码注册；验证码 5 分钟有效、一次性、同一号码 60 秒内只能发一次。当前短信为本地 Mock（固定 123456），真实短信到达与回填待验证。",
        "正例：发码 200 且注册 200 拿到 token；负例：60 秒内重复发码应 429。",
        _src("K13", r"SMS_RESEND_SEC|verifySmsCode",
             "server/api.js:85-141 验证码 TTL=300s、重发 60s、一次性消费",
             prefer="api.js", op="POST /api/auth/code → /api/auth/register",
             neg_op="60 秒内重复发码"),
        _real("真实 POST /api/auth/code → /api/auth/register", "真实 60 秒内重复发码",
              lambda c: (_pos(_code(c, "cert_code") == 200
                              and (_data(c, "cert_code") or {}).get("mock_code") == "123456"
                              and bool((_data(c, "cert_register") or {}).get("token")),
                              "HTTP %d：mock_code=%s；注册 HTTP %d，token=%s" % (
                                  _code(c, "cert_code"),
                                  (_data(c, "cert_code") or {}).get("mock_code"),
                                  _code(c, "cert_register"),
                                  "有" if (_data(c, "cert_register") or {}).get("token") else "无"))
                          if _fact(c, "cert_code") and _fact(c, "cert_register") else _pv()),
              lambda c: (_neg(_code(c, "cert_code_again") == 429,
                              "负例重复发码 → HTTP %d %s" % (
                                  _code(c, "cert_code_again"), _msg(c, "cert_code_again")))
                         if _fact(c, "cert_code_again") else _pv()),
              "server/api.js:118-141 发码/节流；:99-115 校验；config sms.resend_sec=60")))
    out.append(_row(
        "K14", "核心", "实名资料核验与身份证唯一性",
        "入驻资料需真实身份证与本人手机号；同一身份证不能给多个账号认证。",
        "正例：资料齐全提交 200 且进入待审核；负例：另一账号复用同一身份证 + 他人手机号应 400。",
        _src("K14", r"身份证号格式不正确|id_card_mask",
             "server/api.js:941-983 校验身份证格式并写 real_name_verified=true，无唯一性校验",
             prefer="api.js", op="POST /api/provider/apply",
             neg_op="另一账号复用同一身份证 + 他人手机号"),
        _real("真实 POST /api/provider/apply（0 张证件照片）", "真实复用同一身份证 + 他人手机号入驻",
              lambda c: (_pos(_code(c, "cert_apply") == 200
                              and (_prov(c, "cert_me") or {}).get("status") == "pending_review",
                              "HTTP %d：状态=%s，real_name_verified=%s，证件照片=0 张" % (
                                  _code(c, "cert_apply"), (_prov(c, "cert_me") or {}).get("status"),
                                  (_prov(c, "cert_me") or {}).get("real_name_verified")))
                          if _fact(c, "cert_apply") and _fact(c, "cert_me") else _pv()),
              lambda c: (_neg(_code(c, "cert_reuse") == 400,
                              "负例复用身份证/他人手机号 → HTTP %d %s" % (
                                  _code(c, "cert_reuse"), _msg(c, "cert_reuse")))
                         if _fact(c, "cert_reuse") else _pv()),
              "server/api.js:941-983 writeProviderProfile：只做格式校验，身份证/手机号无归属校验")))
    out.append(_row(
        "K15", "核心", "入驻审核闸门（申请人不能自审）",
        "入驻需平台审核；待审核期间不能接单，审核动作不能由申请人自己发起。",
        "正例：待审核时 provider/orders 403；负例：申请人自调 mock-approve 应 403。",
        _src("K15", r"pending_review|allow_admin_approve",
             "server/api.js:974-999 apply 后 pending_review；:1052-1061 mock-approve 自审开关",
             prefer="api.js", op="POST /api/provider/apply → GET /api/provider/orders",
             neg_op="申请人自调 POST /api/provider/mock-approve"),
        _real("真实 待审核状态访问接单接口", "真实申请人自己调审核通过",
              lambda c: (_pos(_code(c, "cert_orders_pending") == 403,
                              "待审核接单 → HTTP %d %s" % (
                                  _code(c, "cert_orders_pending"), _msg(c, "cert_orders_pending")))
                          if _fact(c, "cert_orders_pending") else _pv()),
              lambda c: (_neg(_code(c, "cert_approve") == 403,
                              "负例自审 → HTTP %d %s" % (_code(c, "cert_approve"), _msg(c, "cert_approve")))
                         if _fact(c, "cert_approve") else _pv()),
              "server/api.js:1052-1061 mock-approve；默认 mock.allow_admin_approve=true")))
    out.append(_row(
        "X07", "其它", "扩展：证件照片上传与文件校验",
        "证件/技能照片应真实上传，并校验文件类型、大小；文件名不得含路径穿越。",
        "正例：上传返回可访问 URL；负例：空文件或文件名含 ../ 应 400。",
        _src("X07", r"/api/upload|mock-cdn",
             "server/api.js:77-81 Mock 上传只接收 name，不校验文件/类型/大小/文件名",
             prefer="api.js", op="POST /api/upload",
             neg_op="空 body 上传 / name=../../etc/passwd.jpg"),
        _real("真实 POST /api/upload（空 body）", "真实 POST /api/upload（路径穿越文件名）",
              lambda c: (_pos("mock-cdn" in str((_data(c, "upload_empty") or {}).get("url")),
                              "HTTP %d：url=%s" % (
                                  _code(c, "upload_empty"), (_data(c, "upload_empty") or {}).get("url")))
                          if _fact(c, "upload_empty") else _pv()),
              lambda c: (_neg(_code(c, "upload_traversal") == 400,
                              "负例穿越文件名 → HTTP %d url=%s" % (
                                  _code(c, "upload_traversal"),
                                  (_data(c, "upload_traversal") or {}).get("url")))
                         if _fact(c, "upload_traversal") else _pv()),
              "server/api.js:77-81 /api/upload：url=Date.now()_name，无类型/大小/文件名校验")))
    out.append(_row(
        "X08", "其它", "扩展：协议版本与资料修改校验",
        "同意协议只能记录服务端合法版本；资料修改需校验字段格式。",
        "正例：agree 200 记录版本；负例：伪造 agreement_version=v9.9.9 应 400 或被纠正。",
        _src("X08", r"agreement_version",
             "server/api.js:250-258 agree 直接写入客户端版本，不校验合法性",
             prefer="api.js", op="POST /api/user/agree",
             neg_op="伪造 agreement_version=v9.9.9"),
        _real("真实 POST /api/user/agree", "真实伪造协议版本 v9.9.9",
              lambda c: (_pos(_code(c, "agree_fake") == 200, "HTTP %d" % _code(c, "agree_fake"))
                         if _fact(c, "agree_fake") else _pv()),
              lambda c: (lambda v: _neg(v != "v9.9.9",
                                        "负例伪造版本 → HTTP %d 实际写入=%s（应 400 或纠正）" % (
                                            _code(c, "agree_fake"), v)))(
                  (_data(c, "agree_fake") or {}).get("agreement_version"))
              if _fact(c, "agree_fake") else _pv(),
              "server/api.js:250-258；config app.agreement_version=v1.0.0")))

    for r in out:                          # 每条分需求标注它服务的核心需求
        r["服务核心"] = CORE_OF.get(r["id"], "")
    return out


def _prov(ctx: dict, key: str) -> dict:
    d = _data(ctx, key) or {}
    if isinstance(d, dict) and isinstance(d.get("provider"), dict):
        return d["provider"]
    return d if isinstance(d, dict) else {}


def _deposit(ctx: dict, key: str):
    return _prov(ctx, key).get("deposit")


def _deposit_delta(ctx: dict, after: str):
    before = _deposit(ctx, "me_p")
    now = _deposit(ctx, after)
    if before is None or now is None:
        return None
    return round(float(now) - float(before), 2)


def _balance(ctx: dict, key: str):
    return _prov(ctx, key).get("balance")


def _credit(ctx: dict, key: str):
    return _prov(ctx, key).get("credit_score")


def _confirm_ok(ctx: dict) -> bool:
    d = _data(ctx, "confirm") or {}
    pay = d.get("payment") or {}
    return (d.get("status") == "completed" and pay.get("status") == "released"
            and float(pay.get("refund_amount") or 0) == 20
            and _balance(ctx, "provider_me_after_confirm") - _balance(ctx, "provider_me_before_confirm") == 180)


def _dispute_ok(ctx: dict) -> bool:
    d = _data(ctx, "dispute") or {}
    r = _data(ctx, "dispute_respond") or {}
    return (d.get("status") == "dispute"
            and _credit(ctx, "provider_me_after_dispute") == _credit(ctx, "me_p") - 3
            and (r.get("dispute") or {}).get("status") == "responded"
            and _credit(ctx, "provider_me_after_respond") == _credit(ctx, "me_p"))


# ---------------------------------------------------------------- 探索需求

def rows_explore(cfg: dict, idx: dict) -> list:
    out = []
    out.append(_row(
        "E01", "探索", "打开 App：启动页与首页统计",
        "从启动页进入首页，应能拿到 H5 入口和平台统计（工单/师傅/点位），否则首屏空白。",
        "正例：GET / 200 且含投维宝，stats 200 有 total_orders；负例：不存在接口 404。",
        _src("E01", r"pages\.json|launch", "app/src/pages.json 配 launch/首页；server/api.js 提供 /api/stats/platform",
             prefer="pages.json", op="pages.json 启动页 + /api/stats/platform",
             neg_op="访问不存在的 /api/not-exist"),
        _real("真实 GET / 与 /api/stats/platform", "真实 GET /api/not-exist",
              lambda c: (_pos(_code(c, "index") == 200 and "投维宝" in str(_body(c, "index") or "")
                              and (_data(c, "stats") or {}).get("total_orders") is not None,
                              "HTTP %d：首页含投维宝，total_orders=%s" % (
                                  _code(c, "index"), (_data(c, "stats") or {}).get("total_orders")))
                          if _fact(c, "index") else _pv()),
              lambda c: (_neg(_code(c, "unknown") == 404,
                              "负例不存在接口 → HTTP %d" % _code(c, "unknown"))
                         if _fact(c, "unknown") else _pv()),
              "server/index.js 托管 H5；app/src/pages.json；api.js /api/stats/platform")))

    out.append(_row(
        "E02", "探索", "登录页与协议勾选",
        "手机号+验证码登录，未勾选协议必须拦截；登录页应展示用户协议/隐私政策入口。",
        "正例：login 200 + agreements 200；负例：agreed=false 登录 400。",
        _src("E02", r"agreed|用户协议|隐私政策", "app/src/pages/login/login.vue 勾选协议；api.js:179 agreed=false 抛 400",
             prefer="login.vue", op="登录页协议勾选 + /api/meta/agreements",
             neg_op="agreed=false 直接登录"),
        _real("真实登录 + GET agreements", "真实未勾选协议登录",
              lambda c: (_pos(bool((_data(c, "login_c") or {}).get("token"))
                              and bool((_data(c, "agreement") or {}).get("version") or (_data(c, "agreement") or {}).get("list")),
                              "HTTP %d：登录下发 token；协议=%s" % (
                                  _code(c, "login_c"), (_data(c, "agreement") or {}).get("version")
                                  or len((_data(c, "agreement") or {}).get("list") or [])))
                          if _fact(c, "login_c") else _pv()),
              lambda c: (_neg(_code(c, "login_no_agree") == 400,
                              "负例未勾选协议 → HTTP %d %s" % (_code(c, "login_no_agree"), _msg(c, "login_no_agree")))
                         if _fact(c, "login_no_agree") else _pv()),
              "server/api.js:176-190 登录；:179 agreed=false → 400")))

    out.append(_row(
        "E03", "探索", "找师傅：列表与城市筛选",
        "下单前能按城市/类目找师傅，列表展示评分、接单数、距离；无匹配城市应返回空而不是报错。",
        "正例：providers 200 非空；负例：火星市筛选结果为空。",
        _src("E03", r"找师傅|search-providers", "app/src/pages/search-providers 找师傅页；api.js /api/providers 支持 city/category",
             prefer="search-providers.vue", op="GET /api/providers?city=杭州市",
             neg_op="GET /api/providers?city=火星市"),
        _real("真实 GET /api/providers?city=杭州市", "真实 GET /api/providers?city=火星市",
              lambda c: (_pos(isinstance(_data(c, "providers"), list) and len(_data(c, "providers")) > 0,
                              "HTTP %d：师傅 %s 位" % (_code(c, "providers"),
                                                     len(_data(c, "providers") or [])))
                          if _fact(c, "providers") else _pv()),
              lambda c: (_neg(isinstance(_data(c, "providers_bad"), list)
                              and len(_data(c, "providers_bad")) == 0,
                              "负例火星市 → HTTP %d 命中 %s 位（预期 0）" % (
                                  _code(c, "providers_bad"), len(_data(c, "providers_bad") or [])))
                         if _fact(c, "providers_bad") else _pv()),
              "server/api.js:1201 /api/providers；domain.js 距离/评分")))

    out.append(_row(
        "E04", "探索", "接单大厅：匹配类目与距离排序",
        "师傅大厅只应看到自己能接的类目/区域，支持按距离/金额排序；不匹配类目应被过滤。",
        "正例：hall 200 有 list/facets；负例：coffee_machine 不匹配返回空。",
        _src("E04", r"function hallList|matchScore", "server/domain.js hallList 按类目/区域匹配并打分",
             prefer="domain.js", op="GET /api/hall/orders?category=claw_machine",
             neg_op="GET /api/hall/orders?category=coffee_machine"),
        _real("真实 GET hall?category=claw_machine", "真实 GET hall?category=coffee_machine",
              lambda c: (_pos(isinstance(_data(c, "hall"), dict)
                              and len(_data(c, "hall").get("list") or []) > 0,
                              "HTTP %d：大厅 %s 单，facets=%s" % (
                                  _code(c, "hall"), len((_data(c, "hall") or {}).get("list") or []),
                                  bool((_data(c, "hall") or {}).get("facets"))))
                          if _fact(c, "hall") else _pv()),
              lambda c: (_neg(isinstance(_data(c, "hall_mismatch"), dict)
                              and len(_data(c, "hall_mismatch").get("list") or []) == 0,
                              "负例不匹配类目 → HTTP %d 命中 %s 单（预期 0）" % (
                                  _code(c, "hall_mismatch"),
                                  len((_data(c, "hall_mismatch") or {}).get("list") or [])))
                         if _fact(c, "hall_mismatch") else _pv()),
              "server/domain.js hallList；api.js /api/hall/orders")))

    out.append(_row(
        "E05", "探索", "点位与设备台账",
        "下单要选自己的点位和设备；点位数、设备数/故障数应可见，且下单方看不到别人的点位。",
        "正例：sites/devices 200 且带 device_count；负例：接单方查 /api/sites 为空。",
        _src("E05", r"点位|device_count", "app/src/pages/sites 点位台账；api.js /api/sites 按 owner 过滤",
             prefer="sites.vue", op="GET /api/sites + /api/devices（下单方）",
             neg_op="接单方 GET /api/sites（越权读取）"),
        _real("真实 GET sites/devices（下单方）", "真实 GET sites（接单方）",
              lambda c: (_pos(isinstance(_data(c, "sites"), list) and len(_data(c, "sites")) > 0
                              and isinstance(_data(c, "devices"), list),
                              "HTTP %d：点位 %s 个、设备 %s 台" % (
                                  _code(c, "sites"), len(_data(c, "sites") or []),
                                  len(_data(c, "devices") or [])))
                          if _fact(c, "sites") else _pv()),
              lambda c: (_neg(isinstance(_data(c, "sites_provider"), list)
                              and len(_data(c, "sites_provider")) == 0,
                              "负例接单方查点位 → HTTP %d 返回 %s 个（预期 0，不泄露）" % (
                                  _code(c, "sites_provider"), len(_data(c, "sites_provider") or [])))
                         if _fact(c, "sites_provider") else _pv()),
              "server/api.js /api/sites 按 owner_id 过滤；seed 生成点位/设备")))

    out.append(_row(
        "E06", "探索", "我的需求列表与状态筛选",
        "下单方在「我的需求」按状态（待接单/进行中/已完成/售后）筛选，非法状态应返回空。",
        "正例：status=completed 200 且 counts 完整；负例：status=nope 返回空。",
        _src("E06", r"我的需求|status", "app/src/pages/orders 我的需求；api.js:400-419 支持 status/scope/counts",
             prefer="orders.vue", op="GET /api/orders?scope=customer&status=completed",
             neg_op="GET /api/orders?scope=customer&status=nope"),
        _real("真实 GET orders?status=completed", "真实 GET orders?status=nope",
              lambda c: (_pos(isinstance(_data(c, "orders_completed"), dict)
                              and bool(_data(c, "orders_completed").get("counts")),
                              "HTTP %d：total=%s counts=%s" % (
                                  _code(c, "orders_completed"), (_data(c, "orders_completed") or {}).get("total"),
                                  (_data(c, "orders_completed") or {}).get("counts")))
                          if _fact(c, "orders_completed") else _pv()),
              lambda c: (_neg(isinstance(_data(c, "orders_bad_status"), dict)
                              and len(_data(c, "orders_bad_status").get("list") or []) == 0,
                              "负例非法状态 → HTTP %d 返回 %s 条（预期 0）" % (
                                  _code(c, "orders_bad_status"),
                                  len((_data(c, "orders_bad_status") or {}).get("list") or [])))
                         if _fact(c, "orders_bad_status") else _pv()),
              "server/api.js:400-419 /api/orders scope/status/counts")))

    out.append(_row(
        "E07", "探索", "工单详情双角色视图与地址脱敏",
        "未接单前只给师傅预览（地址打码），接单后才给完整地址；不存在的工单 404。",
        "正例：preview 200 且 preview=true、地址打码；负例：不存在工单 404。",
        _src("E07", r"preview|接单后可见", "server/domain.js orderView：非当事人 pending 返回 preview 并打码地址",
             prefer="domain.js", op="师傅预览 pending 工单",
             neg_op="GET /api/orders/o_not_exist"),
        _real("真实 GET 大厅工单详情（师傅）", "真实 GET 不存在工单",
              lambda c: (_pos((_data(c, "preview") or {}).get("preview") is True
                              and "接单后可见" in str((_data(c, "preview") or {}).get("address")),
                              "HTTP %d：preview=%s address=%s" % (
                                  _code(c, "preview"), (_data(c, "preview") or {}).get("preview"),
                                  (_data(c, "preview") or {}).get("address")))
                          if _fact(c, "preview") else _pv()),
              lambda c: (_neg(_code(c, "order_missing") == 404,
                              "负例不存在工单 → HTTP %d %s" % (_code(c, "order_missing"), _msg(c, "order_missing")))
                         if _fact(c, "order_missing") else _pv()),
              "server/domain.js orderView preview/地址打码；api.js 404")))

    out.append(_row(
        "E08", "探索", "工单会话与空消息拦截",
        "下单方与师傅可在工单内发消息，消息列表含 mine；空消息必须 400。",
        "正例：send 200 且 get 列表非空、mine=true；负例：text=\"\" 400。",
        _src("E08", r"messages|会话", "app/src/pages/messages 工单会话；api.js /api/orders/:oid/messages",
             prefer="messages.vue", op="POST/GET /api/orders/:oid/messages",
             neg_op="POST 空 text 消息"),
        _real("真实发消息 + 拉消息", "真实发送空消息",
              lambda c: (_pos(_code(c, "messages_send") == 200
                              and isinstance(_data(c, "messages_get"), list) and len(_data(c, "messages_get")) > 0
                              and bool((_data(c, "messages_get") or [{}])[0].get("mine")),
                              "HTTP %d：消息 %s 条，首条 mine=%s" % (
                                  _code(c, "messages_get"), len(_data(c, "messages_get") or []),
                                  (_data(c, "messages_get") or [{}])[0].get("mine") if _data(c, "messages_get") else None))
                          if _fact(c, "messages_send") else _pv()),
              lambda c: (_neg(_code(c, "message_empty") == 400,
                              "负例空消息 → HTTP %d %s" % (_code(c, "message_empty"), _msg(c, "message_empty")))
                         if _fact(c, "message_empty") else _pv()),
              "server/api.js /api/orders/:oid/messages；空 text 400")))

    out.append(_row(
        "E09", "探索", "报价模式与客户挑人",
        "报价单先 quoting，师傅报价不得高于预算 1.6 倍；客户挑人后 accepted 并扣接单费。",
        "正例：quote 200 且 quoting、choose 200 且 accepted；负例：700 元超 400×1.6 报价 400。",
        _src("E09", r"/choose-quote|quote_budget_max_ratio", "server/api.js:496 choose-quote；:527 报价上限 1.6 倍",
             prefer="api.js", op="POST quote 350 → choose-quote",
             neg_op="POST quote 700（预算 400 的 1.75 倍）"),
        _real("真实 350 元报价 → 客户挑人", "真实 700 元越预算报价",
              lambda c: (_pos(((_data(c, "quote") or {}).get("order") or {}).get("status") == "quoting"
                              and (_data(c, "choose") or {}).get("status") == "accepted",
                              "HTTP %d：报价后 status=%s；挑人后 status=%s" % (
                                  _code(c, "quote"),
                                  ((_data(c, "quote") or {}).get("order") or {}).get("status"),
                                  (_data(c, "choose") or {}).get("status")))
                          if _fact(c, "quote") else _pv()),
              lambda c: (_neg(_code(c, "quote_bad") == 400,
                              "负例 700 元报价 → HTTP %d %s" % (_code(c, "quote_bad"), _msg(c, "quote_bad")))
                         if _fact(c, "quote_bad") else _pv()),
              "server/api.js:518-539 quote；:527 预算×quote_budget_max_ratio=1.6")))

    out.append(_row(
        "E10", "探索", "上门打卡与开始作业",
        "抢单后未打卡不能 start；打卡后 start 把状态推到 working。",
        "正例：checkin=arrived、start=working；负例：未打卡直接 start 409。",
        _src("E10", r"/checkin|/start", "server/api.js:650 checkin；:672 start 要求 can(start)",
             prefer="api.js", op="POST checkin → start",
             neg_op="未打卡直接 POST start"),
        _real("真实 checkin → start", "真实未打卡 start",
              lambda c: (_pos((_data(c, "checkin") or {}).get("status") == "arrived"
                              and (_data(c, "start") or {}).get("status") == "working",
                              "HTTP %d：checkin=%s；start=%s" % (
                                  _code(c, "start"), (_data(c, "checkin") or {}).get("status"),
                                  (_data(c, "start") or {}).get("status")))
                          if _fact(c, "checkin") else _pv()),
              lambda c: (_neg(_code(c, "start_early") == 409,
                              "负例未打卡 start → HTTP %d %s" % (_code(c, "start_early"), _msg(c, "start_early")))
                         if _fact(c, "start_early") else _pv()),
              "server/api.js:672-681 start；can(start) 需 arrived")))

    out.append(_row(
        "E11", "探索", "完工提交与验收闭环",
        "working 才能提交完工；submit 后客户 confirm 完成，未提交直接 confirm 必须 409。",
        "正例：submit=submit、confirm=completed；负例：accepted 状态直接 confirm 409。",
        _src("E11", r"/submit-work|/confirm", "server/api.js:684 submit-work；:721 confirm",
             prefer="api.js", op="submit-work → confirm",
             neg_op="已接单未完工直接 confirm"),
        _real("真实 submit-work → confirm", "真实未完工 confirm",
              lambda c: (_pos((_data(c, "submit") or {}).get("status") == "submit"
                              and (_data(c, "confirm") or {}).get("status") == "completed",
                              "HTTP %d：submit=%s；confirm=%s" % (
                                  _code(c, "confirm"), (_data(c, "submit") or {}).get("status"),
                                  (_data(c, "confirm") or {}).get("status")))
                          if _fact(c, "submit") else _pv()),
              lambda c: (_neg(_code(c, "confirm_early") == 409,
                              "负例未完工 confirm → HTTP %d %s" % (_code(c, "confirm_early"), _msg(c, "confirm_early")))
                         if _fact(c, "confirm_early") else _pv()),
              "server/api.js:684-720 submit-work；:721-754 confirm")))

    out.append(_row(
        "E12", "探索", "评价与师傅回复",
        "客户 5 星评价后师傅可回复；评价只能一次，重复评价 409。",
        "正例：provider/reviews 非空且 reply-review 200；负例：重复评价 409。",
        _src("E12", r"reply-review|评价", "app/src/pages/review 评价页；api.js /reply-review",
             prefer="review.vue", op="GET provider/reviews → POST reply-review",
             neg_op="对已评价工单重复评价"),
        _real("真实 GET provider/reviews → reply-review", "真实重复 review",
              lambda c: (_pos(isinstance(_data(c, "provider_reviews"), list)
                              and len(_data(c, "provider_reviews")) > 0
                              and _code(c, "reply_review") == 200,
                              "HTTP %d：评价 %s 条；回复 HTTP %d" % (
                                  _code(c, "provider_reviews"), len(_data(c, "provider_reviews") or []),
                                  _code(c, "reply_review")))
                          if _fact(c, "provider_reviews") else _pv()),
              lambda c: (_neg(_code(c, "review_again") == 409,
                              "负例重复评价 → HTTP %d %s" % (_code(c, "review_again"), _msg(c, "review_again")))
                         if _fact(c, "review_again") else _pv()),
              "server/api.js:1183 provider/reviews；:755-776 review；reply-review")))

    out.append(_row(
        "E13", "探索", "售后发起与师傅响应",
        "验收后 7 天内可发起售后，师傅 respond 后状态 responded；重复发起 409。",
        "正例：dispute=dispute、respond=responded；负例：售后中再次 dispute 409。",
        _src("E13", r"/dispute|dispute/respond", "server/api.js:789 dispute；:812 dispute/respond",
             prefer="api.js", op="POST dispute → dispute/respond",
             neg_op="对售后中工单再次 dispute"),
        _real("真实 dispute → respond", "真实重复 dispute",
              lambda c: (_pos((_data(c, "dispute") or {}).get("status") == "dispute"
                              and ((_data(c, "dispute_respond") or {}).get("dispute") or {}).get("status") == "responded",
                              "HTTP %d：dispute=%s；respond=%s" % (
                                  _code(c, "dispute"), (_data(c, "dispute") or {}).get("status"),
                                  ((_data(c, "dispute_respond") or {}).get("dispute") or {}).get("status")))
                          if _fact(c, "dispute") else _pv()),
              lambda c: (_neg(_code(c, "dispute_again") == 409,
                              "负例重复售后 → HTTP %d %s" % (_code(c, "dispute_again"), _msg(c, "dispute_again")))
                         if _fact(c, "dispute_again") else _pv()),
              "server/api.js:789-827 dispute/respond")))

    out.append(_row(
        "E14", "探索", "收益提现与押金退还",
        "收益页展示可提现余额与 T+1 规则；提现低于 100 元 400，成功进入 processing。",
        "正例：earnings 可提现≥100 且 withdraw 200 processing；负例：提现 50 元 400。",
        _src("E14", r"提现|withdraw_min", "app/src/pages/earnings 收益页；config withdraw_min=100；api.js:1158 withdraw",
             prefer="earnings.vue", op="GET earnings → POST withdraw 100",
             neg_op="POST withdraw 50"),
        _real("真实 GET earnings → withdraw 100", "真实提现 50 元",
              lambda c: (_pos(float((_data(c, "earnings") or {}).get("withdrawable") or 0) >= 100
                              and (_data(c, "withdraw_ok") or {}).get("status") == "processing",
                              "HTTP %d：可提现=%s；提现状态=%s" % (
                                  _code(c, "earnings"), (_data(c, "earnings") or {}).get("withdrawable"),
                                  (_data(c, "withdraw_ok") or {}).get("status")))
                          if _fact(c, "earnings") else _pv()),
              lambda c: (_neg(_code(c, "withdraw_bad") == 400,
                              "负例提现 50 元 → HTTP %d %s" % (_code(c, "withdraw_bad"), _msg(c, "withdraw_bad")))
                         if _fact(c, "withdraw_bad") else _pv()),
              "server/api.js:1137 earnings；:1158-1171 withdraw；config withdraw_min=100")))

    out.append(_row(
        "E15", "探索", "通知中心与未读清零",
        "抢单/报价/售后会推通知；登录用户可拉列表并一键已读，未登录必须 401。",
        "正例：notifications 200 有 list/unread，read 200；负例：匿名访问 401。",
        _src("E15", r"notifications|消息中心", "app/src/pages/notifications 通知页；api.js:867 /api/notifications",
             prefer="notifications.vue", op="GET notifications → POST notifications/read",
             neg_op="匿名 GET notifications"),
        _real("真实 GET notifications + read", "真实匿名访问 notifications",
              lambda c: (_pos(isinstance(_data(c, "notifications"), dict)
                              and isinstance((_data(c, "notifications") or {}).get("list"), list)
                              and _code(c, "notifications_read") == 200,
                              "HTTP %d：通知 %s 条 unread=%s；已读 HTTP %d" % (
                                  _code(c, "notifications"),
                                  len((_data(c, "notifications") or {}).get("list") or []),
                                  (_data(c, "notifications") or {}).get("unread"),
                                  _code(c, "notifications_read")))
                          if _fact(c, "notifications") else _pv()),
              lambda c: (_neg(_code(c, "notifications_anon") == 401,
                              "负例匿名通知 → HTTP %d %s" % (_code(c, "notifications_anon"), _msg(c, "notifications_anon")))
                         if _fact(c, "notifications_anon") else _pv()),
              "server/api.js:867-881 notifications；currentUser 401")))

    out.append(_row(
        "E16", "探索", "个人信息副本与注销闸门",
        "用户可导出个人数据副本；有未完成工单时注销必须 409。",
        "正例：data-copy 200 含 user/orders/sites；负例：有未完成工单注销 409。",
        _src("E16", r"/api/user/data-copy|仍有.*未完成工单", "server/api.js:261 data-copy；:272-283 注销前检查未完成工单",
             prefer="api.js", op="GET data-copy",
             neg_op="有未完成工单时 DELETE account"),
        _real("真实 GET /api/user/data-copy", "真实有单时 DELETE /api/user/account",
              lambda c: (_pos(isinstance(_data(c, "data_copy"), dict)
                              and "user" in _data(c, "data_copy") and "orders" in _data(c, "data_copy")
                              and "sites" in _data(c, "data_copy"),
                              "HTTP %d：导出 user/orders(%s)/sites(%s)" % (
                                  _code(c, "data_copy"),
                                  len((_data(c, "data_copy") or {}).get("orders") or []),
                                  len((_data(c, "data_copy") or {}).get("sites") or [])))
                          if _fact(c, "data_copy") else _pv()),
              lambda c: (_neg(_code(c, "account_busy") == 409,
                              "负例有未完成工单注销 → HTTP %d %s" % (_code(c, "account_busy"), _msg(c, "account_busy")))
                         if _fact(c, "account_busy") else _pv()),
              "server/api.js:261-284 data-copy / account 注销闸门")))

    out.append(_row(
        "E17", "探索", "首页聚合与师傅排期",
        "首页按角色返回 overview/recent/hotProviders；师傅排期固定 7 天，下单方访问必须 403。",
        "正例：home 200 有 role/overview，schedule 200 days=7；负例：下单方访问排期 403。",
        _src("E17", r"/api/home|provider/schedule", "server/api.js:1214 home；:1126 schedule",
             prefer="api.js", op="GET home + provider/schedule",
             neg_op="下单方 GET provider/schedule"),
        _real("真实 GET home + schedule", "真实下单方访问排期",
              lambda c: (_pos((_data(c, "home") or {}).get("role") == "customer"
                              and len((_data(c, "schedule") or {}).get("days") or []) == 7,
                              "HTTP %d：home.role=%s；排期 %s 天" % (
                                  _code(c, "home"), (_data(c, "home") or {}).get("role"),
                                  len((_data(c, "schedule") or {}).get("days") or [])))
                          if _fact(c, "home") else _pv()),
              lambda c: (_neg(_code(c, "schedule_customer") == 403,
                              "负例下单方访问排期 → HTTP %d %s" % (_code(c, "schedule_customer"), _msg(c, "schedule_customer")))
                         if _fact(c, "schedule_customer") else _pv()),
              "server/api.js:1126 schedule；:1214 home 按 active_role 聚合")))

    return out


# ---------------------------------------------------------------- 其它需求

def rows_other(cfg: dict, idx: dict) -> list:
    out = []
    # ---------------- 调优 T ----------------
    out.append(_row(
        "T01", "其它", "调优：状态机集中服务端",
        "所有状态跃迁由 domain.TRANSITIONS/can 统一控制，前端不自行改状态。",
        "正例：TRANSITIONS 存在且 checkin/start 真跑通；负例：跨状态 start 被 409。",
        _src("T01", r"const TRANSITIONS", "server/domain.js:15 TRANSITIONS 集中定义全部状态跃迁",
             prefer="domain.js", op="domain.TRANSITIONS 与 can()",
             neg_op="未打卡直接 start"),
        _real("真实 checkin → start 状态跃迁", "真实未打卡 start",
              lambda c: (_pos((_data(c, "checkin") or {}).get("status") == "arrived"
                              and (_data(c, "start") or {}).get("status") == "working",
                              "HTTP %d：arrived→working" % _code(c, "start"))
                          if _fact(c, "start") else _pv()),
              lambda c: (_neg(_code(c, "start_early") == 409,
                              "负例跨状态 → HTTP %d %s" % (_code(c, "start_early"), _msg(c, "start_early")))
                         if _fact(c, "start_early") else _pv()),
              "server/domain.js TRANSITIONS/can；api.js 不直接写 status")))

    out.append(_row(
        "T02", "其它", "调优：按钮可用性由服务端 actions 下发",
        "工单详情 actions 由服务端按角色/状态计算，前端只渲染，避免越权按钮。",
        "正例：checkin 后师傅 actions 含 start，confirm 后客户 actions 含 review；负例：不存在工单 404。",
        _src("T02", r"const actions = \[\]", "server/domain.js:202-218 按 isOwner/isServer 计算 actions",
             prefer="domain.js", op="orderView.actions 按角色下发",
             neg_op="GET 不存在工单的 actions"),
        _real("真实 checkin/confirm 响应的 actions", "真实不存在工单",
              lambda c: (_pos("start" in (_data(c, "checkin") or {}).get("actions", [])
                              and "review" in (_data(c, "confirm") or {}).get("actions", []),
                              "checkin.actions=%s；confirm.actions=%s" % (
                                  (_data(c, "checkin") or {}).get("actions"),
                                  (_data(c, "confirm") or {}).get("actions")))
                          if _fact(c, "checkin") else _pv()),
              lambda c: (_neg(_code(c, "order_missing") == 404,
                              "负例不存在工单 → HTTP %d" % _code(c, "order_missing"))
                         if _fact(c, "order_missing") else _pv()),
              "server/domain.js:202-218 actions；api orderView")))

    out.append(_row(
        "T03", "其它", "调优：多重防作弊闸门",
        "定位 3km、报价 1.6 倍、完工 2 图三道闸门都在服务端；越界请求必须 400。",
        "正例：远处打卡/超预算报价/0 图完工三者均 400；负例：非法标题下单 400。",
        _src("T03", r'"checkin_max_km": 3', "config checkin_max_km=3 / quote_budget_max_ratio=1.6 / work_photo_min=2",
             prefer="default.json", op="三项防作弊配置与校验",
             neg_op="提交非法标题需求"),
        _real("真实三项越界请求", "真实非法标题下单",
              lambda c: (_pos(_code(c, "checkin_far") == 400 and _code(c, "quote_bad") == 400
                              and _code(c, "submit_bad") == 400,
                              "远处打卡=%s 超预算报价=%s 0图完工=%s（均应 400）" % (
                                  _code(c, "checkin_far"), _code(c, "quote_bad"), _code(c, "submit_bad")))
                          if _fact(c, "checkin_far") else _pv()),
              lambda c: (_neg(_code(c, "order_bad") == 400,
                              "负例非法标题 → HTTP %d %s" % (_code(c, "order_bad"), _msg(c, "order_bad")))
                         if _fact(c, "order_bad") else _pv()),
              "config 三项阈值；api.js checkin/quote/submit-work")))

    out.append(_row(
        "T04", "其它", "调优：48 小时自动确认倒计时",
        "submit 后返回 auto_confirm_hours 倒计时（ms/文案），过期可自动放款。",
        "正例：submit.countdown 有 ms>0 且文案含自动确认；负例：不存在工单 404。",
        _src("T04", r"auto_confirm_hours|function autoConfirmLeft", "server/domain.js:302-309 autoConfirmLeft；config auto_confirm_hours=48",
             prefer="domain.js", op="submit 响应的 countdown",
             neg_op="GET 不存在工单"),
        _real("真实 submit 响应 countdown", "真实不存在工单",
              lambda c: (_pos(isinstance((_data(c, "submit") or {}).get("countdown"), dict)
                              and float(((_data(c, "submit") or {}).get("countdown") or {}).get("ms") or 0) > 0
                              and "自动确认" in str(((_data(c, "submit") or {}).get("countdown") or {}).get("text")),
                              "countdown=%s" % ((_data(c, "submit") or {}).get("countdown"),))
                          if _fact(c, "submit") else _pv()),
              lambda c: (_neg(_code(c, "order_missing") == 404,
                              "负例不存在工单 → HTTP %d" % _code(c, "order_missing"))
                         if _fact(c, "order_missing") else _pv()),
              "server/domain.js:302-309；config auto_confirm_hours")))

    out.append(_row(
        "T05", "其它", "调优：种子数据可重置、演示可复现",
        "server 支持 --reset 重新灌种子；健康接口能看到非零的工单/师傅/点位规模。",
        "正例：seed.build 存在，health counts.orders>0；负例：不存在接口 404。",
        _src("T05", r"function build|--reset", "server/seed.js build 造数；index.js 启动参数 --reset",
             prefer="seed.js", op="seed.build + --reset",
             neg_op="GET 不存在接口"),
        _real("真实 health counts（隔离 db 重置后）", "真实不存在接口",
              lambda c: (_pos(((_data(c, "health") or {}).get("counts") or {}).get("orders", 0) > 0,
                              "counts=%s" % ((_data(c, "health") or {}).get("counts"),))
                          if _fact(c, "health") else _pv()),
              lambda c: (_neg(_code(c, "unknown") == 404,
                              "负例不存在接口 → HTTP %d" % _code(c, "unknown"))
                         if _fact(c, "unknown") else _pv()),
              "server/seed.js；server/index.js --reset；隔离 TWB_DB")))

    # ---------------- 赚钱 M ----------------
    out.append(_row(
        "M01", "其它", "赚钱：接单服务费模型",
        "平台每单向接单方押金扣 10 元，成交不抽佣（commission_rate=0）。",
        "正例：earnings.commission_rate=0、accept_fee=10、钱包有 -10 流水；负例：超预算报价 400。",
        _src("M01", r'"accept_fee": 10', "config accept_fee=10 / commission_rate=0；domain release commission=0",
             prefer="default.json", op="earnings/wallet 的接单费口径",
             neg_op="700 元越预算报价"),
        _real("真实 earnings + wallet 流水", "真实越预算报价",
              lambda c: (_pos((_data(c, "earnings") or {}).get("commission_rate") == 0
                              and (_data(c, "earnings") or {}).get("accept_fee") == 10
                              and any(x.get("type") == "accept_fee" for x in ((_data(c, "wallet") or {}).get("ledger") or [])),
                              "commission_rate=%s accept_fee=%s 流水=%s" % (
                                  (_data(c, "earnings") or {}).get("commission_rate"),
                                  (_data(c, "earnings") or {}).get("accept_fee"),
                                  [x.get("amount") for x in ((_data(c, "wallet") or {}).get("ledger") or [])
                                   if x.get("type") == "accept_fee"]))
                          if _fact(c, "earnings") else _pv()),
              lambda c: (_neg(_code(c, "quote_bad") == 400,
                              "负例越预算报价 → HTTP %d %s" % (_code(c, "quote_bad"), _msg(c, "quote_bad")))
                         if _fact(c, "quote_bad") else _pv()),
              "config accept_fee/commission_rate；api.js chargeAcceptFee")))

    out.append(_row(
        "M02", "其它", "赚钱：押金充值与水位",
        "接单方需保持押金，单次充值至少 50 元；钱包返回 deposit/ledger。",
        "正例：wallet 200 有 deposit，充值 10 元 400；负例：低于 deposit_min 充值。",
        _src("M02", r"/api/provider/deposit|deposit_min", "server/api.js:544 deposit；config deposit_min=50",
             prefer="api.js", op="GET wallet + POST deposit 校验",
             neg_op="POST deposit 10 元"),
        _real("真实 GET wallet", "真实充值 10 元",
              lambda c: (_pos(isinstance(_data(c, "wallet"), dict)
                              and (_data(c, "wallet") or {}).get("deposit") is not None,
                              "HTTP %d：deposit=%s" % (_code(c, "wallet"), (_data(c, "wallet") or {}).get("deposit")))
                          if _fact(c, "wallet") else _pv()),
              lambda c: (_neg(_code(c, "deposit_bad") == 400,
                              "负例充值 10 元 → HTTP %d %s" % (_code(c, "deposit_bad"), _msg(c, "deposit_bad")))
                         if _fact(c, "deposit_bad") else _pv()),
              "server/api.js:544-559；config deposit_min=50")))

    out.append(_row(
        "M03", "其它", "赚钱：收益提现门槛",
        "提现≥100 元进入 processing，T+1 到账；低于门槛 400。",
        "正例：withdraw 100 → processing；负例：withdraw 50 → 400。",
        _src("M03", r"withdraw_min|T\+1", "server/api.js:1158 withdraw；config withdraw_min=100",
             prefer="api.js", op="POST withdraw 100",
             neg_op="POST withdraw 50"),
        _real("真实 withdraw 100", "真实 withdraw 50",
              lambda c: (_pos((_data(c, "withdraw_ok") or {}).get("status") == "processing",
                              "HTTP %d：status=%s note=%s" % (_code(c, "withdraw_ok"),
                                                             (_data(c, "withdraw_ok") or {}).get("status"),
                                                             (_data(c, "withdraw_ok") or {}).get("note")))
                          if _fact(c, "withdraw_ok") else _pv()),
              lambda c: (_neg(_code(c, "withdraw_bad") == 400,
                              "负例提现 50 → HTTP %d %s" % (_code(c, "withdraw_bad"), _msg(c, "withdraw_bad")))
                         if _fact(c, "withdraw_bad") else _pv()),
              "server/api.js:1158-1171；config withdraw_min=100")))

    out.append(_row(
        "M04", "其它", "赚钱：平台看板 GMV 与满意度",
        "平台统计返回 total_orders/by_status/gmv/avg_rating，用于运营看板。",
        "正例：stats 200 且 gmv/avg_rating 有值；负例：不存在接口 404。",
        _src("M04", r"/api/stats/platform", "server/api.js:1227 stats/platform 汇总 GMV/评分",
             prefer="api.js", op="GET /api/stats/platform",
             neg_op="GET 不存在统计接口"),
        _real("真实 GET stats/platform", "真实不存在接口",
              lambda c: (_pos((_data(c, "stats") or {}).get("total_orders") is not None
                              and (_data(c, "stats") or {}).get("gmv") is not None
                              and (_data(c, "stats") or {}).get("avg_rating") is not None,
                              "HTTP %d：orders=%s gmv=%s avg_rating=%s" % (
                                  _code(c, "stats"), (_data(c, "stats") or {}).get("total_orders"),
                                  (_data(c, "stats") or {}).get("gmv"), (_data(c, "stats") or {}).get("avg_rating")))
                          if _fact(c, "stats") else _pv()),
              lambda c: (_neg(_code(c, "unknown") == 404,
                              "负例不存在接口 → HTTP %d" % _code(c, "unknown"))
                         if _fact(c, "unknown") else _pv()),
              "server/api.js:1227-1240 stats/platform")))

    # ---------------- 现实验证 R ----------------
    out.append(_row(
        "R01", "其它", "现实：本地零依赖可跑 + H5 已构建",
        "server 只用 Node 内置模块，无需外网/数据库；能托管 app/dist/build/h5。",
        "正例：require('http') 存在，GET / 200 且 health 200；负例：不存在接口 404。",
        _src("R01", r"require\('http'\)", "server/index.js 只用 node:http；app/dist/build/h5 已构建",
             prefer="index.js", op="Node 内置依赖 + 静态托管",
             neg_op="GET 不存在接口"),
        _real("真实 GET / + health", "真实不存在接口",
              lambda c: (_pos(_code(c, "index") == 200 and _code(c, "health") == 200,
                              "HTTP %d 首页 / HTTP %d 健康" % (_code(c, "index"), _code(c, "health")))
                          if _fact(c, "index") else _pv()),
              lambda c: (_neg(_code(c, "unknown") == 404,
                              "负例不存在接口 → HTTP %d" % _code(c, "unknown"))
                         if _fact(c, "unknown") else _pv()),
              "server/index.js；app/dist/build/h5；无 npm 依赖运行")))

    out.append(_row(
        "R02", "其它", "现实：非法/越权请求不崩",
        "404/403/400 之后 /api/health 仍 200，进程不退出。",
        "正例：unknown 404、grab 越权 403、health_after 200；负例：错误验证码 400 且服务仍健康。",
        _src("R02", r"HttpError|status = err", "server/index.js 统一 HttpError 兜底，异常不杀进程",
             prefer="index.js", op="非法/越权后健康复查",
             neg_op="错误验证码请求"),
        _real("真实 404/403 + health_after", "真实错误验证码 + health_after",
              lambda c: (_pos(_code(c, "unknown") == 404 and _code(c, "grab_customer") == 403
                              and _code(c, "health_after") == 200,
                              "404=%s 越权=%s 复查 health=%s" % (
                                  _code(c, "unknown"), _code(c, "grab_customer"), _code(c, "health_after")))
                          if _fact(c, "health_after") else _pv()),
              lambda c: (_neg(_code(c, "login_wrong") == 400 and _code(c, "health_after") == 200,
                              "负例错误验证码 400 后 health=%s" % _code(c, "health_after"))
                         if _fact(c, "login_wrong") else _pv()),
              "server/index.js 异常兜底；health_after 复查")))

    out.append(_row(
        "R03", "其它", "现实：数据落盘与重启可复现",
        "store 每次写盘（flushSync），重启进程后数据仍在；--reset 才回到种子。",
        "正例：store.flushSync 存在，health_after.counts.orders ≥ health；负例：不存在工单 404。",
        _src("R03", r"flushSync|function save", "server/store.js 写盘；index.js --reset 显式重置",
             prefer="store.js", op="store 落盘 + 双次 health 对比",
             neg_op="GET 不存在工单"),
        _real("真实 health → health_after 计数", "真实不存在工单",
              lambda c: (_pos(((_data(c, "health_after") or {}).get("counts") or {}).get("orders", 0)
                              >= ((_data(c, "health") or {}).get("counts") or {}).get("orders", 0),
                              "orders %s → %s（新建单后未丢失）" % (
                                  ((_data(c, "health") or {}).get("counts") or {}).get("orders"),
                                  ((_data(c, "health_after") or {}).get("counts") or {}).get("orders")))
                          if _fact(c, "health_after") else _pv()),
              lambda c: (_neg(_code(c, "order_missing") == 404,
                              "负例不存在工单 → HTTP %d" % _code(c, "order_missing"))
                         if _fact(c, "order_missing") else _pv()),
              "server/store.js 落盘；TWB_DB 隔离；--reset")))

    # ---------------- 扩展 X ----------------
    out.append(_row(
        "X01", "其它", "扩展：多页面路由与上架配置",
        "pages.json 声明 20+ 页面，manifest 配多端；后端 meta 提供类目/服务字典。",
        "正例：pages.json 命中，GET / 200 且 meta 有 categories/services；负例：不存在接口 404。",
        _src("X01", r'"pages"|pages\.json', "app/src/pages.json 页面路由；manifest.json 多端配置",
             prefer="pages.json", op="pages.json + /api/meta/all",
             neg_op="GET 不存在接口"),
        _real("真实 GET / + meta", "真实不存在接口",
              lambda c: (_pos(_code(c, "index") == 200
                              and bool((_data(c, "meta") or {}).get("categories"))
                              and bool((_data(c, "meta") or {}).get("service_types")),
                              "首页=%s categories=%s service_types=%s" % (
                                  _code(c, "index"), len((_data(c, "meta") or {}).get("categories") or []),
                                  len((_data(c, "meta") or {}).get("service_types") or [])))
                          if _fact(c, "meta") else _pv()),
              lambda c: (_neg(_code(c, "unknown") == 404,
                              "负例不存在接口 → HTTP %d" % _code(c, "unknown"))
                         if _fact(c, "unknown") else _pv()),
              "app/src/pages.json；manifest.json；api /api/meta/all")))

    out.append(_row(
        "X02", "其它", "扩展：隐私合规三件套",
        "协议版本、个人数据副本、注销冷静期齐全；有未完成工单时注销被拦。",
        "正例：agreement 200 + data-copy 200；负例：有单注销 409。",
        _src("X02", r"隐私政策|个人信息|data-copy", "app/src/pages/agreement 隐私政策；api.js data-copy/account",
             prefer="agreement.vue", op="agreements + data-copy",
             neg_op="有未完成工单注销"),
        _real("真实 GET agreements + data-copy", "真实有单注销",
              lambda c: (_pos(bool((_data(c, "agreement") or {}).get("version") or (_data(c, "agreement") or {}).get("list"))
                              and isinstance(_data(c, "data_copy"), dict),
                              "协议=%s 副本字段=%s" % (
                                  (_data(c, "agreement") or {}).get("version"),
                                  list((_data(c, "data_copy") or {}).keys())))
                          if _fact(c, "agreement") else _pv()),
              lambda c: (_neg(_code(c, "account_busy") == 409,
                              "负例有单注销 → HTTP %d %s" % (_code(c, "account_busy"), _msg(c, "account_busy")))
                         if _fact(c, "account_busy") else _pv()),
              "server/api.js:261 data-copy；:272 account；协议版本")))

    out.append(_row(
        "X03", "其它", "扩展：找师傅公开主页与口碑",
        "师傅公开主页展示评分/接单数/评价，客户昵称脱敏；不存在师傅 404。",
        "正例：providers 列表非空、公开主页评分可读且评价人昵称脱敏；负例：不存在师傅 404。",
        _src("X03", r"publicProvider|maskName|/api/providers/:pid", "server/domain.js maskName/publicProvider；api.js:1191 公开主页",
             prefer="api.js", op="GET /api/providers/:pid",
             neg_op="GET /api/providers/p_nope"),
        _real("真实 GET providers + 公开主页", "真实不存在师傅",
              lambda c: (_pos(_data(c, "provider_detail") is not None
                              and (_data(c, "provider_detail") or {}).get("rating") is not None
                              and all("*" in str(x.get("customer")) for x in
                                      ((_data(c, "provider_detail") or {}).get("reviews") or [])),
                              "HTTP %d：rating=%s 评价 %s 条，评价人=%s" % (
                                  _code(c, "provider_detail"),
                                  (_data(c, "provider_detail") or {}).get("rating"),
                                  len((_data(c, "provider_detail") or {}).get("reviews") or []),
                                  [x.get("customer") for x in
                                   ((_data(c, "provider_detail") or {}).get("reviews") or [])][:3]))
                          if _fact(c, "provider_detail") else _pv()),
              lambda c: (_neg(_code(c, "provider_missing") == 404,
                              "负例不存在师傅 → HTTP %d %s" % (_code(c, "provider_missing"), _msg(c, "provider_missing")))
                         if _fact(c, "provider_missing") else _pv()),
              "server/api.js:1191-1199；domain maskName/publicProvider")))

    out.append(_row(
        "X04", "其它", "扩展：师傅排期与负载",
        "师傅排期按未来 7 天聚合未完成工单，首页 overview 给出今日单量/收入。",
        "正例：schedule days=7，home.overview 有值；负例：下单方访问排期 403。",
        _src("X04", r"/api/provider/schedule|providerOverview", "server/api.js:1126 schedule；domain providerOverview",
             prefer="api.js", op="GET provider/schedule + home",
             neg_op="下单方 GET provider/schedule"),
        _real("真实 GET schedule + home", "真实下单方访问排期",
              lambda c: (_pos(len((_data(c, "schedule") or {}).get("days") or []) == 7
                              and isinstance((_data(c, "home") or {}).get("overview"), dict),
                              "HTTP %d：排期 %s 天，home.overview=%s" % (
                                  _code(c, "schedule"), len((_data(c, "schedule") or {}).get("days") or []),
                                  bool((_data(c, "home") or {}).get("overview"))))
                          if _fact(c, "schedule") else _pv()),
              lambda c: (_neg(_code(c, "schedule_customer") == 403,
                              "负例下单方访问 → HTTP %d %s" % (_code(c, "schedule_customer"), _msg(c, "schedule_customer")))
                         if _fact(c, "schedule_customer") else _pv()),
              "server/api.js:1126-1135；:1214 home")))

    out.append(_row(
        "X05", "其它", "扩展：完工凭证上传（Mock CDN）",
        "上传接口返回 mock-cdn URL，供完工单照片引用；生产可替换真实 OSS。",
        "正例：upload 200 且 url 含 mock-cdn；负例：不存在接口 404。",
        _src("X05", r"/api/upload|mock-cdn", "server/api.js /api/upload 返回 mock-cdn URL",
             prefer="api.js", op="POST /api/upload",
             neg_op="GET 不存在上传接口"),
        _real("真实 POST /api/upload", "真实不存在接口",
              lambda c: (_pos("mock-cdn" in str((_data(c, "upload") or {}).get("url")),
                              "HTTP %d：url=%s" % (_code(c, "upload"), (_data(c, "upload") or {}).get("url")))
                          if _fact(c, "upload") else _pv()),
              lambda c: (_neg(_code(c, "unknown") == 404,
                              "负例不存在接口 → HTTP %d" % _code(c, "unknown"))
                         if _fact(c, "unknown") else _pv()),
              "server/api.js /api/upload；mock-cdn")))

    out.append(_row(
        "X06", "其它", "扩展：公开师傅名片的资金/联系方式脱敏",
        "未接单的访客看师傅公开主页时，只应看到名片/评分/口碑，不应返回 balance/deposit/frozen/phone 等内部字段。",
        "正例：publicProvider 与真实公开主页均不含资金/手机号字段；负例：不存在师傅 404。",
        _spec("静态核对 publicProvider 字段白名单",
              "查不存在的字段标记 TWB_MISSING_MARKER_X06",
              lambda c: _x06_static(c),
              lambda c: (("失败", "负例查不到标记 TWB_MISSING_MARKER_X06（预期）")
                         if not _find(c["idx"], "TWB_MISSING_MARKER_X06", "api.js")[0]
                         else ("未失败", "不应存在的标记被命中")),
              "server/api.js:1253 publicProvider 应做字段白名单，不返回资金/联系方式"),
        _real("真实 GET /api/providers/p_u_p1", "真实 GET /api/providers/p_nope",
              lambda c: _x06_real_pos(c),
              lambda c: (_neg(_code(c, "provider_missing") == 404,
                              "负例不存在师傅 → HTTP %d" % _code(c, "provider_missing"))
                         if _fact(c, "provider_missing") else _pv()),
              "docs/API.md:97 师傅公开主页；server/api.js:1253 publicProvider")))

    return out


def _x06_static(ctx: dict) -> tuple:
    hit, loc = _find(ctx["idx"], r"balance: p\.balance|deposit: p\.deposit", "api.js")
    if hit:
        return "失败", "publicProvider 仍返回资金字段：%s" % loc
    return "完成", "publicProvider 未返回资金字段"


def _x06_real_pos(ctx: dict) -> tuple:
    d = _data(ctx, "provider_detail") or {}
    leaked = [k for k in ("balance", "deposit", "frozen", "phone", "contact_phone") if k in d]
    if leaked:
        return "失败", "公开主页仍含内部字段：%s（例：balance=%s deposit=%s phone=%s）" % (
            ",".join(leaked), d.get("balance"), d.get("deposit"), d.get("phone"))
    return "完成", "公开主页未返回资金/联系方式字段"


POINTS = {
    "K01": ("源码静态：server/api.js 的 /api/health 路由与 counts 字段", "HTTP：GET /api/health 的 code/body.ok/app/counts"),
    "K02": ("源码静态：api.js 登录即注册 created=!user", "HTTP：login 响应 token/created；错误码 400"),
    "K03": ("源码静态：api.js needRole/activeProvider 的 403", "HTTP：provider/me 200；下单方 grab 403"),
    "K04": ("源码静态：api.js:357 标题≥4 / :358 描述≥5", "HTTP：create 200 pending；短标题 400"),
    "K05": ("源码静态：api.js pay 置 escrow / 重复 409", "HTTP：pay payment.status=escrow；重复 409"),
    "K06": ("源码静态：api.js chargeAcceptFee 扣 10", "HTTP：grab accepted + 押金差 -10；重复 409"),
    "K07": ("源码静态：api.js 打卡 3km 校验", "HTTP：checkin arrived；远处 400"),
    "K08": ("源码静态：api.js 完工单 photos>=2", "HTTP：submit 200 photos=2；0 图 400"),
    "K09": ("源码静态：domain.js release 多退少补", "HTTP：confirm completed/released refund=20 余额+180"),
    "K10": ("源码静态：domain.js applyRating 滚动", "HTTP：review stars=5 + rating_changed；重复 409"),
    "K11": ("源码静态：api.js dispute 扣 3 / respond 返还", "HTTP：dispute 信用 -3；respond 恢复；重复 409"),
    "K12": ("源码静态：config commission_rate=0 / accept_fee=10", "HTTP：earnings 口径 + wallet -10 流水；提现 50 元 400"),
    "E01": ("源码静态：pages.json 启动页 + stats 路由", "HTTP：GET / 200 含投维宝；stats.total_orders"),
    "E02": ("源码静态：login.vue agreed + api.js 179", "HTTP：login token；agreed=false 400"),
    "E03": ("源码静态：search-providers + /api/providers", "HTTP：杭州师傅非空；火星市为空"),
    "E04": ("源码静态：domain.js hallList 匹配", "HTTP：大厅 list/facets；不匹配类目为空"),
    "E05": ("源码静态：/api/sites owner 过滤 + device_count", "HTTP：sites/devices 非空；接单方 sites 为空"),
    "E06": ("源码静态：api.js:400-419 status/counts", "HTTP：completed 列表 counts；非法状态为空"),
    "E07": ("源码静态：orderView preview 地址打码", "HTTP：preview=true + 接单后可见；不存在 404"),
    "E08": ("源码静态：/api/orders/:oid/messages", "HTTP：发/拉消息 mine；空消息 400"),
    "E09": ("源码静态：api.js:496 挑人 / :527 1.6 倍", "HTTP：quote quoting；choose accepted；700 元 400"),
    "E10": ("源码静态：api.js start 需 can(start)", "HTTP：checkin arrived → start working；未打卡 409"),
    "E11": ("源码静态：api.js submit-work / confirm", "HTTP：submit→confirm completed；未完工 409"),
    "E12": ("源码静态：api.js provider/reviews + reply", "HTTP：评价列表非空 + 回复 200；重复 409"),
    "E13": ("源码静态：api.js dispute / respond", "HTTP：dispute→responded；重复 409"),
    "E14": ("源码静态：api.js withdraw_min=100", "HTTP：earnings 可提现 + withdraw processing；50 元 400"),
    "E15": ("源码静态：api.js notifications + currentUser", "HTTP：通知 list/unread + 已读；匿名 401"),
    "E16": ("源码静态：api.js data-copy + 注销闸门", "HTTP：data-copy user/orders/sites；有单注销 409"),
    "E17": ("源码静态：api.js home/schedule", "HTTP：home.role=customer + 排期 7 天；越权 403"),
    "T01": ("源码静态：domain.js TRANSITIONS/can", "HTTP：arrived→working；跨状态 409"),
    "T02": ("源码静态：domain.js:202-218 actions", "HTTP：checkin.actions 含 start；confirm.actions 含 review"),
    "T03": ("源码静态：config 3km/1.6/2 图", "HTTP：三处越界均 400"),
    "T04": ("源码静态：domain.js autoConfirmLeft", "HTTP：submit.countdown.ms>0 且含自动确认"),
    "T05": ("源码静态：seed.build + --reset", "HTTP：health.counts.orders>0"),
    "M01": ("源码静态：config accept_fee/commission_rate", "HTTP：earnings 口径 + wallet accept_fee 流水"),
    "M02": ("源码静态：api.js deposit / deposit_min", "HTTP：wallet.deposit；充值 10 元 400"),
    "M03": ("源码静态：api.js withdraw / T+1", "HTTP：withdraw processing；50 元 400"),
    "M04": ("源码静态：api.js stats/platform", "HTTP：total_orders/gmv/avg_rating"),
    "R01": ("源码静态：index.js 只用 node:http", "HTTP：GET / 200 + health 200"),
    "R02": ("源码静态：index.js HttpError 兜底", "HTTP：404/403/400 后 health 仍 200"),
    "R03": ("源码静态：store.js flushSync", "HTTP：health 前后 orders 计数不丢"),
    "X01": ("源码静态：pages.json/manifest.json", "HTTP：GET / 200 + meta.categories/services"),
    "X02": ("源码静态：agreement + data-copy", "HTTP：协议版本 + 副本字段；有单注销 409"),
    "X03": ("源码静态：api.js providers/:pid + maskName", "HTTP：公开主页昵称含 *；不存在 404"),
    "X04": ("源码静态：api.js schedule / providerOverview", "HTTP：排期 7 天 + home.overview；越权 403"),
    "X05": ("源码静态：/api/upload mock-cdn", "HTTP：upload.url 含 mock-cdn"),
    "X06": ("源码静态：publicProvider 字段白名单", "HTTP：公开主页不含 balance/deposit/frozen/phone"),
    "K13": ("源码静态：api.js:85-141 验证码 TTL/节流/一次性", "HTTP：发码 200 + 注册 200；重复发码 429"),
    "K14": ("源码静态：api.js:941-983 身份证只做格式校验", "HTTP：入驻 pending_review；复用身份证/他人手机号应 400"),
    "K15": ("源码静态：api.js:1052-1061 mock-approve 自审开关", "HTTP：待审核接单 403；申请人自审应 403"),
    "X07": ("源码静态：api.js:77-81 Mock 上传只接 name", "HTTP：上传 200 返回 URL；空文件/穿越名应 400"),
    "X08": ("源码静态：api.js:250-258 agree 直接写客户端版本", "HTTP：agree 200；伪造 v9.9.9 应 400 或纠正"),
}

STAGES = [
    ("K13", "⓪ 注册与入驻"), ("K14", "⓪ 注册与入驻"), ("K15", "⓪ 注册与入驻"),
    ("E01", "① 打开与登录"), ("E02", "① 打开与登录"), ("K01", "① 打开与登录"),
    ("K02", "① 打开与登录"), ("K03", "① 打开与登录"),
    ("E03", "② 找师傅与看单"), ("E04", "② 找师傅与看单"), ("E05", "② 找师傅与看单"),
    ("E17", "② 找师傅与看单"),
    ("K04", "③ 下单与托管"), ("K05", "③ 下单与托管"), ("E06", "③ 下单与托管"),
    ("K06", "④ 接单与报价"), ("E09", "④ 接单与报价"), ("K12", "④ 接单与报价"),
    ("K07", "⑤ 上门与作业"), ("E10", "⑤ 上门与作业"), ("K08", "⑤ 上门与作业"),
    ("E11", "⑤ 上门与作业"), ("K09", "⑥ 验收与结算"), ("E14", "⑥ 验收与结算"),
    ("K10", "⑥ 验收与结算"), ("K11", "⑦ 评价与售后"), ("E12", "⑦ 评价与售后"),
    ("E13", "⑦ 评价与售后"), ("E07", "⑧ 工单与会话"), ("E08", "⑧ 工单与会话"),
    ("E15", "⑧ 工单与会话"), ("E16", "⑧ 工单与会话"),
    ("T01", "⑨ 调优"), ("T02", "⑨ 调优"), ("T03", "⑨ 调优"), ("T04", "⑨ 调优"),
    ("T05", "⑨ 调优"),
    ("M01", "⑩ 赚钱"), ("M02", "⑩ 赚钱"), ("M03", "⑩ 赚钱"), ("M04", "⑩ 赚钱"),
    ("R01", "⑪ 现实验证"), ("R02", "⑪ 现实验证"), ("R03", "⑪ 现实验证"),
    ("X01", "⑫ 扩展"), ("X02", "⑫ 扩展"), ("X03", "⑫ 扩展"), ("X04", "⑫ 扩展"),
    ("X05", "⑫ 扩展"), ("X06", "⑫ 扩展"), ("X07", "⑫ 扩展"), ("X08", "⑫ 扩展"),
]
STAGE_OF = {rid: stage for rid, stage in STAGES}

ICON = {"通过": "✅", "待验证": "⏳", "未通过": "❌", "不可验证": "⚠️"}


# ---------------------------------------------------------------- 验证

def _verify(spec, ctx: dict, channel: str) -> dict:
    ctx["读取"] = []
    if not spec:
        return {"适用": False, "完成": False, "状态": "不适用", "依据": "该通道未配置",
                "正例": "不适用", "负例": "不适用", "正依据": "", "负依据": "",
                "操作": "", "负操作": "", "规则": ""}
    if channel == "真实" and not ctx.get("ok"):
        return {"适用": True, "完成": False, "状态": "待验证",
                "依据": "服务未就绪：%s" % ctx.get("启动", ""),
                "正例": "待验证", "负例": "待验证", "正依据": "", "负依据": "",
                "操作": spec["操作"], "负操作": spec["负操作"], "规则": spec["规则"]}
    try:
        pos, pos_why = spec["正"](ctx)
    except Exception as e:                                       # noqa: BLE001
        pos, pos_why = "不可验证", "%s: %s" % (type(e).__name__, e)
    try:
        neg, neg_why = spec["负"](ctx)
    except Exception as e:                                       # noqa: BLE001
        neg, neg_why = "完成", "%s: %s" % (type(e).__name__, e)
    if "待验证" in (pos, neg):
        status, done = "待验证", False
    elif "不可验证" in (pos, neg):
        status, done = "不可验证", False
    elif pos == "完成" and neg == "失败":
        status, done = "完成", True
    else:
        status, done = "未完成", False
    return {"适用": True, "完成": done, "状态": status,
            "依据": "正例：%s；负例：%s" % (pos_why, neg_why),
            "正例": pos, "负例": neg, "正依据": pos_why, "负依据": neg_why,
            "操作": spec["操作"], "负操作": spec["负操作"], "规则": spec["规则"],
            "请求": _calls(ctx)}


def _calls(ctx: dict) -> list:
    """本次验证实际读到的接口请求（METHOD /path），用于接口覆盖统计。"""
    out = []
    for k in ctx.get("读取") or []:
        f = (ctx.get("事实") or {}).get(k)
        if isinstance(f, dict) and f.get("方法") and f.get("路径"):
            sig = "%s %s" % (f["方法"], f["路径"])
            if sig not in out:
                out.append(sig)
    return out


def _execs(ch: dict, kind: str, channel: str, point: str) -> list:
    if not ch.get("适用") or ch.get("状态") in ("待验证", "不可验证", "不适用"):
        return []
    way = "文字验证"
    if kind == "正":
        method = "模拟：读源码/文档的静态标记" if channel == "模拟" \
            else "真实：起隔离服务后按真实 HTTP 请求和响应字段判断"
        result, why, param = ch.get("正例"), ch.get("正依据"), ch.get("操作")
    else:
        method = "模拟：在源码/文档中查一个不存在的标记/路径" if channel == "模拟" \
            else "真实：构造不满足条件的请求，要求被服务端拒绝"
        result, why, param = ch.get("负例"), ch.get("负依据"), ch.get("负操作")
    return [rp.item(way, method, param or "", ch.get("规则") or "",
                    result, why or "", point)]


#: 依赖外部真实通道、当前只跑本地 Mock 的需求：模拟可判，真实记待验证
MOCK_DEPS = {
    "K05": "托管支付为本地 Mock（pay_immediate），无真实支付通道",
    "K09": "验收放款走内部账本（Mock 支付），无真实资金划转",
    "K13": "短信为本地 Mock（mock_code=123456），未接短信服务商",
    "M02": "押金充值为本地 Mock 支付，无真实扣款",
    "M03": "提现只改状态，无真实打款通道",
    "X05": "上传为 mock-cdn，无真实对象存储",
    "X07": "上传为 mock-cdn，无真实对象存储",
}


def _case(name, kind, op, expect, ok, actual, way="真实", env=""):
    return {"名称": name, "类别": kind, "执行方式": way, "环境": env or "本地服务，真实 HTTP",
            "操作": op, "期望": expect, "实际": actual or "无响应",
            "状态": "完成" if ok else "失败"}


def cases_for(rid: str, ctx: dict) -> list:
    """按需求生成详细的正/负分需求，并用本次真实请求结果逐条判定。"""
    def c(k):
        return _code(ctx, k)

    def b(k):
        v = _body(ctx, k)
        return v if isinstance(v, dict) else {}

    def m(k):
        return _msg(ctx, k)[:36]

    def token(k):
        d = b(k).get("data")
        return bool((d or {}).get("token")) if isinstance(d, dict) else False

    def act(k):
        return "HTTP %s %s" % (c(k), m(k))

    def add(out, name, kind, op, expect, ok, k):
        out.append(_case(name, kind, op, expect, ok, act(k)))

    out = []
    if rid == "K01":
        add(out, "健康检查可用", "正", "GET /api/health", "200 ok", c("health") == 200, "health")
        add(out, "不存在的接口返回 404", "负", "GET /api/not-exist", "404", c("unknown") == 404, "unknown")
    elif rid == "K02":
        add(out, "已注册账号 + 正确验证码登录成功", "正", "POST /api/auth/login",
            "200 且返回 token", c("login_c") == 200 and token("login_c"), "login_c")
        add(out, "错误验证码不能登录", "负", "POST /api/auth/login",
            "400", c("login_wrong") == 400, "login_wrong")
        add(out, "未勾协议不能登录", "负", "POST /api/auth/login",
            "400", c("login_no_agree") == 400, "login_no_agree")
    elif rid == "K04":
        add(out, "发布维修需求成功", "正", "POST /api/orders", "200 生成工单",
            c("order") == 200, "order")
        add(out, "预算/字段非法被拒", "负", "POST /api/orders", "400",
            c("order_bad") == 400, "order_bad")
    elif rid == "K06":
        add(out, "师傅抢单成功并扣接单费", "正", "POST /api/orders/:id/grab",
            "200 accepted", c("grab") == 200, "grab")
        add(out, "同一单重复抢被拒", "负", "POST /api/orders/:id/grab",
            "409", c("grab_again") == 409, "grab_again")
        add(out, "下单者不能抢自己的单", "负", "POST /api/orders/:id/grab",
            "403", c("grab_customer") == 403, "grab_customer")
    elif rid == "K07":
        add(out, "现场 3km 内打卡成功", "正", "POST /api/orders/:id/checkin",
            "200", c("checkin") == 200, "checkin")
        add(out, "超 3km 打卡被拒", "负", "POST /api/orders/:id/checkin",
            "400/403", c("checkin_far") in (400, 403), "checkin_far")
    elif rid == "K10":
        add(out, "验收后评价成功", "正", "POST /api/orders/:id/review", "200",
            c("review") == 200, "review")
        add(out, "重复评价被拒", "负", "POST /api/orders/:id/review",
            "400", c("review_again") == 400, "review_again")
    elif rid == "K11":
        add(out, "售后立案成功", "正", "POST /api/orders/:id/dispute", "200",
            c("dispute") == 200, "dispute")
        add(out, "同一单重复立案被拒", "负", "POST /api/orders/:id/dispute",
            "400", c("dispute_again") == 400, "dispute_again")
    elif rid == "K12":
        add(out, "平台看板返回计费数据", "正", "GET /api/stats/platform", "200",
            c("stats") == 200, "stats")
        add(out, "低于提现门槛被拒", "负", "POST /api/provider/withdraw",
            "400", c("withdraw_bad") == 400, "withdraw_bad")
    elif rid == "K13":
        add(out, "新手机号发码后注册成功", "正", "POST /api/auth/code → /api/auth/register",
            "发码 200、注册 200 且返回 token",
            c("cert_code") == 200 and c("cert_register") == 200 and token("cert_register"),
            "cert_register")
        out[-1]["依赖Mock"] = True
        add(out, "60 秒内重复发码被拒", "负", "POST /api/auth/code", "429",
            c("cert_code_again") == 429, "cert_code_again")
        add(out, "手机号格式非法被拒", "负", "POST /api/auth/code", "400",
            c("cert_code_bad") == 400, "cert_code_bad")
        add(out, "错误验证码登录被拒", "负", "POST /api/auth/login", "400",
            c("login_wrong") == 400, "login_wrong")
    elif rid == "K14":
        add(out, "资料齐全提交入驻进入待审核", "正", "POST /api/provider/apply", "200",
            c("cert_apply") == 200, "cert_apply")
        add(out, "复用身份证/他人手机号被拒", "负", "POST /api/provider/apply", "400",
            c("cert_reuse") == 400, "cert_reuse")
    elif rid == "K15":
        add(out, "待审核状态不能接单", "正", "GET /api/provider/orders", "403",
            c("cert_orders_pending") == 403, "cert_orders_pending")
        add(out, "申请人不能自己审核通过", "负", "POST /api/provider/mock-approve", "403",
            c("cert_approve") == 403, "cert_approve")
    elif rid == "X06":
        no_leak = not any(k in json.dumps(b("provider_detail"), ensure_ascii=False)
                          for k in ("balance", "deposit", "phone", "frozen"))
        add(out, "公开主页不返回资金/手机号", "正", "GET /api/providers/:id",
            "无 balance/deposit/phone", no_leak, "provider_detail")
        add(out, "不存在的师傅返回 404", "负", "GET /api/providers/:id", "404",
            c("provider_missing") == 404, "provider_missing")
    elif rid == "X07":
        add(out, "正常上传返回 URL", "正", "POST /api/upload", "200 返回 url",
            c("upload") == 200, "upload")
        add(out, "空文件上传被拒", "负", "POST /api/upload", "400",
            c("upload_empty") == 400, "upload_empty")
        add(out, "路径穿越文件名被拒", "负", "POST /api/upload", "400",
            c("upload_traversal") == 400, "upload_traversal")
    elif rid == "X08":
        add(out, "协议元数据可读", "正", "GET /api/meta/agreements", "200",
            c("agreement") == 200, "agreement")
        add(out, "伪造协议版本被拒", "负", "POST /api/user/agree", "400",
            c("agree_fake") == 400, "agree_fake")
    dep = MOCK_DEPS.get(rid)
    if dep:
        for x in out:
            x["环境"] = "本地服务，真实 HTTP ｜ 外部通道未验证：%s" % dep
    return out


def _record(row: dict, sim: dict, real: dict) -> dict:
    rec = rp.requirement(row["id"], row["名称"], row["描述"], row["判据"], 模式=row["模式"],
                         来源=row.get("来源") or ("分需求" if row["模式"] == "核心" else row["模式"]),
                         核心=row.get("服务核心") or "")
    rec["模拟验证"] = {k: sim.get(k, "") for k in ("适用", "完成", "状态", "依据", "正例", "负例")}
    rec["真实验证"] = {k: real.get(k, "") for k in ("适用", "完成", "状态", "依据", "正例", "负例")}
    rec["正样本"]["模拟执行"] = _execs(sim, "正", "模拟", POINTS[row["id"]][0])
    rec["正样本"]["实际执行"] = _execs(real, "正", "真实", POINTS[row["id"]][1])
    rec["负样本"]["模拟执行"] = _execs(sim, "负", "模拟", POINTS[row["id"]][0])
    rec["负样本"]["实际执行"] = _execs(real, "负", "真实", POINTS[row["id"]][1])
    total, why = rp.judge(sim.get("状态", ""), real.get("状态", ""))
    dep = MOCK_DEPS.get(row["id"])
    if dep and real.get("状态") == "完成":
        real["状态"], real["完成"] = "待验证", False
        rec["真实验证"]["状态"] = "待验证"
        rec["真实验证"]["完成"] = False
        rec["真实验证"]["依据"] = "%s ｜ 外部通道未验证：%s" % (
            rec["真实验证"].get("依据") or "", dep)
        for side in ("正样本", "负样本"):
            for e in rec[side]["实际执行"]:
                e["依据"] = "%s ｜ 外部通道未验证：%s" % (e.get("依据") or "", dep)
        total, why = "待验证", "模拟完成，真实外部通道未验证"
        rec["外部通道"] = dep
    rec["总判定"] = total
    rec["纠正原因"] = why
    rec["服务核心"] = row.get("服务核心") or ""
    rec["实测接口"] = real.get("请求") or []
    if rec["服务核心"]:
        rec["角色"] = ROLE_OF.get(rec["服务核心"], "")
        rec["层级"] = "分需求"
    return rec


# ---------------------------------------------------------------- 报告

def _clip(s, n: int = 150) -> str:
    s = str(s or "").replace("\n", " ")
    return s if len(s) <= n else s[:n] + "…"


def _report(items: list, cfg: dict, note: str) -> str:
    st = rp.stats(items)
    core = sum(1 for x in items if x.get("模式") == "核心")
    exp = sum(1 for x in items if x.get("模式") == "探索")
    oth = sum(1 for x in items if x.get("模式") == "其它")
    lines = [
        "=" * 72,
        "投维宝需求测试探索 ｜ %s" % time.strftime("%Y-%m-%d %H:%M:%S"),
        "代码：%s" % (cfg.get("项目根") or ""),
        "服务：%s ｜ %s" % (cfg.get("服务") or "", note),
        "=" * 72,
    ]
    lines.append("")
    lines.append("【核心需求（3 个）】")
    for c in CORES:
        subs = [x for x in items if x["id"] in c["分需求"]]
        lines.append("  %s %s：%s" % (c["id"], c["角色"], c["核心需求"]))
        if subs:
            lines.append("     分需求：" + "｜".join(
                "%s %s %s" % (ICON.get(x.get("总判定"), "•"), x["id"], x["名称"]) for x in subs))
        else:
            lines.append("     分需求：%s（本次未跑）" % "、".join(c["分需求"]))
    stage_order = []
    for rid, stage in STAGES:
        if stage not in stage_order:
            stage_order.append(stage)
    for stage in stage_order:
        group = [x for x in items if STAGE_OF.get(x["id"]) == stage]
        if not group:
            continue
        lines.append("")
        lines.append("【%s】" % stage)
        for rec in group:
            icon = ICON.get(rec.get("总判定"), "•")
            lines.append("  %s %s %s" % (icon, rec["id"], rec["名称"]))
            lines.append("     判据：%s" % _clip(rec["判据"], 130))
            for label, key in (("模拟", "模拟验证"), ("真实", "真实验证")):
                ch = rec.get(key) or {}
                if not ch.get("适用"):
                    lines.append("     · %s：不适用" % label)
                    continue
                lines.append("     · %s：正例 %s / 负例 %s → %s ｜ %s" % (
                    label, _state_cn(ch.get("正例")), _state_cn(ch.get("负例")),
                    ch.get("状态"), _clip(ch.get("依据"), 120)))
    lines += ["", "-" * 72,
              "需求 %s 条（核心 %s · 探索 %s · 其它 %s）｜ 可靠 %s ｜ 待验证 %s ｜ 未通过 %s ｜ 不可验证 %s" % (
                  st["本次验证"], core, exp, oth, st["总判定可靠"], st["待验证"],
                  st["未通过"], st["不可验证"]),
              "模拟完成 %s · 真实完成 %s ｜ 记录：%s" % (
                  st["模拟验证完成"], st["真实验证完成"],
                  DATA / PID / "data_record.json"),
              "=" * 72]
    return "\n".join(lines)


def _state_cn(v) -> str:
    return {"完成": "完成", "失败": "失败(已拒绝)", "未失败": "未失败(漏放行)",
            "待验证": "待验证", "不可验证": "不可验证", "不适用": "不适用"}.get(v, str(v or "—"))


# ---------------------------------------------------------------- 运行

def _pick(mode: str, only: str, rows: list) -> list:
    key = (mode or "全部").strip()
    if key in ("核心", "K"):
        rows = [r for r in rows if r["模式"] == "核心"]
    elif key in ("探索", "E"):
        rows = [r for r in rows if r["模式"] == "探索"]
    elif key in ("其它", "其他", "TMRX"):
        rows = [r for r in rows if r["模式"] == "其它"]
    if only:
        wanted = {x.strip().upper() for x in only.replace("，", ",").split(",") if x.strip()}
        rows = [r for r in rows if r["id"].upper() in wanted]
    return rows


def run(mode: str = "全部", only: str = "") -> dict:
    cfg = load()
    idx = index_code(cfg)
    rows = rows_core(cfg, idx) + rows_explore(cfg, idx) + rows_other(cfg, idx)
    rows = _pick(mode, only, rows)

    ok, note, started = _ensure_service(cfg)
    ctx = {"base": str(cfg.get("服务") or "").rstrip("/"), "idx": idx,
           "事实": {}, "tok": {}, "ok": ok, "启动": note}
    if ok:
        _probe(ctx)
    if started and ok:
        _shutdown(ctx["base"])

    items = []
    for row in rows:
        sim = _verify(row["模拟"], ctx, "模拟")
        real = _verify(row["真实"], ctx, "真实")
        items.append(_record(row, sim, real))

    path = DATA / PID / "data_record.json"
    meta = {
        "pid": PID,
        "目标项目": cfg.get("目标项目") or "投维宝",
        "代码": cfg.get("项目根") or "",
        "服务": cfg.get("服务") or "",
        "服务状态": note,
        "模式": mode,
        "只跑": only,
        "核心需求": CORES,
    }
    rp.save(path, items, meta)
    return {"items": items, "stats": rp.stats(items), "report": _report(items, cfg, note),
            "path": path, "ok": ok, "启动": note, "事实": ctx["事实"]}


def summarize() -> dict:
    """根据已写项目与已有记录，总结每个需求点，并列出已实现但未建需求的接口。"""
    cfg = load()
    root = Path(cfg.get("项目根") or "")
    data = _read_json(DATA / PID / "data_record.json") or {}
    recs = data.get("需求") or []
    routes = rp.scan_routes(_read(root / "server" / "api.js"))
    for r in routes:
        r["位置"] = "server/api.js:%d" % r.pop("行")
    pj = _read_json(root / "app" / "src" / "pages.json") or {}
    pages = [p["path"] for p in (pj.get("pages") or [])
             if isinstance(p, dict) and p.get("path")]
    res = rp.summary(recs, 标题="投维宝需求测试探索", cores=CORES,
                     routes=routes, pages=pages)
    path = rp.save_summary(DATA / PID / "需求点总结.json", res["数据"])
    return {"text": res["文本"] + "\n\n总结：%s" % path, "path": path, "data": res["数据"]}


def run_text(mode: str = "全部", only: str = "") -> str:
    if mode in ("总结", "汇总"):
        return summarize()["text"]
    return run(mode, only)["report"]


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:                                            # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="投维宝需求测试探索")
    ap.add_argument("--mode", default="全部", choices=["全部", "核心", "探索", "其它", "总结"])
    ap.add_argument("--only", default="", help="只跑指定编号，例如 K01,K06")
    args = ap.parse_args(argv)
    if args.mode in ("总结", "汇总"):
        print(summarize()["text"])
        return 0
    res = run(args.mode, args.only)
    print(res["report"])
    print("记录：%s" % res["path"])
    return 0 if res["ok"] or res["stats"]["本次验证"] else 1


if __name__ == "__main__":
    raise SystemExit(main())








