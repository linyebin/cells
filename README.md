# cell

AI能做很多事情，甚至是超越人为的。而目前剩下需求，需要通过人为提供和审核。本项目尝试生成一个需求的整体来让它自主执行。

说明文档
/word
/word/cn/项目说明


## 目录结构

```
cellkit/            公共能力（llm 通道、模式切换）
monitor/web.py      本地 Web 控制台（对话、项目列表、实现块）
simple/
  req_info.py       内部项目信息获取（退避采集、需求/运行/组合三类信息）
  req_web_info.py   外部信息获取（qwen 联网 / 网页检索 / 外部对话输入）
  req_dispatch.py   项目调配（匹配、负载判断、重试冷却、写 data.json）
  req_retry.py      失败计数、转为待验证、档位冷却
  req_internal.py   内部项目相互作用（配置驱动：调优 / 扩展 / 赚钱 / 现实验证）
  data_inbox.py     data.json 信箱（待执行 / 已执行）
  snake_live.py     贪吃蛇实机对局
  snake_raw.py      原始动作修正与调优对比
  req_live_snake.py 贪吃蛇运行时需求分层
  ...               其余为需求生命周期、极性、探针等模块
docs/               流程说明
.trae/skills/       项目内技能（需求生命周期、链路、探索）
```

## 快速开始

要求 Python 3.10+。

```bash
pip install -r requirements.txt
python monitor/web.py                  # http://127.0.0.1:8090
```


## 流程说明
1.会


## 申明
本项目主要是研究类似生命一样的需求生成方向。偏向认为生命模式，不是复杂算法的，而是简单的需求模式的累加。
代码处于研发期，问题可能比较多。对这个方向有兴趣的也可以一起探索研究。

---

## 本次更新：需求测试与心跳（2026-11-27）

> 本节为增量说明，以上章节保持不变。

### 新增执行模块

| 模块 | 作用 |
| --- | --- |
| `simple/req_heartbeat.py` | 项目心跳：判断状态、按签名去重、补需求、跑用例、失败升级、探索模式 |
| `simple/req_cases.py` | 需求测试数据：生成正向/负向/边界用例，真实执行并判定 |
| `simple/req_package.py` | 需求建包：写 data/start/action/finish，同时自动补测试数据 |
| `simple/req_flow.py` | 公共失败链：分析 → 补数据 → 内部项目 → 项目调配 → 新事项/新项目 |
| `simple/page_check.py` | 无头浏览器页面驱动（启动/控制/渲染/吃食物/自动对局） |
| `simple/project_dispatch.py` | 项目调配分发 |
| `simple/project_factory.py` | 新项目创建，并登记心跳计划任务 |
| `simple/tune_verify.py` | 调优回灌校验 |

只同步执行代码，不携带任何项目数据；各项目运行后自行生成 `data/<pid>/` 下的状态与用例记录。

### 需求包与测试数据

每个需求一个包：

```
data/<pid>/requirements/<id>/
  data.json     需求、输入数据、测试数据
  start.json    起始条件
  action.json   执行动作（入口/操作）
  finish.json   结束判据与证据
```

`data.json` 中测试数据格式：

```json
{"测试数据": {
  "正向": [{"id": "P1", "名称": "...", "起始数据": {}, "结束数据": "..."}],
  "负向": [{"id": "N1", "名称": "...", "起始数据": "...", "结束数据": "..."}],
  "边界": [{"id": "B1", "名称": "...", "起始数据": "...", "结束数据": "..."}]
}}
```

- 起始、结束都可以是文字描述，也可以是结构化数据；判定只比对结束数据。
- 建包即生成用例：`req_package.create` → `req_cases.ensure`，无需等心跳才补。
- 执行驱动按优先级选择：真实游戏页（优先含 `id="cv"`，自动跳过演示包装页）→ 命令或图片生成 → 需求 `action.入口` → 都没有则标记 `待补入口`，不编造结果、不冒充通过。
- 判定支持：得分、长度、最高分、宽/高、字节、耗时、条目、HTTP、退出码、文件存在/不存在、生成成功/失败、格式一致、服务已关闭等。

### 心跳机制

- 节奏：失败/待执行 60 秒、活跃 300 秒、全部通过最多 3600 秒；条件失败 600 秒起退避，连续无改善再升级。
- 签名去重：`data.json`、`action.json`、游戏页或脚本的修改时间变化，或上次失败超过 600 秒，才重跑；每个 tick 最多真实执行一条。
- 每个 tick 顺序：补核心需求与直接分需求（`_ensure_direct`）→ 补齐/执行测试数据（`_cases_tick`）→ 汇总状态 → 有失败进入公共失败链。
- 产物：`data/<pid>/heartbeat/state.json`（状态、间隔、下次检查、用例情况）、`heartbeat/用例.json`（签名、结果、时间、证据）。

### 失败处理分层（已保留）

```
失败
 └─ 分析（req_flow.escalate：0 已完成 / 1 自身 / 2 失败分析 / 2.5 条件等待
          / 3 内部项目 / 4 项目调配 / 5 新启事项 / 6 缺协助）
      ├─ 补数据层：数据类问题直接修参数后重跑（_analyze_feedback / _size_fix）
      ├─ 内部项目层：req_flow.pick_project
      ├─ 项目调配层：req_flow.send_package
      └─ 新事项/新项目层：req_flow.make_item / project_factory
```

缺执行入口同样进入公共链，不会被当作完成。

### 当前对话入口的实际行为

Web 控制台入口在 `monitor/web.py` 的 `/api/chat`，新对话走 `simple/pipeline.py`。

| 输入 | 实际路径 | 结果 |
| --- | --- | --- |
| `玩贪吃蛇游戏`（新对话/默认项目） | `run_directive` 无运行词 → `default_route` → 默认项目 | 普通对话；不建项目、不生成需求、不挂心跳 |
| `玩贪吃蛇游戏`（已有项目内） | `_send_chat(pid, msg)` | 该项目对话模板回复 |
| `做一个贪吃蛇游戏` | `pipeline._new_project` | 只建 `project.json` + `chat_template.json` 的空壳项目；没有 `action.操作`、没有游戏页、没有 `heartbeat_config`，需求与心跳不会自动生成 |

`project_factory.ensure_game` 已在仓库内，但目前没有调用方；源仓库由 `simple/intake.py` 调用。本仓库暂缺 `intake.py`、`snake_run.py`、`run_hidden.vbs`，也没有贪吃蛇页面资产，因此“对话直接生成可玩项目并自动心跳”尚未打通。

### 打通所需（按顺序）

1. 复制执行代码：`simple/intake.py`、`simple/snake_run.py`、`simple/run_hidden.vbs`。
2. 落地页面资产：`data/贪吃蛇项目/game/snake.html`（执行资产，不是多余项目数据）。
3. 对话入口加一步：先 `project_factory.ensure_game(用户输入)`，命中则建项目并注册心跳；未命中再走原 `pipeline`。
4. 可选：`_new_project` 建通用项目后也补 `heartbeat_config` 并注册心跳任务。

打通后的链路：对话 → 建项目 → 注册每 5 分钟心跳 → 首个 tick 生成核心与直接分需求 → 每 tick 补测试数据并真实执行一条 → 失败进入分析/补数据/内部项目/新事项或新项目。

### 手动运行

```bash
python simple/req_heartbeat.py -p <项目> --once --execute --due
python simple/req_cases.py --project <项目> --req <需求id>
python simple/req_heartbeat.py --all --once --dry

python monitor/web.py                  # http://127.0.0.1:8090 对话台
```

### 修复记录

- 2026-11-27：已把「玩贪吃蛇游戏」接入对话编排，上表中“不建项目”的描述在本次修复后失效。命中后由 `project_factory.ensure_game` 建项目、立即跑一次心跳，生成核心需求与直接分需求（含正向/负向/边界测试数据），并注册 `CellHeartbeatSNAKE` 每 5 分钟执行。
- 实测：C1 2/2、D1~D4 各 2/2，全部真实执行通过；心跳状态 `用例情况` 为 5/5。

## 本次更新：需求驱动公共流程（2026-11-27）

### 1. 需求 → 项目调配 → 新项目
- `req_flow.provision(need)`：新需求先写交接包到 `data/项目调配/收件箱/`，再 `pick_project` 匹配现有项目能力；匹配不到才由 `project_factory.ensure_demand` 建项目。
- `pipeline`：`文字转图片/文生图/生成图片/图片生成/画图` 即使没有“做/建”也会进入该流程；回复包含调配依据、承接项目、心跳状态、核心需求、需求包数。
- `project_factory.ensure_for_module` 扩展文生图映射：复制 `word_to_image_run.py` 与项目数据，重置旧完成状态，补空账本，类型改为“执行项目”，注册心跳。
- 未知能力：`_ensure_skeleton` 建骨架项目（project/data/start/action/finish + heartbeat_config + 心跳任务），缺入口由公共链继续升级。
- `project_dispatch` 规则补充“文字转图片/文生图/生成图片”。

### 2. 心跳与测试数据
- 交接包落地后写 `接收状态=已接收`，避免心跳把交接包当需求重复执行。
- 用例缓存与需求包状态对齐：包内已是“完成”的，不再显示旧失败。
- `_cases_tick` 单 tick 最多跑一条，但统计仍扫描全部需求包。
- 直接需求全部完成后，间接需求自动转正，继续跑测试数据。
- 上游 1301 内容审核随机误判：命令用例重试 5 次、间隔 5 秒。

### 3. 实测
输入“文字转图片”：调配无现成项目 → 新建 `word_to_image`；11 个需求包全部真实执行通过（C1、D1~D6、T1~T4）；核心需求完成，心跳沉睡/探索，每 3600 秒复核。再输入一次会匹配现有项目，不重复建项目。

## 本次更新：游戏意图兼容（2026-11-27）

- `game_intent` 不再只认“贪吃蛇”或“游戏+玩”：支持超级马里奥、俄罗斯方块、扫雷、五子棋、象棋、坦克大战、飞机大战、打砖块、推箱子、2048、消消乐、我的世界等常见游戏名，也支持“玩 XX”的泛化写法。
- 非贪吃蛇游戏不再误挂贪吃蛇项目：`ensure_game` 新建独立项目骨架（project/data/start/action/finish + heartbeat_config + 心跳任务），核心需求为“打开就能玩 XX”。
- 骨架没有执行入口时，回复如实说明“缺执行入口，补入口后心跳自动执行”，不再声称逐条真实执行。
- 贪吃蛇项目与现有需求包保持不变。

## 本次更新：需求统一走项目调配（2026-11-27）

- 所有新需求（含游戏）统一走 `req_flow.provision`：先写 `data/项目调配/收件箱/`，再由 `pick_project` 匹配现有项目。
- 匹配到项目：直接交给该项目执行（心跳 tick、测试数据），不新建事项、不重复建项目。
- 没有项目：在 `data/项目调配/事项/` 生成新事项记录，新建承接项目并注册心跳任务；若新项目缺少执行入口，再在项目内生成验证事项。
- 复用已有项目时不重复生成事项；测试数据、心跳状态与项目状态保持一致。

## 本次更新：编排与心跳按 Web 选择的模型执行（2026-11-27）

- 新增 `req_flow.apply_selected_model`：读取 `data/llm_settings.json` 的当前模型，写入进程环境并 `set_mode("gpt_api")`；本地和线上走同一入口。
- 心跳 `ask_local` 改为按所选模型调用：选本地时自动拉起 Ollama；选线上时用对应 base_url/model/key；没有 Web 设置时回退本地。
- `pipeline` 对话触发的 `tick` 改为 `llm_on=True`，事项建议不再强制本地。
- 测试执行本身仍是真实浏览器/命令行/出图服务，不经过模型；模型只负责意图、分析和建议。
- 仓库数据保持干净：只保留默认项目与空的项目调配目录。

## 本次更新：补齐俄罗斯方块与 C 盘清理入口（2026-11-27）

- 俄罗斯方块：新增 `simple/tetris_run.py`，生成可玩的 `tetris.html`，并用模拟验证移动、旋转、消行、计分、结束；`ensure_game` 按名称分派，不再是空骨架。
- C 盘清理：新增 `simple/disk_clean_run.py`，默认扫描 C 盘容量/顶层项/临时文件候选；`--apply` 只清理 `--root` 限定目录的旧临时文件。
- `pipeline` 增加 C 盘清理需求词；`ensure_demand` 直接建可执行项目。
- 修复：Tetris/磁盘命令入口被“自动对局”误驱动；生成页面重写导致测试签名漂移、一直重跑第一条；心跳 audit 报告缺键报错。
- 验证后已移除运行时项目与计划任务，仓库保持干净；再次输入会按模板重建。

## 本次更新：缺执行入口也走公共链（2026-11-27）

- 原因：心跳确实读 finish，但“缺执行入口”原来只记进用例汇总（缺执行入口列表），没有变成失败；`snapshot` 看不到失败，`req_flow.handle` 就不会触发。
- 现在：同一需求连续 3 次缺执行入口，按失败调用 `req_flow.handle`：分析 → 项目调配 → 新事项/新项目，并记录层级、信息包、落地事项。
- 已处理签名去重，不会每 tick 重复刷事项。
- 实测“植物大战僵尸”：第 3 次进入「5 新启事项」，生成「补执行入口：C1_验证」事项、项目调配信息包和候选需求；之后不重复。
- 俄罗斯方块、C 盘清理已有真实入口，走的是测试数据执行，不再触发缺入口链。
