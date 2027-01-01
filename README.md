<div align="center">

# FM27EDITOR

**Football Manager 27 纯 Python 补丁构建与官方编辑器无头验证工具链**  
*Pure-Python `.fmf` / `.dbc` / `.slf` Patch Toolchain & Zero-GUI Headless Official Editor 27 Verifier*

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Tests](https://img.shields.io/badge/Tests-149%20Passed-2EA44F)
![DB%20Catalog](https://img.shields.io/badge/DB%20Tables-22%20%7C%202%2C035%2B%20Fields-0969DA)
![Rules%20Catalog](https://img.shields.io/badge/Rules-3%2C448%20Tags%20%7C%202%2C971%20UI%20Maps-8250DF)
![Verify](https://img.shields.io/badge/Editor%2027-Pure%20RE%20(No%20GUI)-D97706)

[中文文档](#中文文档) · [English](#english) · [快速开始 / Quick Start](#快速开始--quick-start) · [项目结构 / Project Layout](#项目结构--project-layout)

</div>

> **免责声明 / Disclaimer**：本项目与 Sports Interactive / SEGA 无关，仓库不包含任何游戏本体、官方数据库或受版权保护的资源文件；修改前请备份个人 `editor data/`。  
> *Unofficial community toolchain, not affiliated with Sports Interactive or SEGA. No game binaries, databases, or copyrighted assets are included.*

---

## 中文文档

用声明式 JSON 描述 FM27 **数据库修改**或**联赛 / 杯赛 / 洲际 / 国际赛事规则**，一键生成原生 `.fmf` 补丁，并支持通过 Frida 进程内纯逆向调用官方 **Editor 27** 完成挂载加载、`Rules → Test Rules`、回写保存与逐字段一致性比对（**零鼠标/键盘/窗口消息自动化**）。

### 核心能力

| 模块 | 覆盖范围与已验证指标 |
| --- | --- |
| **全表数据库编辑 & RCA** | 覆盖官方全部 **22 张表**、**2,035+** 可编辑字段与 **20** 类引用子标签；支持属性/位置/合同/财政/球场（含退化率）/全队批量改写、完整新建与删除、关系数据（转会/租借/球衣/死敌/履历/语言），**精确球员 & 职员 RCA 计算**（基于 `editor.exe` 逆向与 `2700_fm` 官方权重，105 组基准 100% 精确一致），以及 `2700_fm` 离线 SQLite 中英文+重音折叠检索 |
| **容器与方言编解码** | `.fmf`（`afe0/3/4`、`fmf0/3/4`，AES-128-CTR + zstd；`comp_mode=4` 多帧 zstd + 尾部 skippable 元数据帧，覆盖官方 `fonts.fmf`/`languages.fmf` 37/37 条目）、`.ltc` 语言目录解析（`fm27.py ltc`，20/20 官方语言包）、Shortlist `.slf`（`db_only` 官方真机加载通过）、FM20–23 旧世代容器（741 份全解析无损）、社区/FM26 方言（1,528 份真实 `.fmf` / 约 2,090 万 changes 无损往返） |
| **联赛与高级规则** | 内置 **3,448** 条官方规则标签与 **2,971** 条 UI 长名映射（覆盖 80 组规则 XML 全部 **1,307** 项长名）；支持多级升降级、德甲式跨级附加赛（`rele` + `vsdp`）、争冠保级分组、分轮次杯赛、36 队瑞士轮、东道主（`strl` + `hstn`）、`advanced_comps` 任意多阶段、`base_fmf` 克隆改造与 `advanced_overrides`；**`AFpp`（`'chpl'`）、`AFoc`（`'lge1'`→`'lge2'`）、`AFav`（`avpt` + `type=8 'avgr'`）、`AFgf`（`type=2` + `gcfp`）** 现均自动生成可执行阶段；官方 `sicomps/comps.dbc` **1,347/1,347** 成员全解析 |
| **三层验证体系** | ① **构建前**：Schema / UID / 日期 / 升降级守恒与分组整除校验；② **离线**：11 项 DB 校验 + 规则自检（兼容 `mntm` 动态分段与分组 `nrpl×ngps`，`FM27 Greece` 0 误报）+ 字节往返；③ **官方真机**：`Rules → Test Rules` + `Save Editor Data` 回写比对，支持欧洲区 `--baseline-fmf` 过滤基线同源随机噪声 |

<details>
<summary><strong>官方 Editor 27 真机回写与全套实测记录（点击展开）</strong></summary>

| 验证项目 | 范围 | 回写 / 校验结果 |
| --- | --- | --- |
| 6 套内置规则预设 | `pyramid` / `relegation_playoff` / `split` / `staggered_cup` / `ucl_swiss` / `world_cup` | 全部 `ok=true`（`963` / `760` / `693` / `714` / `958` / `360` 全匹配） |
| 高级规则专项真机 | 3 级中国联赛+足协杯 / `AFpp+AFoc` / `AFav+AFgf` / 克隆印度包 / 财务规格 | `1,178/1,178` · `751/751` · `461/461` · `3,840/3,840` · `967/967` |
| 欧洲区 `--baseline-fmf` | 德国补丁 / 英格兰补丁（过滤原库 `on holiday` 与基线 `1/1/1900` 随机噪声） | 德国 `675/675`（过滤 986 条）· 英格兰 `646/646`（过滤 985 条） |
| 自动化测试套件 | `python -W error::ResourceWarning -m unittest discover -s tests -v` | **149/149** 通过（无游戏/无 `work/` 亦可全过） |

</details>

### 接入 AI（Agent & MCP）
- **Coding Agent**（Claude Code / Cursor / Codex / Antigravity 等）：直接引导读取 [`skills/fm27-editor/SKILL.md`](skills/fm27-editor/SKILL.md) 与 `schemas/*.schema.json`，按 **查 UID → 写 JSON → 校验 → 构建 → 测试 → 安装** 闭环执行；二次开发请见 [`CLAUDE.md`](CLAUDE.md)。
- **MCP 客户端**（[`mcp_server.py`](mcp_server.py)）：暴露 **17** 个工具（检索、Schema、校验、构建、测试、RCA 计算、真机验证、预设、官方规则、Shortlist 等）；`mcp` 为可选依赖。

```json
{
  "mcpServers": {
    "fm27-editor": { "command": "python", "args": ["/path/to/FM27EDITOR/mcp_server.py"] }
  }
}
```

### 运行边界与注意事项
- **真机环境依赖**：`--re-verify` 需运行在安装了官方 **FM27 Editor**（已验证 27.2 / Build 2531741）的 Windows 本机；运行期间勿并发开启 FM27 或 Editor 27（日志目录共享），`editor.exe -run_fm_test` 自身不加载 `editor data`。
- **分组与差分语义**：`fixture_schedule_across_groups` 简易分组模式要求 `teams` 及升降级名额整除 `ngps`（非对称赛制请用 `advanced_comps`）；`--baseline-fmf` 仅按基线自身已出现的 `Comp ID` 放行第三方 `on holiday` 与 `1/1/1900` 季前赛抽检行，默认 strict 模式仍要求 `comp errors.txt` 严格为空。

---

## English

A pure-Python toolchain to author Football Manager 27 **database patches** and **league / cup / continental / international competition rules** from JSON specs, and verify them directly inside official **Editor 27** via in-process Frida hooks—without any GUI automation (no mouse clicks, window messages, or OCR).

### Key Capabilities

| Area | Scope & Verified Coverage |
| --- | --- |
| **Database Editing & RCA** | Full offline catalog of all **22** official tables (**2,035+** `(dtty, code)` fields, **20** reference sub-tags); edit/create/remove clubs, stadiums (incl. deterioration), players, staff, kits, transfers, loans, affiliations, histories, and bulk squad updates, **exact offline Player (`ERCL`) & Staff (`NRCA`) calculator** (100% matched across 105 `editor.exe` oracle vectors), backed by a local `2700_fm` SQLite index (EN/ZH + accent-folded search) |
| **Containers & Dialects** | Lossless `.fmf` (`afe0/3/4`, `fmf0/3/4` via AES-128-CTR + zstd; `comp_mode=4` multi-frame zstd + trailing skippable metadata frame, 37/37 entries of official `fonts.fmf`/`languages.fmf`), `.ltc` language catalogues (`fm27.py ltc`, 20/20 official locales), Shortlist `.slf` (Editor 27 `db_only` load verified), FM20–FM23 legacy containers (741 archives verified), and community/FM26 dialects (1,528 `.fmf` files / ~20.9M changes round-tripped) |
| **League & Advanced Rules** | **3,448** rule tags and **2,971** UI field mappings (**1,307/1,307** XML long UI names); multi-tier pyramids, Bundesliga-style `rele` + `vsdp` relegation playoffs, split groups, staggered cups with 3rd-place playoffs, 36-team Swiss League Phase, tournament hosts (`strl` + `hstn`), `advanced_comps` multi-stage definitions, `base_fmf` clone-and-patch, and `advanced_overrides`; wizard options **`AFpp` (`'chpl'`), `AFoc` (`'lge1'`→`'lge2'`), `AFav` (`avpt` + `type=8 'avgr'`), `AFgf` (`type=2` + `gcfp`)** all compile to executable stages; **1,347/1,347** `sicomps/comps.dbc` members parsed |
| **Three-Tier Verification** | **Pre-build** (`fm27_validate.py`: JSON keys, UID/name checks, dates, conservation) → **Offline** (11-point DB & rule checks with dynamic `mntm`/group handling, lossless byte round-trip) → **Live Editor 27** (`--re-verify` + `--verify-values` save-and-diff; `--baseline-fmf` isolates stochastic base-DB noise in European leagues while staying strict on patched comps) |

### Verified Benchmarks (Editor 27.2 / Build 2531741)
- **All 6 Built-in Presets (`--verify-values`)**: `pyramid` (`963/963`), `relegation_playoff` (`760/760`), `split` (`693/693`), `staggered_cup` (`714/714`), `ucl_swiss` (`958/958`), `world_cup` (`360/360`).
- **Advanced & European Real Runs**: China 3-tier + FA Cup (`1,178/1,178`), `AFpp` + `AFoc` (`751/751`), `AFav` + `AFgf` (`461/461`), cloned community India rules (`3,840/3,840`), structured finance (`967/967`), Germany `--baseline-fmf` (`675/675`), England `--baseline-fmf` (`646/646`).
- **Automated Test Suite**: **149/149** tests pass under `python -W error::ResourceWarning` (works cleanly with or without local game files).
- **Requirements & Notes**: Live `--re-verify` requires Windows + official FM27 Editor installed (never run two Editor/FM27 instances concurrently); `fixture_schedule_across_groups` auto-grouping requires `teams` and promo/releg places divisible by `ngps` (use `advanced_comps` for asymmetric formats).

---

## 快速开始 / Quick Start

```bash
# 1. Install (Python 3.10+)
pip install -r requirements.txt
pip install frida   # Optional: live Editor 27 verification (--re-verify)
pip install mcp     # Optional: MCP server (mcp_server.py)

# 2. Doctor & local index setup
python fm27.py doctor
python fm27.py init

# 3. Search UIDs & schema
python fm27.py find club "曼联"
python fm27.py schema "deterioration" --entity stadium

# 4. Validate -> Build -> Test -> Verify in Official Editor 27
python fm27.py preset pyramid --out my_spec.json
python fm27.py validate my_spec.json
python fm27.py build my_spec.json out.fmf
python fm27.py test out.fmf --re-verify --verify-values

# 5. Calculate exact Player/Staff RCA (live 2700_fm lookup, .fmf overlay, or custom attrs), merge, export & run tests
python fm27.py rca --person "Mbappé"
python fm27.py rca --pos ST=20 --attr PDfn=17 --attr Ppac=16 --default-attr 13 --ca 140
python fm27.py rca --staff --role Manager=20 --attr NDja=17 --default-attr 14 --ca 145
python fm27.py merge merged.fmf a.fmf b.fmf --title "Merged" --dedupe
python fm27.py export-json in.fmf dump.json
python -W error::ResourceWarning -m unittest discover -s tests -v
```

<details>
<summary><strong>Minimal Rule Spec Example / 最小规格示例 (<code>league_rules.schema.json</code>)</strong></summary>

```json
{
  "title": "My League",
  "nation": 110,
  "season_start": "2026-08-15",
  "season_end": "2027-05-28",
  "divisions": [
    { "comp": 130931, "level": 0, "teams": 16, "rounds": 2, "relegation_places": 2, "relegation_playoff_places": 1 },
    { "comp": 131126, "level": 1, "teams": 16, "rounds": 2, "promotion_places": 2, "relegation_places": 2, "lower_comp": 130932 }
  ],
  "advanced_overrides": [
    { "path": "fles[0]", "tag": "OvSY", "value": 2025 }
  ]
}
```

Schemas: [`schemas/league_rules.schema.json`](schemas/league_rules.schema.json) · [`schemas/db_patch.schema.json`](schemas/db_patch.schema.json) · Field map: [`tools/fm27_rule_field_map.json`](tools/fm27_rule_field_map.json)

</details>

---

## 项目结构 / Project Layout

| 路径 / Path | 职责 / Responsibility |
| --- | --- |
| [`fm27.py`](fm27.py) | 统一 CLI 入口 / Unified CLI entry point (`doctor`, `init`, `find`, `schema`, `build`, `test`, `rca`, `merge`, `official`, …) |
| [`mcp_server.py`](mcp_server.py) | 17 工具 MCP Server / 17-tool MCP Server (`mcp` optional) |
| [`tools/fmf_decrypt.py`](tools/fmf_decrypt.py) · [`fmf_pack.py`](tools/fmf_pack.py) | `.fmf` 容器加密打包（含 `comp_mode=4` 多帧 + skippable 元数据帧）与旧世代解析 / Container packer, decryptor & FM20–23 reader |
| [`tools/ltc_codec.py`](tools/ltc_codec.py) | 官方 `.ltc` 语言目录解析与校验 / `.ltc` language catalogue reader |
| [`tools/fm27_editor_cli.py`](tools/fm27_editor_cli.py) | 官方 Editor 27 全部 79 个内置 CLI 选项目录 + 无界面透传启动（`fm27.py editor-cli`） / Official 79-option CLI catalog & hidden launcher |
| [`tools/jsb_codec.py`](tools/jsb_codec.py) | `.jsb` 二进制 JSON 无损编解码（`fm27.py jsb`，766/766 官方文件逐字节往返） / Lossless SI binary-JSON codec |
| [`tools/tad_codec.py`](tools/tad_codec.py) | 官方 `.dat` 容器解析（`tad.`/`tadc`/summary 变体，zstd/嵌套 fmf，`fm27.py dat`） / Official `.dat` container reader |
| [`tools/fm27_editor_events.py`](tools/fm27_editor_events.py) | 逆向事件分派表（67+206 键）查询 / Recovered 4CC event dispatcher catalog |
| [`tools/fmf_shortlist.py`](tools/fmf_shortlist.py) | Shortlist `.slf` 无损编解码与容器路由 / `.slf` codec & routing |
| [`tools/dbc_codec.py`](tools/dbc_codec.py) | `.dbc` / `details.aom` 编解码与 `PatchBuilder` API / Binary codec & DB `PatchBuilder` |
| [`tools/fm27_rules.py`](tools/fm27_rules.py) | 联赛与高级规则构建器（含 **3,448** 标签目录与 **2,971** UI 映射）/ Rule builders, `advanced_comps` & offline tester |
| [`tools/fm27_editor_verify.py`](tools/fm27_editor_verify.py) | `sicomps/comps.dbc` 1,347 成员解析、6 套预设与基线生成器 / Official comps parser & presets |
| [`tools/fm27_editor_re_verify.py`](tools/fm27_editor_re_verify.py) | 纯逆向零 GUI 官方 Editor 27 真机验证与 `--baseline-fmf` 差分 / Pure-RE Editor 27 verifier & baseline diff |
| [`tools/fm27_db_verify.py`](tools/fm27_db_verify.py) · [`fm27_validate.py`](tools/fm27_validate.py) · [`fm27_rca.py`](tools/fm27_rca.py) | 11 项 DB 校验、构建前 JSON 校验与精确球员/职员 RCA 计算 / Pre-build validator, 11-point DB verifier & exact Player/Staff RCA |
| [`tools/fm27_db_catalog.py`](tools/fm27_db_catalog.py) · [`fm27_db_index.py`](tools/fm27_db_index.py) · [`fm27_schema.py`](tools/fm27_schema.py) | 全 22 表离线 DB 目录、`2700_fm` SQLite 索引与 `people_db.dat` 实库属性解析 / 22-table catalog, SQLite & `people_db.dat` parser |
| [`tools/fm27_ucl_template.py`](tools/fm27_ucl_template.py) | 欧冠规则包模板与宿主切换 / UCL rules template builder |
| [`examples/`](examples/) · [`tests/`](tests/) | 示例 JSON/FMF 与 **149** 项单元测试 / Examples & **149** unit tests |
