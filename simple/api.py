# -*- coding: utf-8 -*-
"""简化模式的公共方法（不改动 full 模式的行为）。

对外方法：
    load_spec(pid, ...)       读/生成项目描述与核心需求，可选重生成核心 / 分需求
    refresh_core(pid, ...)    只重生成一条整体型核心需求
    refresh_subreq(pid, ...)  生成正相关 / 负相关分需求
    verify_req_data(pid, ...) 逐条需求联网检索大概数据
    run(pid, ...)             跑简化流程（搜索理想数据 → 判定 → 分析，最多两轮）
    execute_reqs(pid, info)   公共需求执行：执行通道 E1–E3
    create_reqs(pid, info)    公共需求创建：新项目自动建核心并生成正 / 负相关需求
    verify_reqs(pid)          公共需求验证：负相关 / 执行错误 / 相互作用场景验证

兼容性：
    - ``run`` 的默认参数与 ``simple/run_simple.run`` 一致（rounds 默认 2）；
    - ``refresh_core / refresh_subreq / verify_req_data`` 只写
      ``data/<pid>/simple/`` 下的文件，不动根目录的 ``finish.json``；
    - full 模式继续走 ``data.run_data.execute(mode="full")``，本模块不参与。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, Optional

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from cellkit import llm                                   # noqa: E402
from simple import run_simple as _impl                    # noqa: E402


def _bind(pid: str, mode: Optional[str] = None) -> str:
    pid = str(pid).split("/items/")[0]
    if mode:
        llm.set_mode(mode)
    llm.use_project(pid)
    return pid


def _model(model: Optional[str]) -> str:
    return str(model or llm.QWEN_MODEL)


def load_spec(pid: str, *, mode: Optional[str] = None,
              refresh_core: bool = False,
              refresh_subreq: bool = False, expand: bool = False,
              model: Optional[str] = None) -> Dict[str, Any]:
    """读取项目描述与需求；``refresh_* / expand`` 为真时先重生成对应部分。

    ``mode``：``dsh`` / ``gpt_api``（线上 Qwen）/ ``local``（本地 Ollama）。
    """
    pid = _bind(pid, mode)
    m = _model(model)
    spec = _impl._spec(pid, m)
    if refresh_core:
        spec = _impl._refresh_core(pid, spec, m)
    if refresh_subreq:
        spec = _impl._gen_subreqs(pid, spec, m)
    if expand:
        spec = _impl._gen_expand_reqs(pid, spec, m)
    return spec


def refresh_core(pid: str, *, mode: Optional[str] = None,
                 model: Optional[str] = None) -> Dict[str, Any]:
    """只保留一条整体型核心需求，原 B/R 规则转为环境规则。"""
    return load_spec(pid, mode=mode, refresh_core=True, model=model)


def refresh_subreq(pid: str, *, mode: Optional[str] = None,
                   model: Optional[str] = None) -> Dict[str, Any]:
    """围绕核心需求生成正相关 / 负相关分需求。"""
    return load_spec(pid, mode=mode, refresh_subreq=True, model=model)


def expand_reqs(pid: str, *, mode: Optional[str] = None,
                model: Optional[str] = None) -> Dict[str, Any]:
    """联网生成与核心需求不直接相关、但属于本项目的外围扩展需求。"""
    return load_spec(pid, mode=mode, expand=True, model=model)


def verify_req_data(pid: str, *, mode: Optional[str] = None,
                    model: Optional[str] = None) -> Dict[str, Any]:
    """逐条需求联网检索大概数据，写到 ``simple/req_data.json|md``。"""
    pid = _bind(pid, mode)
    spec = _impl._spec(pid, _model(model))
    return _impl._verify_reqs(pid, spec, _model(model))


def run(pid: str, *, mode: Optional[str] = None,
        rounds: int = 2, model: Optional[str] = None,
        search: bool = True, refresh_core: bool = False,
        refresh_subreq: bool = False, expand_reqs: bool = False,
        verify_reqs: bool = False) -> Dict[str, Any]:
    """跑简化流程；参数含义与 ``simple/run_simple.run`` 相同。"""
    if mode:
        llm.set_mode(mode)
    return _impl.run(str(pid), rounds=rounds, model=_model(model),
                     search=search, refresh_core=refresh_core,
                     refresh_subreq=refresh_subreq,
                     expand_reqs=expand_reqs, verify_reqs=verify_reqs)


def get_reqs(pid: str, info: str = "", *, mode: Optional[str] = None,
             model: Optional[str] = None) -> Dict[str, Any]:
    """需求获取：没有主需求就生成核心需求；已有主需求就按信息补分需求。"""
    from simple.info_loop import get_reqs as _get
    return _get(_bind(pid, mode), info=info, model=_model(model))


def judge_reqs(pid: str, info, *, mode: Optional[str] = None,
               model: Optional[str] = None) -> Dict[str, Any]:
    """需求判断：信息进来后判哪些已完成，并筛出最近该执行的需求。"""
    from simple.info_loop import judge as _judge
    return _judge(_bind(pid, mode), info, model=_model(model))


def info_loop(pid: str, infos, *, mode: Optional[str] = None,
              model: Optional[str] = None) -> Dict[str, Any]:
    """信息驱动循环：需求获取 → 信息逐条进来 → 需求判断 → 选下一条该做的需求。"""
    from simple.info_loop import run as _run
    return _run(_bind(pid, mode), list(infos or []), model=_model(model))


def dual_step(pid: str, info, *, model: Optional[str] = None,
              mode: Optional[str] = None, max_attempts: int = 2,
              use_llm: bool = True, summary: str = "",
              create: bool = False) -> Dict[str, Any]:
    """双通道闭环走一条信息：执行通道 E1–E3，必要时并行创建通道 C1–C4。

    ``summary`` 可传前面信息的执行总结；``dual_loop`` 会自动累积。
    """
    from simple.dual_loop import step as _step
    return _step(_bind(pid, mode), info, model=_model(model),
                 max_attempts=max_attempts, use_llm=use_llm,
                 create=create, summary=summary)


def dual_loop(pid: str, infos, *, model: Optional[str] = None,
              mode: Optional[str] = None, max_attempts: int = 2,
              use_llm: bool = True,
              create: bool = False) -> Dict[str, Any]:
    """双通道闭环：信息一条条进来，每条都同时跑执行通道与创建通道。"""
    from simple.dual_loop import run as _run
    return _run(_bind(pid, mode), list(infos or []), model=_model(model),
                max_attempts=max_attempts, use_llm=use_llm, create=create)


def execute_reqs(pid: str, info, *, model: Optional[str] = None,
                 mode: Optional[str] = None, max_attempts: int = 2,
                 use_llm: bool = True, summary: str = "") -> Dict[str, Any]:
    """公共需求执行：走执行通道 E1–E3，返回判定、尝试和下一步。"""
    return dual_step(pid, info, model=model, mode=mode,
                     max_attempts=max_attempts, use_llm=use_llm,
                     summary=summary)


def create_reqs(pid: str, info, *, model: Optional[str] = None,
                mode: Optional[str] = None, max_attempts: int = 2,
                use_llm: bool = True) -> Dict[str, Any]:
    """公共需求创建：执行通道 + 创建通道，并强制分析新项目 / 执行错误 / 需求相互作用。

    新项目没有核心需求时，会按首条信息建立核心需求，并围绕核心生成
    正相关与负相关分需求；创建结果写回 ``simple/spec.json``。
    """
    from simple.dual_loop import step as _step
    out = _step(_bind(pid, mode), info, model=_model(model),
                max_attempts=max_attempts, use_llm=use_llm, create=True)
    return {"序号": out.get("序号"),
            "场景": (out.get("创建通道") or {}).get("场景") or "",
            "创建": out.get("创建通道") or {},
            "执行": out.get("执行通道") or {},
            "核心": out.get("核心") or {},
            "核心校准": out.get("核心校准") or {},
            "筛选": out.get("筛选") or {},
            "需求": out.get("需求") or [],
            "实例": out.get("需求实例") or {},
            "下一步": out.get("下一步") or {}}


def verify_reqs(pid: str, *, mode: Optional[str] = None,
                seq: int = 0) -> Dict[str, Any]:
    """公共需求验证：用特定场景验证负相关 / 执行错误 / 相互作用产生的需求。

    负相关用负面场景（撞墙 / 超时 / 越界），执行错误用修复场景，
    相互作用用协调场景；验证通过标「已验证」，验证失败的需求由筛选删除。
    """
    from simple.dual_loop import verify as _verify
    return _verify(_bind(pid, mode), seq=seq)


def condense_project(pid: str, *, mode: Optional[str] = None) -> Dict[str, Any]:
    """cell_speak 兼容：把五块缩写成「项目描述 + finish.json 需求」。

    ``start / action / finish / data / environment`` 任意几块存在即可，
    缺块按空处理；返回结构与 ``simple/spec.json`` 对齐。
    """
    from simple import compat
    return compat.condense(_bind(pid, mode))


def interact(src: str, dst: str, *, model: Optional[str] = None,
             mode: Optional[str] = None, search: bool = True) -> Dict[str, Any]:
    """项目相互作用：源项目能力用到目标项目上的大概提升与需求满足。"""
    from simple.interact import interact as _interact
    return _interact(_bind(src, mode), str(dst), model=_model(model), search=search)


def link(src: str = "", dst: str = "", *, model: Optional[str] = None,
         mode: Optional[str] = None, search: bool = True,
         force: bool = False) -> Dict[str, Any]:
    """项目衔接：判断一对项目是否有利，生成衔接需求与少量数据。"""
    if mode:
        llm.set_mode(mode)
    from simple.link import link as _link
    return _link(str(src), str(dst), model=_model(model), search=search,
                 force=force)
