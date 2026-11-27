English | [简体中文](README.md)

# cell

AI can do many things, even beyond human capability. What remains are requirements that need to be provided and reviewed by humans. This project attempts to generate a whole requirement and let it execute autonomously.

Documentation
/word
/word/cn/项目说明


## Directory structure

```
cellkit/            shared capabilities (LLM channel, mode switching)
monitor/web.py      local web console (chat, project list, implementation blocks)
simple/
  req_info.py       internal project info collection (backoff collection: requirement / run / combination)
  req_web_info.py   external info collection (qwen online / web search / external chat input)
  req_dispatch.py   project dispatch (match, load check, retry cooldown, write data.json)
  req_retry.py      failure count, mark as pending verification, tiered cooldown
  req_internal.py   internal project interaction (config-driven: tuning / extension / monetization / real-world verification)
  data_inbox.py     data.json mailbox (pending / executed)
  snake_live.py     live snake gameplay
  snake_raw.py      raw action correction and tuning comparison
  req_live_snake.py runtime requirement layering for snake
  ...               other modules: requirement lifecycle, polarity, probes, etc.
docs/               workflow docs
.trae/skills/       in-project skills (requirement lifecycle, chain, exploration)
```

## Quick start

Requires Python 3.10+.

```bash
pip install -r requirements.txt
python monitor/web.py                  # http://127.0.0.1:8090
```


## How it works
1. After a chat input, the conversation is turned into a requirement or a chat.
2. Based on the requirement, internally match whether a related project already exists.
3. If a related project exists, execute it.
4. If not, generate a related project.
5. Requirements are generated for the project, then related sub-requirements are generated and verified.
6. After verification, other requirements of internal projects interact to generate new requirements.
7. Each project has a heartbeat mechanism that supervises and triggers requirement generation and completion.


## Usage

Take "play snake" as an example:

1. Type "play snake" in the input box.
2. The system generates the corresponding snake game page and project skeleton.
3. A set of requirements is generated at the same time, for example:
   - Core requirement: the game opens normally
   - Sub-requirement: eat more food
   - Sub-requirement: control direction normally
   - Sub-requirement: avoid hitting the wall
   - Sub-requirement: avoid hitting itself
4. Each requirement generates test cases and is actually executed; failures go through analysis, data completion, and entry completion.
5. The heartbeat keeps checking and advancing unfinished requirements until all pass.

## Statement
This project mainly explores a requirement-generation direction that resembles life. It favors the view that life is built not from complex algorithms, but from the accumulation of simple requirement patterns.
The code is in the R&D stage and may have many issues. Those interested in this direction are welcome to explore and research together.

## Environment variables (optional)
- `CELL_WORD_SRC`: source dir of the text-to-image project
- `CELL_WORD_RUNNER`: path to the text-to-image runner
- `CELL_WORD_TARGET`: text-to-image service dir
- `CELL_SNAKE_DIR`: live snake service dir
Defaults fall back to repo-relative paths.
