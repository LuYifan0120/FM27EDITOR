# FM27EDITOR

面向 **Football Manager 27 (FM27)** 的纯 Python 编辑器数据（`.fmf`）工具链：用 JSON 描述数据库修改或联赛/杯赛/洲际/国际赛事规则，生成可被官方 **FM27** 与 **Editor 27** 原生加载的补丁，并可在官方 Editor 27 中**零 GUI 自动化**地加载、运行官方 `测试规则`、回写逐字段比对。

> 本项目与 Sports Interactive / SEGA 无关。仓库不包含任何游戏本体、官方数据库或受版权保护的资源文件。使用前请备份 `editor data/`。

## 能做什么

### 数据库补丁
- **编辑**：球员 / 职员 / 俱乐部 / 球场 / 赛事 / 国家字段（CA/PA、属性、位置、合同、声望、财政、设施、容量等），以及按条件批量编辑整队。
- **新建 / 删除**：完整新球员（自动补全 36 项属性、8 项性格 + 5 项隐藏属性、习惯动作）、职员、俱乐部、球场；删除记录。
- **关系数据**：转会、带条款租借 / 取消租借、未来转会、球衣、附属俱乐部、死敌、喜恶俱乐部与人物、球员履历、额外语言、青训归属。
- **实体检索**：基于本机 `2700_fm` 构建离线 SQLite 索引，中英文名 → UID，支持重音折叠（`Mbappe` → `Mbappé`）与常用别名（`皇马` / `曼城` / `欧冠`）。

### 候选名单与容器兼容
- **Shortlist `.slf`**：无损解析 / 编回 `PLAYER_SHORTLIST_TYPE_HANDLER` 候选名单，保留全局 `db_id`、名单名称、球员 `unique_id` 顺序、头尾字节与其余容器条目；`inspect` / `export-json` / `import-json` 与 MCP 自动识别，官方 Editor 27 `db_only` 加载已真机验证。
- **FM20–FM23 旧世代容器**：支持 FM20 `legacy-zlib`（schema-5 DBC，TLV 前导 `00`）与 FM21/FM22/FM23 `legacy-sized-zstd`（u32 帧长前缀多帧拼接）；按帧魔数检测而非不可靠的 `header[6]`，无修改重打包保留原 AES chunk 与压缩流以逐字节还原。741 个真实背录文件已全解析、全无损（离线验证）。
- **社区 / FM26 方言**：修正 `0x13=i8`、`0x14=i16`，显式 `i16` / `i64` 分别路由 `0x12` / `0x18`，`dchc` 按 I32 / U64 标签宽度无损；1,528 个真实 FM27 社区补丁全量解析且解压流逐字节无损往返（约 2,090 万 changes，离线验证）。

### 联赛与赛事规则
- **国家联赛**：多级金字塔与升降级、外援 / U21 / 本土球员、阵容与工资帽、自定义积分与扣分、奖金、冬歇期、转会窗、注册窗、红黄牌停赛序列。
- **复杂赛制**：英冠式升级附加赛、**德甲式跨级降级附加赛**（`rele` + `vsdp`）、争冠 / 保级分组、多分区子联赛（南北分区）、跨年赛季。
- **杯赛**：足协杯（各级球队分轮次加入）、两回合、三四名决赛、超级杯。
- **洲际 / 国际**：36 队瑞士轮联赛阶段（新版欧冠）、小组赛 + 淘汰赛、届间隔、**东道主国家与球场**（`strl` + `hstn`）。
- **6 套即用预设**：`pyramid`、`relegation_playoff`、`split`、`staggered_cup`、`ucl_swiss`、`world_cup`。
- **任意官方字段注入与 100% 规则覆盖**：`tools/fm27_rule_catalog_data.py` 内置 **3,448+ 条**官方规则字段目录（离线+在线通用），`tools/fm27_rule_field_map.json` 映射 **2,971 条** UI 名称（100% 覆盖 80 组规则 XML 的 **1,307/1,307** 长 UI 名），支持枚举名解析与递归 dict/list → TLV 编码；`advanced_overrides` 支持 `[comp=...]`, UI 路径段名及 `op: set|append|remove`。
- **国家级高级规则、自定义多阶段赛事与模板克隆**：支持国家根级 `transfer_rules`（`trrl`）、`loan_rules`（`lnrl`）、`work_permit_rules`（`wkpm`）、扩展 `discipline`（`dsrl`）、扩展 `reserve_leagues`（`rsvl`/`rsno`）与季前赛 `pspd`/`pmdf`/`Lpsd`；支持 `advanced_comps` 任意多阶段赛制（`leag`/`grpu`/`cup `/子赛事 `ftye=3`），以及 **`base_fmf` 克隆现成 `.fmf` 增量改规则+DB**（新建高级中国规则 `675/675`、克隆改造真实社区印度高级规则 `3,840/3,840` 均获官方 Editor 27 真机全匹配通过）。
- **结构化财务规格**：支持上座奖金 `attendance_prize_money`、额外电视分成 `extra_tv_money`、洲际补助 `continental_money` 与 MLS 工资帽 / 分配金 / 转会分成 `mls_rules`；官方回写比对 967/967（真机验证）。
- **官方规则库全解析**：`sicomps/comps.dbc` 1,347/1,347 成员可解析（1,276 个 `competition_tlv`、68 个 `fixtures_fixed25`、3 个 `nation_start_dates_tlv`），`audit_official_comps()` 提供逐成员审计与失败隔离（离线验证）。

### 三层验证
| 层级 | 内容 | 依赖 |
| --- | --- | --- |
| 构建前 | JSON 键名、FourCC、日期 / 颜色 / 范围、UID 存在与同名歧义、升降级名额守恒 | 无 |
| 离线 | 11 项数据库语义校验、11 项规则测试器、`.dbc` / `.aom` 逐字节无损往返 | 无（有 SQLite 索引时额外校验 UID） |
| 官方真机 | Frida 进程内加载 `.fmf` → 官方 `Rules → Test Rules` → 官方 `Save Editor Data` 回写 → 逐字段比对意图值 | Windows + Editor 27 + `frida` |

官方真机验证不发送窗口消息、不点鼠标、不做图像识别，不修改 `editor.exe`；输入始终使用临时副本，结束后恢复偏好设置并清理进程与临时目录。

## 验证状态（2026-12）

- 自动化测试：**100 项**全部通过（`-W error::ResourceWarning`），覆盖 shortlist、sicomps 特殊布局、旧世代容器、全 22 张数据库表离线目录与规则字段；无论是已初始化（含 `work/` 提取物）还是干净 clone（无 `work/`、无游戏安装）均全量通过，环境依赖项优雅 skip，配有 GitHub Actions CI。
- Shortlist `.slf` 已通过官方 Editor 27 `db_only` 真机加载验证；新增结构化财务规格官方回写比对 **967/967**。
- MCP 可选包安装与 16 个工具注册冒烟通过；未安装 `mcp` 时仍可导入核心纯函数并运行单测。
- 6 套预设均已通过官方 Editor 27 strict 真机验证（`load_ok` / `test_rules_ok` / 回写字段比对全部通过，输入 SHA-256 不变）：

| 预设 | 说明 | 回写比对 |
| --- | --- | --- |
| `pyramid` | 两级金字塔 + 足协杯 + 超级杯 + 冬歇期 | 963/963 |
| `relegation_playoff` | 德甲式两回合跨级降级附加赛 | 760/760 |
| `split` | 争冠组 / 保级组带分进入 | 693/693 |
| `staggered_cup` | 两级联赛 + 32 队杯赛含三四名决赛 | 714/714 |
| `ucl_swiss` | 36 队瑞士轮 + 淘汰附加赛 + 16 强至决赛 | 958/958 |
| `world_cup` | 32 队小组赛 + 淘汰赛 + 三四名决赛 + 东道主 | 360/360 |

## 快速开始

### 1. 安装（Python 3.10+）

```bash
pip install -r requirements.txt
# 可选：官方 Editor 27 真机验证
pip install frida
# 可选：MCP Server
pip install mcp
```

### 2. 环境自检与初始化

```bash
python fm27.py doctor   # 检查依赖、游戏 / 编辑器路径、索引状态
python fm27.py init     # 只读提取官方 Schema 并构建离线 UID 索引
```

### 3. 常用命令

```bash
# 查 UID 与字段
python fm27.py find player "Lamine Yamal"
python fm27.py find club "曼联"
python fm27.py schema "facilities" --entity club
python fm27.py squad 皇马 --limit 20

# 预设与官方规则库
python fm27.py preset --list
python fm27.py preset relegation_playoff --out my_spec.json
python fm27.py official comp_ger_first_1437 --inspect
python fm27.py rules-coverage

# 校验 → 构建 → 测试
python fm27.py validate my_spec.json
python fm27.py build my_spec.json out.fmf
python fm27.py test out.fmf

# 官方 Editor 27 真机验证（零 GUI 自动化）
python fm27.py test out.fmf --re-verify
python fm27.py test out.fmf --verify-values      # 额外官方回写 + 逐字段比对
python tools/fm27_editor_re_verify.py out.fmf    # 直接输出 JSON

# 安装到 editor data/
python fm27.py build my_spec.json out.fmf --install

# 合并 / 对比 / 无损 JSON（inspect / JSON 往返自动识别 Shortlist）
python fm27.py merge merged.fmf a.fmf b.fmf --title "Merged" --dedupe
python fm27.py diff a.fmf b.fmf
python fm27.py inspect shortlist.fmf
python fm27.py export-json in.fmf dump.json
python fm27.py import-json dump.json repacked.fmf --mode afe0
```

`--re-verify` 返回 JSON 字段：`ok`、`load_ok`、`test_rules_ok`、`activated_leagues`、`editor_messages`、`elapsed_sec`，以及 `--verify-values` 时的 `value_report`。

### 4. 规格示例片段

```jsonc
{
  "title": "My League",
  "nation": 110,
  "season_start": "2026-08-15",
  "season_end": "2027-05-28",
  "divisions": [
    { "comp": 130931, "level": 0, "teams": 16, "rounds": 2,
      "relegation_places": 2, "relegation_playoff_places": 1 },
    { "comp": 131126, "level": 1, "teams": 16, "rounds": 2,
      "promotion_places": 2, "relegation_places": 2, "lower_comp": 130932 }
  ],
  "advanced_overrides": [
    { "path": "fles[0]", "tag": "OvSY", "value": 2025 }
  ]
}
```

完整字段说明见 [`schemas/league_rules.schema.json`](schemas/league_rules.schema.json) 与 [`schemas/db_patch.schema.json`](schemas/db_patch.schema.json)；长 UI 字段名 → 4 字符标签映射见 [`tools/fm27_rule_field_map.json`](tools/fm27_rule_field_map.json)。

## 内置示例（`examples/`）

| 文件 | 内容 |
| --- | --- |
| `csl_cross_year.fmf` / `_spec.json` | 中超跨年赛制：8 月–次年 5 月、冬歇期、双转会窗、中超 / 中甲 / 非激活中乙、U21 联赛、足协杯、超级杯 |
| `ai_league_rules.fmf` / `_spec.json` | 中超争冠 / 保级分组 + 中甲 + 足协杯 + 外援 / U21 规则 |
| `test_all_db_features.fmf` / `.json` | 数据库全功能：俱乐部财政与设施、球场扩容、球员属性与位置、解约、完整新建球员 |

## 接入 AI

- **Coding Agent**（Claude Code / Cursor / Codex / Antigravity 等）：加载 [`skills/fm27-editor/SKILL.md`](skills/fm27-editor/SKILL.md) 与 `schemas/*.schema.json`，按“查 UID → 写 JSON → 校验 → 构建 → 测试 → 安装”闭环工作；二次开发参考 [`CLAUDE.md`](CLAUDE.md)。
- **纯聊天客户端**（Claude Desktop / Cherry Studio 等）：通过 [`mcp_server.py`](mcp_server.py) 提供 16 个工具（检索、Schema、校验、构建、测试、真机验证、官方规则、预设等）；`fm27_inspect_fmf` 与 JSON 往返工具支持 Shortlist，`mcp` 包为可选依赖。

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

## 项目结构

| 路径 | 职责 |
| --- | --- |
| `fm27.py` | 统一 CLI 入口 |
| `mcp_server.py` | MCP Server（16 个工具，核心为纯函数，未装 `mcp` 也可单测） |
| `tools/fmf_decrypt.py` / `fmf_pack.py` | `.fmf` 容器解析 / 打包（`afe0` / `afe3` / `fmf0` / `fmf3`，AES-128-CTR + zstd），兼容 FM20–FM23 旧布局并支持无修改逐字节重打包 |
| `tools/fmf_shortlist.py` | Shortlist `.slf` 无损编解码、完整容器 JSON 往返与 CLI / MCP 路由 |
| `tools/dbc_codec.py` | `.dbc` TLV 与 `details.aom` 无损编解码 + `PatchBuilder` 数据库高层 API，支持旧世代压缩与社区 / FM26 方言 |
| `tools/fm27_rules.py` | `LeagueRuleBuilder` / `TournamentRuleBuilder`、3,448 标签离线目录（`fm27_rule_catalog_data.py` + `fm27_rule_field_map.json`）、国家级高级规则、`advanced_comps`、`base_fmf` 克隆、结构化财务规格、`advanced_overrides` |
| `tools/fm27_editor_verify.py` | 官方 `sicomps/comps.dbc` 1,347 成员全解析与审计、6 套预设、Editor 27 暂存桥 |
| `tools/fm27_editor_re_verify.py` | 官方 Editor 27 纯逆向真机验证，支持 DBC / XML / Shortlist `.slf` 载荷与基线差分 |
| `tools/fm27_db_verify.py` | 11 项数据库补丁语义校验 |
| `tools/fm27_validate.py` | 构建前 JSON 规格校验 |
| `tools/fm27_db_catalog.py` / `fm27_schema.py` | 22 张官方表完整离线数据库目录（2,035+ `(dtty, code)` 可编辑字段、多表 FourCC 消歧、20 个实机验证引用子标签） / 官方 Schema 提取 |
| `tools/fm27_db_index.py` | Steam 路径探测 + 离线 SQLite 实体索引 |
| `tools/fm27_ucl_template.py` | 基于模板的欧冠规则包与宿主国家切换 |
| `tests/` | 111 项自动化测试（含 100% 规则目录/多阶段/`AFpp`+`AFoc`+`AFav`+`AFgf`/欧洲基线过滤/动态 `mntm`/UID 预检/`base_fmf`/全 22 表 DB 目录等；环境依赖项优雅 skip） |

## 运行测试

```bash
python -W error::ResourceWarning -m unittest discover -s tests -v
```

## 已知限制

- **`AFpp` / `AFoc` / `AFav` / `AFgf`**：全部四项现均已支持在保留向导元数据的同时自动生成官方可执行运行时结构——`AFpp`（`'chpl'` 附加赛）、`AFoc`（`'lge1'`→`'lge2'` 上下半季，真机 `751/751`）、`AFav`（`avpt` 平均积分记录 + `type=8 'avgr'` 阶段）、`AFgf`（`type=2` 分组阶段 + `gcfp` 赛程计划，真机 `461/461`）；同时修复离线检验对动态 `mntm` 与分组阶段 `nrpl × ngps` 的兼容（`FM27 Greece` 离线 0 误报）。
- **欧洲国家原库日志与 `--baseline-fmf`**：在官方 `测试规则` 中激活欧洲国家时，FM27 原库欧战资格赛（Comp `1301394` / `1301396` / `31051584`）会向 `comp errors.txt` 写入第三方球队 `on holiday` 随机噪声，部分夏季开赛欧洲联赛还会随机抽查球队输出 `Friendly date range ... Last preseason fixture date is 1/1/1900`。启用 `--baseline-fmf` 后，工具会按未修改基线中已出现的 `Comp ID` 过滤这两类跨随机 seed 噪声（绝不过滤补丁自身 `Comp ID` 的 `on holiday` 或其他错误），已通过德国与英格兰真机复验；默认 strict 模式仍要求该文件严格为空。`relegation_playoff` 预设保留中国 `nation=110`。
- **官方测试 CLI**：`editor.exe -run_fm_test` 只加载基础数据库，不读取 `editor data`，无法测试 `.fmf` 补丁；请使用 `--re-verify`。
- **真机验证环境**：仅支持 Windows + 本机 Editor 27（已验证 27.2 / Build 2531741）；运行期间不要同时打开 FM27 或 Editor 27。
- **规则比对语义**：保证所有意图值在官方回写后不丢失且相等；允许官方重排字段或追加默认列表项（计入 `extra_count`）。

## 免责声明

本仓库仅包含开源工具代码与自建 JSON / FMF 示例，不包含 Football Manager 27 游戏本体、官方数据库二进制或官方编辑器受版权保护的资源文件。
