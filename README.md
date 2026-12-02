# 砾色 · 彩色玻璃珠修复补配

南桥馆装饰物修复室的五人小组为馆藏玻璃珠披饰辨认缺位，给产权许可范围内的物件整理备珠匹配和见证档案。上游是馆藏台账、备珠来源和干式模拟色值，下游是修复档案、物件保管人和出库交接员。

原来用尺卡和颜色贴纸人工查找。直径相合的备珠可能厚过孔座，肉眼接近的干珠在透明模拟介质下可能偏色，预约的珠子还会重复出现在两个工位。砾色将物理可嵌性、颜色估计、单件预留和真实见证记录成一个可回溯链条。演示基于历史光学读数与合成模拟观测。

## 一次台面工作

1. 08:40，管理员查阅业主账 `OWNER-431`，确认 `CHAIN-17` 南桥馆玻璃珠披饰记录允许补配。
2. 操作员登记右侧第七孔 `SEAT-P7`，直径 8.00 mm、深度 3.20 mm。用参考色记录目标 sRGB `[40, 128, 142]`。
3. 读取五块 `MOCK-1` 至 `MOCK-5` 的 80 条既有模拟观测，在透明模拟介质下匹配备珠。
4. 匹配显示 `BEAD-WIDE` 色差在门槛内，但直径为 8.65 mm，预留请求被拒。7.81 mm 的 `BEAD-POND` 同时通过尺寸和色差检查。
5. 操作员把 `ARCHIVE-70` 的 `BEAD-POND` 预留给第七孔。撤回预留会解锁备珠，新的预留需再通过所有条件。
6. 另一位人员核实珠号和落座色，验收入档。借展臂环 `CHAIN-18` 只有展陈授权，匹配可供估测，实际预留被拒。

## 启动

```bash
cp .env.example .env
docker compose up --build --wait
docker compose exec -T backend python -m scripts.seed_demo
curl http://localhost:18429/health
docker compose down
```

HTTP 网关端口为 `18429`，直连 API 为 `19429`，PostgreSQL 为 `17929`。`GET /openapi.json` 提供请求结构。五个服务分别为网关、API、计算进程、PostgreSQL 和 Redis。

| 账号 | 演示密码 | 权限 |
|---|---|---|
| `admin` | `admin-wangxu-demo` | 维护物件授权、备珠来源与校准观察；签另一人预留的见证 |
| `operator` | `operator-wangxu-demo` | 登记孔位，比较候选，预留或退回自己的备珠 |
| `viewer` | `viewer-wangxu-demo` | 查看物件、库存、匹配和见证档案 |

`POST /auth/login` 接收 `username`、`password`。后续认证请求携带 `Authorization: Bearer <access_token>`。

| HTTP 请求 | 操作 |
|---|---|
| `GET/POST /artifacts`、`POST /artifacts/{object_code}/sockets`、`GET /sockets/{code}` | 查和填报物件、授权、缺位和修复档 |
| `GET/POST /bead-stock`、`GET /adhesive-coupons/coverage`、`POST /adhesive-coupons` | 查备珠来源或登记既有校准观测 |
| `POST/GET /sockets/{socket}/match`、`GET /jobs/{id}` | 排队并查看分组验算与候选色差 |
| `POST /sockets/{socket}/locks`、`POST /bead-locks/{id}/withdraw` | 预留或退回备珠；预留时快照落座色差上界 |
| `POST /bead-locks/{id}/witness`、`GET /completed-placements` | 上界合格时由不同账号完成独立见证并查交接档案 |
| `POST/GET /bead-locks/{id}/blind-readings`（别名 `/bead-locks/{id}/readings`） | 上界过线或算不出时提交/查询两人盲测读数，交齐前互相密封 |
| `GET /bead-locks/{id}/handover`（别名 `/handoff`）、`GET /blind-reviews` | 查预留单当时的上界与实测判定；查超线留待复核的读数 |

## 落座色差上界与双人盲测

有些备珠在匹配预估时合格，装座后实测色差才越过 `7.0` 门槛。预留时系统用该匹配运行冻结的整板按组留验误差估算落座色差上界：

- 每个介质的三折按板留组记录各 held-out 整板折的平均 ΔE₇₆（并在证据 `reference.board_holdout` 中保留折最大均值、单板最大均值和逐样本最大残差）；
- 上界 `color_upper_bound = 候选预测 ΔE₇₆ + 最大折平均整板误差`，连同口径写入 `bead_locks` 的 `color_upper_bound / upper_bound_line / upper_bound_basis / upper_bound_at`，此后校准样本增减都不改变这份“预留单当时的上界”；
- 见证仍由 `admin` 账号、且必须与预留人不同（原权限与隔离照旧，预留人不能签）。`POST /bead-locks/{id}/witness` 只在快照上界可算且 `≤ 7.0` 时走原单人见证；上界 `> 7.0` 或为空（算不出）时返回 409，要求改走双人盲测。

盲测规则由 `domain/blind.py` 与迁移 `040_blind_handoff.sql` 强制：

1. 两位不同账号各提交一份实测色（`observed_rgb`，服务端按同一 sRGB→Lab/ΔE₇₆ 口径计算），每个预留单每账号至多一条读数（`UNIQUE(lock_id,reader_id)`），提交在 `SELECT ... FOR UPDATE` 锁预留单后串行化，两人同时提交也各落一条、不重不漏。
2. 两份读数交齐前，查询接口对每位读者只返回其本人读数，另一人内容密封；交齐后两份同时可见。
3. 两份实测 ΔE₇₆ 都 `≤ 7.0` 时，第二份读数所在事务内创建唯一交接档（`placement_witnesses` 中 `handoff_kind='blind_pair'`、`verdict='both_passed'`，记录两份读数 id 与最大实测差），预留单转 `witnessed`，随即出现在 `GET /completed-placements` 与 `GET /bead-locks/{id}/handover`，其中带回当时上界和实测判定。
4. 任一份超线则不出交接档：超线读数原样保留并各开一条 `blind_reading_reviews`（`GET /blind-reviews` 可查），预留单转 `review`，备珠与孔位仍被占用、不能重复预留或撤回，等待复核。
5. 断网重试按同一读者（或请求体 `idempotency_key` / `Idempotency-Key` 头）幂等回放原读数，不新增读数或交接档；交齐后第三人提交返回 409。

`GET /completed-placements` 与 `GET /bead-locks/{id}/handover` 的每条交接记录都带 `color_upper_bound`（同义 `upper_bound_delta_e`）、`upper_bound_basis`、`handoff_kind`、`verdict`（同义 `measurement_verdict`）和盲测读数摘要。

## 计算口径

先线性化 sRGB，再用 D65 参考白将 XYZ 转为 CIELAB。训练输入为干珠的 L*、a*、b* 和反光率，目标为同一模拟条件下的固定位 Lab。按介质分别训练标准化后使用距离倒数加权的五近邻回归。每个介质至少三个包含五条观测的模拟板，采用三折按板留组。记录每折平均 ΔE₇₆、逐样本残差、整板留组误差摘要、总体均值和原始输入摘要。预测 ΔE₇₆ 上限 8.0，平均验证 ΔE₇₆ 上限 6.0。物理侧隙需在 0.05–0.35 mm，深度余量需在 0–0.60 mm。预留时以候选预测 ΔE₇₆ 加最大 held-out 整板折平均误差作为落座色差上界并冻结在预留单上；最后由不同账号见证珠号和实测色，实测色差门槛为 7.0，上界过线或不可算时改由两名账号盲测且两份实测均 ≤ 7.0 才出交接档。上述阈值服务于模拟台账。

## 本地开发和目录

Python 3.11、FastAPI 和 Uvicorn 提供 API，scikit-learn 估计颜色，PostgreSQL 存储样本和任务，Redis 管理心跳，Nginx 转发。领域文件位于 `backend/domain`，数据库表位于 `backend/migrations`（`040_blind_handoff.sql` 增加预留单上界快照、`blind_readings`、`blind_reading_reviews` 与盲测交接档字段），JWT 权限和审计位于 `backend/core`。介质 `clear-film`、`neutral-bed` 和预留状态 `locked`、`withdrawn`、`witnessed`、`review` 同时出现在 `domain/contracts.py`、相关业务路由与 SQL 检查约束中；上界口径在 `domain/color_bound.py`，盲测流程在 `domain/blind.py`。

本地开发可用 Compose 启动 PostgreSQL 和 Redis，在 `backend` 的虚拟环境安装 `requirements.txt`，设置 `DATABASE_URL`、`REDIS_URL`、`PROJECT_ID`、`JWT_SECRET`，分别运行 `uvicorn main:app` 与 `python -m core.queue_worker`。完整环境说明见 `.env.example`。种子按自然键增补，不更新已有记录。

MIT 许可，详见 `LICENSE`。
