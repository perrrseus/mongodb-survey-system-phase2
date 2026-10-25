// Run after the phase-2 data migration:
// mongosh mongodb_survey_system schemas/mongo_validators.js
// Cross-document references, permissions and jump direction are enforced by Python.

const validators = {
  users: {$jsonSchema: {bsonType: "object", required: ["username", "password_hash", "created_at"], properties: {
    username: {bsonType: "string"}, password_hash: {bsonType: "string"}, created_at: {bsonType: "date"}
  }}},
  questions: {$jsonSchema: {bsonType: "object", required: ["owner_id", "current_version_id", "shared_with", "status", "created_at", "updated_at"], properties: {
    owner_id: {bsonType: "objectId"}, current_version_id: {bsonType: "string"},
    shared_with: {bsonType: "array", uniqueItems: true, items: {bsonType: "objectId"}},
    status: {enum: ["active", "archived"]},
    derived_from_question_id: {bsonType: ["string", "null"]}, derived_from_version_id: {bsonType: ["string", "null"]},
    created_at: {bsonType: "date"}, updated_at: {bsonType: "date"}
  }}},
  question_versions: {$jsonSchema: {bsonType: "object", required: ["question_id", "version_no", "text", "type", "created_by", "created_at"], properties: {
    question_id: {bsonType: "string"}, version_no: {bsonType: "int", minimum: 1}, parent_version_id: {bsonType: ["string", "null"]},
    text: {bsonType: "string"}, type: {enum: ["single_choice", "multiple_choice", "text", "number"]},
    options: {bsonType: "array", items: {bsonType: "object", required: ["option_id", "text"], properties: {option_id: {bsonType: "string"}, text: {bsonType: "string"}}}},
    validation: {bsonType: "object"}, created_by: {bsonType: "objectId"}, created_at: {bsonType: "date"}
  }}},
  surveys: {$jsonSchema: {bsonType: "object", required: ["creator_id", "title", "description", "status", "allow_anonymous", "allow_multiple_submissions", "public_id", "questions", "created_at"], properties: {
    creator_id: {bsonType: "objectId"}, title: {bsonType: "string"}, description: {bsonType: "string"}, status: {enum: ["draft", "published", "closed"]},
    allow_anonymous: {bsonType: "bool"}, allow_multiple_submissions: {bsonType: "bool"}, deadline: {bsonType: ["date", "null"]}, public_id: {bsonType: "string"},
    questions: {bsonType: "array", items: {bsonType: "object", required: ["question_id", "question_version_id", "required", "jump_rules"], properties: {
      question_id: {bsonType: "string"}, question_version_id: {bsonType: "string"}, required: {bsonType: "bool"}, jump_rules: {bsonType: "array"}
    }}}, created_at: {bsonType: "date"}, published_at: {bsonType: ["date", "null"]}, closed_at: {bsonType: ["date", "null"]}
  }}},
  responses: {$jsonSchema: {bsonType: "object", required: ["survey_id", "answers", "submitted_at"], properties: {
    survey_id: {bsonType: "objectId"}, respondent_id: {bsonType: "objectId"},
    answers: {bsonType: "array", items: {bsonType: "object", required: ["question_id", "question_version_id", "value"], properties: {
      question_id: {bsonType: "string"}, question_version_id: {bsonType: "string"}, value: {bsonType: ["string", "array", "int", "long", "double", "decimal"]}
    }}}, submitted_at: {bsonType: "date"}
  }}},
  question_banks: {$jsonSchema: {bsonType: "object", required: ["owner_id", "name", "description", "question_ids", "created_at", "updated_at"], properties: {
    owner_id: {bsonType: "objectId"}, name: {bsonType: "string"}, description: {bsonType: "string"},
    question_ids: {bsonType: "array", uniqueItems: true, items: {bsonType: "string"}}, created_at: {bsonType: "date"}, updated_at: {bsonType: "date"}
  }}}
};

for (const [name, validator] of Object.entries(validators)) {
  if (!db.getCollectionNames().includes(name)) db.createCollection(name, {validator});
  else db.runCommand({collMod: name, validator});
}

db.users.createIndex({username: 1}, {unique: true, name: "username_unique"});
db.questions.createIndex({owner_id: 1, status: 1}, {name: "owner_status"});
db.questions.createIndex({shared_with: 1}, {name: "shared_with"});
db.question_versions.createIndex({question_id: 1, version_no: 1}, {unique: true, name: "question_version_unique"});
db.surveys.createIndex({public_id: 1}, {unique: true, name: "public_id_unique"});
db.surveys.createIndex({creator_id: 1, status: 1}, {name: "creator_status"});
db.surveys.createIndex({"questions.question_id": 1}, {name: "survey_question"});
db.surveys.createIndex({"questions.question_version_id": 1}, {name: "survey_question_version"});
db.responses.createIndex({survey_id: 1}, {name: "survey_id"});
db.responses.createIndex({survey_id: 1, respondent_id: 1}, {name: "survey_respondent"});
db.responses.createIndex({"answers.question_id": 1}, {name: "response_question"});
db.responses.createIndex({"answers.question_version_id": 1}, {name: "response_question_version"});
db.question_banks.createIndex({owner_id: 1, name: 1}, {name: "bank_owner_name"});
print("Phase-2 MongoDB validators and indexes initialized");
