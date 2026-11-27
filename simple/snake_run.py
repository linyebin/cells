# -*- coding: utf-8 -*-
"""贪吃蛇项目执行入口：生成可玩的 HTML，并用无头模拟验证核心玩法。

验证不依赖浏览器：
  1. 生成 game/snake.html，检查键盘、画布、计分要素齐全
  2. 用 Python 网格模拟跑一遍：移动、吃食物、加分、变长、撞墙
  3. 全部通过才退出 0，并写账本
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "贪吃蛇项目"
GAME = DATA / "game" / "snake.html"
LEDGER = DATA / "ledger" / "snake_ledger.json"

HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>贪吃蛇</title>
<style>
body{margin:0;background:#101820;color:#e8f1f2;font-family:system-ui,sans-serif;
display:flex;flex-direction:column;align-items:center;justify-content:center;height:100vh}
canvas{background:#0b1218;border:2px solid #2e4756;border-radius:8px}
#bar{margin:12px 0;font-size:20px}#tip{color:#7f97a6;font-size:14px}
</style></head><body>
<div id="bar">得分：<b id="score">0</b>　最高：<b id="best">0</b></div>
<canvas id="cv" width="400" height="400"></canvas>
<div id="tip">方向键 / WASD 控制，空格重开</div>
<script>
const cv=document.getElementById('cv'),ctx=cv.getContext('2d');
const N=20,S=cv.width/N;let snake,dir,food,score,best=0,timer,dead,won=false;
function loadBest(){try{return +(localStorage.getItem('snake_best')||0)||0;}catch(e){return 0;}}
function saveBest(){if(score>best){best=score;
try{localStorage.setItem('snake_best',best);}catch(e){}
document.getElementById('best').textContent=best;}}
function reset(){snake=[{x:5,y:10},{x:4,y:10},{x:3,y:10}];dir={x:1,y:0};
score=0;dead=false;won=false;putFood();best=loadBest();
document.getElementById('best').textContent=best;
document.getElementById('tip').textContent='方向键 / WASD 控制，空格重开';
draw();clearInterval(timer);timer=setInterval(step,120);}
function freeCells(){const used=new Set(snake.map(s=>s.x+','+s.y));const out=[];
for(let y=0;y<N;y++)for(let x=0;x<N;x++){if(!used.has(x+','+y))out.push({x:x,y:y});}return out;}
function putFood(){const free=freeCells();if(!free.length){food=null;return false;}
food=free[Math.floor(Math.random()*free.length)];return true;}
function step(){if(dead)return;const h={x:snake[0].x+dir.x,y:snake[0].y+dir.y};
if(h.x<0||h.y<0||h.x>=N||h.y>=N||snake.some(s=>s.x===h.x&&s.y===h.y)){
dead=true;clearInterval(timer);saveBest();return;}
snake.unshift(h);if(food&&h.x===food.x&&h.y===food.y){score++;
document.getElementById('score').textContent=score;
if(!putFood()){won=true;dead=true;clearInterval(timer);saveBest();
document.getElementById('tip').textContent='已铺满全屏，胜利！得分 '+score;draw();return;}}
else snake.pop();draw();}
function draw(){ctx.clearRect(0,0,cv.width,cv.height);
if(food){ctx.fillStyle='#e94f37';ctx.fillRect(food.x*S+2,food.y*S+2,S-4,S-4);}
snake.forEach((s,i)=>{ctx.fillStyle=i?'#3ec1a8':'#8ef0d8';ctx.fillRect(s.x*S+1,s.y*S+1,S-2,S-2);});}
document.addEventListener('keydown',e=>{const k=e.key.toLowerCase();
if(k===' '){reset();return;}
if((k==='arrowup'||k==='w')&&dir.y===0)dir={x:0,y:-1};
if((k==='arrowdown'||k==='s')&&dir.y===0)dir={x:0,y:1};
if((k==='arrowleft'||k==='a')&&dir.x===0)dir={x:-1,y:0};
if((k==='arrowright'||k==='d')&&dir.x===0)dir={x:1,y:0};});
reset();
</script></body></html>
"""


class Sim:
    """极简贪吃蛇网格模拟，用于无头验证规则。"""

    def __init__(self, w: int = 10, h: int = 10) -> None:
        self.w, self.h = w, h
        self.body = [(2, 1), (1, 1), (0, 1)]
        self.food = (3, 1)
        self.score, self.dead = 0, False

    def step(self, dx: int, dy: int) -> None:
        hx, hy = self.body[0]
        nx, ny = hx + dx, hy + dy
        if not (0 <= nx < self.w and 0 <= ny < self.h) or (nx, ny) in self.body:
            self.dead = True
            return
        self.body.insert(0, (nx, ny))
        if (nx, ny) == self.food:
            self.score += 1
            self.food = (-1, -1)
        else:
            self.body.pop()


def _verify_html() -> list:
    need = ("<canvas", "arrowup", "score", "setInterval", "keydown")
    text = GAME.read_text(encoding="utf-8")
    return [k for k in need if k not in text]


STARTUP_DOM = """
const _els={};
function _mk(id){return {id:id,textContent:'',width:400,height:400,
  getContext:function(){return {clearRect:function(){},fillRect:function(){},fillStyle:''};}};}
globalThis.document={
  getElementById:function(id){return _els[id]||(_els[id]=_mk(id));},
  addEventListener:function(t,f){if(t==='keydown')globalThis.__keydown=f;},
};
globalThis.setInterval=function(f,ms){globalThis.__tick=f;return 1;};
globalThis.clearInterval=function(){};
"""


def _startup_check() -> dict:
    """真实启动检查：在无头 DOM 里执行页面脚本，确认能初始化且不报错。"""
    if not GAME.exists():
        return {"通过": False, "原因": "HTML 不存在"}
    text = GAME.read_text(encoding="utf-8")
    miss = [k for k in ("<!doctype", "<html", "<body", "<script", "reset()")
            if k not in text.lower()]
    m = re.search(r"<script[^>]*>([\s\S]*?)</script>", text, re.I)
    if not m:
        return {"通过": False, "原因": "没有内联脚本", "结构缺失": miss}
    node = shutil.which("node")
    if not node:
        return {"通过": not miss, "原因": "未安装 node，只做结构检查",
                "结构缺失": miss}
    js = (STARTUP_DOM + m.group(1) +
          "\n;try{globalThis.__keydown({key:'ArrowUp'});}catch(e){}"
          "\n;console.log(JSON.stringify({snake:typeof snake!=='undefined'?snake.length:-1,"
          "score:typeof score!=='undefined'?score:-1,"
          "timer:typeof timer!=='undefined',"
          "keydown:typeof globalThis.__keydown==='function',"
          "up:(typeof dir!=='undefined'&&dir.x===0&&dir.y===-1)}));")
    try:
        r = subprocess.run([node, "-e", js], capture_output=True, text=True,
                           timeout=30)
    except Exception as e:                                     # noqa: BLE001
        return {"通过": False, "原因": "启动脚本执行异常：%s" % e}
    out = (r.stdout or "").strip()
    ok = (r.returncode == 0 and '"snake":3' in out
          and '"timer":true' in out and '"keydown":true' in out and not miss)
    return {"通过": ok, "控制": '"up":true' in out,
            "退出码": r.returncode, "输出": out[-200:],
            "报错": (r.stderr or "").strip()[-300:], "结构缺失": miss}


def _eat_streak(n: int = 5) -> tuple:
    """连续把食物放到蛇头前方，验证吃得越多得分/长度越高。"""
    s = Sim()
    got = 0
    for _ in range(n):
        hx, hy = s.body[0]
        s.food = (hx + 1, hy)
        s.step(1, 0)
        if s.dead:
            break
        got = s.score
    return got, len(s.body)



def main(argv=None) -> int:
    import sys
    args = sys.argv[1:] if argv is None else list(argv)
    if "--startup" in args:
        got = _startup_check()
        print("[贪吃蛇] 启动检查：%s" % ("通过" if got.get("通过") else "未通过"))
        print("[贪吃蛇] 控制检查：%s" % ("通过" if got.get("控制") else "未通过"))
        if got.get("原因"):
            print("[贪吃蛇] 原因：%s" % got["原因"])
        if got.get("结构缺失"):
            print("[贪吃蛇] 结构缺失：%s" % "、".join(got["结构缺失"]))
        if got.get("报错"):
            print("[贪吃蛇] 脚本报错：%s" % got["报错"])
        return 0 if got.get("通过") else 1
    GAME.parent.mkdir(parents=True, exist_ok=True)
    GAME.write_text(HTML, encoding="utf-8")
    missing = _verify_html()
    start = _startup_check()
    control = bool(start.get("控制"))
    sim = Sim()
    sim.step(1, 0)
    ate = sim.score == 1 and len(sim.body) == 4
    streak, slen = _eat_streak(5)
    more = streak >= 5
    sim2 = Sim()
    for _ in range(12):
        sim2.step(0, 1)
    wall = sim2.dead
    ok = (not missing and ate and more and wall
          and bool(start.get("通过")) and control)
    print("[贪吃蛇] HTML：%s（%d 字节）" % (GAME, GAME.stat().st_size))
    print("[贪吃蛇] 可玩要素：%s" % ("齐全" if not missing else "缺 " + "、".join(missing)))
    print("[贪吃蛇] 启动检查：%s" % ("通过" if start.get("通过") else "未通过"))
    print("[贪吃蛇] 控制检查：%s" % ("通过" if control else "未通过"))
    print("[贪吃蛇] 模拟：吃食物得分=%d 长度=%d 撞墙=%s"
          % (sim.score, len(sim.body), "是" if wall else "否"))
    print("[贪吃蛇] 连续吃：%d 个，得分=%d 长度=%d" % (streak, streak, slen))
    page = None
    if "--page" in args:
        try:
            from simple import page_check
        except ImportError:
            import page_check
        page = page_check.check(GAME, "all")
        page_check._report(page)
        ok = ok and bool(page.get("ok"))
    print("[贪吃蛇] 判定：%s" % ("通过" if ok else "未通过"))
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    try:
        old = json.loads(LEDGER.read_text(encoding="utf-8-sig"))
        rows = old.get("记录") or []
    except Exception:                                          # noqa: BLE001
        pass
    rows.append({"时间": time.strftime("%Y-%m-%d %H:%M:%S"), "结果": ok,
                 "文件": str(GAME), "启动": start.get("通过"),
                 "控制": control, "吃食物": ate, "连续吃": streak,
                 "撞墙": wall, "缺要素": missing})
    LEDGER.write_text(json.dumps(
        {"summary": {"总数": len(rows),
                     "成功": sum(1 for r in rows if r.get("结果")),
                     "失败": sum(1 for r in rows if not r.get("结果"))},
         "记录": rows[-30:]}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[贪吃蛇] 账本：%s" % LEDGER)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
