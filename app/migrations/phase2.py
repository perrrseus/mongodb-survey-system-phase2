"""Migrate phase-1 embedded questions to phase-2 logical questions.

Dry-run (default):
    python -m app.migrations.phase2

After taking a database backup:
    python -m app.migrations.phase2 --apply --backup-confirmed
"""

import argparse
import hashlib
import json
import os
from copy import deepcopy
from datetime import datetime, timezone

from pymongo import MongoClient

from app.db import create_indexes


MIGRATION_NAME = "phase2_questions_v1"


def stable_id(prefix, survey_id, old_question_id):
    key = f"{survey_id}:{old_question_id}".encode("utf-8")
    return f"{prefix}_mig_{hashlib.sha256(key).hexdigest()[:20]}"


def is_phase2_survey(survey):
    questions = survey.get("questions", [])
    return survey.get("migration", {}).get("phase2") == MIGRATION_NAME or all(
        isinstance(item, dict) and item.get("question_id") and item.get("question_version_id")
        for item in questions
    )


def migrated_content(old_question):
    result = {"text": old_question.get("title", ""), "type": old_question.get("type")}
    if "options" in old_question:
        result["options"] = [
            {"option_id": item.get("option_id"), "text": item.get("label", "")}
            for item in old_question.get("options", [])
        ]
    if "validation" in old_question:
        result["validation"] = deepcopy(old_question.get("validation") or {})
    return result


def plan_survey(survey):
    mapping = {}
    for old in survey.get("questions", []):
        old_id = old.get("question_id")
        mapping[old_id] = {
            "question_id": stable_id("q", survey["_id"], old_id),
            "question_version_id": stable_id("qv", survey["_id"], old_id),
        }
    references = []
    for old in survey.get("questions", []):
        ids = mapping[old.get("question_id")]
        rules = deepcopy(old.get("jump_rules") or [])
        for rule in rules:
            target = mapping.get(rule.get("target_question_id"))
            if target:
                rule["target_question_id"] = target["question_id"]
        references.append({
            **ids,
            "required": old.get("required", False),
            "jump_rules": rules,
        })
    return mapping, references


def migrate(db, *, apply=False, backup_confirmed=False):
    if apply and not backup_confirmed:
        raise RuntimeError("写入迁移前必须完成数据库备份，并显式传入 backup_confirmed=True")
    report = {"mode": "apply" if apply else "dry-run", "surveys_scanned": 0, "surveys_migrated": 0, "surveys_skipped": 0, "questions_created": 0, "versions_created": 0, "responses_migrated": 0, "anonymous_respondents_removed": 0}
    for survey in db.surveys.find({}):
        report["surveys_scanned"] += 1
        anonymous_filter = {"survey_id": survey["_id"], "respondent_id": {"$exists": True}}
        if survey.get("allow_anonymous"):
            report["anonymous_respondents_removed"] += db.responses.count_documents(anonymous_filter)
        if is_phase2_survey(survey):
            # Re-running the fixed migration also repairs databases migrated by
            # the earlier phase-2 script without duplicating questions.
            if apply and survey.get("allow_anonymous"):
                db.responses.update_many(anonymous_filter, {"$unset": {"respondent_id": ""}})
            report["surveys_skipped"] += 1
            continue
        mapping, references = plan_survey(survey)
        report["surveys_migrated"] += 1
        report["questions_created"] += len(references)
        report["versions_created"] += len(references)
        report["responses_migrated"] += db.responses.count_documents({"survey_id": survey["_id"]})
        if not apply:
            continue

        now = datetime.now(timezone.utc)
        for old in survey.get("questions", []):
            ids = mapping[old.get("question_id")]
            question = {
                "_id": ids["question_id"], "owner_id": survey["creator_id"],
                "current_version_id": ids["question_version_id"], "shared_with": [],
                "status": "active", "derived_from_question_id": None,
                "derived_from_version_id": None, "created_at": survey.get("created_at", now),
                "updated_at": now,
            }
            version = {
                "_id": ids["question_version_id"], "question_id": ids["question_id"],
                "version_no": 1, "parent_version_id": None, **migrated_content(old),
                "created_by": survey["creator_id"], "created_at": survey.get("created_at", now),
            }
            db.questions.update_one({"_id": question["_id"]}, {"$setOnInsert": question}, upsert=True)
            db.question_versions.update_one({"_id": version["_id"]}, {"$setOnInsert": version}, upsert=True)

        for response in db.responses.find({"survey_id": survey["_id"]}):
            migrated_answers = []
            mapping_by_new_id = {value["question_id"]: value for value in mapping.values()}
            for answer in response.get("answers", []):
                ids = mapping.get(answer.get("question_id")) or mapping_by_new_id.get(answer.get("question_id"))
                if not ids:
                    raise RuntimeError(f"回答 {response['_id']} 引用了问卷中不存在的旧题目")
                migrated_answers.append({**ids, "value": deepcopy(answer.get("value"))})
            update = {"answers": migrated_answers, "migration.phase2": MIGRATION_NAME}
            if "phase1_answers_backup" not in response:
                update["phase1_answers_backup"] = deepcopy(response.get("answers", []))
            operation = {"$set": update}
            if survey.get("allow_anonymous"):
                operation["$unset"] = {"respondent_id": ""}
            db.responses.update_one({"_id": response["_id"]}, operation)

        survey_update = {"questions": references, "migration.phase2": MIGRATION_NAME, "migration.migrated_at": now}
        if "phase1_questions_backup" not in survey:
            survey_update["phase1_questions_backup"] = deepcopy(survey.get("questions", []))
        db.surveys.update_one({"_id": survey["_id"]}, {"$set": survey_update})

    if apply:
        create_indexes(db)
        report["integrity"] = validate_integrity(db)
    return report


def validate_integrity(db):
    errors = []
    checked_surveys = checked_answers = 0
    for survey in db.surveys.find({"migration.phase2": MIGRATION_NAME}):
        checked_surveys += 1
        references = {item["question_id"]: item for item in survey.get("questions", [])}
        if "phase1_questions_backup" in survey and len(survey["phase1_questions_backup"]) != len(survey.get("questions", [])):
            errors.append(f"问卷 {survey['_id']} 迁移前后题目数量不一致")
        for item in survey.get("questions", []):
            question = db.questions.find_one({"_id": item["question_id"]})
            version = db.question_versions.find_one({"_id": item["question_version_id"], "question_id": item["question_id"]})
            if not question or not version:
                errors.append(f"问卷 {survey['_id']} 存在无效题目/版本引用")
            for rule in item.get("jump_rules", []):
                if rule.get("target_question_id") not in references:
                    errors.append(f"问卷 {survey['_id']} 存在无效跳转目标")
        for response in db.responses.find({"survey_id": survey["_id"]}):
            checked_answers += len(response.get("answers", []))
            if survey.get("allow_anonymous") and "respondent_id" in response:
                errors.append(f"匿名回答 {response['_id']} 仍包含respondent_id")
            backup = response.get("phase1_answers_backup")
            if backup is not None:
                if len(backup) != len(response.get("answers", [])):
                    errors.append(f"回答 {response['_id']} 迁移前后答案数量不一致")
                elif any(old.get("value") != new.get("value") for old, new in zip(backup, response.get("answers", []))):
                    errors.append(f"回答 {response['_id']} 迁移前后答案内容不一致")
            for answer in response.get("answers", []):
                reference = references.get(answer.get("question_id"))
                if not reference or reference.get("question_version_id") != answer.get("question_version_id"):
                    errors.append(f"回答 {response['_id']} 与问卷题目版本不一致")
    if errors:
        raise RuntimeError("迁移完整性检查失败：" + "; ".join(errors[:20]))
    return {"surveys_checked": checked_surveys, "answers_checked": checked_answers, "errors": 0}


def main():
    parser = argparse.ArgumentParser(description="Phase-2 question/version migration")
    parser.add_argument("--apply", action="store_true", help="实际写入；默认仅演练")
    parser.add_argument("--backup-confirmed", action="store_true", help="确认已完成 mongodump 备份")
    parser.add_argument("--uri", default=os.environ.get("MONGO_URI", "mongodb://localhost:27017"))
    parser.add_argument("--database", default=os.environ.get("MONGO_DB_NAME", "mongodb_survey_system"))
    args = parser.parse_args()
    client = MongoClient(args.uri)
    report = migrate(client[args.database], apply=args.apply, backup_confirmed=args.backup_confirmed)
    print(json.dumps(report, ensure_ascii=False, default=str, indent=2))


if __name__ == "__main__":
    main()
