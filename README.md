# 路面检测协作台

检测员协同记录路面裂缝、坑槽和车辙检测数据，分段评定路况等级并核对养护建议。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 路段划分 | `segment` | 路段 | 路段编号、起点桩号、终点桩号 |
| 裂缝记录 | `crack` | 裂缝 | 裂缝编号、裂缝类型、裂缝长度 |
| 坑槽标记 | `pothole` | 坑槽 | 坑槽编号、坑槽面积、坑槽深度 |
| 车辙测量 | `rut` | 车辙 | 车辙编号、车辙深度、车辙宽度 |
| 路况评级 | `grade` | 路况评级 | 评级编号、路段编号、评定等级 |
| 养护方案 | `repair` | 养护方案 | 方案编号、病害类型、处置措施 |
| 纹理检测 | `texture` | 纹理 | 纹理编号、构造深度、摩擦系数 |
| 弯沉检测 | `deflection` | 弯沉 | 弯沉编号、弯沉数值、加载轴重 |
| 芯样采集 | `core` | 芯样 | 芯样编号、采集位置、芯样直径 |
| 标线评估 | `marking` | 标线 | 标线编号、标线类型、逆反射值 |
| 排水设施 | `drainage` | 排水设施 | 设施编号、设施类型、堵塞程度 |
| 材料取样 | `material` | 材料取样 | 取样编号、材料类型、取样日期 |
| 接缝检查 | `joint` | 接缝 | 接缝编号、接缝类型、嵌缝料状态 |
| 日常巡查 | `patrol` | 巡查 | 巡查编号、巡查路线、巡查日期 |
| 抗滑检测 | `skid` | 抗滑检测 | 检测编号、摆式摩擦值、检测速度 |
| 平整度测量 | `roughness` | 平整度 | 测量编号、IRI值、测量长度 |
| 桥面检测 | `bridge` | 桥面 | 桥面编号、桥面铺装、伸缩缝状态 |
| 气候记录 | `climate` | 气候 | 记录日期、气温读数、降水量值 |
| 完工验收 | `accept` | 完工验收 | 验收编号、养护方案、验收日期 |
| 费用台账 | `budget` | 费用台账 | 台账编号、费用类别、发生金额 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 桩号格式迁移（v1 自由文本 → v2 按米位置）

`路段划分`的存量自由文本桩号迁移到可按米计算的第 2 版格式，领域代码见
`backend/app/stake.py`（解析判定）与 `backend/app/migration.py`（迁移编排），
前端控制台为「桩号迁移」页面（`/migration`）。

### 判定规则

- 正式桩号 `K09+025` 与省略 K 前缀的 `9+025` 归并为同一米值 `9025`（千米×1000+偏移），
  规范文本统一为 `K9+025`，两条原始输入分别保留在 `stake_mapping` 对照记录中。
- 北段临牌等无法确定距离的自由文本判定为「待核」，米值恒为 `NULL`，
  **绝不写成 0 米**；真实的 `K0+000` 仍合法核定为 0，与待核严格区分。
- 待核临牌须人工核查补录后重跑迁移方可核定；首次原文在`原始起点桩号/原始终点桩号`
  中冻结，重迁移不会冲掉。

### 分批上线、切换与回滚

阶段机：`idle → in_progress → cut_over → rolled_back → remigrated`，
重迁移后可再次 `cut_over`，支持多轮上线/退回。

| 接口 | 作用 |
| --- | --- |
| `POST /api/migration/batches` | 执行下一批（按 `batch_size`），阶段停留 `in_progress`，旧部署全程可用 |
| `POST /api/migration/cutover` | 切换前对路段/评级整模块留存快照后切到第 2 版 |
| `POST /api/migration/rollback` | 按快照原样恢复旧部署；回执、日志、映射不清理 |
| `POST /api/migration/remigrate` | 回滚后整表幂等重算，不产生重复评级 |
| `GET /api/migration/verify` | 同米值归并、待核清单、伪装 0 米、唯一有效评级等核对报告 |
| `GET /api/migration/receipts` | 桩号/评级确认回执，回滚后仍可查证 |
| `GET /api/migration/grade-range` | 按已核定米值范围筛选评级；临牌与撤回件显式排除并留回查线索 |

### 引用与评级纪律

- 路段业务编号不改写；路段保留`原始起点桩号/原始终点桩号`，
  评级保留`原始路段编号/原始起点标签/原始终点标签`，存量评级可继续按原桩号回查。
- 同一业务编号只允许一份**已确认**有效评级（草稿/待确认为在途、已撤回为失效，均不占名额）；
  第二份评级确认会被服务层拦截。
- 评级确认与路段确认成功即写 `confirmation_receipt`，与业务状态同事务提交，回滚不删除。
- 自动化校验：`backend/tests/test_stake_migration.py`（31 个用例，含 FastAPI 端到端）。
