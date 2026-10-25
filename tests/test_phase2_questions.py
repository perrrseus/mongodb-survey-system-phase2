from pathlib import Path

from bson import ObjectId

from .conftest import create_survey, register


def choice(text="满意度"):
    return {"type": "single_choice", "text": text, "options": [{"text": "好"}, {"text": "差"}]}


def create_question(client, payload=None):
    response = client.post("/api/questions", json=payload or choice())
    assert response.status_code == 201, response.get_json()
    return response.get_json()["data"]


def add_reference(client, survey_id, question_id, version_id=None, required=True):
    payload = {"question_id": question_id, "required": required, "jump_rules": []}
    if version_id:
        payload["question_version_id"] = version_id
    response = client.post(f"/api/surveys/{survey_id}/questions", json=payload)
    assert response.status_code == 201, response.get_json()
    return response.get_json()["data"]


def login(client, username):
    client.post("/api/auth/logout", json={})
    response = client.post("/api/auth/login", json={"username": username, "password": "secret1"})
    assert response.status_code == 200


def test_versions_are_immutable_restore_branches_and_numbers_keep_increasing(logged_in, db):
    question = create_question(logged_in)
    qid, v1 = question["_id"], question["current_version_id"]
    v2 = logged_in.post(f"/api/questions/{qid}/versions", json={"text": "更新题干"}).get_json()["data"]
    assert v2["version_no"] == 2
    assert v2["parent_version_id"] == v1
    assert db.question_versions.find_one({"_id": v1})["text"] == "满意度"

    restored = logged_in.post(f"/api/questions/{qid}/restore", json={"question_version_id": v1})
    assert restored.get_json()["data"]["current_version_id"] == v1
    v3 = logged_in.post(f"/api/questions/{qid}/versions", json={"text": "从第一版分支"}).get_json()["data"]
    assert v3["version_no"] == 3
    assert v3["parent_version_id"] == v1
    assert db.question_versions.count_documents({"question_id": qid}) == 3


def test_reuse_different_versions_and_published_surveys_stay_fixed(logged_in):
    question = create_question(logged_in)
    qid, v1 = question["_id"], question["current_version_id"]
    survey1 = create_survey(logged_in, title="第一份")
    add_reference(logged_in, survey1["_id"], qid, v1)
    assert logged_in.post(f"/api/surveys/{survey1['_id']}/publish", json={}).status_code == 200

    v2 = logged_in.post(f"/api/questions/{qid}/versions", json={"text": "第二版"}).get_json()["data"]
    survey2 = create_survey(logged_in, title="第二份")
    add_reference(logged_in, survey2["_id"], qid)
    assert logged_in.post(f"/api/surveys/{survey2['_id']}/publish", json={}).status_code == 200
    logged_in.post(f"/api/questions/{qid}/versions", json={"text": "第三版"})

    frozen1 = logged_in.get(f"/api/surveys/{survey1['_id']}").get_json()["data"]["questions"][0]
    frozen2 = logged_in.get(f"/api/surveys/{survey2['_id']}").get_json()["data"]["questions"][0]
    assert (frozen1["question_version_id"], frozen1["title"]) == (v1, "满意度")
    assert (frozen2["question_version_id"], frozen2["title"]) == (v2["_id"], "第二版")


def test_sharing_unshare_existing_reference_and_derivation(client, db):
    register(client, "Owner")
    question = create_question(client)
    qid = question["_id"]
    client.post("/api/auth/logout", json={})
    register(client, "Bob")
    login(client, "Owner")
    assert client.put(f"/api/questions/{qid}/sharing", json={"usernames": ["Bob"]}).status_code == 200

    login(client, "Bob")
    assert any(row["_id"] == qid for row in client.get("/api/questions").get_json()["data"])
    assert client.post(f"/api/questions/{qid}/versions", json={"text": "越权修改"}).status_code == 403
    derived = client.post(f"/api/questions/{qid}/derive", json={}).get_json()["data"]
    assert derived["derived_from_question_id"] == qid
    assert derived["owner_id"] == str(db.users.find_one({"username": "Bob"})["_id"])

    existing = create_survey(client, title="共享题草稿")
    add_reference(client, existing["_id"], qid)
    login(client, "Owner")
    client.put(f"/api/questions/{qid}/sharing", json={"usernames": []})
    login(client, "Bob")
    assert client.post(f"/api/surveys/{existing['_id']}/publish", json={}).status_code == 200
    another = create_survey(client, title="新草稿")
    assert client.post(f"/api/surveys/{another['_id']}/questions", json={"question_id": qid}).status_code == 403


def test_question_bank_retains_but_disables_unshared_entry(client):
    register(client, "Owner")
    question = create_question(client)
    qid = question["_id"]
    client.post("/api/auth/logout", json={})
    register(client, "Bob")
    login(client, "Owner")
    client.put(f"/api/questions/{qid}/sharing", json={"usernames": ["Bob"]})
    login(client, "Bob")
    bank = client.post("/api/question-banks", json={"name": "常用题"}).get_json()["data"]
    assert client.put(f"/api/question-banks/{bank['_id']}/questions/{qid}", json={}).status_code == 200
    assert client.put(f"/api/question-banks/{bank['_id']}/questions/{qid}", json={}).status_code == 200
    assert len(client.get(f"/api/question-banks/{bank['_id']}").get_json()["data"]["question_ids"]) == 1
    login(client, "Owner")
    client.put(f"/api/questions/{qid}/sharing", json={"usernames": []})
    login(client, "Bob")
    entry = client.get(f"/api/question-banks/{bank['_id']}").get_json()["data"]["entries"][0]
    assert entry["usable"] is False


def test_anonymous_response_omits_respondent_id(logged_in, db):
    question = create_question(logged_in)
    survey = create_survey(logged_in, title="匿名", allow_anonymous=True)
    runtime = add_reference(logged_in, survey["_id"], question["_id"])
    published = logged_in.post(f"/api/surveys/{survey['_id']}/publish", json={}).get_json()["data"]
    answer = runtime["options"][0]["option_id"]
    assert logged_in.post(f"/api/public/surveys/{published['public_id']}/responses", json={"answers": [{"question_id": question["_id"], "value": answer}]}).status_code == 201
    stored = db.responses.find_one({})
    assert "respondent_id" not in stored
    assert stored["answers"][0]["question_version_id"] == question["current_version_id"]


def test_archive_blocks_new_references_but_existing_draft_can_publish(logged_in):
    question = create_question(logged_in)
    existing = create_survey(logged_in, title="已有草稿")
    add_reference(logged_in, existing["_id"], question["_id"])
    assert logged_in.post(f"/api/questions/{question['_id']}/archive", json={}).status_code == 200
    assert logged_in.post(f"/api/surveys/{existing['_id']}/publish", json={}).status_code == 200
    new_survey = create_survey(logged_in, title="新草稿")
    assert logged_in.post(f"/api/surveys/{new_survey['_id']}/questions", json={"question_id": question["_id"]}).status_code == 409


def test_cross_survey_statistics_are_strictly_per_version(logged_in):
    question = create_question(logged_in)
    qid, v1 = question["_id"], question["current_version_id"]
    option = question["current_version"]["options"][0]["option_id"]
    survey_ids = []
    for title in ("一", "二"):
        survey = create_survey(logged_in, title=title, allow_multiple_submissions=True)
        add_reference(logged_in, survey["_id"], qid, v1)
        published = logged_in.post(f"/api/surveys/{survey['_id']}/publish", json={}).get_json()["data"]
        logged_in.post(f"/api/public/surveys/{published['public_id']}/responses", json={"answers": [{"question_id": qid, "value": option}]})
        survey_ids.append(survey["_id"])
    v2 = logged_in.post(f"/api/questions/{qid}/versions", json={"text": "新版本"}).get_json()["data"]
    third = create_survey(logged_in, title="三", allow_multiple_submissions=True)
    runtime = add_reference(logged_in, third["_id"], qid, v2["_id"])
    published = logged_in.post(f"/api/surveys/{third['_id']}/publish", json={}).get_json()["data"]
    logged_in.post(f"/api/public/surveys/{published['public_id']}/responses", json={"answers": [{"question_id": qid, "value": runtime["options"][0]["option_id"]}]})

    stats1 = logged_in.get(f"/api/questions/{qid}/versions/{v1}/statistics").get_json()["data"]
    stats2 = logged_in.get(f"/api/questions/{qid}/versions/{v2['_id']}/statistics").get_json()["data"]
    assert stats1["survey_count"] == 2 and sum(stats1["counts"].values()) == 2
    assert stats2["survey_count"] == 1 and sum(stats2["counts"].values()) == 1


def test_usage_query_only_returns_current_users_surveys(client):
    register(client, "Owner")
    question = create_question(client)
    own = create_survey(client, title="所有者问卷")
    add_reference(client, own["_id"], question["_id"])
    client.post("/api/auth/logout", json={})
    register(client, "Bob")
    login(client, "Owner")
    client.put(f"/api/questions/{question['_id']}/sharing", json={"usernames": ["Bob"]})
    login(client, "Bob")
    bob = create_survey(client, title="Bob问卷")
    add_reference(client, bob["_id"], question["_id"])
    rows = client.get(f"/api/questions/{question['_id']}/usages").get_json()["data"]
    assert [row["title"] for row in rows] == ["Bob问卷"]


def test_phase2_pages_render(logged_in):
    survey = create_survey(logged_in)
    for url in ("/questions", "/question-banks", f"/surveys/{survey['_id']}/edit"):
        response = logged_in.get(url)
        assert response.status_code == 200
        assert b"<!doctype html>" in response.data


def test_editing_survey_historical_version_uses_bound_version_as_parent(logged_in, db):
    question = create_question(logged_in)
    qid, v1 = question["_id"], question["current_version_id"]
    v2 = logged_in.post(f"/api/questions/{qid}/versions", json={"text": "全局第二版"}).get_json()["data"]
    survey = create_survey(logged_in, title="仍使用第一版")
    add_reference(logged_in, survey["_id"], qid, v1)

    response = logged_in.put(
        f"/api/surveys/{survey['_id']}/questions/{qid}",
        json={"text": "从问卷第一版编辑"},
    )
    assert response.status_code == 200
    created_version_id = response.get_json()["data"]["question_version_id"]
    created_version = db.question_versions.find_one({"_id": created_version_id})
    assert created_version["version_no"] == v2["version_no"] + 1
    assert created_version["parent_version_id"] == v1


def test_reordering_options_preserves_ids_and_existing_jump_rules(logged_in, db):
    question = create_question(logged_in, {
        "type": "single_choice", "text": "入口",
        "options": [{"text": "A"}, {"text": "B"}, {"text": "C"}],
    })
    target = create_question(logged_in, {"type": "text", "text": "终点", "validation": {}})
    qid = question["_id"]
    option_ids = {item["text"]: item["option_id"] for item in question["current_version"]["options"]}
    survey = create_survey(logged_in, title="重排选项")
    add_reference(logged_in, survey["_id"], qid)
    add_reference(logged_in, survey["_id"], target["_id"], required=False)
    rule = {"operator": "equals", "value": option_ids["A"], "target_question_id": target["_id"]}
    assert logged_in.put(f"/api/surveys/{survey['_id']}/questions/{qid}", json={"jump_rules": [rule]}).status_code == 200

    reordered = logged_in.put(
        f"/api/surveys/{survey['_id']}/questions/{qid}",
        json={"options": [{"label": "C"}, {"label": "A"}, {"label": "B"}]},
    )
    assert reordered.status_code == 200
    runtime = reordered.get_json()["data"]
    assert [(item["label"], item["option_id"]) for item in runtime["options"]] == [
        ("C", option_ids["C"]), ("A", option_ids["A"]), ("B", option_ids["B"]),
    ]
    stored_survey = db.surveys.find_one({"_id": ObjectId(survey["_id"])})
    assert stored_survey["questions"][0]["jump_rules"] == [rule]
    assert logged_in.post(f"/api/surveys/{survey['_id']}/publish", json={}).status_code == 200


def test_invalid_reference_input_has_no_database_side_effects(logged_in, db):
    survey = create_survey(logged_in, title="副作用检查")
    before = (db.questions.count_documents({}), db.question_versions.count_documents({}))
    invalid_add = logged_in.post(
        f"/api/surveys/{survey['_id']}/questions",
        json={**choice(), "required": "yes", "jump_rules": []},
    )
    assert invalid_add.status_code == 400
    assert (db.questions.count_documents({}), db.question_versions.count_documents({})) == before
    assert db.surveys.find_one({"_id": ObjectId(survey["_id"])})["questions"] == []

    question = create_question(logged_in)
    add_reference(logged_in, survey["_id"], question["_id"])
    current_before = db.questions.find_one({"_id": question["_id"]})["current_version_id"]
    version_count = db.question_versions.count_documents({"question_id": question["_id"]})
    invalid_update = logged_in.put(
        f"/api/surveys/{survey['_id']}/questions/{question['_id']}",
        json={"text": "不得落库", "jump_rules": "not-an-array"},
    )
    assert invalid_update.status_code == 400
    assert db.question_versions.count_documents({"question_id": question["_id"]}) == version_count
    assert db.questions.find_one({"_id": question["_id"]})["current_version_id"] == current_before


def test_shared_question_hides_full_recipient_list_from_non_owner(client):
    register(client, "Owner")
    question = create_question(client)
    client.post("/api/auth/logout", json={})
    register(client, "Bob")
    client.post("/api/auth/logout", json={})
    register(client, "Carol")
    login(client, "Owner")
    client.put(f"/api/questions/{question['_id']}/sharing", json={"usernames": ["Bob", "Carol"]})
    owner_view = client.get(f"/api/questions/{question['_id']}").get_json()["data"]
    assert len(owner_view["shared_with"]) == 2

    login(client, "Bob")
    shared_view = client.get(f"/api/questions/{question['_id']}").get_json()["data"]
    listed_view = next(item for item in client.get("/api/questions").get_json()["data"] if item["_id"] == question["_id"])
    assert "shared_with" not in shared_view
    assert "shared_with" not in listed_view


def test_filling_and_statistics_templates_do_not_inject_user_content_with_inner_html():
    template_dir = Path(__file__).parents[1] / "app" / "templates"
    assert "innerHTML" not in (template_dir / "fill.html").read_text(encoding="utf-8")
    assert "innerHTML" not in (template_dir / "statistics.html").read_text(encoding="utf-8")


def test_integer_only_survives_version_edit_and_rejects_decimal_answer(logged_in, db):
    question = create_question(logged_in, {
        "type": "number", "text": "人数", "validation": {"min": 0, "integer_only": True},
    })
    qid, first_version_id = question["_id"], question["current_version_id"]

    managed_version = logged_in.post(
        f"/api/questions/{qid}/versions",
        json={
            "parent_version_id": first_version_id, "type": "number", "text": "参与人数",
            "validation": {"min": 0, "integer_only": True},
        },
    )
    assert managed_version.status_code == 201
    managed = managed_version.get_json()["data"]
    assert managed["validation"]["integer_only"] is True

    survey = create_survey(logged_in, title="整数校验回归")
    add_reference(logged_in, survey["_id"], qid, managed["_id"])
    survey_edit = logged_in.put(
        f"/api/surveys/{survey['_id']}/questions/{qid}",
        json={
            "parent_version_id": managed["_id"], "type": "number", "text": "最终人数",
            "validation": {"min": 0, "integer_only": True},
        },
    )
    assert survey_edit.status_code == 200
    edited = survey_edit.get_json()["data"]
    assert edited["validation"]["integer_only"] is True
    assert db.question_versions.find_one({"_id": edited["question_version_id"]})["validation"]["integer_only"] is True

    published = logged_in.post(f"/api/surveys/{survey['_id']}/publish", json={})
    assert published.status_code == 200, published.get_json()
    public_id = published.get_json()["data"]["public_id"]
    rejected = logged_in.post(
        f"/api/public/surveys/{public_id}/responses",
        json={"answers": [{"question_id": qid, "value": 1.5}]},
    )
    assert rejected.status_code == 400
    assert db.responses.count_documents({"survey_id": ObjectId(survey["_id"])}) == 0


def test_integer_only_controls_are_wired_in_both_version_editors():
    template_dir = Path(__file__).parents[1] / "app" / "templates"
    question_manager = (template_dir / "questions.html").read_text(encoding="utf-8")
    survey_editor = (template_dir / "editor.html").read_text(encoding="utf-8")

    assert "version-integer-only" in question_manager
    assert "validation.integer_only===true" in question_manager
    assert "integer_only:$('version-integer-only').checked" in question_manager
    assert "q-integer-only" in survey_editor
    assert "v.integer_only===true" in survey_editor
    assert "integer_only:$('q-integer-only').checked" in survey_editor
