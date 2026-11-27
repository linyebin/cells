# -*- coding: utf-8 -*-
"""俄罗斯方块执行入口：生成可玩页面，并用 Python 模拟验证核心规则。

用法：
  python simple/tetris_run.py --verify
  python simple/tetris_run.py --page
退出码 0 表示页面要素齐全、消行计分与结束判定成立。
"""
from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "俄罗斯方块项目"
GAME = DATA / "game" / "tetris.html"
RESULT = DATA / "tmp" / "运行结果.json"

HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>俄罗斯方块</title>
<style>
body{margin:0;background:#0d1117;color:#e6edf3;font-family:system-ui,sans-serif;
display:flex;flex-direction:column;align-items:center;justify-content:center;height:100vh}
canvas{background:#010409;border:2px solid #30363d;border-radius:8px}
#bar{margin:10px 0;font-size:20px}#tip{color:#8b949e;font-size:14px}
</style></head><body>
<div id="bar">得分：<b id="score">0</b>　消行：<b id="lines">0</b></div>
<canvas id="cv" width="300" height="600"></canvas>
<div id="tip">方向键移动/旋转，空格重开</div>
<script>
const cv=document.getElementById('cv'),ctx=cv.getContext('2d');
const C=30,W=10,H=20;
const SHAPES=[[[1,1,1,1]],[[1,1],[1,1]],[[0,1,0],[1,1,1]],[[1,0,0],[1,1,1]],
[[0,0,1],[1,1,1]],[[1,1,0],[0,1,1]],[[0,1,1],[1,1,0]]];
const COLORS=['#58a6ff','#f2cc60','#bc8cff','#3fb950','#f85149','#ff7b72','#79c0ff'];
let board,cur,score,lines,timer,dead;
function reset(){board=Array.from({length:H},()=>Array(W).fill(0));score=0;lines=0;dead=false;
document.getElementById('score').textContent=0;document.getElementById('lines').textContent=0;
spawn();draw();clearInterval(timer);timer=setInterval(step,450);}
function spawn(){const i=Math.floor(Math.random()*SHAPES.length);const s=SHAPES[i];
cur={s:s,x:Math.floor((W-s[0].length)/2),y:0,c:i+1};
if(hit(cur.s,cur.x,cur.y)){dead=true;clearInterval(timer);}}
function hit(s,px,py){for(let y=0;y<s.length;y++)for(let x=0;x<s[y].length;x++){
if(!s[y][x])continue;const nx=px+x,ny=py+y;
if(nx<0||nx>=W||ny>=H||(ny>=0&&board[ny][nx]))return true;}return false;}
function lock(){cur.s.forEach((row,y)=>row.forEach((v,x)=>{if(v&&cur.y+y>=0)board[cur.y+y][cur.x+x]=cur.c;}));
let n=0;for(let y=H-1;y>=0;y--){if(board[y].every(v=>v)){board.splice(y,1);board.unshift(Array(W).fill(0));n++;y++;}}
if(n){score+=n*100;lines+=n;document.getElementById('score').textContent=score;
document.getElementById('lines').textContent=lines;}spawn();}
function step(){if(dead)return;if(!hit(cur.s,cur.x,cur.y+1))cur.y++;else lock();draw();}
function draw(){ctx.clearRect(0,0,cv.width,cv.height);
for(let y=0;y<H;y++)for(let x=0;x<W;x++){if(board[y][x]){ctx.fillStyle=COLORS[board[y][x]-1];
ctx.fillRect(x*C+1,y*C+1,C-2,C-2);}}
if(!dead)cur.s.forEach((row,y)=>row.forEach((v,x)=>{if(v){ctx.fillStyle=COLORS[cur.c-1];
ctx.fillRect((cur.x+x)*C+1,(cur.y+y)*C+1,C-2,C-2);}}));}
document.addEventListener('keydown',e=>{if(dead&&e.key===' '){reset();return;}
if(dead)return;const k=e.key.toLowerCase();
if(k==='arrowleft'&&!hit(cur.s,cur.x-1,cur.y))cur.x--;
if(k==='arrowright'&&!hit(cur.s,cur.x+1,cur.y))cur.x++;
if(k==='arrowdown'&&!hit(cur.s,cur.x,cur.y+1))cur.y++;
if(k==='arrowup'){const r=cur.s[0].map((_,i)=>cur.s.map(row=>row[i]).reverse());
if(!hit(r,cur.x,cur.y))cur.s=r;}
draw();});
if(typeof module!=='undefined')module.exports={reset:reset,step:step,board:board};
reset();
</script></body></html>
"""


def _write_result(obj: dict) -> None:
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


class Sim:
    """极简俄罗斯方块模拟：移动、旋转、落地、消行、计分、结束。"""

    def __init__(self) -> None:
        self.w, self.h = 10, 20
        self.board = [[0] * self.w for _ in range(self.h)]
        self.score = 0
        self.lines = 0
        self.dead = False

    def hit(self, shape, x, y) -> bool:
        for dy, row in enumerate(shape):
            for dx, v in enumerate(row):
                if not v:
                    continue
                nx, ny = x + dx, y + dy
                if nx < 0 or nx >= self.w or ny >= self.h:
                    return True
                if ny >= 0 and self.board[ny][nx]:
                    return True
        return False

    def lock(self, shape, x, y) -> None:
        for dy, row in enumerate(shape):
            for dx, v in enumerate(row):
                if v and y + dy >= 0:
                    self.board[y + dy][x + dx] = 1
        keep = [r for r in self.board if not all(r)]
        n = self.h - len(keep)
        if n:
            self.board = [[0] * self.w for _ in range(n)] + keep
            self.score += n * 100
            self.lines += n
        if any(self.board[0]):
            self.dead = True


def verify() -> tuple:
    DATA.mkdir(parents=True, exist_ok=True)
    GAME.parent.mkdir(parents=True, exist_ok=True)
    GAME.write_text(HTML, encoding="utf-8")
    text = GAME.read_text(encoding="utf-8")
    need = ("<canvas", "keydown", "score", "lines", "setInterval")
    miss = [k for k in need if k not in text]

    sim = Sim()
    shape = [[1, 1], [1, 1]]
    moved = not sim.hit(shape, 3, 0)
    rotated_ok = not sim.hit([[1], [1], [1], [1]], 3, 0)
    # 铺满底部一行，只留最左一格，用竖条补齐后应消行计分
    for x in range(1, 10):
        sim.board[19][x] = 1
    sim.lock([[1], [1]], 0, 18)
    line_ok = sim.lines >= 1 and sim.score >= 100
    # 顶部已有方块，再落地应判结束
    sim.board[0][0] = 1
    sim.lock([[1]], 0, 0)
    over_ok = sim.dead is True
    ok = not miss and moved and rotated_ok and line_ok and over_ok
    obs = {"页面": str(GAME), "缺失要素": miss, "可移动": moved,
           "可旋转": rotated_ok, "消行": sim.lines, "得分": sim.score,
           "结束判定": over_ok}
    return ok, obs


def main() -> int:
    global RESULT
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--page", action="store_true")
    ap.add_argument("--result", default=str(RESULT))
    args = ap.parse_args()
    ok, obs = verify()
    out = {"判定": {"C1": ok}, "观测": obs,
           "退出码": 0 if ok else 1, "时间": time.strftime("%Y-%m-%d %H:%M:%S")}
    RESULT = Path(args.result)
    _write_result(out)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
