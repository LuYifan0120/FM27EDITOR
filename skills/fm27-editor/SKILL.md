---
name: fm27-editor
description: Generate, inspect, validate, and install Football Manager 27 (.fmf) database patches and advanced league/cup/continental/international rules from natural-language requirements without launching Steam or Editor 27. Use whenever the user asks to edit FM27 players, clubs, finances, facilities, transfers, loans, future transfers, kits, affiliations, rivals, create wonderkids/staff/clubs/stadiums, or build custom FM27 league pyramids, playoffs, sub-divisions, cups, continental or international tournaments.
---

# FM27EDITOR Skill — 自然语言生成 FM27 `.fmf` 补丁标准流程

本技能用于驱动仓库根目录的统一离线工具链 `fm27.py`，在不启动 Steam / 官方 Editor 27 的前提下，将自然语言需求编译为官方 FM27 与 Editor 27 原生可加载的 `.fmf` 补丁，并完成内置 11 项规则与无损结构校验。

## 1. 首次使用环境检查

在执行任何查数或构建前，先确认环境与离线索引状态：

```bash
python fm27.py doctor
```

若 `DB Schema JSON`、`Rules Schema JSON` 或 `Entities SQLite` 显示 `[MISS]`，先运行一次一键初始化（只读本机 Steam FM27 目录，绝不修改游戏文件）：

```bash
python fm27.py init
```

## 2. 标准 5 步工作流（SOP）

收到用户的自然语言补丁需求后，**严格按以下 5 步执行，禁止凭记忆瞎编 UID 或 FourCC**：

### 第 1 步：解析实体 UID 与球队阵容（中英文均可）
使用 `fm27.py find`、`fm27.py squad`、`fm27.py info` 确认涉及的实体 UID（支持重音折叠如 `Mbappe`/`Vinicius`/`Modric` 与常见中文名如 `姆巴佩`/`哈兰德`/`皇马`/`巴萨`/`曼城`/`欧冠`；同名球员务必加 `--club` 消歧）：

```bash
python fm27.py find player "Mbappe"
python fm27.py find player "Haaland" --club "曼城"
python fm27.py squad "曼联"
python fm27.py info player 85139014
python fm27.py find club "皇马"
python fm27.py find comp "欧冠"
```

### 第 2 步：查询官方 FourCC 字段码（如有自定义字段编辑）
如果不确定某个属性/财务/设施/规则的 4 字节 FourCC，先用 `fm27.py schema` 查询（内置 140+ 核心数据库字段，即使本机未安装 Editor 27 也可离线检索）：

```bash
python fm27.py schema "finishing" --entity player
python fm27.py schema "facilities" --entity club
python fm27.py schema "foreign" --scope rules
```

### 第 3 步：按 JSON Schema 编写结构化规格文件
- **纯数据库补丁**：严格遵循 `schemas/db_patch.schema.json`（参考完整示例 `examples/test_all_db_features.json`）。
  - **首选高层声明式编辑**（无需记忆 FourCC，错误率最低）：`edit_players`（支持中英文属性名如 `finishing`/`射门`、FIFA/中文位置名如 `LW`/`中锋`、习惯表现增删、青训归属）、`edit_clubs`（支持 `facilities.all=20` 一键满设施）、`edit_staff`、`edit_stadiums`、`edit_comps`、`edit_nations`（自动路由 `youth_rating`/`reputation` 到 National Team 表）、以及 `bulk_squad_edits`（按俱乐部/年龄/CA/PA 筛选整队批量编辑并自动保证 `CA<=PA`）。
  - 完整支持：`edit_players`、`edit_clubs`、`edit_staff`、`edit_stadiums`、`edit_comps`、`edit_nations`、`bulk_squad_edits`、`edits`、`transfers`、`loans`（含 `club_id: null` 取消租借）、`future_transfers`、`club_kits`、`club_affiliations`、`club_rivals`、`person_relations`、`playing_history`、`person_languages`、`create_players`、`create_staff`、`create_clubs`、`create_stadiums`、`remove_records`。
  - **跨新建实体 `$ref` 联动**：在 `create_stadiums`/`create_clubs`/`create_players`/`create_staff` 上加 `"ref": "my_club"`，即可在同一 JSON 的其他段落里直接写 `"club": "$my_club"`（工具自动按拓扑顺序先建球场→俱乐部→球员/职员再应用球衣/转会/死敌/编辑，无需手算 UID）。
- **高级联赛/杯赛/洲际/国际规则（可同时混装任意 DB 变更）**：严格遵循 `schemas/league_rules.schema.json`（参考 `examples/csl_cross_year_spec.json`、`examples/ai_league_rules_spec.json`）。
  - 国内联赛金字塔（`scope: "nation"`）：支持争冠/保级分组（`split_groups`）、英冠式升级附加赛（`promotion_playoff_teams: 2/4/8`）、多分区可玩子联赛（`sub_divisions`，如中乙南北区 `1002872`/`1002873`）、跨年赛制与冬歇期（`ignored_dates`）、外援/U21/注册窗（`fixture_rules`）、预备队、足协杯与超级杯。
  - 洲际俱乐部大赛（`scope: "continent"`, `continent: "Europe"|"Asia"|1..6`）与国家队大赛（`scope: "international"`）：在 `tournaments` 中配置小组赛（`groups >= 2`）+ 淘汰赛，或纯淘汰赛（`groups: 0`）。

### 第 4 步：预校验、构建并自动运行全量校验
先用 `fm27.py validate` 预校验 JSON 规格（检查键名拼写、FourCC 大小写与所属表、数值范围、实库 UID 存在性与同名歧义），再执行 `fm27.py build`（会自动运行 10 项 DB 语义校验器或 11 项规则测试器）：

```bash
# 查看/生成内置高阶规则预设（pyramid/relegation_playoff/split/staggered_cup/ucl_swiss/world_cup）
python fm27.py preset --list
python fm27.py preset ucl_swiss --out my_ucl_spec.json

# 查询官方 Editor 27 赛事规则库（sicomps/comps.dbc）与官方 basic_comps 队数基线
python fm27.py official --baseline chn
python fm27.py official comp_ger_first_1437 --inspect

# 构建前预校验（含实库 UID 与同名歧义检查）
python fm27.py validate my_spec.json

# 干跑验证（完整编译并过 11 项 DB 校验，不写入输出文件）
python fm27.py build my_spec.json my_patch.fmf --dry-run

# 构建并自动运行 11 项 DB 语义校验 / 高级规则测试（含瑞士轮 cftp、跨级升降级附加赛、分轮次杯赛守恒）
python fm27.py build my_spec.json my_patch.fmf --no-sim

# 仅将通过验证的 .fmf 暂存到本机 editor data/（不弹窗打扰游戏），或 --open-editor 安全拉起官方 Editor 27
python fm27.py test my_patch.fmf --stage-editor

# 合并多个 DB 补丁（--dedupe 自动按后者覆盖去重）并运行 11 项校验
python fm27.py merge combined.fmf patch_a.fmf patch_b.fmf --title "Combined DB Patch" --dedupe

# 对比两个 DB 补丁的字段级语义差异
python fm27.py diff patch_a.fmf patch_b.fmf

# 精确计算球员（ERCL）与职员（NRCA）推荐当前能力，支持直查实库人物及 .fmf 补丁自动叠加 2700_fm 基础属性
python fm27.py rca --person "Mbappé"
python fm27.py rca --pos ST=20 --attr PDfn=17 --attr Ppac=16 --default-attr 13 --ca 140
python fm27.py rca --staff --role Manager=20 --attr NDja=17 --default-attr 14 --ca 145
python fm27.py rca --fmf my_patch.fmf

# 构建、校验并直接安装到本机 FM27 editor data/ 目录
python fm27.py build my_spec.json my_patch.fmf --no-sim --install
```

若 `validate` 或 `test` 输出任何 `[ERR]`（或同名歧义 `[WARN]`），**必须根据报错精确修正 JSON 规格并重新构建，直至 0 错误通过**。

### 第 5 步：复核产物（可选）
- 查看最终 `.fmf` 内部变更与规则树：`python fm27.py inspect my_patch.fmf`
- 对已有 `.fmf` 做无损 JSON 导出 → 编辑 → 回打包：
  ```bash
  python fm27.py export-json existing.fmf dump.json
  python fm27.py import-json dump.json modified.fmf --mode afe0
  ```

## 3. 必避的 7 个常见坑

1. **升降级必须严格守恒**：上级联赛的 `relegation_places` 必须等于下级联赛的 `promotion_places + (1 if promotion_playoff_teams >= 2 else 0)`（或多分区子联赛之和）；若使用德甲式跨级升降级附加赛，在上级联赛配置 `relegation_playoff_places`（工具会自动生成官方 `rele` 阶段与双向 `mnpl..mxpl` 区间）；最底层活跃联赛若设了降级，务必通过 `lower_comp` 指定非激活承接联赛（如中乙 `130932`）。
2. **冬歇期跨元旦必须拆段**：`ignored_dates` 的 `start`/`end` 为 `MM-DD`，跨年冬歇期要拆成 `12-20..12-31` 与 `01-01..02-10` 两段，且杯赛 `round_dates` 不要落入冬歇期内。
3. **杯赛参赛队数与分轮次加入**：单轮全进时参赛队数不超过来源联赛总队数（推荐 2 的幂）；使用足协杯/足总杯式 `entry_rounds` 分轮次加入时，每轮须满足 `上轮晋级队数 + new_teams == teams` 且最终能两两淘汰到 2 队决赛（可选 `third_place_playoff: true` 自动生成官方 `stnm=19` 三四名决赛）。
4. **瑞士轮 / 新版欧冠联赛阶段 (`format: "league_phase"`)**：`teams` 与 `league_phase_matches` 须为偶数（`2 <= matches <= teams - 2`），且 `direct_knockout_teams + playoff_knockout_teams // 2` 须为 2 的幂（如 36 队 8 轮、前 8 直通 16 强 + 9~24 名附加赛）；底层自动用图论 2-因子偶环定向生成严格主客平衡（每队恰 `M/2` 主 `M/2` 客、零重复对手）的官方 `cftp` 对阵表。
5. **新建球员随机潜力（负 PA）**：`-85`、`-9`、`-95`、`-10` 均直接写负整数；正数范围 `1..200`。工具底层会自动用官方 `0x11`（有符号 int8）和 `0x12`（有符号 int16）安全编码，切勿手动修改字节类型。
6. **同名球员消歧与实库 UID**：查人或写 `transfers`/`loans`/`edits` 时，若存在重名请同时传 `player_club` / `from_club` 或直接用 `fm27.py find` 查出的 `uid`（球员名在数据库中为拉丁/英文名，请用英文名或 UID）。
7. **国家青训与国家队声望表类型**：`NYRt`（青训评分）与 `Nrep`（国家队声望）属于 `National Team` 表（`dtty=9`）而非 `Nation` 表（`dtty=10`）；若不写 `table`，工具会自动识别，但手写 `table` 时务必写 `"National Team"`。
8. **大洲 UID 速查**：`Africa=1`、`Asia=2`、`Europe=3`、`North America=4`、`Oceania=5`、`South America=6`。
