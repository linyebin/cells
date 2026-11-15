# -*- coding: utf-8 -*-
"""简化模式公共入口：``from simple import load_spec, refresh_core, ...``。"""
from simple.api import (load_spec, refresh_core, refresh_subreq,
                        expand_reqs, verify_req_data, run, interact, link,
                        get_reqs, judge_reqs, info_loop,
                        dual_step, dual_loop, execute_reqs, create_reqs,
                        verify_reqs, condense_project)  # noqa: F401

__all__ = ["load_spec", "refresh_core", "refresh_subreq",
           "expand_reqs", "verify_req_data", "run", "interact", "link",
           "get_reqs", "judge_reqs", "info_loop", "dual_step", "dual_loop",
           "execute_reqs", "create_reqs", "verify_reqs", "condense_project"]
