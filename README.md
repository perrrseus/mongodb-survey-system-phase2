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

## 运行与测试

```powershell
python app.py
pytest -q
```

访问 `http://127.0.0.1:5000`。自动化测试使用 mongomock，不改写本地 MongoDB。

## Collections

- `users`：Session 登录用户。
- `questions`：逻辑题目、所有权、共享名单、状态、当前版本指针和派生来源。
- `question_versions`：不可原地修改的题干、题型、选项和校验配置；同一题目内版本号唯一递增。
- `surveys`：问卷元数据，以及仅含 `question_id`、`question_version_id`、`required`、`jump_rules` 的题目引用。
- `responses`：每个答案保存逻辑题目和确切版本 ID；匿名问卷不写 `respondent_id`。
- `question_banks`：个人题库，仅保存逻辑题目 ID。

统计按需从 `responses` 聚合，不创建统计结果 collection。共享题目不共享回答；跨问卷统计只纳入当前用户拥有、因而有权查看结果的问卷，并严格按具体版本分开。

## 页面入口

- `/surveys`：我的问卷。
- `/surveys/{id}/edit`：表单式创建新题、从我的/共享题目选择版本、调整顺序及跳转规则。
- `/questions`：题目、版本历史/恢复、新版本、共享、派生、归档、使用情况和跨问卷统计入口。
- `/question-banks`：个人题库创建、加入/移出题目；失效共享条目保留并标为不可用。
- `/survey/{public_id}` 与 `/surveys/{id}/statistics`：填写和单问卷统计。

详细接口见 [docs/api.md](docs/api.md)，实现边界见 [docs/design_decisions.md](docs/design_decisions.md)。
