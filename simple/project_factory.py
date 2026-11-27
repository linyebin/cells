# -*- coding: utf-8 -*-
"""项目工厂：事项模块连续借不到入口时，按需建一个能真实承接的新项目。

目前覆盖：
  分辨率/画质/超分/高清  →  图像超分项目（代码放大，落 D 盘）

产物：data/<项目名>/ 下的 project/start/action/finish/data/heartbeat_config，
以及隐藏心跳脚本与计划任务（失败只记录，不影响项目本身可被借用）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
PY = r"C:\Python314\python.exe"
VBS = ROOT / "simple" / "run_hidden.vbs"

IMAGE_KEYS = ("分辨率", "画质", "超分", "高清", "放大")
IMAGE_PROJECT = "图像超分项目"

TEXT2IMG_KEYS = ("文字转图片", "文生图", "生成图片", "图片生成", "画图")
WORD_PROJECT = "word_to_image"
WORD_SKIP = {"heartbeat", "ledger", "tmp", "generated", "feedback", "flow",
             "inbox", "outbox", "items", "bg", "__pycache__"}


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


def _register_heartbeat(name: str, slug: str) -> str:
    bat = ROOT / "simple" / ("heartbeat_%s.bat" % slug)
    bat.write_text(
        "@echo off\n"
        "chcp 65001 >nul\n"
        "set PYTHONIOENCODING=utf-8\n"
        "cd /d %s\n"
        "%s simple\\req_heartbeat.py -p \"%s\" --once --execute --due "
        ">> data\\%s\\heartbeat\\scheduler.log 2>&1\n"
        % (ROOT, PY, name, name), encoding="utf-8")
    task = "CellHeartbeat" + slug.upper()
    tr = 'wscript.exe //B "%s" "%s" "%s"' % (VBS, ROOT, bat)
    try:
        r = subprocess.run(
            'schtasks /Create /TN "%s" /TR "%s" /SC MINUTE /MO 5 /F'
            % (task, tr.replace('"', '\\"')),
            shell=True, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=60)
        return task if r.returncode == 0 else "未注册(%s)" % (r.stderr or r.stdout or "")[:120]
    except Exception as e:                                     # noqa: BLE001
        return "未注册(%s)" % e


def ensure_for_module(pid: str, module: str, base: Path,
                      inp: dict = None) -> str:
    """按模块能力建项目；返回项目名，无法承接返回空串。"""
    if any(k in module for k in TEXT2IMG_KEYS):
        return _ensure_word_to_image(pid, module, inp)
    if not any(k in module for k in IMAGE_KEYS):
        return ""
    name = IMAGE_PROJECT
    d = DATA / name
    inp = inp or _load(base / "data.json").get("输入数据") or {}
    if not inp:
        inp = _load(base.parent.parent / "data.json").get("输入数据") or {}
    if not (d / "project.json").exists():
        _write(d / "project.json", {
            "名称": name, "类型": "执行项目", "阶段": "建设中",
            "能力": ["超分", "高清", "放大", "分辨率", "图像增强",
                     "图片", "清晰度", "画质"],
            "来源": "项目工厂", "说明": "承接分辨率/画质类缺口，代码放大并落 D 盘",
        })
        _write(d / "start.json", {
            "判断": [
                {"条件": "输入图存在且可读", "判据": "输入数据.文件 可打开"},
                {"条件": "输出盘可写", "判据": "D:\\AI\\output\\upscale 可建目录"},
                {"条件": "放大后宽高都大于输入", "判据": "输出尺寸 > 输入尺寸"},
            ],
            "说明": "只做放大落盘，不改目标项目源码",
        })
        _write(d / "action.json", {
            "验证入口": "%s simple\\image_upscale_run.py" % PY,
            "安装目录": "",
            "成功判据": "输出宽高均大于输入且文件可读",
            "操作": [{"名称": "代码放大", "做什么": "按 2 倍 LANCZOS 放大并落 D 盘"}],
        })
        _write(d / "finish.json", {
            "title": "%s：结束判据" % name,
            "核心需求": {"id": "C1", "名称": "把输入图放大到超过基线并落盘",
                          "状态": "待执行"},
            "判据": [
                {"id": "F1", "名称": "输出文件存在", "critical": True},
                {"id": "F2", "名称": "输出宽高均大于输入", "critical": True},
                {"id": "F3", "名称": "文件可读", "critical": True},
                {"id": "N1", "名称": "未改目标项目源码", "critical": True},
            ],
            "分需求": {"正相关": [], "负相关": []},
        })
        _write(d / "heartbeat_config.json", {
            "执行周期秒": 300, "成功间隔秒": 3600, "深睡间隔秒": 86400,
            "动态计划": False, "沉睡": False,
        })
        task = _register_heartbeat(name, "hd")
        _write(d / "project.json", {
            **_load(d / "project.json"), "心跳任务": task,
        })
    data = _load(d / "data.json")
    if not data.get("输入数据"):
        _write(d / "data.json", {
            "输入数据": inp, "基线": inp, "目标": "宽高均大于输入（默认 2 倍）",
            "来源项目": pid, "来源模块": module,
        })
    _write(d / "评估.json", {
        "时间": _now(), "来源项目": pid, "模块": module,
        "原因": "内部没有可借用该模块能力的项目",
        "事实": {"输入": inp, "已有项目能力": "无超分/高清承接方"},
        "工作量": "中：需要代码放大或接入线上超分模型",
        "结论": "新建项目", "项目": name,
    })
    return name


GAME_KEYS = ("贪吃蛇", "小游戏", "游戏")
GAME_PROJECT = "贪吃蛇项目"

GAME_NAMES = (
    "贪吃蛇", "超级马里奥", "马里奥", "俄罗斯方块", "扫雷", "五子棋", "井字棋",
    "象棋", "围棋", "跳棋", "黑白棋", "坦克大战", "飞机大战", "打砖块", "推箱子",
    "华容道", "数独", "2048", "消消乐", "连连看", "斗地主", "塔防", "跑酷",
    "赛车", "平台跳跃", "我的世界", "植物大战僵尸", "愤怒的小鸟",
)
_GAME_SKIP = {"", "游戏", "小游戏", "一下", "一会", "一个", "这个", "那个", "什么"}


def game_title(text: str) -> str:
    """从对话里提取游戏名；不是游戏需求返回空串。"""
    t = str(text or "").strip()
    for k in GAME_NAMES:
        if k in t:
            return k
    m = re.search(r"(?:玩|打|做|建|开发|创建|来一局|打一局|玩一局)\s*"
                  r"([\u4e00-\u9fa5A-Za-z0-9]{2,10}?)(?:游戏)?\s*$", t)
    if not m:
        return ""
    got = m.group(1).strip()
    return "" if got in _GAME_SKIP else got


def ensure_game(text: str) -> str:
    """对话里的游戏需求：贪吃蛇走现成模板，其它游戏建独立项目骨架。"""
    title = game_title(text)
    if not title:
        return ""
    if title == "俄罗斯方块":
        return _ensure_tetris(text)
    if title != "贪吃蛇":
        return _ensure_game_skeleton(title, text)
    name = GAME_PROJECT
    d = DATA / name
    if (d / "project.json").exists():
        return name
    _write(d / "project.json", {
        "名称": name, "类型": "执行项目", "阶段": "建设中",
        "能力": ["贪吃蛇", "小游戏", "游戏", "键盘控制", "计分"],
        "来源": "对话需求", "说明": "生成可玩的贪吃蛇，用无头模拟验证核心玩法",
    })
    _write(d / "start.json", {
        "判断": [
            {"条件": "游戏目录可写", "判据": "data/贪吃蛇项目/game 可建"},
            {"条件": "执行入口可运行", "判据": "python simple\\snake_run.py 退出码 0"},
            {"条件": "核心玩法成立", "判据": "移动/吃食物/加分/变长/撞墙 模拟通过"},
        ],
    })
    _write(d / "action.json", {
        "验证入口": "%s simple\\snake_run.py --page" % PY,
        "成功判据": "页面能启动、键盘可控、吃食物加分变长、连续吃持续得分、撞墙成立",
        "操作": [
            {"名称": "正常打开游戏",
             "做什么": "页面在浏览器里加载并初始化，无脚本报错，出现蛇和食物",
             "入口": "%s simple\\page_check.py --file data\\%s\\game\\snake.html --check open"
                     % (PY, d.name)},
            {"名称": "键盘正常控制",
             "做什么": "方向键/WASD 改变方向，蛇按新方向移动，反向操作不会自撞",
             "入口": "%s simple\\page_check.py --file data\\%s\\game\\snake.html --check control"
                     % (PY, d.name)},
            {"名称": "正常吃到食物",
             "做什么": "蛇头碰到食物后得分 +1，蛇身长度增加",
             "入口": "%s simple\\page_check.py --file data\\%s\\game\\snake.html --check eat"
                     % (PY, d.name)},
            {"名称": "吃得越多越好",
             "做什么": "连续吃到多个食物，得分和长度持续增加并达到目标",
             "入口": "%s simple\\page_check.py --file data\\%s\\game\\snake.html --check more"
                     % (PY, d.name)},
        ],
    })
    _write(d / "finish.json", {
        "title": "%s：结束判据" % name,
        "核心需求": {"id": "C1",
                      "名称": "打开就能玩，键盘可控、能计分、无报错",
                      "状态": "待执行"},
        "判据": [
            {"id": "F0", "名称": "页面能正常启动（无脚本报错）", "critical": True},
            {"id": "F1", "名称": "HTML 已生成", "critical": True},
            {"id": "F2", "名称": "键盘/画布/计分要素齐全", "critical": True},
            {"id": "F3", "名称": "吃食物能加分变长", "critical": True},
            {"id": "F4", "名称": "撞墙判定成立", "critical": True},
            {"id": "N1", "名称": "未改动其它项目源码", "critical": True},
        ],
        "分需求": {"正相关": [], "负相关": []},
        "说明": "先保证可玩，再扩玩法、接调优/赚钱/素材项目。",
    })
    _write(d / "data.json", {
        "玩法": ["经典", "加速", "穿墙", "障碍", "双人", "排行榜"],
        "衔接": ["图片生成做皮肤", "语音生成做音效",
                 "调优项目做可玩性/性能", "赚钱计划做皮肤与广告"],
        "输出": "data/贪吃蛇项目/game/snake.html",
    })
    _write(d / "heartbeat_config.json", {
        "执行周期秒": 60, "成功间隔秒": 3600, "深睡间隔秒": 86400,
        "探索阈值": 2, "动态计划": False, "沉睡": False,
    })
    task = _register_heartbeat(name, "snake")
    _write(d / "project.json", {**_load(d / "project.json"), "心跳任务": task})
    return name

def _word_srcs() -> list:
    out = []
    env = os.environ.get("CELL_WORD_SRC")
    if env:
        out.append(Path(env))
    out.append(ROOT / "simple" / "templates" / "word_to_image")
    out.append(ROOT / "data" / "word_to_image")
    return out


def _word_runner_srcs() -> list:
    out = []
    env = os.environ.get("CELL_WORD_RUNNER")
    if env:
        out.append(Path(env))
    out.append(ROOT / "simple" / "templates" / "word_to_image_run.py")
    out.append(ROOT / "simple" / "word_to_image_run.py")
    return out


def _copy_word_project(d: Path) -> bool:
    src = next((x for x in _word_srcs() if (x / "project.json").exists()), None)
    if not src:
        return False
    d.mkdir(parents=True, exist_ok=True)
    for x in src.iterdir():
        if x.name in WORD_SKIP:
            continue
        dst = d / x.name
        if x.is_dir():
            shutil.copytree(x, dst, dirs_exist_ok=True)
        else:
            shutil.copy2(x, dst)
    return True


def _copy_word_runner() -> None:
    dst = ROOT / "simple" / "word_to_image_run.py"
    if dst.exists():
        return
    src = next((x for x in _word_runner_srcs() if x.exists()), None)
    if src:
        shutil.copy2(src, dst)


def _reset_word_project(d: Path) -> None:
    fin = _load(d / "finish.json")
    core = fin.get("核心需求")
    if isinstance(core, dict):
        core["状态"] = "待执行"
        core.pop("证据", None)
        core.pop("用例结果", None)
    for xs in (fin.get("分需求") or {}).values():
        for r in xs or []:
            if isinstance(r, dict):
                r["状态"] = "待执行"
                r.pop("证据", None)
                r.pop("用例结果", None)
    fin.pop("验证时间", None)
    _write(d / "finish.json", fin)
    for f in (d / "requirements").glob("*/finish.json"):
        x = _load(f)
        if "状态" in x:
            x["状态"] = "待执行"
        for k in ("证据", "用例结果", "验证时间", "结果", "实际结束"):
            x.pop(k, None)
        _write(f, x)
    dj = _load(d / "data.json")
    if dj:
        dj["待执行"] = []
        dj["已执行"] = []
        _write(d / "data.json", dj)


def _ensure_word_to_image(pid: str, module: str, inp: dict = None) -> str:
    name = WORD_PROJECT
    d = DATA / name
    if not (d / "project.json").exists():
        if not _copy_word_project(d):
            return _ensure_skeleton(module, source=pid, inp=inp)
        _reset_word_project(d)
        _copy_word_runner()
    led = d / "ledger" / "word_to_image_ledger.json"
    if not led.exists():
        led.parent.mkdir(parents=True, exist_ok=True)
        _write(led, {"pid": name, "created_at": _now(), "updated_at": _now(),
                     "summary": {}, "requirements": []})
    if not (d / "heartbeat_config.json").exists():
        _write(d / "heartbeat_config.json", {
            "执行周期秒": 300, "成功间隔秒": 3600, "深睡间隔秒": 86400,
            "动态计划": False, "沉睡": False,
        })
    task = _register_heartbeat(name, "word")
    pj = _load(d / "project.json")
    pj["心跳任务"] = task
    if str(pj.get("类型") or "") in ("", "内部项目"):
        pj["类型"] = "执行项目"
    pj.setdefault("阶段", "建设中")
    caps = [str(x) for x in (pj.get("能力") or [])]
    for k in ("文字转图片", "文生图", "图片生成", "出图"):
        if k not in caps:
            caps.append(k)
    pj["能力"] = caps
    _write(d / "project.json", pj)
    dj = _load(d / "data.json")
    if inp and not dj.get("输入数据"):
        dj["输入数据"] = inp
    if inp and not dj.get("基线"):
        dj["基线"] = inp
    if dj:
        _write(d / "data.json", dj)
    _write(d / "评估.json", {
        "时间": _now(), "来源项目": pid, "模块": module,
        "原因": "项目调配没有可承接「文字转图片」的现成项目",
        "事实": {"外部工程": os.environ.get("CELL_WORD_SRC") or "未内置（可用 CELL_WORD_SRC 指定）", "承接方式": "复制调用器与项目数据"},
        "结论": "新建项目", "项目": name,
    })
    return name


def _ensure_skeleton(need: str, source: str = "对话", inp: dict = None) -> str:
    base = re.sub(r"[\\/:*?\"<>|\s]", "", str(need))[:12] or "新需求项目"
    name, n = base, 2
    while (DATA / name / "project.json").exists():
        name = "%s%d" % (base, n)
        n += 1
    d = DATA / name
    task = _register_heartbeat(name, "dm%s" % hashlib.md5(name.encode("utf-8")).hexdigest()[:6])
    _write(d / "project.json", {
        "名称": name, "类型": "执行项目", "阶段": "建设中",
        "能力": [str(need), "待补入口"], "来源": source,
        "说明": "项目工厂按新需求生成的骨架，等待补执行入口",
        "心跳任务": task,
    })
    _write(d / "data.json", {
        "输入数据": inp or {"原始需求": str(need)}, "基线": inp or {},
    })
    _write(d / "start.json", {"判断": [], "说明": "新需求项目骨架，等待补执行入口"})
    _write(d / "action.json", {
        "验证入口": "", "安装目录": "", "成功判据": "待补充", "操作": [],
    })
    _write(d / "finish.json", {
        "title": "%s：结束判据" % name,
        "核心需求": {"id": "C1", "名称": str(need), "状态": "待执行",
                      "判据": "待补充"},
        "判据": [], "分需求": {"正相关": [], "负相关": []},
    })
    _write(d / "heartbeat_config.json", {
        "执行周期秒": 300, "成功间隔秒": 3600, "深睡间隔秒": 86400,
        "动态计划": False, "沉睡": False,
    })
    _write(d / "评估.json", {
        "时间": _now(), "来源项目": source, "模块": str(need),
        "结论": "新建骨架项目", "项目": name,
    })
    return name


def ensure_demand(need: str, source: str = "对话", inp: dict = None) -> str:
    """按新需求建项目：已知能力直接落地，未知能力建骨架。"""
    need = str(need or "").strip()
    if not need:
        return ""
    if game_title(need):
        return ensure_game(need)
    if any(k in need for k in ("C盘清理", "清理C盘", "磁盘清理", "空间清理")):
        return _ensure_disk_clean(need, source, inp or {})
    got = ensure_for_module(source, need, DATA / "项目调配", inp or {})
    if got:
        return got
    if any(k in need for k in GAME_KEYS):
        return ensure_game(need)
    return _ensure_skeleton(need, source=source, inp=inp)

def _ensure_game_skeleton(title: str, text: str) -> str:
    base = re.sub(r"[\\/:*?\"<>|\s]", "", title)[:16] or "新游戏"
    name = base + "项目"
    d = DATA / name
    if (d / "project.json").exists():
        return name
    task = _register_heartbeat(
        name, "game%s" % hashlib.md5(name.encode("utf-8")).hexdigest()[:6])
    _write(d / "project.json", {
        "名称": name, "类型": "执行项目", "阶段": "建设中",
        "能力": [title, "游戏", "小游戏", "待补入口"],
        "来源": "对话游戏",
        "说明": "对话提出「%s」游戏需求，尚未实现，等待补游戏页与执行入口" % title,
        "心跳任务": task,
    })
    _write(d / "data.json", {
        "输入数据": {"游戏": title, "原始需求": str(text)},
        "基线": {"游戏": title},
    })
    _write(d / "start.json", {"判断": [
        {"条件": "游戏页可加载", "判据": "待补执行入口"},
        {"条件": "键盘可控", "判据": "待补执行入口"},
    ]})
    _write(d / "action.json", {
        "验证入口": "", "安装目录": "",
        "成功判据": "可加载、键盘可控、计分、无报错", "操作": [],
    })
    _write(d / "finish.json", {
        "title": "%s：结束判据" % name,
        "核心需求": {"id": "C1",
                      "名称": "打开就能玩 %s，键盘可控、有计分、无报错" % title,
                      "状态": "待执行", "判据": "待补充"},
        "判据": [
            {"id": "F0", "名称": "页面能正常启动", "critical": True},
            {"id": "F1", "名称": "键盘可控", "critical": True},
            {"id": "F2", "名称": "能计分", "critical": True},
        ],
        "分需求": {"正相关": [], "负相关": []},
        "说明": "游戏尚未实现，先登记需求与测试数据；缺入口由公共链升级。",
    })
    _write(d / "heartbeat_config.json", {
        "执行周期秒": 60, "成功间隔秒": 3600, "深睡间隔秒": 86400,
        "探索阈值": 2, "动态计划": False, "沉睡": False,
    })
    _write(d / "评估.json", {
        "时间": _now(), "来源项目": "对话", "模块": title,
        "原因": "对话提出游戏需求，现有模板只有贪吃蛇",
        "结论": "新建独立游戏项目骨架", "项目": name,
    })
    return name


def _ensure_tetris(text: str) -> str:
    """俄罗斯方块：生成可玩页面 + 规则验证入口，不再只是骨架。"""
    name = "俄罗斯方块项目"
    d = DATA / name
    if (d / "project.json").exists():
        return name
    task = _register_heartbeat(name, "tetris")
    entry = "%s simple\\tetris_run.py --verify" % PY
    _write(d / "project.json", {
        "名称": name, "类型": "执行项目", "阶段": "建设中",
        "能力": ["俄罗斯方块", "游戏", "键盘控制", "消行计分"],
        "来源": "对话游戏", "说明": "生成可玩的俄罗斯方块，用页面要素 + 规则模拟验证",
        "心跳任务": task,
    })
    _write(d / "start.json", {"判断": [
        {"条件": "游戏页可加载", "判据": "data/俄罗斯方块项目/game/tetris.html 存在"},
        {"条件": "执行入口可运行", "判据": "python simple\\tetris_run.py --verify 退出码 0"},
        {"条件": "核心玩法成立", "判据": "移动/旋转/消行/计分/结束 模拟通过"},
    ]})
    _write(d / "action.json", {
        "验证入口": entry,
        "成功判据": "页面可玩、键盘可控、消行得分、结束可判、无报错",
        "操作": [
            {"名称": "正常打开游戏", "做什么": "生成并加载俄罗斯方块页面",
             "入口": entry},
            {"名称": "键盘正常控制", "做什么": "方向键移动，上键旋转",
             "入口": entry},
            {"名称": "消行得分", "做什么": "填满一行后消除并加分",
             "入口": entry},
            {"名称": "游戏结束与重开", "做什么": "顶部堆满判结束，空格重开",
             "入口": entry},
        ],
    })
    _write(d / "finish.json", {
        "title": "%s：结束判据" % name,
        "核心需求": {"id": "C1", "名称": "打开就能玩，键盘可控、能消行计分、无报错",
                      "状态": "待执行"},
        "判据": [
            {"id": "F0", "名称": "页面能正常启动", "critical": True},
            {"id": "F1", "名称": "画布/键盘/计分要素齐全", "critical": True},
            {"id": "F2", "名称": "移动与旋转成立", "critical": True},
            {"id": "F3", "名称": "消行加分成立", "critical": True},
            {"id": "F4", "名称": "结束判定成立", "critical": True},
        ],
        "分需求": {"正相关": [], "负相关": []},
    })
    _write(d / "data.json", {"输出": "data/%s/game/tetris.html" % name,
                             "说明": "命令行入口驱动验证；页面可直接打开游玩"})
    _write(d / "heartbeat_config.json", {
        "执行周期秒": 60, "成功间隔秒": 3600, "深睡间隔秒": 86400,
        "探索阈值": 2, "动态计划": False, "沉睡": False,
    })
    req = d / "requirements" / "C1"
    _write(req / "data.json", {
        "项目": name, "需求id": "C1", "需求": "打开就能玩，键盘可控、能消行计分、无报错",
        "输入数据": {},
        "测试数据": {
            "正向": [{"id": "P1", "名称": "入口验证通过", "起始数据": {},
                      "结束数据": "退出码=0"}],
            "边界": [{"id": "B1", "名称": "限定时间内完成",
                      "起始数据": {"超时": 120}, "结束数据": "退出码=0"}],
        },
    })
    _write(req / "start.json", {"判断": [{"条件": "入口可运行", "判据": "退出码 0"}]})
    _write(req / "action.json", {"入口": entry, "成功判据": "退出码 0"})
    _write(req / "finish.json", {"核心需求": {"id": "C1", "状态": "待执行"},
                                 "判据": "退出码 0"})
    return name


def _ensure_disk_clean(need: str, source: str, inp: dict) -> str:
    """C 盘查看/清理：扫描 C 盘，边界可指定路径；清理只作用于限定目录。"""
    name = "C盘清理项目"
    d = DATA / name
    if (d / "project.json").exists():
        return name
    task = _register_heartbeat(name, "disk")
    entry = "%s simple\\disk_clean_run.py --scan" % PY
    _write(d / "project.json", {
        "名称": name, "类型": "执行项目", "阶段": "建设中",
        "能力": ["C盘清理", "磁盘清理", "空间查看"],
        "来源": "对话需求", "说明": "扫描 C 盘容量与临时文件；清理只作用于限定目录",
        "心跳任务": task,
    })
    _write(d / "start.json", {"判断": [
        {"条件": "C 盘可读", "判据": "python simple\\disk_clean_run.py --scan 退出码 0"},
        {"条件": "非法路径有错误", "判据": "指定不存在路径时退出码非 0"},
    ]})
    _write(d / "action.json", {
        "验证入口": entry,
        "成功判据": "扫描成功、容量与临时文件可读；非法路径给出错误",
        "操作": [
            {"名称": "查看 C 盘", "做什么": "读取容量、顶层项、临时文件候选",
             "入口": entry},
            {"名称": "异常路径", "做什么": "不存在路径返回明确错误",
             "入口": entry},
        ],
    })
    _write(d / "finish.json", {
        "title": "%s：结束判据" % name,
        "核心需求": {"id": "C1", "名称": "能查看 C 盘容量并识别可清理项",
                      "状态": "待执行"},
        "判据": [{"id": "F0", "名称": "扫描成功", "critical": True},
                {"id": "F1", "名称": "非法路径有错误", "critical": True}],
        "分需求": {"正相关": [], "负相关": []},
    })
    _write(d / "data.json", {"说明": "默认只扫描；--apply 只清理 --root 限定目录的旧临时文件"})
    _write(d / "heartbeat_config.json", {
        "执行周期秒": 60, "成功间隔秒": 3600, "深睡间隔秒": 86400,
        "探索阈值": 2, "动态计划": False, "沉睡": False,
    })
    req = d / "requirements" / "C1"
    _write(req / "data.json", {
        "项目": name, "需求id": "C1", "需求": "能查看 C 盘容量并识别可清理项",
        "输入数据": {},
        "测试数据": {
            "正向": [{"id": "P1", "名称": "默认扫描 C 盘", "起始数据": {},
                      "结束数据": "退出码=0"}],
            "负向": [{"id": "N1", "名称": "不存在路径报错",
                      "起始数据": {"路径": "Z:\\不存在"},
                      "结束数据": "退出码!=0"}],
            "边界": [{"id": "B1", "名称": "根路径边界", "起始数据": {"路径": "C:\\"},
                      "结束数据": "退出码=0"}],
        },
    })
    _write(req / "start.json", {"判断": [{"条件": "入口可运行", "判据": "扫描成功"}]})
    _write(req / "action.json", {"入口": entry, "成功判据": "退出码 0"})
    _write(req / "finish.json", {"核心需求": {"id": "C1", "状态": "待执行"},
                                 "判据": "退出码 0"})
    return name
