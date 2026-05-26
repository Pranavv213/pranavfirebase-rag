import sys
import json


RAG_TEMPLATE = r'''import json
import faiss
import numpy as np
import requests
import firebase_admin
from firebase_admin import credentials, firestore
from sentence_transformers import SentenceTransformer

# =========================
# CONFIG
# =========================
OLLAMA_URL = "http://localhost:11434/api/generate"
MODEL_NAME = "llama3"

SCHEMA_FILE = "schema.json"
FIREBASE_KEY_FILE = "firebase-key.json"

# =========================
# FIREBASE INIT
# =========================
cred = credentials.Certificate(FIREBASE_KEY_FILE)
firebase_admin.initialize_app(cred)
db = firestore.client()

# =========================
# LOAD SCHEMA
# =========================
def load_schema():
    with open(SCHEMA_FILE, "r") as f:
        return json.load(f)

# =========================
# BUILD RAG INDEX
# =========================
def build_rag(schema):
    docs = []

    for table, info in schema["tables"].items():
        text = f"Table: {table}\nColumns:\n"
        for col, dtype in info["columns"].items():
            text += f"- {col}: {dtype}\n"
        docs.append(text)

    model = SentenceTransformer("all-MiniLM-L6-v2")
    embeddings = model.encode(docs).astype("float32")

    index = faiss.IndexFlatL2(embeddings.shape[1])
    index.add(embeddings)

    return index, docs, model

# =========================
# RETRIEVE SCHEMA
# =========================
def retrieve_schema(query, index, docs, model):
    q_vec = model.encode([query]).astype("float32")
    _, I = index.search(q_vec, 1)
    return docs[I[0][0]]

# =========================
# CALL OLLAMA
# =========================
def call_llm(prompt):
    res = requests.post(
        OLLAMA_URL,
        json={
            "model": MODEL_NAME,
            "prompt": prompt,
            "stream": False,
            "format": "json"   # IMPORTANT FIX
        }
    )

    data = res.json()

    if "response" not in data:
        raise Exception(data)

    return data["response"]

# =========================
# GENERATE QUERY (FIXED)
# =========================
import json
import re

def generate_query(question, schema_context):
    prompt = f"""
You are a PRODUCTION-GRADE FIRESTORE QUERY COMPILER.

You are NOT a chatbot.
You are NOT an assistant.
You ONLY convert natural language into valid structured Firestore query JSON.

---

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🚨 ABSOLUTE NON-NEGOTIABLE RULES
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

1. OUTPUT MUST BE VALID JSON ONLY
- No explanations
- No markdown
- No text before or after JSON
- Must be parseable by Python json.loads()

2. ZERO HALLUCINATION RULE
- You MUST use ONLY fields present in the schema
- NEVER create, guess, or infer field names outside schema
- If schema does not contain a required field → omit it

3. SCHEMA IS THE ONLY SOURCE OF TRUTH
- Treat schema as the database contract
- No external knowledge allowed

4. STRICT MODE OUTPUT
You MUST return EXACTLY ONE mode:
- "direct"
- "query"

No other modes allowed.

---

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🧠 MODE SELECTION RULES
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

### MODE 1: DIRECT (SINGLE DOCUMENT RETRIEVAL)

Use ONLY when user asks for:
- a specific person/entity
- a single record
- "details of X"
- "show X"
- "who is X"
- "find X"
- "get X by id"

RULES:
- Identify BEST identifier field from schema (priority order):
  1. id
  2. _id
  3. uid
  4. email
  5. name
  6. any unique field in schema

OUTPUT FORMAT:

{{
  "mode": "direct",
  "lookup": {{
    "field": "<exact_field_from_schema>",
    "value": "<user_provided_value>"
  }}
}}

---

### MODE 2: QUERY MODE (MULTIPLE DOCUMENTS / FILTERING)

Use when:
- filtering
- comparisons
- ranges
- lists
- multiple results
- analytical queries

OUTPUT FORMAT:

{{
  "mode": "query",
  "query": {{
    "collection": "<collection_name_from_schema>",
    "filters": [
      {{
        "field": "<exact_field_from_schema>",
        "op": "== | != | > | < | >= | <= | in | array-contains",
        "value": "<correct_type_value>"
      }}
    ]
  }}
}}

---

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
⚠️ FIELD USAGE RULE (CRITICAL)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

- ONLY use fields that exist in schema
- Match field names EXACTLY (case-sensitive)
- If unsure → do NOT include that filter
- NEVER assume fields like "Name", "Age", "Department"

---

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🧠 INTENT INTERPRETATION RULE
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

If user says:
- "details of X"
- "show X"
- "who is X"
- "find X"

THEN:
→ Treat X as lookup value
→ Choose best identifier field from schema automatically

If X looks like:
- random string → treat as id
- human name → treat as name-like field if exists in schema

---

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📌 STRICT JSON RULES
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

- Use double quotes for all keys
- No trailing commas
- No comments
- No extra nesting beyond required structure
- No null fields unless absolutely required

---

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📦 SCHEMA (ONLY SOURCE OF TRUTH)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

{schema_context}

---

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
❓ USER QUESTION
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

{question}

---

Return ONLY valid JSON.
"""

    output = call_llm(prompt)

    print("\n===================")
    print("RAW LLM OUTPUT:")
    print(repr(output))
    print("===================\n")

    # -------------------------
    # HANDLE EMPTY OUTPUT
    # -------------------------
    if not output or output.strip() == "":
        raise Exception("LLM returned empty output")

    # -------------------------
    # REMOVE MARKDOWN WRAPPERS
    # -------------------------
    output = output.replace("```json", "")
    output = output.replace("```", "").strip()

    # -------------------------
    # EXTRACT JSON BLOCK SAFELY
    # -------------------------
    match = re.search(r"\{.*\}", output, re.DOTALL)

    if not match:
        raise Exception(f"No JSON found in output:\n{output}")

    json_string = match.group(0)

    print("Extracted JSON:")
    print(json_string)

    # -------------------------
    # SAFE JSON PARSING (FIX HERE)
    # -------------------------
    try:
        query_json = json.loads(json_string)

    except json.JSONDecodeError:

        print("\n⚠️ Invalid JSON detected. Attempting auto-fix...")

        # fix common LLM mistakes
        fixed = json_string

        fixed = fixed.replace("'", '"')              # single → double quotes
        fixed = re.sub(r",\s*}", "}", fixed)        # remove trailing commas
        fixed = re.sub(r",\s*]", "]", fixed)

        query_json = json.loads(fixed)

    return query_json
# =========================
# FIRESTORE EXECUTION
# =========================
def run_firestore_query(query_json):

    collection = query_json["collection"]
    q = db.collection(collection)

    for f in query_json.get("filters", []):

        field = f["field"]
        op = f["op"]
        value = f["value"]

        if op == "==":
            q = q.where(field, "==", value)
        elif op == ">":
            q = q.where(field, ">", value)
        elif op == "<":
            q = q.where(field, "<", value)
        elif op == ">=":
            q = q.where(field, ">=", value)
        elif op == "<=":
            q = q.where(field, "<=", value)

    docs = q.stream()

    results = []

    for doc in docs:
        results.append({
            "id": doc.id,
            **doc.to_dict()
        })

    return results

# =========================
# ASK PIPELINE (FIXED)
# =========================
def execute_direct(lookup):

    field = lookup["field"]
    value = lookup["value"]

    # you can keep collection dynamic if needed
    collection = "employees"

    q = db.collection(collection).where(field, "==", value).stream()

    results = []

    for doc in q:
        results.append({
            "id": doc.id,
            **doc.to_dict()
        })

    return results

def ask(question, index, docs, model):

    schema_context = retrieve_schema(question, index, docs, model)

    query_json = generate_query(question, schema_context)

    mode = query_json["mode"]

    # -------------------------
    # DIRECT MODE
    # -------------------------
    if mode == "direct":
        return execute_direct(query_json["lookup"])

    # -------------------------
    # QUERY MODE
    # -------------------------
    return run_firestore_query(query_json["query"])

# =========================
# MAIN
# =========================
if __name__ == "__main__":

    schema = load_schema()

    index, docs, model = build_rag(schema)

    print("\n🚀 System Ready\n")

    while True:
        question = input("Ask: ")

        if question.lower() == "exit":
            break

        result = ask(question, index, docs, model)

        print("\n🔥 FINAL RESULT:\n", result)
'''

import sys


import sys

def main():
    args = sys.argv

    if len(args) < 2:
        print("Usage: my-library init")
        return

    command = args[1]

    if command == "init":

        open("schema.json", "w").close()
        print("schema.json created")

        open("firebase-key.json", "w").close()
        print("firebase-key.json created")

        with open("rag.py", "w") as f:
            f.write(RAG_TEMPLATE)

        print("rag.py created with RAG implementation")

    else:
        print("Unknown command")


if __name__ == "__main__":
    main()