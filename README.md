# AgentAuto (Memory-Enabled Azure Function)

An Azure Functions (Python) HTTP endpoint that answers user questions using internal (SharePoint‑indexed) documents plus an OpenAI model, while persisting multi‑turn conversation memory per user in Azure Cosmos DB. The repository focuses on how short‑term (window) and long‑term (persistent) memory are handled.

---
## ✨ Core Features
- Hybrid retrieval: finds the most relevant internal documents (vector similarity) to ground model answers.
- Conversation memory:
  - In‑process sliding window (`ConversationBufferWindowMemory`) keeps only the last *k* turns for context sent to the model (default k=5).
  - Long‑term persistent memory in Cosmos DB (one container per user) stores every exchanged message.
- Automatic conversation creation: sending `memory_id = 0` (or omitting / empty) creates or reuses a pending conversation with only one user message.
- Separation of concerns: SharePoint document embeddings stored in database `BDD_DocSearch`; user conversational memories stored in database `memories`.
- Token safeguarding: messages added to the plain list memory are truncated if their aggregated character length would exceed `max_tokens` (default 81,920 characters) to prevent runaway context.

---
## 🧠 Memory Architecture
```
                +------------------------------+
User Request --> |  Azure Function (HTTP Trigger) | --> Vectorize question --> Similar doc search
                 |    __init__.py                |
                 |        |                      |
                 |        v                      |
                 |  Short-term Window (k=5)      |  (ConversationBufferWindowMemory)
                 |        |                      |
                 |        v                      |
                 |  OpenAI Chat Completion <-----+ (System prompt + window history + new user msg)
                 |        |
                 |        v
                 |  Persistent Memory (Cosmos DB)  (container: user_<USER_ID>)
                 +--------------------------------+
```

### Components
| Component | Purpose |
|-----------|---------|
| `ConversationMemory` | Generic append + truncation memory (character-based token proxy). |
| `ConversationBufferWindowMemory` | Sliding window of the latest *k* messages (deque) passed to the model. |
| `CosmosDBManager` | Creates per-user containers, inserts messages, retrieves history. |

### Container Strategy
- Database: `memories` (configurable via `COSMOS_DB_DATABASE_NAME`).
- Container naming: `user_<user_id>` (e.g. `user_41a0e7f2-...`).
- Each document (conversation) item schema:
```json
{
  "id": "<user_id>_<memory_id>",
  "user_id": "<user_id>",
  "memory_id": 7,
  "created_at": "2025-08-14T09:55:00Z",
  "last_modified": "2025-08-14T09:56:30Z",
  "ttl": 5184000,
  "messages": [
    {"role": "user", "content": "Question...", "timestamp": "..."},
    {"role": "assistant", "content": "Answer...", "timestamp": "..."}
  ]
}
```
- `ttl` (60 days) enables automatic cleanup of stale conversations.

### Conversation Flow
1. Client POSTs a question with `user_id` and `memory_id`.
2. If `memory_id == 0` or absent: the function searches for a *pending* conversation (exactly one user message, no assistant reply yet). If none, it creates a new conversation with the next incremental `memory_id`.
3. User message is appended to both: in‑memory window + Cosmos DB persistent record.
4. Relevant documents are retrieved and grouped by approximate token size.
5. OpenAI completion is requested using: system prompt + window messages + current user message.
6. Assistant response returned and persisted (memory window + Cosmos DB).

---
## 🔧 Setup
### 1. Prerequisites
- Python 3.11+ (Azure Functions Python worker compatible)
- Azure Functions Core Tools v4
- An Azure OpenAI resource (with models: `gpt-4o-mini`, `gpt-4o`, embedding model)
- An Azure Cosmos DB (SQL API) account with 2 databases:
  - `BDD_DocSearch` (documents & embeddings already prepared externally)
  - `memories` (for user conversation containers)

### 2. Clone & Install
```bash
git clone <your-fork-or-repo-url>
cd AgentAutonome---memory
python -m venv .venv
# (Linux/macOS) source .venv/bin/activate
# (Windows PowerShell) .venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 3. Configure Settings
Copy the sample settings:
```bash
cp local.settings.json.example local.settings.json
```
Fill in:
- `AZURE_OPENAI_ENDPOINT_FR`
- `AZURE_OPENAI_API_KEY_FR`
- `COSMOSDB_URL`
- `COSMOSDB_KEY`
- `COSMOSDB_DATABASE` (documents DB, e.g. `BDD_DocSearch`)
- `COSMOS_DB_DATABASE_NAME` (memory DB, e.g. `memories`)

> Never commit real keys. Use environment variable injection in CI/CD or Azure Function App Configuration.

### 4. Run Locally
```bash
func start
```
Default local URL:
```
http://localhost:7071/api/AgentAuto
```

---
## 📡 API Usage
### Request (JSON Body)
| Field | Required | Description |
|-------|----------|-------------|
| `user_question` | Yes | User's natural language query. |
| `context_chat` | Yes | System-level user context (role framing). |
| `sharepoint_site` | Yes* | Used to build container name for document retrieval. |
| `sharepoint_library` | Yes* | Used with site to locate embedded documents. |
| `internal_doc` | No | Raw additional user-provided content or "no". |
| `model` | Yes | `openai35` (maps to `gpt-4o-mini`) or `openaigpt4o` (maps to `gpt-4o`). |
| `user_id` | No | Enables persistent memory; UUID recommended. |
| `memory_id` | No | `0` (or omit) = start / continue pending; >0 = continue that conversation. |

### Start a New Conversation
```bash
curl -X POST http://localhost:7071/api/AgentAuto \
  -H "Content-Type: application/json" \
  -d '{
    "user_question": "How do I request admin rights?",
    "internal_doc": "no",
    "sharepoint_site": "IntranetPortal",
    "sharepoint_library": "IT Procedures",
    "context_chat": "You are a helpful enterprise assistant.",
    "web_search": "auto",
    "model": "openai35",
    "user_id": "2b4e9dc1-9c1e-4e21-8bf0-12b3c34d5ef7",
    "memory_id": "0"
  }'
```
Response (truncated):
```json
{
  "tokens_used": 2345,
  "response": "<p>...HTML formatted answer...</p>
                ",
  "memory_id": 12
}
```

### Continue the Conversation
```bash
curl -X POST http://localhost:7071/api/AgentAuto \
  -H "Content-Type: application/json" \
  -d '{
    "user_question": "Thanks. Can you clarify approval steps?",
    "internal_doc": "no",
    "sharepoint_site": "IntranetPortal",
    "sharepoint_library": "IT Procedures",
    "context_chat": "You are a helpful enterprise assistant.",
    "web_search": "auto",
    "model": "openai35",
    "user_id": "2b4e9dc1-9c1e-4e21-8bf0-12b3c34d5ef7",
    "memory_id": "12"
  }'
```

### Without Memory (Stateless)
Omit `user_id` & `memory_id` → only retrieval + single answer.

---
## 🧪 Testing
The repository includes tests and manual scripts in `tests/`:
- `test_memory_fix.py` – Demonstrates creating and then continuing a conversation (prints memory id).
- `test_database_separation.py` – Validates document vs memory database separation.
- `test_agents.py` – (Currently references agent classes not present in this trimmed repo; adjust or remove if out of scope.)

Run all (pytest style not configured explicitly, so you can invoke individual scripts):
```bash
python tests/test_memory_fix.py
```
Or with unittest discovery (if adapted):
```bash
python -m unittest discover -s tests -p "test_*.py"
```

---
## ⚙️ Configuration & Environment Variables
| Name | Purpose |
|------|---------|
| `AZURE_OPENAI_ENGINE_GPT4OMINI` | Deployment name for lightweight GPT model. |
| `AZURE_OPENAI_ENGINE_GPT4O` | Deployment name for full GPT-4o. |
| `AZURE_OPENAI_EMBEDDING_ENGINE` | Deployment name for embeddings (e.g. `text-embedding-ada-002`). |
| `AZURE_OPENAI_EMBEDDING_ENGINE_VERSION` | API version for embedding calls. |
| `AZURE_OPENAI_ENDPOINT_FR` | Azure OpenAI endpoint base URL. |
| `AZURE_OPENAI_API_KEY_FR` | API key for the above endpoint. |
| `AZURE_OPENAI_VERSION` | Chat completion API version. |
| `COSMOSDB_URL` | Cosmos DB account endpoint. |
| `COSMOSDB_KEY` | Cosmos DB key. |
| `COSMOSDB_DATABASE` | Database containing document embeddings. |
| `COSMOS_DB_DATABASE_NAME` | Database for conversation memory (default `memories`). |
| `MODEL_NAME` | Friendly model/assistant name injected into system prompt. |

---
## 🔒 Security Notes
- Never log or return secrets. Current logging is info-level; review before production.
- Add network restrictions / private endpoints for Cosmos DB & OpenAI resources in production.
- Consider content filtering or moderation pipeline if exposed to untrusted end users.

---
## 📏 Token & Truncation Strategy
- Short-term context: last `k` messages only (`k=5`).
- Long-term store retains full history (until TTL expiry) enabling analytics or future summarization strategies.
- `ConversationMemory._truncate_if_needed` removes oldest messages if character length > `max_tokens` (a proxy; could be refined to genuine token counting with the existing `tiktoken` dependency).

Potential future enhancements:
- Summarize older parts of a conversation into a condensed memory slot.
- Introduce semantic search over past conversations.
- Implement true token-based truncation with model-specific encoders.

---
## 🚀 Deployment (High Level)
1. Provision Azure resources (Functions App + Storage + Cosmos DB + Azure OpenAI).
2. Configure Application Settings with all environment keys.
3. Deploy (e.g. via `func azure functionapp publish <APP_NAME>` or CI/CD).
4. Monitor Functions logs & Cosmos request units (RU) consumption.

---
## ❗ Troubleshooting
| Symptom | Likely Cause | Action |
|---------|--------------|--------|
| 404 error: container does not exist | Document container missing in `BDD_DocSearch` | Ensure ingestion pipeline created it. |
| Memory not persisted | Missing `user_id` or failing to create `user_<id>` container | Verify `COSMOS_DB_DATABASE_NAME` and account key. |
| Empty model response | Model deployment name mismatch | Confirm deployment names & API version. |
| High RU consumption | Large queries or container per-user overhead | Consider consolidating containers with a partition key strategy. |

---
## 🗺️ Roadmap Ideas
- Add REST endpoint to list a user's conversations.
- Add endpoint to fetch a specific conversation transcript.
- Implement conversation summarization & retrieval augmentation from past turns.
- Replace per-user container approach with single container partitioned on `user_id` (cost optimization) if needed.
- Add retry/backoff wrappers with granular exception handling.

---
## 📄 License
Add a suitable open-source license (e.g. MIT) to encourage contributions.

---
## 🤝 Contributing
Issues & pull requests welcome. Please redact secrets from logs in any provided traces.

---
## ✅ Quick Reference
| Action | Command |
|--------|---------|
| Install deps | `pip install -r requirements.txt` |
| Run local function | `func start` |
| New conversation (curl) | See example above with `memory_id=0` |
| Continue conversation | Use returned `memory_id` in next request |
| Run memory test script | `python tests/test_memory_fix.py` |

---
**Happy building!**
