from app.errors import BusinessError
from .validation import validate_answer


def rule_matches(question_type, value, rule):
    operator = rule.get("operator")
    expected = rule.get("value")
    if question_type == "single_choice":
        return operator == "equals" and value == expected
    if question_type == "multiple_choice":
        actual = set(value)
        expected_set = set(expected if isinstance(expected, list) else [])
        if operator == "contains_any":
            return bool(actual & expected_set)
        if operator == "contains_all":
            return expected_set.issubset(actual)
        if operator == "equals":
            return actual == expected_set
        return False
    if question_type == "number":
        operations = {
            "equals": lambda: value == expected,
            "lt": lambda: value < expected,
            "lte": lambda: value <= expected,
            "gt": lambda: value > expected,
            "gte": lambda: value >= expected,
        }
        return operator in operations and operations[operator]()
    return False


def next_question_index(questions, current_index, value):
    question = questions[current_index]
    if value is not None:
        by_id = {item["question_id"]: index for index, item in enumerate(questions)}
        for rule in question.get("jump_rules") or []:
            if rule_matches(question["type"], value, rule):
                return by_id[rule["target_question_id"]]
    return current_index + 1


def validate_submission_path(questions, submitted_answers):
    answer_map = {}
    for answer in submitted_answers:
        if not isinstance(answer, dict) or "question_id" not in answer or "value" not in answer:
            raise BusinessError("每个答案必须包含question_id和value")
        qid = answer["question_id"]
        if qid in answer_map:
            raise BusinessError("同一道题不能重复提交")
        answer_map[qid] = answer["value"]

    valid_ids = {question["question_id"] for question in questions}
    if not set(answer_map).issubset(valid_ids):
        raise BusinessError("提交包含不存在的题目")

    visited = []
    index = 0
    while index < len(questions):
        question = questions[index]
        qid = question["question_id"]
        visited.append(qid)
        present = qid in answer_map
        if question.get("required") and not present:
            raise BusinessError(f"必答题“{question['title']}”未回答")
        value = answer_map.get(qid)
        if present:
            validate_answer(question, value)
        index = next_question_index(questions, index, value)

    skipped_answers = set(answer_map) - set(visited)
    if skipped_answers:
        raise BusinessError("提交包含跳转路径中被跳过的题目")

    return [
        {
            "question_id": question["question_id"],
            "question_version_id": question.get("question_version_id"),
            "value": answer_map[question["question_id"]],
        }
        for question in questions
        if question["question_id"] in visited and question["question_id"] in answer_map
    ]

