# MongoDB Survey System（第二阶段）

Flask + PyMongo 问卷系统。第二阶段在保留问卷生命周期、四种题型、跳转、发布冻结、填写与单问卷统计的基础上，引入独立逻辑题目、不可变版本、题目复用与共享、派生题、个人题库、使用关系查询和同版本跨问卷统计。

## 环境与安装

- Python 3.11+（当前开发环境为 3.13）
- MongoDB 7/8
- 可选 `mongosh`（安装 collection validator）

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

环境变量：`MONGO_URI`（默认 `mongodb://localhost:27017`）、`MONGO_DB_NAME`（默认 `mongodb_survey_system`）、`SECRET_KEY`。默认 Session 密钥只适合本地开发。

## 从第一阶段迁移

不要先安装第二阶段 validator，否则旧的嵌入式问卷可能无法通过新结构校验。推荐顺序：

```powershell
# 1. 必须先备份；请按实际连接参数调整
mongodump --uri="mongodb://localhost:27017" --db=mongodb_survey_system --out=backup_phase1

# 2. 只读演练，打印预计迁移数量
python -m app.migrations.phase2

# 3. 确认备份后实际迁移；缺少 --backup-confirmed 会拒绝写入
python -m app.migrations.phase2 --apply --backup-confirmed

# 4. 迁移成功并完成引用校验后再更新 validators/indexes
mongosh mongodb_survey_system schemas/mongo_validators.js
```

迁移以“问卷 ID + 旧题目 ID”生成确定性映射，不按题干合并；重复执行会跳过已迁移问卷，并清理匿名问卷历史回答中第一阶段遗留的 `respondent_id`。原始嵌入题目和答案分别保留在 `phase1_questions_backup` 与 `phase1_answers_backup`，并在写入后检查题目/版本引用、回答引用、匿名身份字段和跳转目标。生产回滚首选停止应用后用迁移前的 `mongodump` 恢复；不要把文档内备份字段当成完整数据库备份。

全新开发库无需执行迁移，直接运行 validator 脚本即可。

## 启动

```powershell
python app.py
```

访问 `http://127.0.0.1:5000`。

## 数据设计：6 个核心 Collections

系统设计了以下 6 个核心 MongoDB collections：

| Collection | 作用 | 主要字段 |
|---|---|---|
| `users` | 保存 Session 登录用户 | `_id`、`username`、`password_hash`、`created_at` |
| `questions` | 表示可复用的逻辑题目，记录所有权、共享、归档和当前版本 | `_id`、`owner_id`、`current_version_id`、`shared_with`、`status`、`derived_from_*` |
| `question_versions` | 保存不可原地修改的题目版本及父子关系 | `_id`、`question_id`、`version_no`、`parent_version_id`、`text`、`type`、`options`、`validation` |
| `surveys` | 保存问卷生命周期和对具体题目版本的有序引用 | `_id`、`creator_id`、`title`、`status`、`allow_anonymous`、`public_id`、`questions` |
| `responses` | 保存一次问卷提交及其实际回答的题目版本 | `_id`、`survey_id`、可选 `respondent_id`、`answers`、`submitted_at` |
| `question_banks` | 保存用户的个人题库和逻辑题目 ID 列表 | `_id`、`owner_id`、`name`、`description`、`question_ids` |

### 核心数据关系

- 一个 `questions` 逻辑题目对应多个 `question_versions`；`questions.current_version_id` 指向默认当前版本，各版本通过 `parent_version_id` 形成可追踪的版本父子关系。
- `surveys.questions` 不复制题目内容，而是按顺序保存 `question_id` 与确切的 `question_version_id`，并附带该问卷专属的 `required` 和 `jump_rules`。因此问卷发布后不会随逻辑题目的当前版本变化。
- `responses.survey_id` 关联被填写的问卷；每个 `answers` 元素同时保存 `question_id`、`question_version_id` 和 `value`，使历史回答能按当时使用的具体版本统计。匿名问卷不保存 `respondent_id`。
- `question_banks.question_ids` 引用逻辑题目；共享题目只授予题目使用权，不共享问卷回答。

统计按需从 `responses` 聚合，不创建统计结果 collection。共享题目不共享回答；跨问卷统计只纳入当前用户拥有、因而有权查看结果的问卷，并严格按具体版本分开。

### Schema 与索引

MongoDB 的字段类型、必填字段、枚举约束以及唯一/查询索引集中定义在 [schemas/mongo_validators.js](schemas/mongo_validators.js)。跨 collection 引用、权限、跳转方向和按题型的业务校验由 Python 应用层处理，README 不重复完整 Schema 代码。

## 功能与 API 概览

| 模块 | 主要功能与代表接口 |
|---|---|
| 认证 | 注册、登录、退出：`/api/auth/register`、`/api/auth/login`、`/api/auth/logout` |
| 问卷 | 创建/列表、修改草稿、发布/关闭、题目加入/移出/排序：`/api/surveys`、`/api/surveys/{id}` 及其子路径 |
| 题目与版本 | 创建逻辑题目、查看历史、创建不可变版本、恢复版本、归档和使用关系查询：`/api/questions`、`/api/questions/{qid}/versions`、`/api/questions/{qid}/restore`、`/api/questions/{qid}/archive`、`/api/questions/{qid}/usages` |
| 共享与派生 | 所有者维护共享名单；接收者可读取或创建自己的派生题：`/api/questions/{qid}/sharing`、`/api/questions/{qid}/derive` |
| 个人题库 | 创建/维护题库，将逻辑题目加入或移出：`/api/question-banks` 及其子路径 |
| 填写 | 获取已发布问卷、服务端校验路径并提交回答：`/api/public/surveys/{public_id}`、`/api/public/surveys/{public_id}/responses` |
| 统计 | 单问卷、单题以及同一版本跨问卷统计：`/api/surveys/{id}/statistics`、题目统计子路径、`/api/questions/{qid}/versions/{vid}/statistics` |

接口统一使用 JSON 和 Session 认证。完整方法、路径、请求示例和行为说明见 [docs/api.md](docs/api.md)，设计边界见 [docs/design_decisions.md](docs/design_decisions.md)。

主要页面入口：

- `/surveys`：我的问卷。
- `/surveys/{id}/edit`：表单式创建新题、从我的/共享题目选择版本、调整顺序及跳转规则。
- `/questions`：题目、版本历史/恢复、新版本、共享、派生、归档、使用情况和跨问卷统计入口。
- `/question-banks`：个人题库创建、加入/移出题目；失效共享条目保留并标为不可用。
- `/survey/{public_id}` 与 `/surveys/{id}/statistics`：填写和单问卷统计。

## 自动化测试

测试覆盖认证、问卷生命周期、四类题目及校验、跳转路径、回答提交、匿名隐私、统计聚合、不可变版本与父子关系、选项 ID 稳定性、共享权限、个人题库、第一阶段迁移、失败请求副作用、XSS 防护以及 `integer_only` 回归场景。

```powershell
pytest -q
```

自动化测试使用 `mongomock`，不会读写本地或生产 MongoDB。提交 `a8137f5` 对应的既有测试记录为 **64 passed in 51.25s**；这是该代码提交当时的记录，并非本次 README 修改后的重新执行结果。

目前尚未完成真实 MongoDB 环境中的 collection Validator 和聚合运行时验证；部署或验收前仍需在隔离的真实 MongoDB 测试库中执行 [Schema/索引脚本](schemas/mongo_validators.js) 并验证关键聚合行为。
