# -*- coding: utf-8 -*-
"""植物大战僵尸：打开游戏 → 玩家手动玩 → 记录操作与日志。

不修改 pvz_auto：只读取它的游戏目录，用本脚本起一个带注入的静态服务。
浏览器打开的是 http://127.0.0.1:8767/，页面里被注入一段记录脚本：

* 每次点击/按键：元素路径、坐标、时间戳
* 每 2 秒一次状态快照：页面上阳光/波次/僵尸/植物相关节点的数量与文本
* 页面报错、离开页面（beacon 落盘，不丢尾部事件）

记录写到 data/植物大战僵尸/对局记录/<session>.jsonl，退出时打印小结。

用法::

    python simple/pvz_play_record.py                  # 起服务 + 自动开浏览器
    python simple/pvz_play_record.py --port 8768
    python simple/pvz_play_record.py --no-open        # 只起服务
    python simple/pvz_play_record.py --dir <游戏目录>
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import re
import sys
import threading
import time
import webbrowser
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "植物大战僵尸" / "对局记录"
PVZ_CONFIG = Path("E:/code/pvz_auto/config.json")
DEFAULT_GAME = Path("E:/code/train_image_cell/game/pvz_js")
ENTRIES = ("index.htm", "index.html", "PlantsVsZombies.htm",
           "plantsvszombies.htm", "main.htm", "game.htm")

RECORDER = r"""
(function () {
  var S = window.__PVZ_SESSION__ || "unknown";
  var buf = [];
  function push(o) { o.t = Date.now(); o.session = S; buf.push(o); if (buf.length >= 8) flush(); }
  function flush() {
    if (!buf.length) return;
    var body = JSON.stringify(buf.splice(0));
    try {
      if (navigator.sendBeacon) {
        navigator.sendBeacon("/__event", new Blob([body], { type: "application/json" }));
      } else {
        fetch("/__event", { method: "POST", body: body,
                            headers: { "Content-Type": "application/json" } });
      }
    } catch (e) {}
  }
  setInterval(flush, 800);

  function desc(el) {
    var p = [], n = 0;
    while (el && el.nodeType === 1 && n < 4) {
      var s = el.tagName.toLowerCase();
      if (el.id) s += "#" + el.id;
      else if (el.className && typeof el.className === "string") {
        s += "." + el.className.trim().split(/\s+/).slice(0, 2).join(".");
      }
      p.unshift(s); el = el.parentElement; n++;
    }
    return p.join(">");
  }

  function safe(fn, d) { try { return fn(); } catch (e) { return d; } }

  function kind(o) {
    var n = (o && (o.EName || o.PName)) || "";
    return String(n).replace(/^o/, "") || "未知";
  }

  function cn(o) {
    return safe(function () { return (o && o.CName) || kind(o); }, "");
  }

  // 草坪坐标 → 行/列：复用游戏自己的 GetC / ChosePlantY
  function gridOf(e) {
    return safe(function () {
      var x = e.clientX - EDAlloffsetLeft + (EBody && EBody.scrollLeft || 0);
      var y = e.clientY + (EBody && EBody.scrollTop || 0);
      var c = safe(function () { return GetC(x); }, null);
      // ChosePlantY 返回 [像素 top, 行号]，行号在第二个
      var r = safe(function () { return ChosePlantY(y); }, null);
      return { col: c, row: r ? r[1] : null };
    }, null);
  }

  function selected() {
    return safe(function () {
      var i = oS.ChoseCard, card = null;
      if (ArCard && ArCard[i] && ArCard[i].PName && ArCard[i].PName.prototype) {
        card = ArCard[i].PName.prototype.CName;
      }
      return { card: card, 种植: oS.Chose === 1, 铲子: oS.Chose === -1 };
    }, null);
  }

  function listPlants() {
    return safe(function () {
      var out = [], k, p;
      for (k in $P) {
        if (k === "length") continue;
        p = $P[k];
        if (!p || !p.id) continue;
        out.push({ 类型: cn(p), 类: kind(p), 行: p.R, 列: p.C, 血量: p.HP });
      }
      return out;
    }, []);
  }

  function listZombies() {
    return safe(function () {
      var out = [], k, z;
      for (k in $Z) {
        z = $Z[k];
        if (!z || !z.id) continue;
        out.push({
          类型: cn(z), 类: kind(z), 行: z.R,
          列: safe(function () { return GetC(z.X + (z.beAttackedPointL || 0)); }, null),
          血量: Math.round(z.HP || 0),
          x: safe(function () { return Math.round(z.X); }, null)
        });
      }
      return out;
    }, []);
  }

  function listCards() {
    return safe(function () {
      var out = [], i, c, pr;
      for (i = 0; i < ArCard.length; i++) {
        c = ArCard[i];
        if (!c) continue;
        pr = c.PName && c.PName.prototype;
        out.push({ 名称: (pr && pr.CName) || kind(c.PName), 冷却好: !!c.CDReady,
                   阳光够: !!c.SunReady });
      }
      return out;
    }, []);
  }

  document.addEventListener("click", function (e) {
    var t = e.target, r = t.getBoundingClientRect ? t.getBoundingClientRect() : null;
    var sel = selected();
    push({ type: "click", x: Math.round(e.clientX), y: Math.round(e.clientY),
           sel: desc(t), text: (t.innerText || "").slice(0, 40),
           grid: gridOf(e), card: sel && sel.card,
           rect: r ? [Math.round(r.left), Math.round(r.top),
                      Math.round(r.width), Math.round(r.height)] : null });
  }, true);

  // 种植物/铲植物走的是 mousedown，不记这个会丢掉所有种植动作
  document.addEventListener("mousedown", function (e) {
    var sel = selected();
    if (sel && (sel.种植 || sel.铲子)) {
      push({ type: "plant", x: Math.round(e.clientX), y: Math.round(e.clientY),
             sel: desc(e.target), grid: gridOf(e), card: sel.card,
             铲子: sel.铲子 });
    }
  }, true);

  document.addEventListener("keydown", function (e) {
    push({ type: "key", key: e.key });
  }, true);

  window.addEventListener("error", function (e) {
    push({ type: "error", msg: String(e.message || "").slice(0, 200) });
  });

  function snap() {
    var o = safe(function () {
      return {
        level: (typeof oS !== "undefined" && (oS.LevelName || oS.LevelEName)) || "",
        sun: (typeof oS !== "undefined" ? oS.SunNum : null),
        wave: safe(function () {
          return { 当前: oP.FlagZombies, 总波数: oP.FlagNum, 剩余僵尸: oP.NumZombies };
        }, null),
        plants: listPlants(),
        zombies: listZombies(),
        cards: listCards(),
        selected: selected()
      };
    }, null);
    push({ type: "state", state: o });
  }
  setInterval(snap, 1000);

  window.addEventListener("pagehide", function () { push({ type: "end" }); flush(); });
  push({ type: "start", url: location.href, w: innerWidth, h: innerHeight });
})();
"""


def game_dir(cli: str | None) -> Path:
    if cli:
        return Path(cli)
    try:
        p = (json.loads(PVZ_CONFIG.read_text(encoding="utf-8")).get("game") or {}).get("dir")
        if p:
            return Path(p)
    except Exception:                                          # noqa: BLE001
        pass
    return DEFAULT_GAME


def entry_of(d: Path) -> Path | None:
    for n in ENTRIES:
        p = d / n
        if p.is_file():
            return p
    hits = sorted(p for p in d.glob("*.htm*") if p.is_file())
    return hits[0] if hits else None


class Handler(BaseHTTPRequestHandler):
    game = DEFAULT_GAME
    entry: Path | None = None

    def log_message(self, fmt, *a):                            # noqa: A002
        if "404" in (fmt % a) or "500" in (fmt % a):
            sys.stderr.write("[pvz] " + (fmt % a) + "\n")

    def _send(self, data: bytes, ctype: str, code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:                                   # noqa: N802
        path = self.path.split("?")[0]
        if path == "/__recorder.js":
            return self._send(RECORDER.encode("utf-8"),
                              "application/javascript; charset=utf-8")
        if path in ("/", "/index.html", "/index.htm"):
            p = self.entry
            sid = time.strftime("%Y%m%d_%H%M%S")
            if p and p.is_file():
                html = p.read_text(encoding="utf-8", errors="replace")
                inject = ('<script>window.__PVZ_SESSION__="%s";</script>'
                          '<script src="/__recorder.js"></script>' % sid)
                if re.search(r"</body>", html, re.I):
                    html = re.sub(r"</body>", inject + "</body>", html, count=1, flags=re.I)
                else:
                    html += inject
                self._meta(sid)
                return self._send(html.encode("utf-8"), "text/html; charset=utf-8")
            return self._send(b"game entry not found", "text/plain; charset=utf-8", 404)
        rel = path.lstrip("/")
        f = (self.game / rel).resolve()
        try:
            f.relative_to(self.game.resolve())
        except Exception:                                       # noqa: BLE001
            return self._send(b"forbidden", "text/plain", 403)
        if not f.is_file():
            return self._send(b"not found", "text/plain", 404)
        ctype = mimetypes.guess_type(str(f))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        return self._send(f.read_bytes(), ctype)

    def do_POST(self) -> None:                                  # noqa: N802
        if self.path.split("?")[0] != "/__event":
            return self._send(b"not found", "text/plain", 404)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode("utf-8", "replace")
        try:
            rows = json.loads(raw)
            if isinstance(rows, dict):
                rows = [rows]
        except Exception:                                       # noqa: BLE001
            rows = [{"type": "raw", "text": raw[:500]}]
        OUT.mkdir(parents=True, exist_ok=True)
        sid = (rows[0].get("session") if rows else None) or time.strftime("%Y%m%d_%H%M%S")
        p = OUT / ("%s.jsonl" % sid)
        with p.open("a", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        return self._send(b'{"ok":true}', "application/json")

    def do_OPTIONS(self) -> None:                               # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.end_headers()

    @staticmethod
    def _meta(sid: str) -> None:
        OUT.mkdir(parents=True, exist_ok=True)
        p = OUT / ("%s.meta.json" % sid)
        if not p.exists():
            p.write_text(json.dumps({
                "session": sid, "开始": time.strftime("%Y-%m-%d %H:%M:%S"),
                "游戏目录": str(Handler.game), "入口": str(Handler.entry),
                "记录": str(OUT / ("%s.jsonl" % sid)),
            }, ensure_ascii=False, indent=2), encoding="utf-8")


def summarize() -> None:
    files = sorted(OUT.glob("*.jsonl"))
    if not files:
        return
    p = files[-1]
    rows = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rows.append(json.loads(line))
        except Exception:                                       # noqa: BLE001
            pass
    c = Counter(r.get("type") for r in rows)
    clicks = [r for r in rows if r.get("type") == "click"]
    plants = [r for r in rows if r.get("type") == "plant"]
    states = [r for r in rows if r.get("type") == "state"]
    span = ""
    if rows:
        span = "%d 秒" % max(0, int((rows[-1].get("t", 0) - rows[0].get("t", 0)) / 1000))
    print("\n本次记录：%s" % p)
    print("时长 %s ｜ 事件 %d ｜ 点击 %d ｜ 种植 %d ｜ 状态快照 %d ｜ 按键 %d ｜ 报错 %d"
          % (span, len(rows), c.get("click", 0), c.get("plant", 0), c.get("state", 0),
             c.get("key", 0), c.get("error", 0)))
    for r in plants[:30]:
        g = r.get("grid") or {}
        print("  %s 种下 %s → 第%s行第%s列"
              % (time.strftime("%H:%M:%S", time.localtime(r.get("t", 0) / 1000)),
                 r.get("card") or "?", g.get("row"), g.get("col")))
    last = states[-1].get("state") if states else None
    if isinstance(last, dict):
        wave = last.get("wave") or {}
        print("末帧：关卡 %s ｜ 阳光 %s ｜ 波次 %s/%s ｜ 剩余僵尸 %s"
              % (last.get("level"), last.get("sun"), wave.get("当前"),
                 wave.get("总波数"), wave.get("剩余僵尸")))
        for p2 in (last.get("plants") or [])[:45]:
            print("  植物 %s 第%s行第%s列 血%s"
                  % (p2.get("类型"), p2.get("行"), p2.get("列"), p2.get("血量")))
        for z in (last.get("zombies") or [])[:20]:
            print("  僵尸 %s 第%s行第%s列 血%s"
                  % (z.get("类型"), z.get("行"), z.get("列"), z.get("血量")))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="打开植物大战僵尸并记录手动操作")
    ap.add_argument("--dir", default=None, help="游戏目录（默认读 pvz_auto/config.json）")
    ap.add_argument("--port", type=int, default=8767)
    ap.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    args = ap.parse_args(argv)

    Handler.game = game_dir(args.dir)
    Handler.entry = entry_of(Handler.game)
    if not Handler.entry:
        print("x 游戏目录里没找到入口 .htm/.html：%s" % Handler.game)
        return 1
    print("游戏目录 : %s" % Handler.game)
    print("入口文件 : %s" % Handler.entry.name)
    print("记录目录 : %s" % OUT)

    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = "http://127.0.0.1:%d/" % args.port
    print("游戏地址 : %s" % url)
    print("玩法：正常点击开局，玩完直接关页面；退出本脚本会打印本局小结。")
    if not args.no_open:
        threading.Thread(target=lambda: (time.sleep(0.5), webbrowser.open(url)),
                         daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        summarize()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
