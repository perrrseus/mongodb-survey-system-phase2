import secrets
from datetime import timezone

import bcrypt
from flask import Blueprint, jsonify, redirect, render_template, request, session, url_for
from pymongo.errors import DuplicateKeyError

from .db import create_indexes, get_db
from .errors import BusinessError
from .services.jump_logic import validate_submission_path
from .services.publish_validation import validate_for_publish
from .services.questions import (
    can_use,
    create_question,
    create_version,
    get_version,
    hydrate_references,
    require_question_access,
    version_to_runtime,
)
from .utils import current_user_id, json_result, login_required, parse_datetime, parse_object_id, utcnow


api = Blueprint("api", __name__, url_prefix="/api")
pages = Blueprint("pages", __name__)


@api.app_errorhandler(BusinessError)
def handle_business_error(error):
    return jsonify(ok=False, error=error.message, errors=error.errors), error.status


@api.app_errorhandler(404)
def handle_404(_error):
    return jsonify(ok=False, error="接口不存在"), 404


def body():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise BusinessError("请求体必须是JSON对象")
    return payload


def owned_survey(survey_id):
    survey = get_db().surveys.find_one({"_id": parse_object_id(survey_id, "问卷")})
    if not survey:
        raise BusinessError("问卷不存在", 404)
    if survey["creator_id"] != current_user_id():
        raise BusinessError("无权访问该问卷", 403)
    return survey


def hydrate_survey(survey):
    result = dict(survey)
    result["questions"] = hydrate_references(get_db(), survey.get("questions", []))
    return result


def require_draft(survey):
    if survey["status"] != "draft":
        raise BusinessError("问卷发布后不能修改结构", 409)


def is_expired(survey):
    deadline = survey.get("deadline")
    if deadline is None:
        return False
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    return utcnow() >= deadline


def public_survey_or_error(public_id):
    survey = get_db().surveys.find_one({"public_id": public_id})
    if not survey:
        raise BusinessError("问卷不存在", 404)
    if survey["status"] != "published":
        raise BusinessError("问卷当前不可填写", 409)
    if is_expired(survey):
        raise BusinessError("问卷已超过截止时间", 409)
    return survey


def question_summary(question):
    version = get_version(get_db(), question["_id"], question["current_version_id"])
    owner = question["owner_id"] == current_user_id()
    result = {
        **question,
        "current_version": version,
        "title": version["text"],
        "type": version["type"],
        "access": "owner" if owner else "shared",
    }
    if not owner:
        result.pop("shared_with", None)
    return result


def validate_new_reference(question, user_id):
    if question.get("status") != "active":
        raise BusinessError("归档题目不能新增到问卷", 409)
    if not can_use(question, user_id):
        raise BusinessError("无权使用该题目", 403)


def reference_index(survey, question_id):
    return next((i for i, item in enumerate(survey.get("questions", [])) if item["question_id"] == question_id), None)


def validated_reference_config(payload, existing=None):
    existing = existing or {}
    required = payload.get("required", existing.get("required", False))
    jump_rules = payload.get("jump_rules", existing.get("jump_rules", []))
    if not isinstance(required, bool):
        raise BusinessError("required必须是Boolean")
    if not isinstance(jump_rules, list) or any(not isinstance(rule, dict) for rule in jump_rules):
        raise BusinessError("jump_rules必须是对象数组")
    return required, jump_rules


@api.post("/auth/register")
def register():
    payload = body()
    username, password = payload.get("username"), payload.get("password")
    if not isinstance(username, str) or not username.strip():
        raise BusinessError("username不能为空")
    if not isinstance(password, str) or len(password) < 6:
        raise BusinessError("密码至少6位")
    create_indexes(get_db())
    user = {"username": username, "password_hash": bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode(), "created_at": utcnow()}
    try:
        result = get_db().users.insert_one(user)
    except DuplicateKeyError as exc:
        raise BusinessError("username已存在", 409) from exc
    session.clear()
    session["user_id"] = str(result.inserted_id)
    return json_result({"id": result.inserted_id, "username": username}, 201)


@api.post("/auth/login")
def login():
    payload = body()
    username, password = payload.get("username"), payload.get("password")
    user = get_db().users.find_one({"username": username}) if isinstance(username, str) else None
    if not (user and isinstance(password, str) and bcrypt.checkpw(password.encode(), user["password_hash"].encode())):
        raise BusinessError("用户名或密码错误", 401)
    session.clear()
    session["user_id"] = str(user["_id"])
    return json_result({"id": user["_id"], "username": user["username"]})


@api.post("/auth/logout")
def logout():
    session.clear()
    return json_result(message="已退出登录")


# Independent questions and immutable versions


@api.post("/questions")
@login_required
def create_standalone_question():
    create_indexes(get_db())
    question, version = create_question(get_db(), current_user_id(), body())
    return json_result({**question_summary(question), "version": version}, 201)


@api.get("/questions")
@login_required
def list_questions():
    user_id = current_user_id()
    include_archived = request.args.get("include_archived") == "1"
    query = {"$or": [{"owner_id": user_id}, {"shared_with": user_id}]}
    if not include_archived:
        query["status"] = "active"
    rows = [question_summary(item) for item in get_db().questions.find(query).sort("updated_at", -1)]
    return json_result(rows)


@api.get("/questions/<question_id>")
@login_required
def get_question(question_id):
    return json_result(question_summary(require_question_access(get_db(), question_id, current_user_id())))


@api.get("/questions/<question_id>/versions")
@login_required
def list_question_versions(question_id):
    require_question_access(get_db(), question_id, current_user_id())
    return json_result(list(get_db().question_versions.find({"question_id": question_id}).sort("version_no", -1)))


@api.post("/questions/<question_id>/versions")
@login_required
def add_question_version(question_id):
    question = require_question_access(get_db(), question_id, current_user_id(), owner=True)
    payload = body()
    version = create_version(get_db(), question, current_user_id(), payload, payload.get("parent_version_id"))
    return json_result(version, 201)


@api.post("/questions/<question_id>/restore")
@login_required
def restore_question_version(question_id):
    require_question_access(get_db(), question_id, current_user_id(), owner=True)
    version_id = body().get("question_version_id")
    get_version(get_db(), question_id, version_id)
    get_db().questions.update_one({"_id": question_id}, {"$set": {"current_version_id": version_id, "updated_at": utcnow()}})
    return json_result(get_db().questions.find_one({"_id": question_id}))


@api.put("/questions/<question_id>/sharing")
@login_required
def update_question_sharing(question_id):
    require_question_access(get_db(), question_id, current_user_id(), owner=True)
    payload = body()
    usernames, user_ids = payload.get("usernames"), payload.get("user_ids")
    if usernames is not None:
        if not isinstance(usernames, list) or any(not isinstance(item, str) for item in usernames):
            raise BusinessError("usernames必须是字符串数组")
        users = list(get_db().users.find({"username": {"$in": usernames}}))
        if {item["username"] for item in users} != set(usernames):
            raise BusinessError("共享用户不存在")
        shared_with = [item["_id"] for item in users if item["_id"] != current_user_id()]
    elif isinstance(user_ids, list):
        shared_with = [parse_object_id(item, "用户") for item in user_ids]
        if get_db().users.count_documents({"_id": {"$in": shared_with}}) != len(set(shared_with)):
            raise BusinessError("共享用户不存在")
        shared_with = [item for item in shared_with if item != current_user_id()]
    else:
        raise BusinessError("请提供usernames或user_ids数组")
    get_db().questions.update_one({"_id": question_id}, {"$set": {"shared_with": list(dict.fromkeys(shared_with)), "updated_at": utcnow()}})
    return json_result(get_db().questions.find_one({"_id": question_id}))


@api.post("/questions/<question_id>/derive")
@login_required
def derive_question(question_id):
    source = require_question_access(get_db(), question_id, current_user_id())
    payload = body()
    source_version_id = payload.get("question_version_id") or source["current_version_id"]
    source_version = get_version(get_db(), question_id, source_version_id)
    overrides = payload.get("content", {})
    if not isinstance(overrides, dict):
        raise BusinessError("content必须是对象")
    derived, version = create_question(get_db(), current_user_id(), {**source_version, **overrides}, (question_id, source_version_id))
    return json_result({**question_summary(derived), "version": version}, 201)


@api.post("/questions/<question_id>/archive")
@login_required
def archive_question(question_id):
    require_question_access(get_db(), question_id, current_user_id(), owner=True)
    get_db().questions.update_one({"_id": question_id}, {"$set": {"status": "archived", "updated_at": utcnow()}})
    return json_result(get_db().questions.find_one({"_id": question_id}))


@api.get("/questions/<question_id>/usages")
@login_required
def question_usages(question_id):
    require_question_access(get_db(), question_id, current_user_id())
    query = {"creator_id": current_user_id(), "questions.question_id": question_id}
    version_id = request.args.get("question_version_id")
    if version_id:
        get_version(get_db(), question_id, version_id)
        query["questions.question_version_id"] = version_id
    rows = list(get_db().surveys.find(query, {"title": 1, "status": 1, "questions": 1, "public_id": 1}))
    return json_result(rows)


# Personal question banks


def owned_bank(bank_id):
    bank = get_db().question_banks.find_one({"_id": parse_object_id(bank_id, "题库")})
    if not bank:
        raise BusinessError("题库不存在", 404)
    if bank["owner_id"] != current_user_id():
        raise BusinessError("无权访问该题库", 403)
    return bank


@api.route("/question-banks", methods=["GET", "POST"])
@login_required
def question_banks():
    if request.method == "GET":
        return json_result(list(get_db().question_banks.find({"owner_id": current_user_id()}).sort("updated_at", -1)))
    payload = body()
    if not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise BusinessError("题库名称不能为空")
    now = utcnow()
    bank = {"owner_id": current_user_id(), "name": payload["name"], "description": payload.get("description", ""), "question_ids": [], "created_at": now, "updated_at": now}
    if not isinstance(bank["description"], str):
        raise BusinessError("description必须是字符串")
    bank["_id"] = get_db().question_banks.insert_one(bank).inserted_id
    return json_result(bank, 201)


@api.route("/question-banks/<bank_id>", methods=["GET", "PUT", "DELETE"])
@login_required
def question_bank(bank_id):
    bank = owned_bank(bank_id)
    if request.method == "GET":
        entries = []
        for qid in bank.get("question_ids", []):
            question = get_db().questions.find_one({"_id": qid})
            usable = bool(question and question.get("status") == "active" and can_use(question, current_user_id()))
            entries.append({"question_id": qid, "usable": usable, "question": question_summary(question) if usable else None})
        return json_result({**bank, "entries": entries})
    if request.method == "DELETE":
        get_db().question_banks.delete_one({"_id": bank["_id"]})
        return json_result(message="题库已删除；题目未受影响")
    payload = body()
    update = {key: payload[key] for key in ("name", "description") if key in payload}
    if "name" in update and (not isinstance(update["name"], str) or not update["name"].strip()):
        raise BusinessError("题库名称不能为空")
    if "description" in update and not isinstance(update["description"], str):
        raise BusinessError("description必须是字符串")
    update["updated_at"] = utcnow()
    get_db().question_banks.update_one({"_id": bank["_id"]}, {"$set": update})
    return json_result(get_db().question_banks.find_one({"_id": bank["_id"]}))


@api.put("/question-banks/<bank_id>/questions/<question_id>")
@login_required
def add_bank_question(bank_id, question_id):
    bank = owned_bank(bank_id)
    question = require_question_access(get_db(), question_id, current_user_id())
    validate_new_reference(question, current_user_id())
    get_db().question_banks.update_one({"_id": bank["_id"]}, {"$addToSet": {"question_ids": question_id}, "$set": {"updated_at": utcnow()}})
    return json_result(get_db().question_banks.find_one({"_id": bank["_id"]}))


@api.delete("/question-banks/<bank_id>/questions/<question_id>")
@login_required
def remove_bank_question(bank_id, question_id):
    bank = owned_bank(bank_id)
    get_db().question_banks.update_one({"_id": bank["_id"]}, {"$pull": {"question_ids": question_id}, "$set": {"updated_at": utcnow()}})
    return json_result(get_db().question_banks.find_one({"_id": bank["_id"]}))


# Surveys and version references


@api.post("/surveys")
@login_required
def create_survey():
    payload = body()
    survey = {
        "creator_id": current_user_id(), "title": payload.get("title", ""), "description": payload.get("description", ""),
        "status": "draft", "allow_anonymous": payload.get("allow_anonymous", False),
        "allow_multiple_submissions": payload.get("allow_multiple_submissions", False), "deadline": parse_datetime(payload.get("deadline")),
        "public_id": secrets.token_urlsafe(12), "questions": [], "created_at": utcnow(), "published_at": None, "closed_at": None,
    }
    if not isinstance(survey["title"], str) or not isinstance(survey["description"], str):
        raise BusinessError("title和description必须是字符串")
    if not isinstance(survey["allow_anonymous"], bool) or not isinstance(survey["allow_multiple_submissions"], bool):
        raise BusinessError("问卷开关必须是Boolean")
    create_indexes(get_db())
    survey["_id"] = get_db().surveys.insert_one(survey).inserted_id
    return json_result(survey, 201)


@api.get("/surveys")
@login_required
def list_surveys():
    return json_result(list(get_db().surveys.find({"creator_id": current_user_id()}).sort("created_at", -1)))


@api.get("/surveys/<survey_id>")
@login_required
def get_survey(survey_id):
    return json_result(hydrate_survey(owned_survey(survey_id)))


@api.put("/surveys/<survey_id>")
@login_required
def update_survey(survey_id):
    survey = owned_survey(survey_id)
    require_draft(survey)
    payload = body()
    if "status" in payload or "questions" in payload:
        raise BusinessError("status和questions不能通过普通PUT修改")
    update = {key: payload[key] for key in {"title", "description", "allow_anonymous", "allow_multiple_submissions", "deadline"} if key in payload}
    if "deadline" in update:
        update["deadline"] = parse_datetime(update["deadline"])
    if "title" in update and not isinstance(update["title"], str):
        raise BusinessError("title必须是字符串")
    if "description" in update and not isinstance(update["description"], str):
        raise BusinessError("description必须是字符串")
    for key in ("allow_anonymous", "allow_multiple_submissions"):
        if key in update and not isinstance(update[key], bool):
            raise BusinessError(f"{key}必须是Boolean")
    get_db().surveys.update_one({"_id": survey["_id"]}, {"$set": update})
    return json_result(hydrate_survey(get_db().surveys.find_one({"_id": survey["_id"]})))


@api.post("/surveys/<survey_id>/publish")
@login_required
def publish_survey(survey_id):
    survey = owned_survey(survey_id)
    if survey["status"] != "draft":
        raise BusinessError("只有draft问卷可以发布", 409)
    errors = validate_for_publish(hydrate_survey(survey))
    if errors:
        raise BusinessError("发布校验失败", 400, errors)
    get_db().surveys.update_one({"_id": survey["_id"]}, {"$set": {"status": "published", "published_at": utcnow()}})
    return json_result(hydrate_survey(get_db().surveys.find_one({"_id": survey["_id"]})))


@api.post("/surveys/<survey_id>/close")
@login_required
def close_survey(survey_id):
    survey = owned_survey(survey_id)
    if survey["status"] != "published":
        raise BusinessError("只有published问卷可以关闭", 409)
    get_db().surveys.update_one({"_id": survey["_id"]}, {"$set": {"status": "closed", "closed_at": utcnow()}})
    return json_result(hydrate_survey(get_db().surveys.find_one({"_id": survey["_id"]})))


@api.post("/surveys/<survey_id>/questions")
@login_required
def add_question(survey_id):
    survey = owned_survey(survey_id)
    require_draft(survey)
    payload = body()
    required, jump_rules = validated_reference_config(payload)
    question_id = payload.get("question_id")
    if question_id and reference_index(survey, question_id) is not None:
        raise BusinessError("同一逻辑题目不能在问卷中重复", 409)
    if question_id:
        question = require_question_access(get_db(), question_id, current_user_id())
        validate_new_reference(question, current_user_id())
        version_id = payload.get("question_version_id") or question["current_version_id"]
        version = get_version(get_db(), question_id, version_id)
    else:
        question, version = create_question(get_db(), current_user_id(), payload)
        question_id, version_id = question["_id"], version["_id"]
    reference = {"question_id": question_id, "question_version_id": version_id, "required": required, "jump_rules": jump_rules}
    get_db().surveys.update_one({"_id": survey["_id"]}, {"$push": {"questions": reference}})
    return json_result(version_to_runtime(version, reference), 201)


@api.put("/surveys/<survey_id>/questions/<question_id>")
@login_required
def update_question(survey_id, question_id):
    survey = owned_survey(survey_id)
    require_draft(survey)
    index = reference_index(survey, question_id)
    if index is None:
        raise BusinessError("题目不存在", 404)
    payload = body()
    reference = dict(survey["questions"][index])
    required, jump_rules = validated_reference_config(payload, reference)
    if {"title", "text", "type", "options", "validation"} & set(payload):
        question = require_question_access(get_db(), question_id, current_user_id(), owner=True)
        parent_version_id = payload.get("parent_version_id") or reference["question_version_id"]
        version = create_version(get_db(), question, current_user_id(), payload, parent_version_id)
        reference["question_version_id"] = version["_id"]
    elif "question_version_id" in payload:
        question = require_question_access(get_db(), question_id, current_user_id())
        validate_new_reference(question, current_user_id())
        version = get_version(get_db(), question_id, payload["question_version_id"])
        reference["question_version_id"] = version["_id"]
    else:
        version = get_version(get_db(), question_id, reference["question_version_id"])
    reference["required"] = required
    reference["jump_rules"] = jump_rules
    survey["questions"][index] = reference
    get_db().surveys.update_one({"_id": survey["_id"]}, {"$set": {"questions": survey["questions"]}})
    return json_result(version_to_runtime(version, reference))


@api.delete("/surveys/<survey_id>/questions/<question_id>")
@login_required
def delete_question(survey_id, question_id):
    survey = owned_survey(survey_id)
    require_draft(survey)
    if reference_index(survey, question_id) is None:
        raise BusinessError("题目不存在", 404)
    references = [item["question_id"] for item in survey["questions"] if any(rule.get("target_question_id") == question_id for rule in item.get("jump_rules", []))]
    if references:
        raise BusinessError("该题目仍被跳转规则引用，请先删除对应规则", 409)
    get_db().surveys.update_one({"_id": survey["_id"]}, {"$pull": {"questions": {"question_id": question_id}}})
    return json_result(message="题目已从问卷移除；逻辑题目未删除")


@api.put("/surveys/<survey_id>/questions/order")
@login_required
def reorder_questions(survey_id):
    survey = owned_survey(survey_id)
    require_draft(survey)
    order = body().get("question_ids")
    current = {item["question_id"]: item for item in survey["questions"]}
    if not isinstance(order, list) or len(order) != len(set(order)) or set(order) != set(current):
        raise BusinessError("question_ids必须完整且不重复")
    references = [current[qid] for qid in order]
    get_db().surveys.update_one({"_id": survey["_id"]}, {"$set": {"questions": references}})
    return json_result(hydrate_references(get_db(), references))


# Filling and statistics


@api.get("/public/surveys/<public_id>")
@login_required
def get_public_survey(public_id):
    survey = hydrate_survey(public_survey_or_error(public_id))
    return json_result({key: survey[key] for key in ("title", "description", "public_id", "deadline", "questions")})


@api.post("/public/surveys/<public_id>/responses")
@login_required
def submit_response(public_id):
    survey = public_survey_or_error(public_id)
    respondent_id = current_user_id()
    if not survey["allow_anonymous"] and not survey["allow_multiple_submissions"] and get_db().responses.find_one({"survey_id": survey["_id"], "respondent_id": respondent_id}):
        raise BusinessError("该问卷不允许重复提交", 409)
    answers = body().get("answers")
    if not isinstance(answers, list):
        raise BusinessError("answers必须是数组")
    normalized = validate_submission_path(hydrate_references(get_db(), survey["questions"]), answers)
    response = {"survey_id": survey["_id"], "answers": normalized, "submitted_at": utcnow()}
    if not survey["allow_anonymous"]:
        response["respondent_id"] = respondent_id
    response["_id"] = get_db().responses.insert_one(response).inserted_id
    return json_result({"id": response["_id"], "submitted_at": response["submitted_at"]}, 201)


def stats_from_pipeline(question, base):
    qtype = question["type"]
    result = {"question_id": question["question_id"], "question_version_id": question["question_version_id"], "type": qtype, "title": question["title"]}
    if qtype in {"single_choice", "multiple_choice"}:
        pipeline = base + ([{"$unwind": "$answers.value"}] if qtype == "multiple_choice" else []) + [{"$group": {"_id": "$answers.value", "count": {"$sum": 1}}}]
        rows = list(get_db().responses.aggregate(pipeline))
        counts = {row["_id"]: row["count"] for row in rows}
        result["options"] = question["options"]
        result["counts"] = {option["option_id"]: counts.get(option["option_id"], 0) for option in question["options"]}
        if qtype == "single_choice":
            result["total_answers"] = sum(row["count"] for row in rows)
        return result
    values = [row["value"] for row in get_db().responses.aggregate(base + [{"$project": {"_id": 0, "value": "$answers.value"}}])]
    result["values"] = values
    if qtype == "number":
        result["average"] = sum(values) / len(values) if values else None
    return result


def question_statistics(survey, question):
    # The missing-version branch keeps pre-migration responses readable until the
    # phase-2 migration has backfilled their exact version reference.
    base = [
        {"$match": {"survey_id": survey["_id"]}},
        {"$unwind": "$answers"},
        {"$match": {
            "answers.question_id": question["question_id"],
            "$or": [
                {"answers.question_version_id": question["question_version_id"]},
                {"answers.question_version_id": {"$exists": False}},
            ],
        }},
    ]
    return stats_from_pipeline(question, base)


@api.get("/surveys/<survey_id>/statistics")
@login_required
def all_statistics(survey_id):
    survey = owned_survey(survey_id)
    questions = hydrate_references(get_db(), survey["questions"])
    return json_result({"survey_id": survey["_id"], "total_responses": get_db().responses.count_documents({"survey_id": survey["_id"]}), "questions": [question_statistics(survey, item) for item in questions]})


@api.get("/surveys/<survey_id>/questions/<question_id>/statistics")
@login_required
def single_statistics(survey_id, question_id):
    survey = owned_survey(survey_id)
    index = reference_index(survey, question_id)
    if index is None:
        raise BusinessError("题目不存在", 404)
    question = hydrate_references(get_db(), [survey["questions"][index]])[0]
    return json_result(question_statistics(survey, question))


@api.get("/questions/<question_id>/versions/<version_id>/statistics")
@login_required
def cross_survey_statistics(question_id, version_id):
    require_question_access(get_db(), question_id, current_user_id())
    version = get_version(get_db(), question_id, version_id)
    surveys = list(get_db().surveys.find({"creator_id": current_user_id(), "questions": {"$elemMatch": {"question_id": question_id, "question_version_id": version_id}}}))
    survey_ids = [item["_id"] for item in surveys]
    question = version_to_runtime(version)
    base = [{"$match": {"survey_id": {"$in": survey_ids}}}, {"$unwind": "$answers"}, {"$match": {"answers.question_id": question_id, "answers.question_version_id": version_id}}]
    result = stats_from_pipeline(question, base)
    result.update({"survey_count": len(surveys), "response_count": get_db().responses.count_documents({"survey_id": {"$in": survey_ids}})})
    return json_result(result)


# Pages


@pages.get("/")
def home():
    return redirect(url_for("pages.dashboard") if session.get("user_id") else url_for("pages.auth_page"))


@pages.get("/auth")
def auth_page():
    return render_template("auth.html")


@pages.get("/surveys")
def dashboard():
    if not session.get("user_id"):
        return redirect(url_for("pages.auth_page"))
    return render_template("dashboard.html")


@pages.get("/questions")
def questions_page():
    if not session.get("user_id"):
        return redirect(url_for("pages.auth_page"))
    return render_template("questions.html")


@pages.get("/question-banks")
def banks_page():
    if not session.get("user_id"):
        return redirect(url_for("pages.auth_page"))
    return render_template("banks.html")


@pages.get("/surveys/<survey_id>/edit")
def editor(survey_id):
    if not session.get("user_id"):
        return redirect(url_for("pages.auth_page"))
    return render_template("editor.html", survey_id=survey_id)


@pages.get("/survey/<public_id>")
def fill_survey(public_id):
    if not session.get("user_id"):
        return redirect(url_for("pages.auth_page"))
    return render_template("fill.html", public_id=public_id)


@pages.get("/surveys/<survey_id>/statistics")
def statistics_page(survey_id):
    if not session.get("user_id"):
        return redirect(url_for("pages.auth_page"))
    return render_template("statistics.html", survey_id=survey_id)
