# Architecture: Jupyter-Assistant

This document describes the internal architecture of **Jupyter-Assistant**: how the frontend and backend communicate, how notebook state is handled, how the LLM agent uses tool calling, and how proposed changes flow back to the UI.

> Scope: current implementation using FastAPI + WebSockets + OpenAI-compatible LLM APIs (OpenAI / Azure OpenAI / DeepInfra / OpenRouter).  
> Out of scope: notebook execution (this app edits notebooks; execution is expected in JupyterLab/Jupyter).

---

## 1. High-Level Goals

### 1.1 Goals
- Enable **safe cell-by-cell editing** of Jupyter notebooks (`.ipynb`) with LLM assistance.
- Use **tool calling** (function calling) so the model can:
  - inspect notebook content (`list_notebook_cells`, `get_multiple_cells`, etc.)
  - propose edits (`update_cell`)
  - search notebook (`search_notebook`)
  - use web tools (DuckDuckGo search, scraping, screenshots)
- Provide a UI that shows **diffs** and lets the user accept/reject changes explicitly.

### 1.2 Non-goals
- Executing notebook cells (not supported).
- Storing notebooks permanently on the server (current design keeps notebook state in memory).
- Multi-tenant authentication and authorization (not implemented; local dev oriented).

---

## 2. System Overview

### 2.1 Components

**Frontend (React / TypeScript)**
- Reads `.ipynb` from local disk (browser file input; works in Chrome/Safari with FileReader fallback)
- Renders notebook cells
- Lets users select cells as context
- Sends notebook state and chat requests via WebSocket
- Displays:
  - streaming assistant tokens
  - proposed changes as diffs
  - accept/reject workflow

**Backend (FastAPI + WebSockets)**
- Serves frontend static build (when present)
- WebSocket endpoint: `/ws`
- Health endpoint: `/health`
- Owns the in-memory notebook JSON
- Runs the “agent loop” (LLM requests + tool calls)
- Broadcasts streaming assistant messages and tool results to clients

**Agent**
- Maintains conversation state (`message_history`)
- Calls the LLM with tools enabled (`tools=[...]`, `tool_choice="auto"`)
- Parses streaming deltas (tokens + tool calls)
- Executes tools and feeds results back to the LLM
- Uses a bounded tool loop to prevent infinite tool recursion

**Tools**
- Pure Python functions exposed via the OpenAI tool schema
- Implement notebook queries and edits and web utilities
- `update_cell()` does not mutate immediately; it broadcasts `propose_changes` to the UI

**LLM Provider Layer (`src/llm/`)**
- Global provider selection from environment (`.env`)
- Supports:
  - `openai` (OpenAI)
  - `azure` (AzureOpenAI)
  - `deepinfra` (OpenAI-compatible base_url)
  - `openrouter` (OpenAI-compatible base_url)

---

## 3. Repository Layout (Key Files)

Backend:
- `src/agents/unified_server.py`
  - FastAPI app
  - WebSocket endpoint `/ws`
  - Mounts frontend build folder
  - Main loop: reads user_input from a queue and calls `agent.process_query(...)`
- `src/agents/web_server.py`
  - `ConnectionManager`: manages connected clients and notebook state
  - handles `notebook_opened` and `notebook_updated`
- `src/agents/agent.py`
  - LLM streaming logic
  - tool calling parsing + tool execution loop
- `src/agents/tools.py`
  - tool implementations + strict JSON schemas
  - `call_function()` dispatcher
- `src/agents/search_notebook.py`
  - semantic search (sentence-transformers)
  - keyword search
  - formatting results

LLM abstraction:
- `src/llm/settings.py`
  - reads environment configuration
- `src/llm/client_factory.py`
  - instantiates the correct client and returns correct model/deployment

Frontend:
- `frontend/src/App.tsx`
  - creates WebSocket connection
  - chat send path (constructs `<cell_i_type>` tags)
- `frontend/src/components/NotebookPanel.tsx`
  - open/save notebook
  - diff display and accept/reject changes
- `frontend/src/services/websocket.ts`
  - WebSocket service (URL derived from window.location, with override)

---

## 4. Runtime Architecture

### 4.1 Startup
1. `run.py` loads `.env` (for local runs) and starts `unified_server.main()`.
2. FastAPI app starts on port `8765`.
3. Frontend build is served at `/` (if present).
4. WebSocket endpoint is available at `/ws`.

### 4.2 Notebook State
- The backend stores the current notebook JSON in memory at:
  - `ConnectionManager.notebook_contents`
- The notebook is updated when:
  - frontend sends `notebook_opened`
  - frontend sends `notebook_updated`

> Limitation: This is a single-process in-memory store. A server restart loses state.

---

## 5. WebSocket Message Protocol

All messages are JSON objects with a `type` field. Below are the important ones.

### 5.1 Frontend → Backend

#### `notebook_opened`
Sent when user opens a `.ipynb` file.
```json
{
  "type": "notebook_opened",
  "path": "example.ipynb",
  "content": "{...stringified notebook json...}",
  "timestamp": "..."
}
```

#### `notebook_updated`
Sent when user saves changes (UI downloads the file and also notifies backend).
```json
{
  "type": "notebook_updated",
  "path": "example.ipynb",
  "content": "{...stringified notebook json...}",
  "timestamp": "..."
}
```

#### `user_input`
Sent when user asks a question / requests edits.
```json
{
  "type": "user_input",
  "message": "What is this cell about?",
  "selected_cells": "<cell_2_code>...</cell_2_code>",
  "timestamp": "..."
}
```

### 5.2 Backend → Frontend

#### `message`
Used for streaming assistant output and system messages.
```json
{
  "type": "message",
  "agent": "Assistant",
  "content": "partial streamed tokens ...",
  "timestamp": "..."
}
```

#### `propose_changes`
Sent when a tool proposes notebook changes (e.g., `update_cell()`).
```json
{
  "type": "propose_changes",
  "changes": [
    {
      "type": "update",
      "index": 3,
      "old_content": "...",
      "new_content": "...",
      "cell_type": "markdown"
    }
  ]
}
```

---

## 6. Agent + Tool Calling Loop

### 6.1 How the Agent Builds Context
When the user sends input, the agent constructs messages like:

- System prompt (`SYSTEM_MESSAGE_EDITOR`)
- Optional context message containing selected cells:
  - wrapped as `<cell_i_type> ... </cell_i_type>`
- User message (the instruction/question)

This ensures the model sees:
- the user request
- relevant cell content
- instructions to use tools when needed

### 6.2 Tool Calling Lifecycle
1. Agent calls the LLM with:
   - `tools=[...]`
   - `tool_choice="auto"`
   - `stream=True`
2. The LLM streams:
   - text tokens (assistant content)
   - tool call deltas (`delta.tool_calls`)
3. Agent collects tool call(s) and executes each tool via `call_function(name, args)`
4. Agent appends tool results as messages of role `"tool"`:
   ```json
   {
     "role": "tool",
     "tool_call_id": "...",
     "name": "get_multiple_cells",
     "content": "..."
   }
   ```
5. Agent calls the LLM again with the extended conversation so it can use the tool results.
6. Repeat until no more tool calls or max rounds reached.

### 6.3 Safety Bound
The agent loop is bounded (`counter < 10`) to prevent infinite cycles.

---

## 7. Proposed Changes Workflow (Diff-based Editing)

**Key idea:** tools do not “silently rewrite” your notebook.

Instead:
- `update_cell()` broadcasts `propose_changes`
- Frontend shows a diff (`DiffCell` + `ChangesSummary`)
- User accepts or rejects changes
- On save, frontend sends `notebook_updated` to backend

This design:
- makes notebook edits transparent
- avoids corrupted notebooks
- prevents unintended modifications

---

## 8. Tool Layer Design

### 8.1 Strict Schemas
Tools are defined with `"strict": true`. This has a major implication:

> The JSON schema for tool parameters must match the Python function signature defaults.

Example:
- If Python has `output_path: Optional[str] = None`, then schema should not require `output_path`.

This reduces tool-call failures and improves reliability across providers.

### 8.2 Notebook Tools
- `list_notebook_cells()` – summaries of each cell
- `get_cell_content(index)`
- `get_multiple_cells(cell_indices)`
- `update_cell(cell_index, content, cell_type='markdown')`
- `search_notebook(query, keywords?, top_k, min_score, match_all)`

### 8.3 Web Tools
- `search_with_retry(query, max_results=10, max_retries=3)` (DuckDuckGo)
- `scrape_websites(urls, max_concurrent=5)`
- `take_webpage_screenshot(...)` / `_sync(...)`

> Note: screenshot/scraping tools depend on Playwright; in Docker you may need to install browser binaries.

---

## 9. LLM Provider Layer

### 9.1 Global provider selection
Configured via `.env`:

```dotenv
LLM_PROVIDER=deepinfra|openai|azure|openrouter
LLM_MODEL=...
```

### 9.2 OpenAI-Compatible Providers
DeepInfra and OpenRouter use the OpenAI SDK with `base_url`.

```dotenv
OPENAI_BASE_URL=https://api.deepinfra.com/v1/openai
OPENAI_API_KEY=...
```

### 9.3 Azure OpenAI
Azure uses deployment names:
```dotenv
AZURE_OPENAI_ENDPOINT=https://<resource>.openai.azure.com/
AZURE_OPENAI_DEPLOYMENT=<deployment-name>
AZURE_OPENAI_API_KEY=...
AZURE_OPENAI_API_VERSION=...
```

### 9.4 Streaming + Tool Calling
The agent implementation assumes:
- streaming tokens via `delta.content`
- streaming tool call deltas via `delta.tool_calls`

DeepInfra has been validated to support streaming tool call deltas.

---

## 10. Concurrency & State Model (Current)

### 10.1 WebSockets
- `ConnectionManager` keeps a list of active connections.
- `broadcast(message)` sends to all connected clients.

### 10.2 Notebook State
- Stored globally inside `ConnectionManager.notebook_contents`
- There is not yet per-client notebook isolation.

### 10.3 Agent State
- Agent uses `self.message_history` for conversation continuity.
- Currently global to the server instance (not per client session).

> This is fine for single-user local development, but it is not multi-tenant safe.

---

## 11. Known Limitations / Risks

### 11.1 Multi-user mixing
Since notebook state + agent history are global:
- multiple browser clients could overwrite state or context

### 11.2 Persistence
No server-side persistence; state resets on restart.

### 11.3 Security hardening
- CORS is `*` for development
- No authentication
- Web scraping/screenshot tools can access arbitrary URLs

### 11.4 Heavy dependencies
- sentence-transformers model download on first use
- NLTK downloads (depending on summarization path)
- Playwright browser dependencies (if used)

---

## 12. Suggested Improvements (Roadmap)

### 12.1 Per-session state
Maintain notebook content and agent history per WebSocket connection:
- `manager.notebook_contents_by_client[client_id]`
- `agent_by_client[client_id]`

### 12.2 Tool compatibility layer
Some providers/models differ in streaming tool-call behavior. Add a fallback:
- stream content for UI
- if tool calls missing, do a non-stream request to fetch tool_calls reliably

### 12.3 Persistence layer
Optional notebook persistence:
- store notebook JSON in `/uploads` or a DB
- add notebook “projects” concept

### 12.4 AuthN/AuthZ
- token-based auth for websocket + API
- restrict scraping tools in production deployments

### 12.5 Observability
- structured logs (JSON logs)
- request tracing
- better error surfacing in UI

---

## 13. Diagrams

### 13.1 High-level sequence (Notebook open + chat)

```mermaid
sequenceDiagram
  autonumber
  participant UI as Frontend (React)
  participant WS as WebSocket (/ws)
  participant CM as ConnectionManager
  participant AG as Agent
  participant LLM as LLM Provider
  participant T as Tools

  UI->>WS: notebook_opened {content}
  WS->>CM: handle_notebook_opened()
  CM-->>CM: notebook_contents = parsed JSON

  UI->>WS: user_input {message, selected_cells}
  WS-->>AG: enqueue query
  AG->>LLM: chat.completions.create(stream=true, tools=...)
  LLM-->>AG: streamed tokens + tool_call deltas
  AG->>T: call_function(tool_name, args)
  T-->>AG: tool result
  AG->>LLM: follow-up completion with tool result
  LLM-->>AG: final answer tokens
  AG-->>UI: broadcast "message" (streamed)
```

### 13.2 Proposed changes flow (Diff/Accept/Save)

```mermaid
sequenceDiagram
  autonumber
  participant UI as Frontend
  participant AG as Agent
  participant T as update_cell tool
  participant CM as ConnectionManager

  AG->>T: update_cell(index, content)
  T->>CM: broadcast propose_changes
  CM-->>UI: propose_changes (diff shown)
  UI->>UI: user accepts change locally
  UI->>CM: notebook_updated (on save)
  CM-->>CM: notebook_contents updated
```

---

## 14. Message Payload Examples (Reference)

### 14.1 Selected cells formatting
Frontend sends selected cells as a string:

```text
<cell_2_code>
print("hello")
</cell_2_code>

<cell_5_markdown>
## Some text
</cell_5_markdown>
```

This is consumed by the agent as context.

### 14.2 Tool execution messages in conversation
When tools are used, the agent appends:

- assistant tool call(s)
- tool result(s)
- next assistant completion

This is standard OpenAI-compatible tool calling.

---

## 15. Deployment Notes

### 15.1 Docker
The Docker image builds frontend in a Node build stage and copies the build into the Python image.

### 15.2 Provider DNS
Azure endpoints must resolve via DNS. If the endpoint hostname is not resolvable from your machine/container, the SDK will fail with connection errors.

DeepInfra works via:
- `OPENAI_BASE_URL=https://api.deepinfra.com/v1/openai`