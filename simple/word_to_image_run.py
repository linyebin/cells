#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""word_to_image 需求调用器：启动服务 → 生成图片 → 核验落盘 → 失败分析。

只读调用外部 word_to_image 工程（可用环境变量 CELL_WORD_TARGET 指定），不修改其源码与配置。
"""
import argparse
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
DATA = HERE / "data" / "word_to_image"
TARGET = Path(os.environ.get("CELL_WORD_TARGET") or (HERE / "word_to_image"))
LEDGER = DATA / "ledger" / "word_to_image_ledger.json"
RESULT = DATA / "tmp" / "运行结果.json"
ANALYSIS = DATA / "tmp" / "失败分析.json"
HISTORY = DATA / "tmp" / "运行记录.jsonl"
DATA_JSON = DATA / "data.json"
PROJECT = DATA / "project.json"
SRC_EXT = {".py", ".json", ".html", ".md", ".txt"}
SKIP_DIRS = {"out", "bg", ".git", "__pycache__", "venv", ".venv", "node_modules"}


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot() -> dict:
    got = {}
    for p in TARGET.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in SRC_EXT:
            continue
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        try:
            got[str(p.relative_to(TARGET))] = _sha(p)
        except OSError:
            continue
    return got


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def http_json(url, payload=None, timeout=30):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST" if body else "GET")
    if body:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            try:
                return r.status, json.loads(raw)
            except ValueError:
                return r.status, {"raw": raw[:500]}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"raw": raw[:500]}
    except Exception as e:                                     # noqa: BLE001
        return 0, {"error": str(e)}


def config_info(provider=None) -> dict:
    try:
        conf = json.loads((TARGET / "config.json").read_text(encoding="utf-8"))
        provs = conf.get("providers") or {}
        name = provider or conf.get("default_provider") or next(iter(provs), "")
        p = provs.get(name) or {}
        sizes = p.get("sizes") or []
        return {"conf": conf, "providers": provs, "name": name, "p": p,
                "ready": bool(p.get("enabled", True) and p.get("api_key")),
                "sizes": sizes, "size": p.get("size_default") or (sizes[0] if sizes else "1024x1024"),
                "out": Path(conf.get("save_dir") or "out")}
    except Exception:                                          # noqa: BLE001
        return {"conf": {}, "providers": {}, "name": provider or "", "p": {},
                "ready": False, "sizes": [], "size": "1024x1024", "out": Path("out")}


def image_kind(head: bytes) -> str:
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if head[:3] == b"\xff\xd8\xff":
        return "jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:2] == b"BM":
        return "bmp"
    return ""


def start_server(port: int, log_path: Path) -> tuple:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "server.py", "--port", str(port)],
                            cwd=str(TARGET), stdout=fh, stderr=subprocess.STDOUT,
                            text=True)
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + 25
    last = {}
    while time.time() < deadline:
        if proc.poll() is not None:
            return proc, False, {}, "server 退出码=%s" % proc.returncode
        code, js = http_json(base + "/health", timeout=3)
        if code == 200:
            return proc, True, js, ""
        last = {"code": code, "resp": js}
        time.sleep(0.4)
    return proc, False, last, "health 25s 未就绪：%s" % last


def stop_server(proc, base):
    if proc is None:
        return
    try:
        http_json(base + "/shutdown", {}, timeout=3)
    except Exception:                                          # noqa: BLE001
        pass
    try:
        proc.wait(timeout=5)
        return
    except Exception:                                          # noqa: BLE001
        pass
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:                                          # noqa: BLE001
        try:
            proc.kill()
        except Exception:                                      # noqa: BLE001
            pass


def evaluate(health_ok, health, http_code, resp, elapsed, timeout, changed, error, cfg, request_size):
    items = resp.get("items") or resp.get("saved") or []
    if not isinstance(items, list):
        items = []
    out_dir = (TARGET / cfg["out"]).resolve()
    rows = []
    for it in items:
        if not isinstance(it, dict):
            continue
        pth = Path(str(it.get("path") or ""))
        exists = pth.is_file()
        actual = pth.stat().st_size if exists else 0
        head = b""
        if exists:
            try:
                with open(pth, "rb") as f:
                    head = f.read(16)
            except OSError:
                head = b""
        kind = image_kind(head)
        ext = str(it.get("ext") or pth.suffix).lower().lstrip(".")
        try:
            under = exists and pth.resolve().is_relative_to(out_dir)
        except Exception:                                      # noqa: BLE001
            under = False
        declared = int(it.get("bytes") or 0)
        rows.append({"item": it, "path": pth, "exists": exists, "actual": actual,
                     "kind": kind, "ext": ext, "under": under, "declared": declared,
                     "bytes_ok": (declared or actual) >= 1024 and bool(kind),
                     "file_ok": exists and actual > 0 and (not declared or declared == actual),
                     "ext_ok": bool(kind) and (ext == kind or (kind == "jpg" and ext in ("jpg", "jpeg"))),
                     "fields_ok": all(str(it.get(k) or "").strip() for k in ("file", "path", "ext", "url"))})

    checks = {}
    checks["R1"] = (bool(health_ok), "GET /health=%s" % ("200" if health_ok else "失败"))
    checks["R2"] = (bool(cfg["ready"]), "provider=%s，enabled+key=%s"
                    % (cfg["name"] or "?", "是" if cfg["ready"] else "否"))
    checks["R3"] = (http_code == 200 and resp.get("ok") is True,
                    "HTTP=%s，ok=%s" % (http_code, resp.get("ok")))
    checks["R4"] = (bool(rows) and all(r["bytes_ok"] for r in rows),
                    "条目=%d，有效字节=%d/%d"
                    % (len(rows), sum(r["bytes_ok"] for r in rows), len(rows)))
    checks["R5"] = (bool(rows) and all(r["file_ok"] for r in rows),
                    "落盘=%d/%d" % (sum(r["file_ok"] for r in rows), len(rows)))
    checks["R6"] = (bool(rows) and all(r["ext_ok"] for r in rows),
                    "格式一致=%d/%d" % (sum(r["ext_ok"] for r in rows), len(rows)))
    checks["R7"] = (bool(rows) and all(r["under"] and r["fields_ok"] for r in rows),
                    "可追溯=%d/%d" % (sum(r["under"] and r["fields_ok"] for r in rows), len(rows)))
    checks["R8"] = (elapsed <= timeout, "耗时 %.1fs / 上限 %.0fs" % (elapsed, timeout))
    checks["N1"] = (not changed, "源码变化=%s" % (changed or "无"))
    checks["N2"] = (checks["R3"][0] and checks["R4"][0], "真实图片=%s"
                    % ("是" if checks["R3"][0] and checks["R4"][0] else "否"))
    checks["N3"] = (not error and elapsed <= timeout,
                    "错误=%s，耗时=%.1fs" % (error or "无", elapsed))
    checks["N4"] = (not (http_code == 200 and resp.get("ok") is not True),
                    "200 且 ok=true=%s" % (http_code == 200 and resp.get("ok") is True))

    first = rows[0] if rows else None
    obs = {
        "端口": health.get("_port") or "",
        "健康": bool(health_ok),
        "供应商": resp.get("provider") or cfg["name"],
        "模型": resp.get("model") or cfg["p"].get("model", ""),
        "请求尺寸": request_size,
        "响应尺寸": resp.get("size") or "",
        "条目": len(rows),
        "图片真实": checks["R4"][0],
        "成图": str(first["path"]) if first and first["exists"] else "",
        "文件大小": first["actual"] if first else 0,
        "耗时秒": round(elapsed, 1),
        "源码变化": changed,
        "错误": error,
    }
    c1 = all(checks[k][0] for k in checks)
    checks["_C1"] = (c1, "R1~R8=%s，N1~N4=%s"
                     % ("✓" if all(checks["R%d" % i][0] for i in range(1, 9)) else "✗",
                        "✓" if all(checks["N%d" % i][0] for i in range(1, 5)) else "✗"))
    return c1, checks, obs, rows


def diagnose(health_ok, http_code, resp, rows, elapsed, timeout, changed, error, cfg) -> list:
    causes = []
    if not health_ok:
        causes.append({"id": "FX1", "原因": "服务未启动或 /health 未就绪",
                       "证据": error or "health 失败", "修复维度": ["action", "environment"],
                       "修复动作": "检查 server.py 启动参数/端口/服务日志"})
    if not cfg["ready"]:
        causes.append({"id": "FX2", "原因": "供应商未启用或缺少 Key",
                       "证据": "provider=%s，enabled+key=否" % (cfg["name"] or "?"),
                       "修复维度": ["environment"],
                       "修复动作": "在 config.json 打开供应商并填入 api_key（不改源码）"})
    if http_code != 200 or resp.get("ok") is not True:
        causes.append({"id": "FX3", "原因": "生成接口未成功",
                       "证据": "HTTP=%s，响应=%s" % (http_code, str(resp)[:200]),
                       "修复维度": ["action"],
                       "修复动作": "按响应错误修正请求参数或稍后重试"})
    if not rows or not all(r["bytes_ok"] for r in rows):
        causes.append({"id": "FX4", "原因": "未拿到有效图片字节",
                       "证据": "条目=%d，有效字节=否" % len(rows),
                       "修复维度": ["action", "data"],
                       "修复动作": "核对 items[].bytes 与文件头；重试生成"})
    if rows and not all(r["file_ok"] and r["ext_ok"] for r in rows):
        causes.append({"id": "FX5", "原因": "落盘文件缺失或格式不一致",
                       "证据": "落盘/格式=%s/%s"
                               % (sum(r["file_ok"] for r in rows), sum(r["ext_ok"] for r in rows)),
                       "修复维度": ["action", "data"],
                       "修复动作": "核对 save_dir 与 ext，按文件头重新落盘"})
    if elapsed > timeout:
        causes.append({"id": "FX6", "原因": "耗时超过上限",
                       "证据": "耗时 %.1fs > %.0fs" % (elapsed, timeout),
                       "修复维度": ["environment"],
                       "修复动作": "放宽 timeout 或检查网络/额度"})
    if changed:
        causes.append({"id": "FX7", "原因": "目标工程源码被改动",
                       "证据": "变化=%s" % changed, "修复维度": ["action", "environment"],
                       "修复动作": "回滚调用层误写，保持只读调用"})
    return causes


def fix_requirements(health_ok, cfg, real_image) -> list:
    now = _now()
    return [
        {"id": "E-FIX1", "名称": "环境：服务可启动并健康", "层级": "分需求",
         "维度": "environment", "核心": "C1",
         "状态": "完成" if health_ok else "阻塞",
         "判据": "GET /health 返回 200",
         "依据": "本轮 health=%s" % ("成功" if health_ok else "失败"),
         "验证": "已验证" if health_ok else "未验证",
         "来源": "失败分析", "生成时间": now},
        {"id": "E-FIX2", "名称": "环境：供应商启用且有 Key", "层级": "分需求",
         "维度": "environment", "核心": "C1",
         "状态": "完成" if cfg["ready"] else "阻塞",
         "判据": "config.json 中 provider enabled=true 且 api_key 非空",
         "依据": "provider=%s，%s" % (cfg["name"] or "?",
                                     "已就绪" if cfg["ready"] else "未就绪"),
         "验证": "已验证" if cfg["ready"] else "未验证",
         "来源": "失败分析", "生成时间": now},
        {"id": "A-FIX1", "名称": "动作：POST /generate 产出真实图片", "层级": "分需求",
         "维度": "action", "核心": "C1",
         "状态": "完成" if real_image else (
             "待执行" if (health_ok and cfg["ready"]) else "阻塞"),
         "判据": "返回 200/ok=true，且至少 1 条图片字节有效",
         "依据": "真实图片=%s" % ("是" if real_image else "否"),
         "验证": "已验证" if real_image else "未验证",
         "来源": "失败分析", "生成时间": now},
        {"id": "D-FIX1", "名称": "数据：补齐图片观测字段", "层级": "分需求",
         "维度": "data", "核心": "C1",
         "状态": "完成",
         "判据": "结果含 path/file/ext/bytes/url 与文件大小",
         "依据": "本轮结果已写 成图/文件大小/条目",
         "验证": "已验证", "来源": "失败分析", "生成时间": now},
    ]


def update_ledger(checks, rows, fixes) -> dict:
    led = json.loads(LEDGER.read_text(encoding="utf-8"))
    dyn = []
    for i, r in enumerate(rows, 1):
        ok = r["bytes_ok"] and r["file_ok"] and r["ext_ok"]
        dyn.append({
            "id": "I%d" % i, "名称": "生成图片 I%d @%s" % (i, r["path"].name),
            "层级": "分需求", "核心": "C1", "状态": "完成" if ok else "失败",
            "判据": "path 存在、大小>0、字节>=1024、文件头与 ext 一致",
            "依据": "%s（%d 字节，%s）" % (r["path"], r["actual"], r["kind"] or "格式未知"),
            "验证": "已验证", "来源": "实时生成", "生成时间": _now()})
    keep = []
    for r in led.get("requirements") or []:
        rid = r.get("id")
        if rid == "C1":
            r["状态"] = "完成" if checks["_C1"][0] else "失败"
            r["依据"] = checks["_C1"][1]
        elif rid in checks:
            r["状态"] = ("守住" if rid.startswith("N") else "完成") if checks[rid][0] else "失败"
            r["依据"] = checks[rid][1]
        elif r.get("来源") in ("实时生成", "失败分析"):
            continue
        keep.append(r)
    led["requirements"] = keep + dyn + fixes
    stats = {}
    for r in led["requirements"]:
        stats[r.get("状态", "未执行")] = stats.get(r.get("状态", "未执行"), 0) + 1
    led["summary"] = {"诉求": "输入文字 → 本地服务 → 真实供应商 → 图片落盘",
                      "总数": len(led["requirements"]),
                      "完成": stats.get("完成", 0) + stats.get("守住", 0),
                      "失败": stats.get("失败", 0),
                      "待验证": stats.get("待验证", 0), "阻塞": stats.get("阻塞", 0)}
    led["updated_at"] = _now()
    LEDGER.write_text(json.dumps(led, ensure_ascii=False, indent=2), encoding="utf-8")
    return led


def main():
    ap = argparse.ArgumentParser(description="word_to_image 需求调用器（只读调用）")
    ap.add_argument("--text", default="一只赛博朋克风格的橘猫，霓虹灯背景，高清细节")
    ap.add_argument("--provider", default=None, help="默认用 config.json 的 default_provider")
    ap.add_argument("--size", default=None, help="默认用供应商 size_default")
    ap.add_argument("--n", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=300.0)
    a = ap.parse_args()

    DATA.joinpath("tmp").mkdir(parents=True, exist_ok=True)
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    cfg = config_info(a.provider)
    size = a.size or cfg["size"]
    if cfg["sizes"] and size not in cfg["sizes"]:
        size = cfg["size"]
    port = free_port()
    base = "http://127.0.0.1:%d" % port
    log_path = DATA / "tmp" / "server_stdout.log"

    before = snapshot()
    t0 = time.time()
    proc = None
    health_ok, health, error = False, {}, ""
    http_code, resp = 0, {}
    try:
        proc, health_ok, health, error = start_server(port, log_path)
        if health_ok:
            payload = {"text": a.text, "size": size, "n": a.n, "format": "json"}
            if a.provider:
                payload["provider"] = a.provider
            http_code, resp = http_json(base + "/generate", payload,
                                        timeout=min(a.timeout, 180))
    except Exception as e:                                     # noqa: BLE001
        error = "%s: %s" % (e.__class__.__name__, e)
    finally:
        elapsed = time.time() - t0
        stop_server(proc, base)

    after = snapshot()
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    c1, checks, obs, rows = evaluate(health_ok, health, http_code, resp, elapsed,
                                     a.timeout, changed, error, cfg, size)
    obs["端口"] = port
    causes = diagnose(health_ok, http_code, resp, rows, elapsed, a.timeout,
                      changed, error, cfg) if not c1 else []
    fixes = fix_requirements(health_ok, cfg, checks["R4"][0]) if not c1 else []
    led = update_ledger(checks, rows, fixes)

    analysis = {"时间": _now(), "结果": "成功" if c1 else "失败",
                "原因": causes, "修复需求": fixes,
                "下一步": ("已产出真实图片" if c1 else
                           "按环境类修复需求处理后重跑；动作类 A-FIX1 会在依赖就绪时自动验证")}
    ANALYSIS.write_text(json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8")

    out = {"时间": _now(), "参数": vars(a), "服务": {"端口": port, "健康": health_ok,
                                                    "错误": error},
           "响应": {"HTTP": http_code, "ok": resp.get("ok"),
                    "provider": resp.get("provider"), "model": resp.get("model"),
                    "items": len(rows), "error": resp.get("error") or resp.get("raw")},
           "观测": obs,
           "判定": {"C1": c1, **{k: checks[k][0] for k in checks if not k.startswith("_")}},
           "依据": {k: checks[k][1] for k in checks if not k.startswith("_")},
           "源码变化": changed, "失败分析": analysis}
    RESULT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    with open(HISTORY, "a", encoding="utf-8") as f:
        f.write(json.dumps({"时间": out["时间"], "文本": a.text, "供应商": obs["供应商"],
                            "条目": obs["条目"], "成图": obs["成图"],
                            "字节": obs["文件大小"], "耗时秒": obs["耗时秒"],
                            "C1": "完成" if c1 else "失败"}, ensure_ascii=False) + "\n")

    try:
        dj = json.loads(DATA_JSON.read_text(encoding="utf-8"))
        dj.setdefault("已执行", []).append({
            "id": "Q" + time.strftime("%H%M%S") + "01",
            "消息": "运行 word_to_image（只读调用，文本=%s）" % a.text[:30],
            "来源": "cli", "状态": "已执行", "时间": out["时间"], "完成时间": out["时间"],
            "结果": "C1=%s；%s；成图=%s；耗时 %.1fs"
                    % ("完成" if c1 else "失败", checks["_C1"][1],
                       obs["成图"] or "无", obs["耗时秒"])})
        dj["已执行"] = dj["已执行"][-20:]
        DATA_JSON.write_text(json.dumps(dj, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:                                          # noqa: BLE001
        pass
    try:
        pj = json.loads(PROJECT.read_text(encoding="utf-8"))
        pj["updated_at"] = out["时间"]
        PROJECT.write_text(json.dumps(pj, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:                                          # noqa: BLE001
        pass

    print("\n[word_to_image] 结果：%s  服务=%s  供应商=%s  条目=%d  耗时=%.1fs"
          % ("成功" if c1 else "失败", "✓" if health_ok else "✗",
             obs["供应商"] or "-", obs["条目"], obs["耗时秒"]))
    print("[word_to_image] 判定：%s" % checks["_C1"][1])
    print("[word_to_image] 成图：%s（%d 字节）"
          % (obs["成图"] or "-", obs["文件大小"]))
    if causes:
        print("[word_to_image] 失败分析：")
        for c in causes:
            print("  - %s %s；证据：%s → %s"
                  % (c["id"], c["原因"], c["证据"], c["修复动作"]))
        print("[word_to_image] 已生成修复需求：%s（%s）"
              % ("、".join(f["id"] for f in fixes),
                 "、".join(sorted({str(f["状态"]) for f in fixes}))))
    print("[word_to_image] 账本：%s" % LEDGER)
    return 0 if c1 else 1


if __name__ == "__main__":
    sys.exit(main())
