# cell_speak

需求驱动的项目闭环：**信息获取 → 项目调配 → data.json 信箱 → 事项执行 → 结果回写**。

项目按「需求」组织：每个项目下有核心需求、分需求与事项（start / action / finish / data / environment），
执行结果写回账本，再由信息采集与调配决定下一步。

## 目录结构

```
cellkit/            公共能力（llm 通道、模式切换）
monitor/web.py      本地 Web 控制台（对话、项目列表、实现块）
simple/
  req_info.py       内部项目信息获取（退避采集、需求/运行/组合三类信息）
  req_web_info.py   外部信息获取（qwen 联网 / 网页检索 / 外部对局与对话输入）
  req_dispatch.py   项目调配（匹配、负载判断、重试冷却、写 data.json）
  req_retry.py      失败计数、转为待验证、档位冷却
  req_internal.py   内部项目相互作用（配置驱动：调优 / 扩展 / 赚钱 / 现实验证）
  data_inbox.py     data.json 信箱（待执行 / 已执行）
  pvz_play_record.py  植物大战僵尸对局记录服务（注入式，不改游戏）
  pvz_flow.py       对局记录 → 五件套 → 事项 → 对比 → 合并 / 未决派生事项
  snake_live.py     贪吃蛇实机对局
  snake_raw.py      原始动作修正与调优对比
docs/               流程说明
.trae/skills/       项目内技能（需求生命周期、链路、探索）
```

## 快速开始

要求 Python 3.10+。

```bash
pip install -r requirements.txt
python monitor/web.py            # http://127.0.0.1:8090
```

常用命令：

```bash
python simple/req_info.py --force                    # 全量核对所有项目信息
python simple/req_dispatch.py --consume-external     # 消费外部信息并派发
python simple/pvz_play_record.py                     # 打开游戏并记录对局（8767）
python simple/pvz_flow.py                            # 分析最近一局 → 事项验证
python simple/pvz_flow.py --scope                    # 适用范围对比，未决则派生事项
```

## 运行时数据

- `data/` 为运行时目录（对话、账本、对局记录、收件箱、派发队列），**不入库**，首次运行自动创建。
- `data/llm_settings.json` 保存模型通道与密钥，本机自用，已被 `.gitignore` 排除。
- 外部可选依赖：贪吃蛇服务（`E:/code/cells/snake/server.py`，默认 8795）、
  植物大战僵尸静态游戏目录与 `E:/code/pvz_auto`；缺失时相关功能不可用，其余模块不受影响。

## 核心约定

- 项目间只通过 `data.json` 作用：写入「待执行」→ 项目执行 → 标注「已执行」并删除。
- 核心需求不被单次验证目标改写；小目标只作为分需求，验证更优才合并。
- 需求带适用范围，不适用判 N/A；对比结论未决时派生验证事项，而不是直接判优劣。
