from datetime import datetime, timezone

import pytest
from bson import ObjectId

from app.migrations.phase2 import MIGRATION_NAME, migrate, validate_integrity


def test_phase2_migration_dry_run_apply_integrity_and_idempotence(db):
    owner_id, survey_id, response_id = ObjectId(), ObjectId(), ObjectId()
    created = datetime.now(timezone.utc)
    db.surveys.insert_one({
        "_id": survey_id, "creator_id": owner_id, "title": "旧问卷", "description": "", "status": "published",
        "allow_anonymous": False, "allow_multiple_submissions": False, "public_id": "legacy", "created_at": created,
        "questions": [
            {"question_id": "old-a", "type": "single_choice", "title": "入口", "required": True, "options": [{"option_id": "yes", "label": "是"}, {"option_id": "no", "label": "否"}], "jump_rules": [{"operator": "equals", "value": "yes", "target_question_id": "old-b"}]},
            {"question_id": "old-b", "type": "text", "title": "说明", "required": False, "validation": {}},
        ],
    })
    db.responses.insert_one({"_id": response_id, "survey_id": survey_id, "respondent_id": ObjectId(), "answers": [{"question_id": "old-a", "value": "yes"}, {"question_id": "old-b", "value": "内容"}], "submitted_at": created})

    dry = migrate(db)
    assert dry["surveys_migrated"] == 1
    assert db.questions.count_documents({}) == 0
    with pytest.raises(RuntimeError, match="备份"):
        migrate(db, apply=True)

    report = migrate(db, apply=True, backup_confirmed=True)
    assert report["integrity"]["answers_checked"] == 2
    survey = db.surveys.find_one({"_id": survey_id})
    assert survey["migration"]["phase2"] == MIGRATION_NAME
    assert len(survey["phase1_questions_backup"]) == 2
    assert survey["questions"][0]["question_id"] != "old-a"
    assert survey["questions"][0]["jump_rules"][0]["target_question_id"] == survey["questions"][1]["question_id"]
    response = db.responses.find_one({"_id": response_id})
    assert response["respondent_id"] is not None
    assert response["answers"][0]["question_version_id"] == survey["questions"][0]["question_version_id"]
    assert response["phase1_answers_backup"][0]["question_id"] == "old-a"
    assert validate_integrity(db)["errors"] == 0

    again = migrate(db, apply=True, backup_confirmed=True)
    assert again["surveys_skipped"] == 1
    assert db.questions.count_documents({}) == 2
    assert db.question_versions.count_documents({}) == 2


def test_anonymous_migration_removes_historical_respondent_id_and_repairs_reruns(db):
    owner_id, survey_id, response_id = ObjectId(), ObjectId(), ObjectId()
    created = datetime.now(timezone.utc)
    db.surveys.insert_one({
        "_id": survey_id, "creator_id": owner_id, "title": "旧匿名问卷", "description": "",
        "status": "published", "allow_anonymous": True, "allow_multiple_submissions": False,
        "public_id": "anonymous-legacy", "created_at": created,
        "questions": [{"question_id": "old-text", "type": "text", "title": "意见", "required": False, "validation": {}}],
    })
    db.responses.insert_one({
        "_id": response_id, "survey_id": survey_id, "respondent_id": ObjectId(),
        "answers": [{"question_id": "old-text", "value": "匿名内容"}], "submitted_at": created,
    })

    dry_run = migrate(db)
    assert dry_run["anonymous_respondents_removed"] == 1
    assert "respondent_id" in db.responses.find_one({"_id": response_id})

    applied = migrate(db, apply=True, backup_confirmed=True)
    assert applied["anonymous_respondents_removed"] == 1
    assert "respondent_id" not in db.responses.find_one({"_id": response_id})
    assert applied["integrity"]["errors"] == 0

    # A database migrated by the earlier script is also repaired on rerun.
    db.responses.update_one({"_id": response_id}, {"$set": {"respondent_id": ObjectId()}})
    repaired = migrate(db, apply=True, backup_confirmed=True)
    assert repaired["surveys_skipped"] == 1
    assert repaired["anonymous_respondents_removed"] == 1
    assert "respondent_id" not in db.responses.find_one({"_id": response_id})
