import secrets

from pymongo.errors import DuplicateKeyError

from app.errors import BusinessError
from app.utils import utcnow


QUESTION_TYPES = {"single_choice", "multiple_choice", "text", "number"}


def new_id(prefix):
    return f"{prefix}_{secrets.token_urlsafe(9)}"


def normalize_version(payload, existing=None):
    """Build immutable question-version content from form/API input."""
    if not isinstance(payload, dict):
        raise BusinessError("题目必须是对象")
    existing = existing or {}
    qtype = payload.get("type", existing.get("type"))
    if qtype not in QUESTION_TYPES:
        raise BusinessError("题型不合法")
    text = payload.get("text", payload.get("title", existing.get("text", "")))
    if not isinstance(text, str):
        raise BusinessError("题干必须是字符串")

    version = {"text": text, "type": qtype}
    if qtype in {"single_choice", "multiple_choice"}:
        raw_options = payload.get("options", existing.get("options", []))
        if not isinstance(raw_options, list):
            raise BusinessError("options必须是数组")
        # Match unchanged option text across the whole parent version rather
        # than by array position. Reordering therefore retains stable IDs and
        # keeps survey jump rules that point at those IDs valid.
        reusable_ids = {}
        for old_option in existing.get("options", []):
            reusable_ids.setdefault(old_option.get("text"), []).append(old_option.get("option_id"))
        options = []
        for option in raw_options:
            if not isinstance(option, dict):
                raise BusinessError("每个选项必须是对象")
            label = option.get("text", option.get("label"))
            if not isinstance(label, str):
                raise BusinessError("每个选项必须包含字符串text或label")
            option_id = option.get("option_id")
            if option_id is not None and not isinstance(option_id, str):
                raise BusinessError("option_id必须是字符串")
            if not option_id and reusable_ids.get(label):
                option_id = reusable_ids[label].pop(0)
            options.append({"option_id": option_id or new_id("opt"), "text": label})
        version["options"] = options

    if qtype in {"multiple_choice", "text", "number"}:
        validation = payload.get("validation", existing.get("validation", {}))
        if not isinstance(validation, dict):
            raise BusinessError("validation必须是对象")
        version["validation"] = validation
    return version


def version_to_runtime(version, reference=None):
    reference = reference or {}
    result = {
        "question_id": version["question_id"],
        "question_version_id": version["_id"],
        "version_no": version["version_no"],
        "type": version["type"],
        "title": version["text"],
        "required": reference.get("required", False),
        "jump_rules": reference.get("jump_rules", []),
    }
    if "options" in version:
        result["options"] = [
            {"option_id": item["option_id"], "label": item["text"]}
            for item in version["options"]
        ]
    if "validation" in version:
        result["validation"] = version["validation"]
    return result


def can_use(question, user_id):
    return question.get("owner_id") == user_id or user_id in question.get("shared_with", [])


def require_question_access(db, question_id, user_id, owner=False):
    question = db.questions.find_one({"_id": question_id})
    if not question:
        raise BusinessError("题目不存在", 404)
    if owner and question.get("owner_id") != user_id:
        raise BusinessError("只有题目所有者可以执行此操作", 403)
    if not owner and not can_use(question, user_id):
        raise BusinessError("无权访问该题目", 403)
    return question


def get_version(db, question_id, version_id):
    version = db.question_versions.find_one({"_id": version_id, "question_id": question_id})
    if not version:
        raise BusinessError("题目版本不存在或不属于该题目", 400)
    return version


def create_question(db, owner_id, payload, derived_from=None):
    content = normalize_version(payload)
    now = utcnow()
    question_id = new_id("q")
    version_id = new_id("qv")
    question = {
        "_id": question_id,
        "owner_id": owner_id,
        "current_version_id": version_id,
        "shared_with": [],
        "status": "active",
        "derived_from_question_id": None,
        "derived_from_version_id": None,
        "created_at": now,
        "updated_at": now,
    }
    if derived_from:
        question["derived_from_question_id"], question["derived_from_version_id"] = derived_from
    version = {
        "_id": version_id,
        "question_id": question_id,
        "version_no": 1,
        "parent_version_id": None,
        **content,
        "created_by": owner_id,
        "created_at": now,
    }
    db.questions.insert_one(question)
    try:
        db.question_versions.insert_one(version)
    except Exception:
        db.questions.delete_one({"_id": question_id})
        raise
    return question, version


def create_version(db, question, user_id, payload, parent_version_id=None):
    if question["owner_id"] != user_id:
        raise BusinessError("共享题目只读；请创建派生题后再修改", 403)
    parent_id = parent_version_id or question["current_version_id"]
    parent = get_version(db, question["_id"], parent_id)
    content = normalize_version(payload, parent)
    latest = db.question_versions.find_one(
        {"question_id": question["_id"]}, sort=[("version_no", -1)]
    )
    version = {
        "_id": new_id("qv"),
        "question_id": question["_id"],
        "version_no": (latest or {"version_no": 0})["version_no"] + 1,
        "parent_version_id": parent_id,
        **content,
        "created_by": user_id,
        "created_at": utcnow(),
    }
    try:
        db.question_versions.insert_one(version)
    except DuplicateKeyError as exc:
        raise BusinessError("版本号冲突，请重试", 409) from exc
    db.questions.update_one(
        {"_id": question["_id"]},
        {"$set": {"current_version_id": version["_id"], "updated_at": utcnow()}},
    )
    return version


def hydrate_references(db, references):
    hydrated = []
    for reference in references:
        version = get_version(db, reference["question_id"], reference["question_version_id"])
        hydrated.append(version_to_runtime(version, reference))
    return hydrated
