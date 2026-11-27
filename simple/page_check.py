# -*- coding: utf-8 -*-
"""公共页面运行检查：用真实浏览器加载页面，验证启动、控制、交互与渲染。

不依赖 Playwright/Selenium：起本地 HTTP 服务 + Edge/Chrome 无头模式，
在页面里注入一个同源测试页，真实执行原页面脚本后回读结果。

用法::

    python simple/page_check.py --file data/贪吃蛇项目/game/snake.html
    python simple/page_check.py --file ... --check open|control|eat|more|all
"""
from __future__ import annotations

import argparse
import functools
import http.server
import json
import os
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HARNESS_NAME = "_page_check.html"

HARNESS = """<!doctype html><html><head><meta charset="utf-8"><title>page-check</title></head>
<body><iframe id="f" src="%s" width="440" height="460"></iframe><script>window.__CASES__=%s;</script><pre id="r">PENDING</pre>
<script>
function done(o){document.getElementById('r').textContent='RESULT:'+JSON.stringify(o);}
function caseFn(c){
  function st(){return {'画布':[cv.width,cv.height],
    '蛇头':snake[0]?{x:snake[0].x,y:snake[0].y}:null,
    '长度':snake.length,'得分':score,'方向':{x:dir.x,y:dir.y},
    '食物':food?{x:food.x,y:food.y}:null,
    '死亡':dead,'胜利':won,'计时器':!!timer,'最高分':best,'无报错':true,
    '食物在蛇身':!!(food&&snake.some(function(s){return s.x===food.x&&s.y===food.y;})),
    '食物检查':window.__foodCheck||null};}
  clearInterval(timer);reset();clearInterval(timer);window.__foodCheck=null;
  var s=c['起始数据'];
  if(typeof s==='string'){
    if(s.indexOf('铺满差一格')>=0){var cells=[];for(var y=0;y<20;y++)for(var x=0;x<20;x++){if(x===19&&y===19)continue;cells.push({x:x,y:y});}cells=cells.filter(function(p){return !(p.x===18&&p.y===19);});snake=[{x:18,y:19}].concat(cells);food={x:19,y:19};score=396;}
    else if(s.indexOf('右边界')>=0){snake=[{x:19,y:10},{x:18,y:10},{x:17,y:10}];dir={x:1,y:0};food={x:0,y:0};score=0;}
  }else if(s&&typeof s==='object'){
    if(s['蛇']==='铺满差一格'){var cs=[];for(var y=0;y<20;y++)for(var x=0;x<20;x++){if(x===19&&y===19)continue;cs.push({x:x,y:y});}cs=cs.filter(function(p){return !(p.x===18&&p.y===19);});snake=[{x:18,y:19}].concat(cs);}
    else if(s['蛇']){snake=s['蛇'].map(function(p){return {x:p.x,y:p.y};});}
    if(s['方向']){dir={x:s['方向'].x,y:s['方向'].y};}
    if('食物' in s){food=s['食物']?{x:s['食物'].x,y:s['食物'].y}:null;}
    if(typeof s['得分']==='number'){score=s['得分'];}
    if(typeof s['死亡']==='boolean'){dead=s['死亡'];}
    if(typeof s['胜利']==='boolean'){won=s['胜利'];}
    if(typeof s['最高分']==='number'){best=s['最高分'];try{localStorage.setItem('snake_best',best);}catch(e){}}
  }
  document.getElementById('score').textContent=score;
  document.getElementById('best').textContent=best;
  var drv=c['驱动']||'自动对局';
  if(drv==='自动对局'){if(!dead&&!won){step();}var steps=0;while(!dead&&!won&&steps<120000){var p=snake[0],x=p.x,y=p.y,nx;if(y===0){nx=x<19?{x:x+1,y:0}:{x:19,y:1};}else if(x===0){nx=y>1?{x:0,y:y-1}:{x:0,y:0};}else if(y===19&&x===1){nx={x:0,y:19};}else if(y&1){nx=x>1?{x:x-1,y:y}:{x:1,y:y+1};}else{nx=x<19?{x:x+1,y:y}:{x:19,y:y+1};}var dx=nx.x-x,dy=nx.y-y;var k=dx===1?'ArrowRight':dx===-1?'ArrowLeft':dy===1?'ArrowDown':'ArrowUp';document.dispatchEvent(new KeyboardEvent('keydown',{key:k}));step();steps++;}}
  return st();
}
function runCases(w){
  var out=[];
  (window.__CASES__||[]).forEach(function(c){
    try{out.push({id:c.id,'实际结束':w.eval("("+caseFn.toString()+")("+JSON.stringify(c)+")")});}
    catch(e){out.push({id:c.id,'错误':String(e)});}
  });
  return out;
}
const f=document.getElementById('f');
let tries=0;
const t=setInterval(function(){
  tries++;
  try{
    const w=f.contentWindow, d=w&&w.document;
    if(!w||!d||!d.getElementById('cv')){if(tries>80){clearInterval(t);done({ok:false,why:'页面未初始化'});}return;}
    if(window.__CASES__&&window.__CASES__.length){clearInterval(t);done({'用例':runCases(w)});return;}
    const snap=w.eval("(function(){return {snake:snake.length,score:score,dir:{x:dir.x,y:dir.y},cv:[cv.width,cv.height]};})()");
    clearInterval(t);
    const out={};
    out.canvas=snap.cv; out.snake=snap.snake; out.score=snap.score;
    const cv=d.getElementById('cv'), ctx=cv.getContext('2d');
    const px=ctx.getImageData(0,0,cv.width,cv.height).data;
    let green=0, red=0;
    for(let i=0;i<px.length;i+=4){
      const r=px[i], g=px[i+1], b=px[i+2];
      if(g>150&&r<130)green++;
      if(r>180&&g<130&&b<100)red++;}
    out.green=green; out.red=red;
    w.eval("clearInterval(timer)");
    d.dispatchEvent(new w.KeyboardEvent('keydown',{key:'ArrowUp'}));
    out.up=w.eval("dir.x===0&&dir.y===-1");
    w.eval("reset();clearInterval(timer)");
    out.eat=w.eval("(function(){var h=snake[0];food={x:h.x+1,y:h.y};step();return score;})()");
    out.eatLen=w.eval("snake.length");
    w.eval("reset();clearInterval(timer)");
    out.more=w.eval("(function(){var got=0;for(var k=0;k<10;k++){var h=snake[0];food={x:h.x+1,y:h.y};step();if(dead)break;got=score;}return got;})()");
    out.moreLen=w.eval("snake.length");
    w.eval("reset();clearInterval(timer)");
    out.max=w.eval("(function(){clearInterval(timer);var cells=[];for(var y=0;y<20;y++)for(var x=0;x<20;x++){if(x===19&&y===19)continue;cells.push({x:x,y:y});}cells=cells.filter(function(c){return !(c.x===18&&c.y===19);});snake=[{x:18,y:19}].concat(cells);dir={x:1,y:0};score=396;dead=false;won=false;food={x:19,y:19};step();return {score:score,len:snake.length,dead:dead,won:!!won,foodNull:food===null,tip:(document.getElementById('tip')||{}).textContent};})()");
    out.play=w.eval("(function(){clearInterval(timer);reset();clearInterval(timer);var steps=0; while(!dead&&!won&&steps<120000){var p=snake[0],x=p.x,y=p.y,nx; if(y===0){nx=x<19?{x:x+1,y:0}:{x:19,y:1};}else if(x===0){nx=y>1?{x:0,y:y-1}:{x:0,y:0};}else if(y===19&&x===1){nx={x:0,y:19};}else if(y&1){nx=x>1?{x:x-1,y:y}:{x:1,y:y+1};}else{nx=x<19?{x:x+1,y:y}:{x:19,y:y+1};} var dx=nx.x-x,dy=nx.y-y; var key=dx===1?'ArrowRight':dx===-1?'ArrowLeft':dy===1?'ArrowDown':'ArrowUp'; document.dispatchEvent(new KeyboardEvent('keydown',{key:key})); step(); steps++;} return {score:score,len:snake.length,dead:dead,won:!!won,steps:steps};})()");
    w.eval("reset();clearInterval(timer)");
    out.neg=w.eval("(function(){var r={};var dx=dir.x,dy=dir.y;try{document.dispatchEvent(new KeyboardEvent('keydown',{key:'x'}));}catch(e){r.err=String(e);}r.invalid=(dir.x===dx&&dir.y===dy);var s0=JSON.stringify(snake),sc=score;document.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowLeft'}));r.reverse=(dir.x===dx&&dir.y===dy&&JSON.stringify(snake)===s0&&score===sc);try{step();r.alive=!dead;}catch(e){r.err2=String(e);}return r;})()");
    out.wall=w.eval("(function(){snake=[{x:19,y:10},{x:18,y:10},{x:17,y:10}];dir={x:1,y:0};food={x:0,y:0};dead=false;won=false;score=0;step();return {dead:dead,headX:snake[0].x,len:snake.length};})()");
    w.eval("reset();clearInterval(timer)");
    out.edge=w.eval("(function(){snake=[{x:19,y:10},{x:19,y:11},{x:19,y:12}];dir={x:0,y:-1};food={x:0,y:0};dead=false;won=false;score=0;document.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowLeft'}));var turned=(dir.x===-1&&dir.y===0);step();return {turned:turned,alive:!dead,headX:snake[0].x,headY:snake[0].y};})()");
    out.free=w.eval("(function(){var bad=0,n=0;for(var k=0;k<200;k++){reset();clearInterval(timer);if(food&&snake.some(function(s){return s.x===food.x&&s.y===food.y;}))bad++;}reset();clearInterval(timer);for(var k=0;k<12;k++){var h=snake[0],nx=h.x+1;if(nx>=20)break;food={x:nx,y:h.y};step();if(food&&snake.some(function(s){return s.x===food.x&&s.y===food.y;}))bad++;n++;}return {checks:200+n,onBody:bad};})()");
    w.eval("reset();clearInterval(timer)");
    out.replay=w.eval("(function(){snake=[{x:19,y:10},{x:18,y:10},{x:17,y:10}];dir={x:1,y:0};food={x:0,y:0};dead=false;won=false;score=0;step();var died=dead;document.dispatchEvent(new KeyboardEvent('keydown',{key:' '}));var r={died:died,score:score,len:snake.length,dead:dead,timer:!!timer};clearInterval(timer);return r;})()");
    out.best=w.eval("(function(){var shown='';try{localStorage.setItem('snake_best','25');}catch(e){}reset();clearInterval(timer);shown=String((document.getElementById('best')||{}).textContent);return {shown:shown,ok:shown==='25'};})()");
    out.scoreText=(d.getElementById('score')||{}).textContent;
    const open=out.canvas[0]===400&&out.canvas[1]===400&&out.snake===3&&out.score===0;
    const render=out.green>0&&out.red>0;
    const eat=out.eat>=1&&out.eatLen>=4;
    const mx=!!out.max&&out.max.score===397&&out.max.len===400&&out.max.dead===true&&out.max.won===true;
    const play=!!out.play&&out.play.score===397&&out.play.won===true;
    const more=out.more>=10&&out.moreLen>=13&&mx&&play;
    const neg=!!out.neg&&out.neg.invalid===true&&out.neg.reverse===true&&!out.neg.err&&!out.neg.err2;
    const wall=!!out.wall&&out.wall.dead===true&&out.wall.headX===19&&out.wall.len===3;
    const edge=!!out.edge&&out.edge.turned===true&&out.edge.alive===true&&out.edge.headX===18&&out.edge.headY===10;
    const free=!!out.free&&out.free.onBody===0&&out.free.checks>=200;
    const replay=!!out.replay&&out.replay.died===true&&out.replay.score===0&&out.replay.len===3&&out.replay.dead===false&&out.replay.timer===true;
    const best=!!out.best&&out.best.ok===true;
    out.ok={open:open,control:out.up,render:render,eat:eat,more:more,max:mx,play:play,
            neg:neg,wall:wall,edge:edge,free:free,replay:replay,best:best};
    done(out);
  }catch(e){clearInterval(t);done({ok:{},why:String(e)});}
},100);
</script></body></html>"""


def _tmpdir() -> Path:
    base = Path(os.environ.get("TEMP") or ".")
    if str(base).upper().startswith("C:"):
        for d in "DEF":
            p = Path("%s:/AI/tmp" % d)
            try:
                p.mkdir(parents=True, exist_ok=True)
                return p
            except OSError:
                continue
    base.mkdir(parents=True, exist_ok=True)
    return base


def _browser() -> str:
    cands = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for p in cands:
        if Path(p).exists():
            return p
    return shutil.which("msedge") or shutil.which("chrome") or ""


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a, **k):
        pass


def _serve(directory: Path) -> tuple:
    handler = functools.partial(_Quiet, directory=str(directory))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]


def check(file: Path, want: str = "all", timeout: int = 90,
          cases: list | None = None) -> dict:
    if not file.exists():
        return {"ok": False, "why": "页面不存在：%s" % file}
    exe = _browser()
    if not exe:
        return {"ok": False, "why": "未找到 Edge/Chrome，无法做页面运行检查"}
    file = file.resolve()
    harness = file.parent / HARNESS_NAME
    harness.write_text(HARNESS % (file.name, json.dumps(cases or [], ensure_ascii=False)),
                       encoding="utf-8")
    httpd, port = _serve(file.parent)
    prof = Path(tempfile.mkdtemp(prefix="pagecheck_", dir=str(_tmpdir())))
    url = "http://127.0.0.1:%d/%s" % (port, HARNESS_NAME)
    try:
        r = subprocess.run(
            [exe, "--headless=new", "--disable-gpu", "--no-first-run",
             "--no-default-browser-check", "--disable-extensions",
             "--user-data-dir=%s" % prof, "--virtual-time-budget=8000",
             "--dump-dom", url],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout)
        text = (r.stdout or "") + "\n" + (r.stderr or "")
        m = re.search(r"RESULT:(\{.*?\})</pre>", text, re.S)
        if not m:
            m = re.search(r"RESULT:(\{.*\})", text, re.S)
        if not m:
            return {"ok": False, "why": "浏览器没有返回结果", "退出码": r.returncode}
        out = json.loads(m.group(1))
    except subprocess.TimeoutExpired:
        return {"ok": False, "why": "页面检查超时（%ss）" % timeout}
    except Exception as e:                                     # noqa: BLE001
        return {"ok": False, "why": "页面检查异常：%s" % e}
    finally:
        try:
            httpd.shutdown()
        except Exception:                                      # noqa: BLE001
            pass
        try:
            harness.unlink()
        except OSError:
            pass
        shutil.rmtree(prof, ignore_errors=True)
    if cases:
        rows = out.get("用例") or []
        bad = [r for r in rows if r.get("错误")]
        return {"ok": not bad and len(rows) == len(cases), "用例": rows, "原始": out}
    flags = out.get("ok") or {}
    if out.get("why"):
        return {"ok": False, "why": out["why"], "原始": out}
    need = (["open", "control", "render", "eat", "more", "max", "play",
             "neg", "wall", "edge", "free", "replay", "best"]
            if want == "all" else [want])
    ok = all(bool(flags.get(k)) for k in need)
    return {"ok": ok, "想要的检查": need, "结果": flags, "原始": out}


def _report(res: dict) -> None:
    if res.get("why"):
        print("[页面运行] 未通过：%s" % res["why"])
        return
    f = res.get("结果") or {}
    o = res.get("原始") or {}
    print("[页面运行] 启动：%s（画布 %s，蛇 %s 节，得分 %s）"
          % ("通过" if f.get("open") else "未通过",
             o.get("canvas"), o.get("snake"), o.get("score")))
    print("[页面运行] 控制：%s" % ("通过" if f.get("control") else "未通过"))
    print("[页面运行] 渲染：%s（绿 %s 红 %s）"
          % ("通过" if f.get("render") else "未通过", o.get("green"), o.get("red")))
    print("[页面运行] 吃食物：%s（得分 %s，长度 %s）"
          % ("通过" if f.get("eat") else "未通过", o.get("eat"), o.get("eatLen")))
    print("[页面运行] 连续吃：%s（%s 个，长度 %s）"
          % ("通过" if f.get("more") else "未通过", o.get("more"), o.get("moreLen")))
    mx = o.get("max") or {}
    print("[页面运行] 铺满上限：%s（得分 %s，长度 %s，胜利 %s）"
          % ("通过" if f.get("max") else "未通过", mx.get("score"), mx.get("len"),
             "是" if mx.get("won") else "否"))
    pl = o.get("play") or {}
    print("[页面运行] 实际对局：%s（得分 %s，长度 %s，胜利 %s，步数 %s）"
          % ("通过" if f.get("play") else "未通过", pl.get("score"), pl.get("len"),
             "是" if pl.get("won") else "否", pl.get("steps")))
    ng = o.get("neg") or {}
    wl = o.get("wall") or {}
    eg = o.get("edge") or {}
    fr = o.get("free") or {}
    rp = o.get("replay") or {}
    bs = o.get("best") or {}
    print("[页面运行] 负向按键：%s（非法键不转向 %s，反向被忽略 %s）"
          % ("通过" if f.get("neg") else "未通过",
             "是" if ng.get("invalid") else "否", "是" if ng.get("reverse") else "否"))
    print("[页面运行] 撞墙结束：%s（死亡 %s，头停在 x=%s，长度 %s）"
          % ("通过" if f.get("wall") else "未通过",
             "是" if wl.get("dead") else "否", wl.get("headX"), wl.get("len")))
    print("[页面运行] 贴边转向：%s（转向 %s，存活 %s，位置 %s,%s）"
          % ("通过" if f.get("edge") else "未通过",
             "是" if eg.get("turned") else "否", "是" if eg.get("alive") else "否",
             eg.get("headX"), eg.get("headY")))
    print("[页面运行] 食物位置：%s（检查 %s 次，落在蛇身 %s 次）"
          % ("通过" if f.get("free") else "未通过", fr.get("checks"), fr.get("onBody")))
    print("[页面运行] 死后重开：%s（得分 %s，长度 %s，计时器 %s）"
          % ("通过" if f.get("replay") else "未通过", rp.get("score"), rp.get("len"),
             "在" if rp.get("timer") else "无"))
    print("[页面运行] 最高分保留：%s（显示 %s）"
          % ("通过" if f.get("best") else "未通过", bs.get("shown")))
    print("[页面运行] 判定：%s" % ("通过" if res.get("ok") else "未通过"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True, help="要检查的 HTML 文件")
    ap.add_argument("--check", default="all",
                    choices=["all", "open", "control", "render", "eat", "more",
                             "max", "play", "neg", "wall", "edge", "free",
                             "replay", "best"])
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    res = check(Path(a.file), a.check)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        _report(res)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
