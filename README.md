# FM27EDITOR

面向 **Football Manager 27 (FM27)** 的离线数据库补丁（`.fmf` / `.dbc` / `details.aom`）与复杂高级联赛规则（`rlgr` / `fles`）命令行工具链。

支持从结构化 JSON 直接生成可由官方 **FM27** 与 **Editor 27** 原生加载、并通过官方 `测试规则` 验证的 `.fmf` 补丁包。

## 核心功能

| 模块 | 说明 |
| --- | --- |
| `tools/fmf_decrypt.py` | `.fmf` 归档解密与解包（支持 `afe.` 模式 `0x00`/`0x03` 与明文 `fmf.`、递归目录树） |
| `tools/fmf_pack.py` | `.fmf` 重新打包器（每条目独立随机 AES-128-CTR key/IV，支持 `afe0` / `afe3` / `fmf0`） |
| `tools/fm27_schema.py` | 从本机官方 Editor 27 提取并索引全部 22 张数据库表、33 组枚举与 2187 个字段 FourCC |
| `tools/fm27_db_index.py` | 从本机 FM27 `2700_fm` 数据库构建离线中英文实体名 → UID SQLite 索引（俱乐部/赛事/国家/城市/球场/奖项/人员） |
| `tools/dbc_codec.py` | `.dbc` TLV 与 `_data/details.aom` 100% 无损编解码器 + 高层数据库补丁/转会/完整新建球员生成器 |
| `tools/fm27_rules.py` | 复杂联赛与杯赛高级规则引擎（多级联赛、争冠/保级分组、升降级、跨年赛制、冬歇期、超级杯、足协杯、外援/U21/注册窗、预备队）+ 内置 **11 项规则测试器** |

## 内置成品示例 (`examples/`)

以下成品均已通过官方 **Editor 27** 实机加载 / `测试规则` 与内置校验器验证：

- **`examples/csl_cross_year.fmf`**（配置：`examples/csl_cross_year_spec.json`）  
  **中超跨年赛制完整版（2026–27）**：8 月–次年 5 月跨年赛制，含 7 周冬歇期（12/20–2/10 避开严寒与春节）、夏/冬双转会窗与注册窗、中超 16 队双循环（5 外援 + 2 U21 + 官方交锋排序 + 阶梯奖金）、中甲 16 队双循环（3 外援 + 2 U21 + 升 2 降 2）、非激活中乙承接、U21 跨年梯队联赛、32 队跨年中国足协杯（两回合半决赛）与 8 月中国超级杯揭幕战。
- **`examples/ai_league_rules.fmf`**（配置：`examples/ai_league_rules_spec.json`）  
  **中超争冠/保级分组赛制**：16 队常规赛 → 前 8 争冠组 / 后 8 保级组（带分进入）+ 中甲 16 队 + 非激活中乙 + 32 队足协杯 + 外援/U21 规则。
- **`examples/test_all_db_features.fmf`**（配置：`examples/test_all_db_features.json`）  
  **数据库全功能示例**：俱乐部声望/财政/全 6 项设施、球场容量扩容、赛事与国家青训评分、球员 `CA`/`PA`/`PDxx` 属性与位置、解约转会、以及完整新建球员（外貌/出生城市/第二国籍/完整合同/14 位置/自动补全 36 项外场属性与 8 性格 5 隐藏/习惯表现）。

## 快速开始

### 1. 安装依赖（Python 3.10+）

```bash
pip install -r requirements.txt
```

### 2. 首次本机初始化索引（读取你本机已安装的 FM27 与 Editor 27）

```bash
# 提取官方 Editor 27 数据库与规则 Schema（写入本地 work/schema/，不会修改游戏目录）
python tools/fmf_decrypt.py "<FM27 Editor 目录>/shared/data/editor.fmf" work/schema/editor
python tools/fmf_decrypt.py "<FM27 Editor 目录>/data/format.fmf" work/schema/format
python tools/fmf_decrypt.py "<FM27 Editor 目录>/data/basic comps.fmf" work/schema/basic_comps
python tools/fm27_schema.py build
python tools/fm27_rules.py build-schema

# 构建离线中英文实体名 → UID 索引（写入本地 work/db/fm27_entities.sqlite）
python tools/fm27_db_index.py build
```

### 3. 常用命令

```bash
# 查询中英文实体 UID
python tools/fm27_db_index.py find player "Lamine Yamal"
python tools/fm27_db_index.py find club "曼联"
python tools/fm27_db_index.py find comp "中超"

# 查询官方字段 FourCC
python tools/fm27_schema.py search "facilities" --entity club
python tools/fm27_rules.py search "foreign"

# 生成数据库 / 转会 / 新建球员补丁 .fmf
python tools/dbc_codec.py build examples/test_all_db_features.json out_db.fmf --mode afe0

# 生成复杂联赛 / 跨年赛制 .fmf 并运行内置规则测试
python tools/fm27_rules.py build examples/csl_cross_year_spec.json out_csl.fmf --mode afe0
python tools/fm27_rules.py test out_csl.fmf --no-sim

# 检查任意现有 .fmf 内的变更或规则树
python tools/dbc_codec.py inspect examples/test_all_db_features.fmf --limit 30
python tools/fm27_rules.py inspect examples/csl_cross_year.fmf --depth 3
```

### 4. 使用生成的 `.fmf`

将生成的 `.fmf` 文件放入：

```text
Documents/Sports Interactive/Football Manager 27/editor data/
```

启动 **Football Manager 27** 新建存档时勾选对应编辑器数据，或在 **Editor 27** 中加载查看 / 执行 `测试规则`。

## 免责声明

本仓库仅包含开源工具代码与自建 JSON/FMF 示例，不包含任何 Football Manager 27 游戏本体、官方数据库二进制文件或官方编辑器受版权保护的资源文件。
