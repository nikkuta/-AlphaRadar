# AlphaRadar 项目约定（AI 编码必读）

## 0. 项目定位
- A 股盘后量化复盘系统，V3.10+
- 数据流: Tushare → SQLite → Supabase → 前端

## 1. 不可修改的圣域（SACRED）
### 1.1 通达信 RS 公式
- 文件: src/engine/indicators.py → calculate_original_rs()
- 公式: RS = ((CLOSE/INDEXC) / SMA(RS1,20) - 1) × 10
- 禁止: 添加任何优化逻辑（250日新高、行业比较等）

### 1.2 三维融合权重
- 文件: src/engine/scoring_engine.py L46-48
- W_TECH=0.5, W_MACRO=0.3, W_SENT=0.2
- 验证: 三者之和必须为 1.0

### 1.3 共振乘数
- 强共振: Φ=1.15 (macro≥80 ∧ sent≥80)
- 弱共振: Φ=1.08 (macro≥65 ∧ sent≥65)

### 1.4 数据源
- 唯一数据源: Tushare ts.pro_bar(adj='qfq') 前复权
- 禁止本地二次复权

### 1.5 交易日校验
- 必须使用 Tushare trade_cal API 校验
- OHLC 与前一日全等 → 判定为假数据

## 2. 模块边界（禁止越界）
### 2.1 技术面打分 → 纯确定性，零 LLM
### 2.2 三维诊断 → 纯确定性公式 compute_consistency()
### 2.3 AI 看图 → 仅盲区补漏，不打分
### 2.4 追踪器 → T0 仅入池，不判买点

## 3. 已废弃模块（禁止引用）
- master_agent.py, star_scraper.py, rs_rating, ai_evaluation, trade_plan

## 3-A. 文档真相源（必读）
- **现行规范**以 `docs/FEATURE_REGISTRY.md` 和 `docs/核心金融业务逻辑与量化算子白皮书.md` 为准
- `docs/cross_validation_V*.md`、`docs/scientific_audit_V*.md` 为**历史归档**，仅供追溯，不作为编码依据
- 任何文档中的参数值与代码不一致时，**以代码为准**（代码是唯一的运行时真相）

## 4. 环境约束
- PowerShell: 用 ; 不用 &&
- DeepSeek API: 必须 thinking: disabled
- Supabase URL: 不能带 /rest/v1/ 后缀
- **Windows 终端默认 GBK 编码**：`.py` / `.sh` / `.bat` / `.ps1` 中的输出、注释、提示文案禁止使用 emoji / 彩色图标符号（如 🔴🟢🟡✅❌⚠️★✓✗🎉💬 等），统一使用 ASCII 标记（如 `[OK]` `[WARN]` `[FAIL]` `[RED]` `[GREEN]` `[YELLOW]` `[*]` `[BLOCK]`）。回归测试：`python tests/test_no_emoji.py`。

## 5. Harness 工具链（AI 编码安全网）
项目已构建多层防御机制，确保 AI 编码不越界、文档与代码一致性：

### 5.1 冒烟测试 — `tests/smoke_test.py`
30 秒验证所有 SACRED 不变量，无需 DB、无需网络。

### 5.1-A 编码回归测试 — `tests/test_no_emoji.py`
扫描运行时源码（`.py` / `.sh` / `.bat` / `.ps1`），禁止 emoji / 图标符号，防止 Windows GBK 终端输出乱码或抛 `UnicodeEncodeError`。
```powershell
python tests/smoke_test.py          # 完整模式（9 项测试类）
python tests/smoke_test.py --quick  # 快速模式（5 项核心）
```
**新增 SACRED 断言后，必须同步补充对应的冒烟测试。**

### 5.2 管线前置校验 — `scripts/preflight.py`
pipeline 起飞前 10 秒检查：L0 环境 → L1 交易日 → L2 Schema → L3 Cache → L4 冒烟测试。
```powershell
python scripts/preflight.py 20260624   # 完整检查
python scripts/preflight.py --quick    # 仅环境变量
```
**pipeline.py 已在 Step 1 前自动调用 preflight；`--skip-preflight` 可跳过。**

### 5.3 文档漂移检测 — `scripts/audit_doc_drift.py`
定期检测代码与白皮书/FR 文档的参数一致性（只读、不修改）。
```powershell
python scripts/audit_doc_drift.py
```
**文档白名单**: `docs/FEATURE_REGISTRY.md` + `docs/核心金融业务逻辑与量化算子白皮书.md`

### 5.4 Git Pre-commit Hook（可选）
每次 commit 前自动跑 `--quick` 冒烟测试 + 前置校验。
```powershell
# 已安装到 .git/hooks/pre-commit
# 如需临时跳过: git commit -m "xxx" --no-verify
```

## 6. 修改前检查清单
- [ ] 是否修改了 SACRED 区域？
- [ ] 是否跨模块边界？
- [ ] 是否在 signals 表新增字段？（需同步 SQLite + Supabase + 前端）
- [ ] 是否修改了 scoring_json 结构？（需同步前端解析逻辑）
- [ ] 新增 SACRED 断言后，是否补充了冒烟测试？
