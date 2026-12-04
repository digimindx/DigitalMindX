# DigitalMindX Technical Reference

Every file, class and function in the project, with the details you need to modify the code yourself.

## 1. Project map

```
DigitalMindX/
├── main.py                  (299 lines) entry point: config, approval prompt, interactive loop
├── classes/
│   ├── __init__.py          (empty) makes the folder a Python package
│   ├── agent.py             (542 lines) the core: model calls, tool loop, memory
│   ├── Executer.py          (123 lines) OS command execution + system info
│   ├── filemanager.py       (176 lines) 5 sandboxed file tools
│   ├── searchweb.py         (47 lines)  DuckDuckGo web search
│   └── webscrapper.py       (74 lines)  fetch and extract web page text
├── requirements.txt         pinned dependencies
├── DigitalMindX.spec        PyInstaller recipe for a single executable
├── .gitignore
├── README.md / README_AR.md
├── USER_GUIDE_EN.md / USER_GUIDE_AR.md
└── TECHNICAL_EN.md / TECHNICAL_AR.md
```

Folders created at runtime, never committed:

```
<your home>/.digitalmindx/config.json        global config
<working folder>/workspace/                  file-tool sandbox
<working folder>/.digitalmindx/chats/        per-folder memory
<working folder>/.digitalmindx/settings/     per-folder config overrides
```

## 2. The architecture in one idea

The core is interface-independent. `classes/agent.py` never prints a prompt and never calls `input()`. Everything user-facing (the console loop, the approval question) lives in `main.py`. The two sides meet through constructor parameters, so a future desktop UI can reuse `Agent` unchanged and supply its own approval dialog.

Every capability is a "manager" class that exposes two properties:

| Property | Contents |
|---|---|
| `schemas` | List of OpenAI function-calling schemas describing the tools to the model |
| `tools` | Dictionary mapping tool name to the callable that actually runs |

`Agent.__init__` aggregates the schemas and tools of every manager it receives. Adding a capability means writing one class and adding it to one list in `main.py`. Nothing else changes.

## 3. Request lifecycle

1. `main.py` reads your input. Slash commands are handled locally; anything else goes to `Agent.run(prompt)`.
2. `Agent.run` appends the user message to `self.messages` and starts the tool loop (at most `max_turns` rounds, default 8).
3. Each round calls `_call_model`, which sends the message list trimmed to `CONTEXT_BUDGET_TOKENS` plus all tool schemas to the server.
4. If the reply has no tool calls, its text is the answer. Memory is saved and the text returns to `main.py`.
5. If the reply requests tools, `_execute_tool_call` runs each one: parse and validate the JSON arguments, ask the approval callback first for dangerous tools, run the callable, append the result as a `tool` message. The loop then calls the model again with the results.
6. The loop stops early if the exact same call (name plus arguments) appears 3 times in a row, and stops at `max_turns` with a message that the work is saved.
7. After every finished request, `save_memory` writes both memory files.

## 4. main.py in detail

### DEFAULT_CONFIG (line 12)

Dictionary with the ten config keys: `URL` (`http://localhost:1234/v1`), `API` (`lm-studio`), `AUTO_APPROVE` (`false`), `MAX_TURNS` (`8`), `REQUEST_TIMEOUT` (`180` seconds), `CONTEXT_BUDGET_TOKENS` (`6000`, estimated), `SHOW_TRIM_NOTICE` (`false`), `CLEAN_OUTPUT` (`true`), `SHOW_TIMING` (`true`) and `MODEL` (empty, meaning auto-detect). Both config loaders fall back to it.

### load_or_create_config() (line 41)

Reads `~/.digitalmindx/config.json`. Creates it with defaults when missing, backfills any key the user deleted, and backs up a corrupted file to `config.json.bak` before rewriting defaults. Returns a config dictionary.

### load_folder_settings(folder) (line 93)

Reads `<folder>/.digitalmindx/settings/settings.json`. Creates the folder and a stub file (with a `_README` key explaining the format) when missing. Returns a dictionary of overrides, empty when there is nothing to override. In the startup sequence, `config.update(load_folder_settings("."))` applies the folder values over the global ones.

### print_intro() (line 119)

Clears the screen and prints the banner box.

### showHelp() (line 136)

Prints the slash-command table.

### approval_gate(tool_name, tool_args) (line 165)

The approval callback passed to `Agent`. Skipped entirely when `AUTO_APPROVE` is on or the user chose "always" this session. Otherwise prints the exact command, adds a warning line when `Executer.is_dangerous` matches, and loops until the user answers y, n or a. Returns True to allow execution.

### timing_printer(event) (line 190)

The frontend half of the core's timing events: prints one line per tool call when `SHOW_TIMING` is on. Passed to `Agent` as `timing_callback`.

### The interactive loop (from line 230)

Reads input with `input("->> ")`, routes slash commands, and sends everything else to `agent.run(prompt)`. `KeyboardInterrupt` and `EOFError` exit cleanly; an interrupt during `agent.run` keeps the saved history and returns to the prompt; any other exception prints an error instead of ending the session. The `/command` branch runs the command through `Executer.execute_command` directly and then calls `agent.record_direct_command` so the run appears in history. When the request finishes, `main.py` prints the total, model and tool seconds from `agent.last_run_stats`.

## 5. classes/agent.py: class Agent

### Console cleanup helpers (lines 11-67)

Four small helpers (`_split_table_row`, `_is_table_row`, `_is_separator_row`, `_table_block_to_dash_list`) are used only by `clean_for_console`. `clean_for_console(text)` (line 45) turns HTML `<br>` tags into real line breaks and unfolds any markdown table the model still emits into a dash list, using the header row as labels. `Agent.run` applies it to the final answer when `clean_output` is on; the stored history keeps the original text.

### Class attribute DEFAULT_DANGEROUS_TOOLS (line 87)

Set of tool names that always pass through the approval callback: `{"execute_command"}`. Overridable per instance through the `dangerous_tools` constructor parameter.

### Class attribute CHARS_PER_TOKEN (line 90)

Rough characters-per-token estimate used by `_estimate_tokens`; good enough for English and code.

### __init__(base_url, api_key, managers, workspace_path="./workspace", memory_dir=None, max_turns=8, approval_callback=None, dangerous_tools=None, request_timeout=180, context_budget_tokens=6000, model="", show_trim_notice=False, clean_output=True, timing_callback=None) (line 92)

Creates the OpenAI client with the request timeout and a single retry, aggregates `schemas` and `tools` from the managers, creates the workspace folder, resolves the memory directory, builds the system prompt, calls `load_memory`, refreshes the system prompt and drops an unfinished tail. When `memory_dir` is omitted, memory goes to `<workspace's parent>/.digitalmindx/chats/`, which keeps it reachable per folder but outside the sandbox.

### _drop_unfinished_tail() (line 164)

Removes a half-finished tool turn left by an interrupted run: trailing `tool` messages, and an assistant message whose tool calls have no results. Called at the end of `__init__`, and saves memory when it drops anything.

### _build_system_prompt() (line 185)

Builds the system prompt with today's date, the tool rules (call `get_system_info` before any OS command, stay inside the workspace, never read or write the memory files) and the console formatting rules (no markdown tables, no `<br>`).

### _refresh_system_prompt() (line 198)

Replaces the stored system prompt with a fresh one after memory is loaded, so the date is current even when the history came from an older session.

### load_memory() (line 209)

Loads `chat_history.json` when present. Otherwise attempts a one-time migration from the legacy format (a JSON block inside `workspace/chat_history.md`), saving immediately in the new layout when that succeeds and removing the old file. Any parse problem falls back to a fresh history with a printed warning, never a crash.

### save_memory() (line 250)

Writes two files: `chat_history.json` (the exact `self.messages` list, the source of truth) and `chat_history.md` (a regenerated human-readable view). The two writes are independent, so a failure in one is reported without losing the other.

### clear_memory() (line 273)

Keeps only the system prompt, saves, returns a confirmation string.

### record_direct_command(command, output) (line 279)

Appends a `/command` run as a user message plus an assistant message and saves. Called from `main.py` after every direct execution.

### search_history(query) (line 288)

Case-insensitive substring search over `self.messages`. Returns numbered matches, each truncated to 300 characters, or a no-match message.

### _clean_message(message) (line 312)

Converts the SDK's response object into a plain dictionary, preserving `tool_calls` (id, type, function name, arguments) when present. Private helper.

### _estimate_tokens(messages) (line 332)

Cheap estimate over a message list: content and tool-call arguments divided by `CHARS_PER_TOKEN`, plus a small per-message overhead.

### _trim_messages_for_context() (line 341)

Returns the list actually sent to the server: the system prompt plus the newest messages that fit `context_budget_tokens`. Older messages are left out of that request, never deleted. Orphan tool results, and a leading assistant message whose tool calls lost their results, are dropped so the API contract still holds.

### _resolve_model() (line 378)

Picks the model name: the first model the server reports through `/models`, else `local-model`. On a failed call the name stays unset and the next request tries again.

### check_server() (line 391)

Startup reachability check: one readable line with the URL and the model in use, or a clear message when the server answers with no loaded models or is not reachable at all. Called once from `main.py`.

### _call_model() (line 408)

The only place that talks to the server: `client.chat.completions.create` with the detected model name (falling back to `local-model`), the trimmed message list, all schemas, and `tool_choice="auto"`. A timeout prints the timeout message, any other error prints the connection error, and the method returns None so the caller can answer gracefully.

### _execute_tool_call(tool_call) (line 429)

Runs one requested tool. In order: parse the JSON arguments (invalid JSON becomes an error message fed back to the model, which usually self-corrects on the next round); reject unknown tool names; for dangerous tools call `approval_callback` and turn a refusal into a tool result telling the model not to retry; run the callable, converting wrong-argument TypeErrors and any other exception into error strings. It always returns a string, so the loop never dies on a bad call.

### _emit_timing(event) (line 467)

Sends a timing event to the frontend callback. A frontend error is swallowed, so it can never break the loop.

### run(user_prompt) (line 475)

The agentic loop described in section 3. Appends the user message, loops up to `max_turns` rounds, tracks recent (name, arguments) pairs for loop detection, saves memory before every exit path, and always returns a displayable string: the model's answer, an outage message, a loop-stop message, or a turn-limit message. It also measures model time and tool time, emits a timing event per tool call, and fills `last_run_stats` for the frontend.

## 6. classes/Executer.py: class Executer

### DANGEROUS_PATTERNS (line 20)

Regular expressions matching obviously destructive commands: recursive/forced deletion on absolute or home paths, Windows recursive or forced delete, drive formatting, `mkfs`, raw disk writes with `dd`, power commands, the fork bomb, registry deletion, boot and disk tools, firewall changes. Used only to add a warning line to the approval prompt.

### get_system_info() (line 34)

Returns OS, platform, architecture and current directory as a formatted string. Exposed as a tool; the system prompt instructs the model to call it before running OS commands.

### is_dangerous(command) (line 47)

True when the command matches any pattern in `DANGEROUS_PATTERNS`. Called by `approval_gate` in `main.py`.

### execute_command(command, timeout=10) (line 52)

Runs the command through the system shell with captured output and a timeout. Returns a formatted result: success with stdout, failure with return code and stderr, timeout notice, or exception text. `errors='replace'` keeps undecodable output from raising.

### schemas / tools (lines 80, 119)

The manager contract: schemas for `get_system_info` and `execute_command`, and the name-to-callable dictionary.

## 7. classes/filemanager.py: class FileManager

### __init__(workspace_path="./workspace") (line 9)

Stores the absolute sandbox path and creates it.

### _ensure_safe_path(file_path) (line 13)

Joins the requested relative path to the sandbox, resolves it, and verifies with `os.path.commonpath` that the result is still inside. Raises ValueError on traversal attempts like `../../`. Every file tool calls this first.

### create_file / read_file / edit_file / delete_file / list_files (lines 21, 37, 47, 58, 68)

The five file tools. `create_file` refuses to overwrite and creates parent folders; `edit_file` requires the file to exist; `list_files` marks directories and files. All return human-readable result strings that go straight back to the model.

### schemas / tools (lines 91, 168)

The manager contract for the five tools.

## 8. classes/searchweb.py: class SearchManager

### web_search(lookingfor) (line 10)

Static method. Runs a DuckDuckGo text search through the `ddgs` package, formats up to 5 results as title, URL and snippet blocks. Exceptions become an error string.

### schemas / tools (lines 29, 46)

The manager contract for the `web_search` tool.

## 9. classes/webscrapper.py: class WebScraper

### read_url(url, max_length=6000) (line 13)

Adds `https://` when missing, fetches with a browser User-Agent and a 15-second timeout, strips script/style/navigation elements with BeautifulSoup, and returns the remaining text truncated to `max_length` characters with a truncation notice. Each failure type (HTTP, connection, timeout, other) returns its own readable message.

### schemas / tools (lines 54, 74)

The manager contract for the `read_url` tool.

## 10. The 9 tools at a glance

| Tool | Manager | Approval |
|---|---|---|
| `get_system_info` | Executer | no |
| `execute_command` | Executer | yes, always |
| `create_file` | FileManager | no (sandboxed) |
| `read_file` | FileManager | no (sandboxed) |
| `edit_file` | FileManager | no (sandboxed) |
| `delete_file` | FileManager | no (sandboxed) |
| `list_files` | FileManager | no (sandboxed) |
| `web_search` | SearchManager | no |
| `read_url` | WebScraper | no |

## 11. Memory format

`chat_history.json` holds the raw message list exactly as sent to the API: system, user, assistant (with optional `tool_calls`), and tool messages. Keep that in mind when editing by hand: a `tool` message must follow the assistant message that requested it and carry its `tool_call_id`, or the next API call fails.

`chat_history.md` is generated from the same list and is never read back. Editing it changes nothing.

## 12. Configuration resolution

Effective config = `DEFAULT_CONFIG`, updated by `~/.digitalmindx/config.json`, updated by `<folder>/.digitalmindx/settings/settings.json`. Later sources win. Nothing is validated beyond key presence, plus integer parsing for `MAX_TURNS`, `REQUEST_TIMEOUT` and `CONTEXT_BUDGET_TOKENS`, each falling back to its default when the value cannot be read as an integer.

## 13. Adding a new tool

1. Create a class in `classes/` with the methods you want to expose.
2. Add a `schemas` property returning one OpenAI function schema per method.
3. Add a `tools` property mapping each schema name to its method.
4. In `main.py`, instantiate it and add it to the `managers` list passed to `Agent`.

The agent loop, approval plumbing and history recording need no changes. If the new tool can damage the system, add its name to `dangerous_tools` when constructing the Agent so it passes through the approval callback.

## 14. Security model and its limits

- File tools are confined to the workspace by path resolution, which is real enforcement.
- OS commands are gated by the approval callback, which is real enforcement as long as `AUTO_APPROVE` stays off.
- The destructive-pattern list only decorates the prompt; never treat it as a filter.
- Content fetched by `web_search` and `read_url` enters the model's context as data. A hostile page can try to talk the model into running commands, which is exactly why the approval prompt shows you the exact command. Read it before answering.
- The system prompt's rules (call `get_system_info` first, stay in the workspace) are instructions to the model, not enforcement. The enforcement lives in `_ensure_safe_path` and the approval gate.
