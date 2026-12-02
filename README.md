# 蒲环纺机·环形绕线架落纱相位复验

将台架编码器角度拟合为完整的周期密度，生成旋转一圈内的复验相位窗。

蒲环纺机售后试验室 · 7 人，负责检修后的环形绕线架空载复验。检修员在围护内完成空载测试，用编码器记录落纱触发相位。复验班按照参考组的典型触发角度复测和查找偏移批。

- 接近 359° 和 1° 的同一位置容易被表格分成两段。
- 只有圆均值时会掩盖同架的第二个常见触发位置。
- 一批偏离可能被另一批正常测次抵消，需要按复验批逐批检查。

**上游** 读取按绕线架与参考或复验批标识的编码器角度 CSV。

**下游** 将已签发的复验窗口和值班员要复测的异常批号交给台架班。

## 业务接口

| 模块 | 接口 |
|---|---|
| 落纱相位记录 | `GET /api/datasets` 查询，`POST /api/datasets` 按内容哈希登记 CSV（可带 `source_key` / `replaces_dataset_id` 谱系字段） |
| 来源更正 | `POST /api/datasets/{dataset_id}/correct`（别名 `/corrections`、`/revise`）以旧版本为谱系登记更正 CSV |
| 相位窗验算 | `POST /api/runs` 提交异步计算，`GET /api/runs/{id}` 读取状态、结果和指标（含 `evidence_current`） |
| 绕线架复验检查 | `GET /api/domain/spool-recheck/{run_id}` 提供下游结构化数据，`GET /api/runs/{id}/csv` 导出明细 |
| 相位复验单 | `POST /api/runs/{id}/review` 复核签发，`GET /api/runs/{id}/handoff.csv` 导出已签发且仍有效的项目 |
| 审计 | `GET /api/audit` 读取导入、计算、签发、退回、来源更正与签发失效记录 |

## 试车来源治理规则

同一次试车只能为拟合（参考）或验收（复验）一边提供证据。系统在每次计算前对全部记录做完整性筛查（`src/business/integrity.py`），筛查结果写入运行结果 `cards[].integrity`：

1. **换号复制照样识别**：试车同一性按「绕线架 + 归一化相位内容」判定，不依赖可改写的 `sample_id` / 批号；若 CSV 自带 `trial_id`、`trial_no`、`run_no`、`试车号` 等试车号列（五个标准字段齐全时额外列自动识别），则以试车号为权威同一性。同一试车记录跨参考、复验两边出现即判为争用。
2. **缺号整批搁置**：批号内测次编号末尾序号断号（如 `…-01、…-02、…-04` 缺 03）或批内序号重复，该批整体标记搁置，不参与拟合与命中率评估；诊断列出缺失序号。
3. **争用只做整批取舍**：卷入跨边争用或缺号的批号整批搁置，取舍只依据来源同一性，不看相位数值、窗口位置或命中率。搁置后某绕线架剩余独立批不足（参考至少 2 批 48 条、复验至少 2 批 24 条）时，该架结果决策为 `待补测`，其余绕线架照常计算与签发；无完整性问题但原始数据本身不足时，任务仍按原口径 `failed` 并给出诊断。
4. **来源更新立即失效**：同一逻辑来源（同名 `source_key`，或显式谱系/更正接口）登记新版本后，系统逐架比对新旧版本记录指纹，把受影响绕线架已签发的样本从复核单中撤销（`Review.invalidated_samples`，状态 `partially_invalidated` / `invalidated`），并写审计；同单未受影响的绕线架保持 `released`，交接 CSV 只导出仍有效项目，全部失效时交接接口返回 409。
5. **并发旧证据签不了**：每个来源有 `source_heads` 指针行；签发事务对该行 `SELECT … FOR UPDATE`，与来源更正事务串行。若签发时指针已指向更新版本，返回 409「旧证据算出的相位窗不能签发」，须用最新数据重新提交计算。级联失效的复核查询使用锁定读，避免并发提交的复核单被旧快照漏掉。

复核签发还要求被勾选绕线架当前决策为 `待签复验窗口`；`待补测`、`复验故障组` 等结果不能签发。`GET /api/runs/{id}` 与 `GET /api/domain/spool-recheck/{run_id}` 返回 `review.status`（`active` / `partially_invalidated` / `invalidated`）、`invalidated_samples` 与每卡 `issue_state`（`released` / `revoked` / `pending`）、`evidence_current`。

## 模型与输入

**环形 von Mises 核密度与弧段概率质量**

每个参考相位贡献等权 von Mises 核，密度与 exp(64·cos(θ−θᵢ)) 成正比，使用 2πI₀(64) 归一化。以 1° 为间距枚举与输入宽度相同的弧段，借助周期 CDF 差计算概率质量。按局部极大的概率质量选至多 3 段，单段至少 12%，各段互不重叠，起止可跨 0°。用独立复验批的实际弧段命中率评估，总体至少 65%、每批至少 50%，与模型概率之差不超过 25 个百分点。窗口是台架复测位置建议。

| CSV 字段 | 含义 | 格式 |
|---|---|---|
| `sample_id` | 测次编号 | text |
| `frame` | 绕线架编号 | text |
| `batch` | 台架试验批号 | text |
| `split` | 样本用途 | 参考 / 复验 |
| `phase_deg` | 落纱编码器相位（°） | 0–360 |

运行参数 `window_width` 默认 42，范围 18–90。每个复验窗按固定弧长搜索，360° 与零位连续。

计算前先做试车来源完整性筛查：跨参考/复验的同次试车（即使换了编号）、批号缺号与争用都会使相关批号整批搁置；剔除后独立批不足的绕线架给出 `待补测` 决策。筛查细节随运行结果 `cards[].integrity` 返回。

数据不足或输入口径不成立时，任务返回 `failed` 及诊断信息（完整性筛查导致的独立批不足除外，该情形按架返回 `待补测`）。演示使用固定种子；可用数据版本 SHA-256、运行参数与依赖版本复现。

## 启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:19531/healthz
```

API `http://127.0.0.1:19531`，OpenAPI 入口 `/docs`，数据库端口 `18031`（loopback）。
网关、FastAPI、计算 worker、MySQL 8、Redis 均由 Compose 管理。SQLAlchemy 负责持久化，scikit-learn/NumPy 与 SciPy 用于计算。

默认演示账号的邮箱为 `analyst@demo.local`、`reviewer@demo.local` 和 `viewer@demo.local`，统一密码 `Yangfan-demo-2026`。

| 角色 | 权限 |
|---|---|
| 分析员 `analyst` | 导入 CSV、提交计算、读取结果与导出 |
| 复核员 `reviewer` | 检查业务结果、签发或退回复核 |
| 观察员 `viewer` | 读取数据、计算、交接与审计 |

```bash
curl -fsS http://127.0.0.1:19531/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"analyst@demo.local","password":"Yangfan-demo-2026"}'
```

携带返回的 `token`，以 `Authorization: Bearer <token>` 访问业务接口。

## 演示班次

种子数据 `蒲环_落纱触发相位复验_2026-11-29.csv` 的文件可从数据版本接口导出。

1. 08:15 检修员导出蒲环_落纱触发相位复验_2026-11-29.csv。
2. 08:30 核查 3 台绕线架，每台两参考批 80 次和两复验批 50 次。
3. 08:45 输入 42° 的固定复验窗宽。
4. 08:50 核对 PH-R03 首选窗从 336° 至 18°，同时覆盖零位两侧。
5. 09:05 将 PH-R07-V1 零命中偏移批交故障组复验。
6. 09:20 复核员签发 PH-R03 和 PH-R11 复验窗。

## 维护

- 在容器内重播 seed，执行 `docker compose exec -T backend python -m scripts.seed_demo`。同内容只登记一次。
- 本地开发可安装 `backend/requirements.txt`，进入 `backend/` 后为 API 与 worker 设置相同的数据库和 Redis 连接，再分别运行 `uvicorn src.main:app` 和 `python -m src.worker`。
- `backend/src/business` 存放数据生成、核心算法和业务交接，`models/routes/services` 管理存储、认证、任务和复核，`scripts/seed_demo.py` 与 `migrations` 负责初始化。
- `BACKEND_PORT`、`DB_PORT` 控制本机端口，`SEED_DEMO` 控制启动演示数据，`DB_PASSWORD` 和 `JWT_SECRET` 配置连接与签名。部署时使用独立签名密钥及数据库密码，并关闭演示数据。
- `Role`、`Stage`、`Decision` 位于 `src/constants/workflow.py`，用于 JWT、运行响应和复核接口。
- 停止本项目用 `docker compose down`，保留数据库与计算产物命名卷。

本项目采用 MIT 许可，详见 LICENSE。
