# CLAUDE.md — FM27EDITOR AI 开发者协作指南

本文件面向接手、使用或二次开发本仓库的任意 AI Agent（Claude Code / Cursor / Codex / Antigravity / OpenCode 等），提供纯净的模块架构、核心不变量与改后必跑的自检命令。

## 1. 仓库定位与架构地图

FM27EDITOR 是面向 **Football Manager 27 (FM27)** 的纯 Python 离线 `.fmf` 数据库补丁与高级联赛规则工具链（Headless，无 GUI，支持 CLI、Skill 与 MCP Server 三种调用方式）：

| 路径 | 职责 |
| --- | --- |
| `fm27.py` | 统一 CLI 入口（`doctor` / `init` / `find` / `squad` / `info` / `schema` / `validate` / `build` / `merge` / `diff` / `test` / `official` / `preset` / `inspect` / `export-json` / `import-json`） |
| `mcp_server.py` | 极薄 MCP Server（16 个 MCP 工具，供无终端纯聊天客户端直接调用；核心逻辑为纯 Python 函数，未装 `mcp` 包也可导入单测） |
| `skills/fm27-editor/SKILL.md` | 标准 Agent Skill，指导 AI 按 SOP 将自然语言需求编成经过验证的 `.fmf` |
| `schemas/*.schema.json` | 数据库补丁与联赛/杯赛/洲际/国际规则的机器可读 JSON Schema |
| `tools/fmf_decrypt.py` | `.fmf` 容器解析与解密（`afe.` 加密 `0x00`/`0x03` 与明文 `fmf.`，保留递归目录树）；兼容 FM20 `legacy-zlib` 与 FM21/FM22/FM23 `legacy-sized-zstd`（u32 帧长前缀多帧），按帧魔数而非不可靠的 `header[6]` 检测；741 个真实旧世代背录文件全解析、全无损（离线验证） |
| `tools/fmf_pack.py` | `.fmf` 打包（每条目随机 16B AES-128-CTR key/IV，支持 `afe0`/`afe3`/`fmf0`/`fmf3`）与可选 `FM27Simulator.exe` 校验；支持旧世代布局，无修改重打包复用原 AES chunk 与压缩流以逐字节还原 |
| `tools/fmf_shortlist.py` | `PLAYER_SHORTLIST_TYPE_HANDLER` 候选名单 `.slf` 无损编解码（9B 头 `03 01 "fls."` + 全局 `db_id` + 名称 + 计数 + 每人 4B `unique_id` + 1B 尾标志）；`fm27.py inspect/export-json/import-json` 与 MCP `tool_inspect_fmf` 自动路由 |
| `tools/dbc_codec.py` | `.dbc` TLV 与 `_data/details.aom` 100% 无损编解码器 + `PatchBuilder` 数据库全功能高层 API；支持 FM20 schema-5 TLV 前导 `00` 与 FM21–FM23 多帧压缩；社区/FM26 方言 `0x13=i8`、`0x14=i16`（`TYPE_I8_ALT`/`TYPE_I16_ALT`，旧名保留兼容别名），显式 `i16`/`i64` 路由 `0x12`/`0x18`，`dchc` 按标签宽度（I32/U64）无损；1,528 个真实 FM27 社区补丁全量解析且解压流逐字节无损往返（约 2,090 万 changes，离线验证） |
| `tools/fm27_rules.py` | `LeagueRuleBuilder`（国家联赛/分组/升级附加赛/德甲式跨级升降级附加赛 `rele`/子分区/分轮次加入杯赛/三四名决赛/自定义积分与扣分/14+ 阵容与工资帽规则）、`TournamentRuleBuilder`（洲际 `ftye=5` / 国际 `ftye=6` / 36 队瑞士轮 `cftp` 联赛阶段）、`advanced_overrides`（按路径注入任意官方 4 字符 DBC 规则字段）与综合规则测试器 `test_rules()`；内置静态类型表覆盖 409 个标签（含补齐的 82 个官方字段），新增 `attendance_prize_money`/`extra_tv_money`/`continental_money`/`mls_rules` 财务规格，`rules_coverage()` 区分 `supported` 与 `emitted` |
| `tools/fm27_editor_verify.py` | 官方 Editor 27 `sicomps/comps.dbc` 1,347/1,347 全成员解析（`competition_tlv` 1,276 + `fixtures_fixed25` 68 + `nation_start_dates_tlv` 3），`audit_official_comps()` 审计与单成员失败隔离；`basic_comps` 国家基线查询、6 套即用高级规则预设生成器，以及防打扰 FM27 进程的 Editor 27 暂存/拉起验证桥 |
| `tools/fm27_editor_re_verify.py` | 官方 Editor 27 纯逆向真机验证：Frida 进程内挂载 `.fmf`、触发 `Rules -> Test Rules`，零 GUI 自动化，输入始终用临时副本；识别 `.slf` 候选名单并以 `db_only` 加载（已真机验证）；`--verify-values` 通过官方 `Save Editor Data` 回写并按 `<fmf>.values.json` 逐字段比对意图值（标量/引用/日期/颜色/float `0x0d`/null/列表项/`ADDR`/`REMR` 元操作多重集/AOM/规则值）；`--baseline-fmf` 基线差分：先用 `activation_baseline_spec` 生成仅激活国家联赛的最小基线补丁采集原库 comp errors 噪声，再只对**新增**错误行判失败（`verify_with_baseline_diff`） |
| `tools/fm27_rule_field_map.json` | 从 editor.exe 属性注册表提取的 137 个官方长 UI 规则字段名 → 4 字符 DBC 标签映射（如 `end_date`→`endt`、`priority`→`prio`）；divisions/cups/tournaments/fixture_rules 支持实体级 `extra_fields`，根级支持 `overridden_start_year`/`overridden_end_year`，division 支持 `average_points`/`promotion_playoffs`/`opening_closing`/`fixture_schedule_across_groups`（AFav/AFpp/AFoc/AFgf） |
| `tools/fm27_schema.py` | 从本机官方 Editor 27 提取并索引 22 张表、33 组枚举、2,199 个数据库 FourCC（内置核心表 ID 回退，无 Editor 27 也可正常构建） |
| `tools/fm27_db_catalog.py` | 内置覆盖官方全部 22 张表、`2,035+` 条 `(dtty, code)` 可编辑字段与 20 个 `editor.exe` 实证引用子标签的离线数据库 FourCC 目录（含 `tools/fm27_db_catalog_data.py` 与多表 FourCC 消歧），驱动离线 `schema` 检索与 `PatchBuilder` 编译期防错守卫 |
| `tools/fm27_db_verify.py` | 11 项数据库补丁语义、跨字段一致性与实库 UID 校验器（接入 `fm27.py build/test/merge` 与 `mcp_server.py`） |
| `tools/fm27_validate.py` | 零依赖构建前 JSON 规格校验器（检查 Schema 键名、FourCC、表类型、日期/颜色/范围、实库 UID/同名歧义、冬歇期拆分与升降级守恒） |
| `tools/fm27_ucl_template.py` | 基于 `rlgr + fles` 模板生成欧冠（UCL）规则包并支持 `--host-package` 宿主国家切换 |
| `tools/fm27_db_index.py` | Steam 多库自动探测 + 解析本机 `2700_fm` 数据库为离线 SQLite 实体名 → UID 索引 |
| `examples/` | 已验证的 JSON 规格与成品 `.fmf` 示例 |
| `tests/` | 全量自动化单元测试套件共 100 项（含 shortlist/sicomps/legacy/全 22 表 DB 目录/规则字段覆盖测试；含或不含 `work/` 提取物均全量通过，环境依赖项优雅 skip） |

## 1.1 已知限制与已验证边界

- `fles.hstn`（`host_nations` / `host_stadiums`）：已通过在前置位置输出官方依赖字段 `strl`（`stadium_rules`，默认 `9=pick_from_major_nations`）解决官方保存丢弃问题，官方 Editor 27 真机验证 100% 保留。
- 跨级降级附加赛 `rele` + `vsdp`：已补齐官方 `btpr.id`/`nmsn.id`、`leag.ftac(type=17)`、`rele` (`strq`/`advs`/`srnd`/`rnds`/`ftac` `TYPE_I32 stag`) 与下级 `vsdp`，已通过官方 Editor 27 `Test Rules` 与回写验证；`relegation_playoff` 预设保留中国 `nation=110`（14th vs 3rd）。FM27 原库 `2700_fm` 在激活欧洲国家时会由原库欧战资格赛 `1301394/1301396/31051584` 向 `comp errors.txt` 输出第三国球队 `on holiday` 噪声；该噪声随每次官方测试的随机 seed 改变，同一基线两次运行分别为 985/988 行，`(comp, team, date)` 三元组仅约 52% 重叠，`--random_seed=N` 与 `--random_seed N` 实验均未固定 seed。因此单次 `--baseline-fmf` 精确多重集差分不能可靠用于欧洲国家（会把随机噪声误判为新增错误），只适用于噪声可复现的场景；strict 模式仍为默认且要求 `comp errors.txt` 严格为空。
- `AFav/AFpp/AFoc/AFgf`：对照组实验已证实它们在官方 Editor 27 中仅作为向导属性被通用 `Record` 序列化透传保留，未在规则引擎运行时直接激活（需要实际生效的附加赛/分组请使用 `promotion_playoff_teams` / `relegation_playoff_places` / `split_groups`）。
- Shortlist `.slf` 的官方 Editor 27 `db_only` 加载已真机验证，不涉及 `Test Rules` 或 DBC changes 回写；新增结构化财务规格的官方回写比对为 967/967（真机验证）。旧世代容器与社区/FM26 方言兼容性均为真实语料离线验证，不代表旧版游戏或编辑器真机兼容承诺。

## 2. 二进制协议核心不变量（严禁破坏）

1. **`.fmf` 容器加密无隐藏 MAC**：`afe.` 条目布局严格为 `u32 key_len(16) + u32 iv_len(16) + 16B key + 16B IV + AES-128-CTR(ct)`，`span = 40 + len(ct)`。
2. **`.dbc` 有符号整数编码红线（实机验证）**：
   - `TYPE_U8 (0x11)` 在官方 Editor 27 中按 **有符号 `int8`（`-128..127`）** 解析！
   - 凡 `128..32767` 的正整数（例如 `PCAB=195`、`PPAB=199`、`Phes=186`）**必须**使用 `TYPE_U16 (0x12)`（有符号 `int16`），否则会被 Editor 27 读成负数并截断为 `0`。始终使用 `dbc_codec.compact_int_typed()`。
3. **100% 无损 round-trip**：修改 `dbc_codec.py` 后，必须保证 `examples/*.fmf` 的 `encode_dbc_raw(parse_dbc_raw(raw)) == raw` 逐字节一致。
4. **规则测试器 0 误报**：修改 `fm27_rules.py` 时，必须保证 `examples/ai_league_rules.fmf`、`examples/csl_cross_year.fmf` 以及附加赛/子分区/洲际/国际测试全部 `ok=True, errors=0`，且能稳定拦截故意破坏的负向用例。
5. **仓库纯净原则**：严禁把本机绝对路径、用户名、游戏本体文件、SQLite 索引或提取的版权 XML 提交到 Git（均由 `.gitignore` 排除）。

## 3. 修改代码后的必跑自检

每次改动后，运行以下命令并确保 **0 失败、0 ResourceWarning**：

```bash
python -W error::ResourceWarning -m unittest discover -s tests -v
```

新增功能建议同步补充：
- 若新增 JSON 规格字段 → 同步更新 `schemas/db_patch.schema.json` 或 `schemas/league_rules.schema.json`；
- 若新增高层 API 或规则模板 → 在 `tests/test_all.py` 中补充无外部依赖的单元测试；
- 保持所有文件读写使用 `with open(...)` 以避免句柄泄漏。
