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

### 第 1 步：解析实体 UID（中英文均可）
使用 `fm27.py find` 确认所有涉及的球员、职员、俱乐部、国家、赛事、城市、球场或奖项 UID（同名球员务必加 `--club` 消歧）：

```bash
python fm27.py find player "Lamine Yamal"
python fm27.py find player "Haaland" --club "Manchester City"
python fm27.py find club "曼联"
python fm27.py find comp "中超"
python fm27.py find stadium "Old Trafford"
```

### 第 2 步：查询官方 FourCC 字段码（如有自定义字段编辑）
如果不确定某个属性/财务/设施/规则的 4 字节 FourCC，先用 `fm27.py schema` 查询：

```bash
python fm27.py schema "finishing" --entity player
python fm27.py schema "facilities" --entity club
python fm27.py schema "foreign" --scope rules
```

### 第 3 步：按 JSON Schema 编写结构化规格文件
- **纯数据库补丁**：严格遵循 `schemas/db_patch.schema.json`（参考完整示例 `examples/test_all_db_features.json`）。
  - 支持：`edits`、`transfers`、`loans`（含 `club_id: null` 取消租借）、`future_transfers`、`club_kits`、`club_affiliations`、`club_rivals`、`person_relations`、`playing_history`、`person_languages`、`create_players`、`create_staff`、`create_clubs`、`create_stadiums`、`remove_records`。
- **高级联赛/杯赛/洲际/国际规则（可同时混装任意 DB 变更）**：严格遵循 `schemas/league_rules.schema.json`（参考 `examples/csl_cross_year_spec.json`、`examples/ai_league_rules_spec.json`）。
  - 国内联赛金字塔（`scope: "nation"`）：支持争冠/保级分组（`split_groups`）、英冠式升级附加赛（`promotion_playoff_teams: 2/4/8`）、多分区可玩子联赛（`sub_divisions`，如中乙南北区 `1002872`/`1002873`）、跨年赛制与冬歇期（`ignored_dates`）、外援/U21/注册窗（`fixture_rules`）、预备队、足协杯与超级杯。
  - 洲际俱乐部大赛（`scope: "continent"`, `continent: "Europe"|"Asia"|1..6`）与国家队大赛（`scope: "international"`）：在 `tournaments` 中配置小组赛（`groups >= 2`）+ 淘汰赛，或纯淘汰赛（`groups: 0`）。

### 第 4 步：一键构建并自动运行校验
`fm27.py build` 会自动识别 DB 补丁或规则补丁，并在构建后自动执行无损校验或 11 项规则测试器：

```bash
# 仅构建并测试
python fm27.py build my_spec.json my_patch.fmf --no-sim

# 构建、测试并直接安装到本机 FM27 editor data/ 目录
python fm27.py build my_spec.json my_patch.fmf --no-sim --install
```

若 `test` 输出任何 `[ERR]` 或关键 `[WARN]`，**必须根据报错修改 JSON 规格并重新构建，直至 0 错误通过**。

### 第 5 步：复核产物（可选）
- 查看最终 `.fmf` 内部变更与规则树：`python fm27.py inspect my_patch.fmf`
- 对已有 `.fmf` 做无损 JSON 导出 → 编辑 → 回打包：
  ```bash
  python tools/dbc_codec.py export-json existing.fmf dump.json
  python tools/dbc_codec.py import-json dump.json modified.fmf --mode afe0
  ```

## 3. 必避的 6 个常见坑

1. **升降级必须严格守恒**：上级联赛的 `relegation_places` 必须等于下级联赛的 `promotion_places + (1 if promotion_playoff_teams >= 2 else 0)`（或多分区子联赛之和）；最底层活跃联赛若设了降级，务必通过 `lower_comp` 指定非激活承接联赛（如中乙 `130932`）。
2. **冬歇期跨元旦必须拆段**：`ignored_dates` 的 `start`/`end` 为 `MM-DD`，跨年冬歇期要拆成 `12-20..12-31` 与 `01-01..02-10` 两段，且杯赛 `round_dates` 不要落入冬歇期内。
3. **杯赛参赛队数不超过来源联赛总队数**：且推荐为 2 的幂（8/16/32/64）。
4. **新建球员随机潜力（负 PA）**：`-85`、`-9`、`-95`、`-10` 均直接写负整数；正数范围 `1..200`。工具底层会自动用官方 `0x11`（有符号 int8）和 `0x12`（有符号 int16）安全编码，切勿手动修改字节类型。
5. **同名球员消歧**：查人或写 `transfers`/`loans`/`edits` 时，若存在重名请同时传 `player_club` / `from_club` 或直接用 `uid`。
6. **大洲 UID 速查**：`Africa=1`、`Asia=2`、`Europe=3`、`North America=4`、`Oceania=5`、`South America=6`。
