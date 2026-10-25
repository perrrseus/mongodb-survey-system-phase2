# 第二阶段 API

所有接口使用 JSON，成功响应为 `{"ok": true, "data": ...}`，业务错误包含 `error`。除注册/登录外，当前接口均沿用 Session 登录。

## 认证与问卷

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/auth/register`、`/api/auth/login`、`/api/auth/logout` | Session 认证 |
| POST/GET | `/api/surveys` | 创建/列出自己的问卷 |
| GET/PUT | `/api/surveys/{id}` | 读取（展开版本内容）/修改 draft 基本信息 |
| POST | `/api/surveys/{id}/publish`、`/close` | 发布/关闭 |
| POST | `/api/surveys/{id}/questions` | 传题目内容以新建并加入，或传 `question_id`/可选 `question_version_id` 复用 |
| PUT | `/api/surveys/{id}/questions/{question_id}` | 修改问卷级配置、切换版本；若含内容字段则创建新版本 |
| DELETE | `/api/surveys/{id}/questions/{question_id}` | 仅移出问卷，不删除逻辑题目 |
| PUT | `/api/surveys/{id}/questions/order` | 按完整、不重复的 `question_ids` 重排 |

问卷引用示例：

```json
{"question_id":"q_xxx","question_version_id":"qv_xxx","required":true,"jump_rules":[]}
```

## 独立题目、共享和版本

| 方法 | 路径 | 说明 |
|---|---|---|
| POST/GET | `/api/questions` | 创建题目及 v1 / 列出我的和共享题目 |
| GET | `/api/questions/{qid}` | 题目和当前版本 |
| GET/POST | `/api/questions/{qid}/versions` | 历史版本 / 所有者创建不可变新版本 |
| POST | `/api/questions/{qid}/restore` | 将 `current_version_id` 指向已有版本 |
| PUT | `/api/questions/{qid}/sharing` | 所有者以 `usernames` 或 `user_ids` 替换共享名单；空数组取消共享 |
| POST | `/api/questions/{qid}/derive` | 从有权使用的版本创建自己拥有的派生题 |
| POST | `/api/questions/{qid}/archive` | 所有者软归档 |
| GET | `/api/questions/{qid}/usages` | 当前用户有权查看的使用关系；可按版本过滤 |
| GET | `/api/questions/{qid}/versions/{vid}/statistics` | 当前用户问卷内同一具体版本的跨问卷统计 |

题目创建示例：

```json
{"type":"single_choice","text":"满意吗？","options":[{"text":"满意"},{"text":"不满意"}]}
```

## 个人题库

| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST | `/api/question-banks` | 列表/创建 |
| GET/PUT/DELETE | `/api/question-banks/{id}` | 查看（含可用状态）/重命名与说明/删除题库 |
| PUT/DELETE | `/api/question-banks/{id}/questions/{qid}` | 加入/移出逻辑题目，加入操作幂等 |

## 填写与统计

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/public/surveys/{public_id}` | 返回填写所需问卷及固定版本内容 |
| POST | `/api/public/surveys/{public_id}/responses` | 后端重算路径并保存答案和版本 ID |
| GET | `/api/surveys/{id}/statistics` | 所有者查看整卷统计 |
| GET | `/api/surveys/{id}/questions/{qid}/statistics` | 所有者查看单题统计 |

提交仍只需发送题目 ID 与值；服务端从问卷固定引用写入正确的 `question_version_id`：

```json
{"answers":[{"question_id":"q_xxx","value":"opt_xxx"}]}
```
