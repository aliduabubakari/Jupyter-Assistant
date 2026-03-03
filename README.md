# Jupyter-Assistant

A web-based Jupyter Notebook editor inspired by tools like Cursor—built to help you **review and edit notebooks cell-by-cell** with the assistance of a tool-using LLM agent.

Unlike typical notebook experiences, Jupyter-Assistant focuses on **editing notebook JSON safely** (cell-by-cell) rather than executing code. It supports **LLM tool calling** for tasks like:

- searching within the notebook
- retrieving cell content
- proposing edits to cells
- web search, web scraping
- website screenshots

The UI shows proposed diffs and lets you apply changes with a click.

---

## Demo

See the original demo video:

[![Jupyter-Assistant Demo](https://img.youtube.com/vi/WVLLtWDX8tE/0.jpg)](https://www.youtube.com/watch?v=WVLLtWDX8tE)

---

## Why this exists

Jupyter notebooks (`.ipynb`) are JSON documents. Traditional LLM-driven editors often struggle with them because:

- editing raw JSON is error-prone
- a single missing bracket can corrupt the notebook
- “large context” notebook editing is inefficient

Jupyter-Assistant solves this by letting the model operate at the **cell level** using explicit tools (get cell content, update cell content, search notebook, etc.), and by presenting notebook diffs clearly before applying them.

---

## Key Features

### Notebook Editing (Safe / Cell-level)
- Open `.ipynb` files locally in the browser
- View and edit cells (code + markdown)
- Select cells to provide context to the assistant
- Apply model-proposed edits with a click via a diff UI

### Tool-Using Agent (Function Calling)
The assistant can call tools to:
- list notebook cells with summaries
- retrieve one or multiple cells
- propose a cell update (diff shown in UI)
- semantic + keyword search within the notebook
- run DuckDuckGo searches
- scrape websites
- take webpage screenshots (Playwright)

### Multi-LLM Support (Global Provider Selection)
You can select one provider globally via `.env`:

- **OpenAI** (default OpenAI endpoint)
- **Azure OpenAI** (`AzureOpenAI`, deployment-based)
- **DeepInfra** (OpenAI-compatible endpoint + function calling + streaming)
- **OpenRouter** (OpenAI-compatible gateway)

> Note: Anthropic support requires a separate adapter because their SDK is not OpenAI-chat-completions compatible. The current architecture is optimized for OpenAI-compatible providers.

---

## Tech Stack

### Frontend
- React + TypeScript
- WebSocket connection to backend
- Notebook diff UI for proposed changes

### Backend
- FastAPI (serves frontend + health endpoint)
- WebSockets (real-time bidirectional messaging)
- OpenAI Python SDK (used for OpenAI-compatible providers + AzureOpenAI)
- Tool calling + streaming support
- Notebook semantic search via `sentence-transformers`

---

## Architecture Overview

### Components
- **Frontend (React UI)**
  - opens `.ipynb` locally
  - renders cells
  - sends notebook content + user queries to backend over WebSocket
  - displays assistant messages and proposed changes

- **Backend (FastAPI + WebSocket)**
  - serves the React build (`/`)
  - exposes WebSocket endpoint (`/ws`)
  - maintains notebook content in-memory (per server instance)
  - runs the agent loop (LLM streaming + tool calls)
  - broadcasts messages to connected clients

- **Agent**
  - maintains conversation state (`message_history`)
  - calls LLM with `tools=[...]` and `tool_choice="auto"`
  - executes tool calls locally (Python functions)
  - emits tool results back into the conversation
  - continues until completion (bounded tool loop)

---

## Data Flow (End-to-End)

### 1) Open notebook
1. User clicks **Open** in the UI and selects a `.ipynb`.
2. Frontend reads it, parses JSON, validates `cells`.
3. Frontend sends:
   ```json
   {
     "type": "notebook_opened",
     "path": "example.ipynb",
     "content": "{...json...}"
   }
   ```
4. Backend stores notebook JSON in memory.

### 2) Ask assistant a question / request an edit
1. User selects cells and sends a message.
2. Frontend sends:
   ```json
   {
     "type": "user_input",
     "message": "Refactor cell 2 ...",
     "selected_cells": "<cell_2_code>...</cell_2_code>"
   }
   ```
3. Backend calls LLM in streaming mode with:
   - system prompt
   - selected cell context
   - user request
   - tool definitions

### 3) Tool calling
If the model decides it needs data or wants to edit:
- It calls tools like:
  - `get_multiple_cells`
  - `list_notebook_cells`
  - `update_cell`

Backend executes the tool and appends a `role="tool"` message into the conversation.

### 4) Propose changes to frontend
When `update_cell(...)` runs, it does not mutate the notebook directly. Instead it broadcasts:

```json
{
  "type": "propose_changes",
  "changes": [
    {
      "type": "update",
      "index": 2,
      "old_content": "...",
      "new_content": "...",
      "cell_type": "code"
    }
  ]
}
```

Frontend displays the diff and lets the user accept or reject.

### 5) Save notebook
When the user saves, the UI downloads an updated `.ipynb` and also notifies backend:

```json
{
  "type": "notebook_updated",
  "content": "{...updated json...}"
}
```

---

## Project Structure

High-level layout:

```
.
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── run.py
├── frontend/
│   ├── src/
│   └── package.json
└── src/
    ├── agents/
    │   ├── unified_server.py        # FastAPI + WS + static hosting
    │   ├── agent.py                 # LLM loop (stream + tools)
    │   ├── tools.py                 # tool implementations + schemas
    │   ├── web_server.py            # ConnectionManager for websocket clients
    │   ├── search_notebook.py       # semantic + keyword notebook search
    │   └── ...
    └── llm/
        ├── settings.py              # .env settings
        └── client_factory.py        # provider selection + client creation
```

---

## Setup

### Prerequisites
- Docker + Docker Compose
- (Optional) Node 18+ and Python 3.12+ for local development without Docker

---

## Running with Docker (recommended)

### 1) Create a `.env`

Create a local `.env` file in project root (do not commit it).

#### DeepInfra example
```dotenv
LLM_PROVIDER=deepinfra
OPENAI_API_KEY=YOUR_DEEPINFRA_TOKEN
OPENAI_BASE_URL=https://api.deepinfra.com/v1/openai
LLM_MODEL=Qwen/Qwen2.5-72B-Instruct
LLM_TEMPERATURE=0.2
LLM_MAX_TOKENS=2048
```

#### OpenAI example
```dotenv
LLM_PROVIDER=openai
OPENAI_API_KEY=YOUR_OPENAI_KEY
LLM_MODEL=gpt-4o
LLM_TEMPERATURE=0.2
LLM_MAX_TOKENS=2048
```

#### Azure OpenAI example
```dotenv
LLM_PROVIDER=azure
AZURE_OPENAI_ENDPOINT=https://YOUR_RESOURCE.openai.azure.com/
AZURE_OPENAI_API_KEY=YOUR_AZURE_KEY
AZURE_OPENAI_API_VERSION=2024-12-01-preview
AZURE_OPENAI_DEPLOYMENT=gpt-5-mini

LLM_MODEL=gpt-5-mini
LLM_MAX_TOKENS=2048
```

> Azure note: Azure uses a *deployment name* in the `model` field.  
> Also some models (e.g. GPT-5 family) may require `temperature=0.0` and may use `max_completion_tokens` instead of `max_tokens` depending on provider behavior. The backend includes compatibility logic for GPT-5-like models.

### 2) Build & run
```bash
docker compose up --build
```

### 3) Open the app
- UI: http://localhost:8765
- WebSocket: ws://localhost:8765/ws
- Health check: http://localhost:8765/health

---

## Running locally (without Docker)

### Backend
```bash
python -m venv .venv
source .venv/bin/activate

pip install -r requirements.txt
python run.py
```

### Frontend
```bash
cd frontend
npm install
npm start
```

If running frontend separately, you may set a WebSocket URL override:

```bash
export REACT_APP_WS_URL=ws://localhost:8765/ws
```

---

## LLM Provider Configuration

Provider selection is global via:

```dotenv
LLM_PROVIDER=openai|azure|deepinfra|openrouter
```

### OpenAI-compatible providers (DeepInfra / OpenRouter)
These use the OpenAI Python SDK but with a custom base URL:

```dotenv
OPENAI_BASE_URL=https://api.deepinfra.com/v1/openai
OPENAI_API_KEY=...
```

### Azure OpenAI
Uses `AzureOpenAI` client:

```dotenv
AZURE_OPENAI_ENDPOINT=...
AZURE_OPENAI_API_KEY=...
AZURE_OPENAI_API_VERSION=...
AZURE_OPENAI_DEPLOYMENT=...
```

---

## Tool Calling

Tools are defined in `src/agents/tools.py` with strict JSON schemas (`strict: true`).

Available tools include:
- `list_notebook_cells`
- `get_cell_content`
- `get_multiple_cells`
- `update_cell`
- `search_notebook` (semantic + keyword)
- `search_with_retry` (DuckDuckGo)
- `scrape_websites`
- `take_webpage_screenshot` / `_sync`

### Important: Playwright in Docker
If you plan to use screenshot/scraping tools inside Docker, you may need browser binaries installed. A typical approach:

```dockerfile
RUN python -m playwright install --with-deps chromium
```

This increases image size.

---

## Browser Support Notes

- Chrome works well for notebook open/save flows.
- Safari can be stricter around file reading APIs; the frontend implements a cross-browser file input approach, but if you see issues, check the browser console logs.

---

## Troubleshooting

### “Connection error” when calling Azure
If `curl https://<resource>.openai.azure.com/` fails with:
```
Could not resolve host
```
Then DNS/networking is the issue (wrong endpoint, private endpoint, or restricted DNS). No code change will fix that until DNS resolves.

### Tool calls failing with “Invalid arguments”
Tool schemas are strict. If you modify Python tool function signatures, update the corresponding JSON schema in `tools = [...]` to match defaults and optional parameters.

### First-time run is slow
- `sentence-transformers` will download embedding models on first use
- NLTK resources may download on demand

---

## Security Notes

- Do **not** commit `.env`.
- If deploying beyond local dev:
  - restrict CORS
  - add authentication
  - consider isolating web scraping tools
  - consider rate limiting and logging controls

---

## Contributing

Typical workflow:
```bash
git checkout -b feat/your-change
# make changes
git commit -am "..."
git push origin feat/your-change
```

## Architecture
For a deeper technical overview of components, message flow, and the tool-calling loop, see:

- [docs/architecture.md](docs/architecture.md)

---

## License

MIT License (see `LICENSE`).