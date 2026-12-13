# FM27EDITOR

面向 **Football Manager 27 (FM27)** 的离线数据库补丁（`.fmf` / `.dbc` / `details.aom`）与复杂高级联赛规则（`rlgr` / `fles`）命令行工具链。

支持从结构化 JSON 直接生成可由官方 **FM27** 与 **Editor 27** 原生加载、并通过官方 `测试规则` 验证的 `.fmf` 补丁包。

## 当前状态

- 核心 `.fmf` / `.dbc` / AOM 编解码、数据库补丁、国家联赛/杯赛/超级杯规则已通过 31 项自动化测试（无 Editor 27 与无 SQLite 索引的全新克隆环境也可直接跑通全部核心测试，并配有 GitHub Actions 跨平台 CI），示例包均可重复构建与无损 round-trip。
- 国家联赛规则已在官方 Editor 27 中实机验证（中超/中甲/中乙升降级、南北分区等）。
- 洲际/国际高级规则仍在适配 Editor 27 的 `ctrl` / `cpcs` 结构，暂不作为稳定功能；请勿直接用于正式联赛项目。
- 使用前请备份 `editor data/`。本项目与 Sports Interactive 无关。

## 核心架构

| 文件 | 说明 |
| --- | --- |
| `fm27.py` | **统一 CLI 入口**（`doctor` / `init` / `find` / `squad` / `info` / `schema` / `validate` / `build` / `merge` / `diff` / `test` / `inspect` / `export-json` / `import-json`），自动探测 Steam 库路径、一键初始化、支持 `--dry-run`、`--dedupe` 与 `--install` |
| `skills/fm27-editor/SKILL.md` | **标准 Agent Skill**（供 Claude Code / Cursor / Codex / Antigravity 等 Coding Agent 一键加载，按 5 步 SOP 自然语言生成并验证 `.fmf`） |
| `mcp_server.py` | **极薄 MCP Server**（供 Claude Desktop / Cherry Studio 等无终端聊天客户端直接调用 16 个原子工具，按需 `pip install mcp`） |
| `schemas/` | 机器可读 JSON Schema（`db_patch.schema.json` 与 `league_rules.schema.json`），让任意 AI 无需翻源码即可写出 100% 合法规格 |
| `CLAUDE.md` | 面向外部 AI 开发者的公开版架构地图、二进制不变量红线与改后必跑自检清单 |
| `tools/fmf_decrypt.py` | `.fmf` 归档解密与解包（支持 `afe.` 模式 `0x00`/`0x03` 与明文 `fmf.`，完整保留递归目录树，可选 `--flat`） |
| `tools/fmf_pack.py` | `.fmf` 打包与校验器（每条目独立随机 AES-128-CTR key/IV，支持 `afe0` / `afe3` / `fmf0` / `fmf3`，可选 `FM27Simulator.exe` 原生校验） |
| `tools/fm27_schema.py` | 从本机官方 Editor 27 提取并索引全部 22 张数据库表、33 组枚举与 2187 个字段 FourCC |
| `tools/fm27_db_index.py` | 从本机 FM27 `2700_fm` 数据库构建离线中英文实体名 → UID SQLite 索引（俱乐部/赛事/国家/城市/球场/奖项/人员，支持重音折叠检索如 `Mbappe`→`Mbappé`、中英文常用别名如 `皇马`/`Real Madrid`/`巴萨`/`曼城`/`欧冠`、职员 `psty` 过滤与 `--club` 同名消歧） |
| `tools/dbc_codec.py` | `.dbc` TLV 与 `_data/details.aom` 100% 无损编解码器（支持 `export-json` ↔ `import-json`）+ 完整数据库高层 API：字段编辑、转会、**带条款租借/取消租借**（`Pion`/`PLcl`）、**未来转会**（`PFcl`）、**俱乐部球衣**（`Tko1..3`/`Tkg1..3`）、**附属俱乐部**（`Cafl`）、**死敌俱乐部**（`Crvc`）、**喜恶俱乐部与人物**（`Pfvc`/`Pdsc`/`Pfvp`/`Pdsp`）、**球员历史履历**（`Plhs`）、**额外语言**（`PElg`）、删除记录（`REMR`）、新建完整球员（青训归属 `Phgc`/`Phgn`、第二国籍、自动补全 36 项外场属性与 8 性格 5 隐藏、习惯表现）/新建职员/新建俱乐部/新建球场 |
| `tools/fm27_rules.py` | 复杂联赛、杯赛与洲际/国际大赛高级规则引擎：多级联赛、争冠/保级分组、**英冠式升级附加赛**（`chpl` + `qurl`）、**多分区可玩子联赛**（`chdc`）、**洲际俱乐部杯赛**（`ftye=5` 小组赛+淘汰赛）与**国家队国际大赛**（`ftye=6` 届间隔 `ygap` 小组赛+淘汰赛）、跨年赛制、冬歇期 `ifdr`、超级杯、足协杯、外援/U21/注册窗、预备队、真实红黄牌 `DcSq` 序列，并支持同文件打包 DB 变更 + 内置 **11 项规则测试器** |
| `tools/fm27_db_catalog.py` | 内置 140+ 已验证 FM27 数据库 FourCC 字段目录（含精确表 `dtty`、语义类型、官方值域与中英文名），无 Editor 27 也可离线检索与编译期强校验 |
| `tools/fm27_db_verify.py` | **11 项数据库补丁语义校验器**（无损往返、`dchc`/头部、有符号紧凑整型溢出、表-字段匹配、二进制值类型与引用标签、值域、`ADDR`/`REMR` 生命周期与 UID/`db_id` 一致性、`lsop` 列表结构、实库 SQLite UID 存在性、重复冲突编辑、跨字段一致性 `CA<=PA`/球场容量/日期先后） |
| `tools/fm27_validate.py` | 零额外依赖的构建前 JSON 规格校验器（校验字段键名、FourCC、表类型、日期/颜色/CA-PA 范围、实库 UID/同名歧义、跨年冬歇期拆分与升降级守恒） |
| `tools/fm27_ucl_template.py` | 基于已验证 `rlgr + fles` 模板的欧冠（UCL）规则包生成器，支持 `--host-package` 切换宿主国家与 AOM 元数据无损修补 |
| `tests/test_all.py` | 端到端自动化单元测试套件（50 项测试：容器四模式与多/嵌套目录树打包、有符号整数边界与 U8/U16 负数解码、9 字节 dbc header 校验、AOM 原始字节保留、0x19/0x52 规则组值类型、字符串 `value_type` 与颜色规范化、内置字段目录与编译期类型/表/范围守卫、全套声明式 `edit_players`/`edit_clubs`/`edit_staff`/`edit_stadiums`/`edit_comps`/`edit_nations` 与 `bulk_squad_edits`、跨新建实体 `$ref` 联动、15+ 段全量 Spec 校验、11 项 DB 语义校验器含跨字段一致性正负向测试、重音折叠检索与中英文常用别名、`squad`/`info`/`merge --dedupe`/`diff`/`--dry-run`、无 Editor 27 回退、FM27 新旧版 `lang_db.dat` 国家表解析、UCL 模板宿主重绑、闰年日期、无损 round-trip、新建全实体、租借/未来转会/球衣/附属/死敌/喜恶/履历/语言、附加赛与多分区子联赛、洲际与国际大赛、联赛规则正负向测试、统一 CLI 与 MCP 工具链全测） |

## 内置成品示例 (`examples/`)

以下成品均已通过官方 **Editor 27** 实机加载 / `测试规则` 与内置校验器验证：

- **`examples/csl_cross_year.fmf`**（配置：`examples/csl_cross_year_spec.json`）  
  **中超跨年赛制完整版（2026–27）**：8 月–次年 5 月跨年赛制，含 7 周冬歇期（12/20–2/10 避开严寒与春节）、夏/冬双转会窗与注册窗、中超 16 队双循环（5 外援 + 2 U21 + 官方交锋排序 + 4 黄停赛 + 阶梯奖金）、中甲 16 队双循环（3 外援 + 2 U21 + 升 2 降 2）、非激活中乙承接、U21 跨年梯队联赛、32 队跨年中国足协杯（两回合半决赛）与 8 月中国超级杯揭幕战。
- **`examples/ai_league_rules.fmf`**（配置：`examples/ai_league_rules_spec.json`）  
  **中超争冠/保级分组赛制**：16 队常规赛 → 前 8 争冠组 / 后 8 保级组（带分进入）+ 中甲 16 队 + 非激活中乙 + 32 队足协杯 + 外援/U21 规则。
- **`examples/test_all_db_features.fmf`**（配置：`examples/test_all_db_features.json`）  
  **数据库全功能示例**：俱乐部声望/财政/全 6 项设施、球场容量扩容、赛事与国家青训评分、球员 `CA`/`PA`/`PDxx` 属性与位置、解约转会、以及完整新建球员（外貌/出生城市/第二国籍/完整合同/14 位置/自动补全 36 项外场属性与 8 性格 5 隐藏/习惯表现）。

## 快速开始

### 1. 安装依赖（Python 3.10+）

```bash
pip install -r requirements.txt
```

### 2. 环境自检与一键初始化（自动探测 Steam 安装路径）

```bash
# 检查依赖、游戏/编辑器路径与本地索引状态
python fm27.py doctor

# 自动解包官方 Editor 27 Schema 并构建离线中英文 UID 索引（只读，绝不修改游戏目录）
python fm27.py init
```

### 3. 常用命令（统一 CLI `fm27.py`）

```bash
# 中英文查实体 UID（支持 --club 过滤同名球员）
python fm27.py find player "Lamine Yamal"
python fm27.py find club "曼联"
python fm27.py find comp "中超"

# 查询官方数据库字段与规则 FourCC
python fm27.py schema "facilities" --entity club
python fm27.py schema "foreign" --scope rules

# 构建前预校验 JSON 规格（检查拼写、日期、FourCC、冬歇期拆分与升降级守恒）
python fm27.py validate examples/csl_cross_year_spec.json

# 一键构建并自动测试（自动识别 DB 补丁或联赛规则，加 --install 直接装入 editor data/）
python fm27.py build examples/test_all_db_features.json out_db.fmf
python fm27.py build examples/csl_cross_year_spec.json out_csl.fmf --install

# 测试任意 .fmf（11 项 DB 校验或高级规则测试器）
python fm27.py test examples/csl_cross_year.fmf
# --json 输出单个聚合对象：{"offline": ..., "re_verify": ..., "staging": ...}（stdout 纯 JSON，提示写 stderr）
python fm27.py test examples/csl_cross_year.fmf --json --no-sim
# 官方 Editor 27 真机验证：纯逆向进程内加载 + Rules -> Test Rules（零 GUI 自动化，输入始终用临时副本）
python fm27.py test examples/csl_cross_year.fmf --re-verify --re-timeout 180
# 逐字段值校验：官方 Save Editor Data 回写后，按 build 生成的 <fmf>.values.json 比对每个意图值
# 覆盖标量/引用/日期/颜色/null/列表项（球衣/附属/死敌/关系/履历/语言/青训）、AOM 标题作者与规则值
python fm27.py test out_db.fmf --verify-values --re-timeout 180
python tools/fm27_editor_re_verify.py examples/csl_cross_year.fmf
python fm27.py inspect examples/test_all_db_features.fmf --limit 30

# 生成内置高级联赛/大赛规则预设（支持德甲式升降级附加赛、分轮次足协杯、36 队新版欧冠瑞士轮、世界杯三四名决赛等）
python fm27.py preset --list
python fm27.py preset ucl_swiss --out my_ucl_spec.json

# 高级规则字段覆盖报告：列出官方 Schema 中尚未由构建器/预设发出的 4 字符 DBC 字段
python fm27.py rules-coverage
python fm27.py rules-coverage --json

# 任意官方 4 字符规则字段可按路径注入（类型/枚举由 fm27_rules_schema.json 校验）
# 在 JSON 规格中加入：
#   "advanced_overrides": [
#     {"path": "fles[0]", "tag": "OvSY", "value": 2025},
#     {"path": "fles[0].comps[0]", "tag": "vwon", "value": true},
#     {"path": "fles[0]", "tag": "end_date", "value": "2027-05-30"}  # 长 UI 名自动映射到 endt
#   ]
#   长 UI 名称 → 4 字符 DBC 标签映射见 tools/fm27_rule_field_map.json（65/65 已覆盖）
#   常用高层封装：
#     "overridden_start_year": 2025              # -> OvSY
#     "fixture_rules": [{"max_subs": 7, "period": 2, "priority": 1, ...}]  # -> SBmx/perd/prio
#     "divisions": [{"comp": "...", ..., "extra_fields": [{"tag": "colour", "value": "#FF0000"}]}]
#   高级功能记录（挂在 competition/division 记录上）：
#     "average_points":                  {"index": 0, "type": 0, "years": 2}          # AFav
#     "promotion_playoffs":              {"index": 0, "number_promoted_teams": 2, ...} # AFpp
#     "opening_closing":                 {"index": 0, "comp_1": "...", "comp_2": "...", ...} # AFoc
#     "fixture_schedule_across_groups":  {"index": 0, "number_matches": 2, "groups": [...]}  # AFgf

# 查询本机 Editor 27 官方 1,347 份赛事规则库（sicomps/comps.dbc）与国家队数基线（basic_comps）
python fm27.py official --baseline chn
python fm27.py official comp_ger_first_1437 --inspect

# 100% 无损 JSON 导出与回打包
python fm27.py export-json examples/test_all_db_features.fmf dump.json
python fm27.py import-json dump.json repacked.fmf --mode afe0
```

### 4. 让其他 AI 直接调用与修改

本仓库原生支持 **Skill（首选，适合 Coding Agent）** 与 **MCP（适合无终端聊天客户端）** 两种接入方式：

- **Coding Agent（Claude Code / Cursor / Codex / Antigravity 等）**：
  - 直接加载技能文件 `skills/fm27-editor/SKILL.md` 与 `schemas/*.schema.json`，零额外依赖，AI 会自动通过 `fm27.py` 完成“查 UID → 写 JSON → 构建 → 11 项测试 → 安装”闭环。
  - 二次开发与改源码请参考仓库根目录的 `CLAUDE.md`。
- **纯聊天客户端（Claude Desktop / Cherry Studio 等，MCP 接入）**：
  ```bash
  pip install mcp
  ```
  MCP 工具 `fm27_re_verify_fmf` 可在纯聊天客户端直接触发上述官方 Editor 27 纯逆向真机验证。

  在客户端 MCP 配置中加入：
  ```json
  {
    "mcpServers": {
      "fm27-editor": {
        "command": "python",
        "args": ["/path/to/FM27EDITOR/mcp_server.py"]
      }
    }
  }
  ```

### 5. 运行自动化测试套件

```bash
python -W error::ResourceWarning -m unittest discover -s tests -v
```

### 6. 在游戏中使用生成的 `.fmf`

使用 `--install` 或手动将 `.fmf` 放入：

```text
Documents/Sports Interactive/Football Manager 27/editor data/
```

启动 **Football Manager 27** 新建存档时勾选对应编辑器数据，或在 **Editor 27** 中加载查看 / 执行 `测试规则`。

## 已知限制与已验证边界（2026-12）

- **已解决 — 东道主国家与球场（`fles.hstn`）**：官方 `comp.xml` 声明 `hstn` 依赖前置字段 `strl`（`stadium_rules`）。`TournamentRuleBuilder` 现已自动在 `hstn` 前输出 `strl`（默认 `9=pick_from_major_nations`，可通过 `host_selection_rule` 覆盖），官方 Editor 27 保存与 `Test Rules` 已实机验证 100% 保留。
- **已解决 — 跨级降级附加赛（`rele` + `vsdp`）**：`LeagueRuleBuilder` 已补齐官方 `btpr.id`/`nmsn.id`、`leag.ftac(type=17)`、`rele` 阶段 `strq`/`advs`/`srnd`/`rnds`/`ftac(TYPE_I32 stag)` 以及下级联赛 `vsdp`（`virtual_stage_dependencies`），完全消除 `round id -1` 与 `virtual stage` 报错，`relegation_playoff` 预设已通过官方 Editor 27 `Test Rules` 与回写校验。
- **原库欧洲区日志说明**：FM27 原库 `2700_fm` 在官方 `Test Rules` 激活任意欧洲国家（如德国 `nation=771`，即便是纯直接升降级）时，原库欧战资格赛（`Comp ID 1301394/1301396/31051584`）会对北马其顿/阿塞拜疆等第三国俱乐部向 `comp errors.txt` 输出 `on holiday` 模拟日志（但官方 `tsan` 本身通过并自动写入 `verf=["27.0.0"]`）；为保持 `fm27_editor_re_verify.py` 对 `comp errors.txt` 为空的零放宽校验，`relegation_playoff` 预设采用中国联赛（`nation=110`）展示德甲式两回合跨级附加赛。
- **向导属性透传（`AFav`/`AFpp`/`AFoc`/`AFgf`）**：经对照组实验（非法 `index=99` 与虚构标签 `ZZZZ` 均原样回写保留且不触发规则校验报错）证实，官方 Editor 27 对 `AFav`/`AFpp`/`AFoc`/`AFgf` 仅作为向导阶段属性通过通用 `Record` 序列化透传保留，**未在规则引擎运行时直接激活**；需要真正生效的附加赛/分组赛制请使用构建器原生支持的 `promotion_playoff_teams`、`relegation_playoff_places` 与 `split_groups`。
- **规则值比较语义**：`compare_rule_values` 保证“全部输入意图值在官方回写后不丢失且值相等”，允许官方编辑器重排记录字段或追加默认列表项（额外项计入 `extra_count`）。

## 免责声明

本仓库仅包含开源工具代码与自建 JSON/FMF 示例，不包含任何 Football Manager 27 游戏本体、官方数据库二进制文件或官方编辑器受版权保护的资源文件。
