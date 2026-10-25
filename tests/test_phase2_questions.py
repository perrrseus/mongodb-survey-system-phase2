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
