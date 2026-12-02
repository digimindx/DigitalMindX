import json
import os
import re
import time
from datetime import datetime
from openai import OpenAI

# ==========================================
# 🧹 CONSOLE OUTPUT CLEANUP
# ==========================================
def _split_table_row(line: str) -> list:
    """Splits a markdown table row into trimmed cells."""
    return [cell.strip() for cell in line.strip().strip('|').split('|')]


def _is_table_row(line: str) -> bool:
    s = line.strip()
    return s.startswith('|') and s.count('|') >= 2


def _is_separator_row(line: str) -> bool:
    # The | --- | --- | row under a markdown table header
    cells = _split_table_row(line)
    return bool(cells) and all(cell and set(cell) <= set('-: ') for cell in cells)


def _table_block_to_dash_list(block: list) -> list:
    """Converts markdown table lines to dash-list lines, using the header as labels."""
    rows = [_split_table_row(line) for line in block if not _is_separator_row(line)]
    if not rows:
        return block
    header = rows[0]
    if len(rows) == 1:
        return ["- " + ", ".join(header)]
    out = []
    for row in rows[1:]:
        parts = []
        for idx, cell in enumerate(row):
            label = header[idx] if idx < len(header) and header[idx] else f"Column {idx + 1}"
            parts.append(f"{label}: {cell}")
        out.append("- " + ", ".join(parts))
    return out


def clean_for_console(text: str) -> str:
    """Light cleanup so model replies read well in a plain terminal.

    Turns HTML <br> tags into real line breaks and unfolds any markdown table
    the model still emits into a dash list. Everything else passes through.
    """
    if not text:
        return text
    text = re.sub(r'(?i)<br\s*/?>', '\n', text)
    lines = text.split('\n')
    out = []
    i = 0
    while i < len(lines):
        if _is_table_row(lines[i]):
            block = []
            while i < len(lines) and _is_table_row(lines[i]):
                block.append(lines[i])
                i += 1
            out.extend(_table_block_to_dash_list(block))
        else:
            out.append(lines[i])
            i += 1
    return '\n'.join(out)

# ==========================================
# 🤖 AGENT RUNNER
# ==========================================
class Agent:
    """Orchestrates the LLM, manages tool registration, and handles the conversation loop with persistent memory.

    Memory layout (per folder where DigitalMindX is launched):
        .digitalmindx/chats/chat_history.json  -> machine-readable history (source of truth)
        .digitalmindx/chats/chat_history.md    -> human-readable view, regenerated on every save

    This mirrors the planned desktop app layout: a working folder holding a
    chats folder and a settings folder, reloaded every time the folder opens.

    Both live OUTSIDE the './workspace' sandbox, so the model's file tools
    cannot read, overwrite or delete its own memory.
    """

    # Tools that always require user approval before running (unless auto-approve is on).
    DEFAULT_DANGEROUS_TOOLS = {"execute_command"}

    # Rough estimate for English/code text; good enough for budgeting.
    CHARS_PER_TOKEN = 4

    def __init__(self, base_url: str, api_key: str, managers: list, workspace_path: str = "./workspace",
                 memory_dir: str = None, max_turns: int = 8, approval_callback=None,
                 dangerous_tools: set = None, request_timeout: int = 180,
                 context_budget_tokens: int = 6000, model: str = "",
                 show_trim_notice: bool = False, clean_output: bool = True,
                 timing_callback=None):
        # Explicit timeout and a single retry: the SDK default (600s read, 2 retries)
        # can leave the CLI silent for ~30 minutes when the local server stalls.
        self.request_timeout = request_timeout
        # Upper bound on tokens sent per request. Small local models (e.g. 1.7B with
        # a 4k-32k window) stall or lose track when the migrated history overflows
        # the server-side context. Trimming here bounds what is SENT; the full
        # history always stays in the memory files.
        self.context_budget_tokens = context_budget_tokens
        # Off by default: a notice after every model call is noise. Turn it on
        # via the SHOW_TRIM_NOTICE config key when debugging context trimming.
        self.show_trim_notice = show_trim_notice
        # On by default: model replies get a light console cleanup (<br> tags
        # become line breaks, markdown tables become dash lists). CLEAN_OUTPUT
        # in the config turns it off to show the raw model output.
        self.clean_output = clean_output
        # Frontend hook for live timing events (e.g. a console printer). The
        # core never prints timings itself; run() fills last_run_stats and the
        # frontend decides what to display.
        self.timing_callback = timing_callback
        self.last_run_stats = None
        self.base_url = base_url
        # Model name sent with each request. Empty means auto-detect: the first
        # model the server reports via /models is used, falling back to
        # "local-model" (what LM Studio accepts regardless). Resolved lazily so a
        # server that is still starting up does not lock in a wrong name.
        self.model = model or None
        self.client = OpenAI(base_url=base_url, api_key=api_key,
                             timeout=request_timeout, max_retries=1)
        self.managers = managers
        self.max_turns = max_turns
        self.approval_callback = approval_callback
        self.dangerous_tools = set(dangerous_tools) if dangerous_tools else set(self.DEFAULT_DANGEROUS_TOOLS)

        # Aggregate all schemas and tools from registered managers
        self.tools_schemas = []
        self.available_tools = {}

        for manager in self.managers:
            self.tools_schemas.extend(manager.schemas)
            self.available_tools.update(manager.tools)

        # 🌟 Setup Workspace (tool sandbox) and Memory directory (outside the sandbox)
        self.workspace_path = os.path.abspath(workspace_path)
        os.makedirs(self.workspace_path, exist_ok=True)

        if memory_dir:
            self.memory_dir = os.path.abspath(memory_dir)
        else:
            # Sibling of the workspace: per-folder memory the file tools cannot reach.
            # Layout: <working folder>/.digitalmindx/chats/ (settings/ sits beside it).
            self.memory_dir = os.path.abspath(os.path.join(self.workspace_path, os.pardir, ".digitalmindx", "chats"))
        os.makedirs(self.memory_dir, exist_ok=True)

        self.memory_json_file = os.path.join(self.memory_dir, "chat_history.json")
        self.memory_md_file = os.path.join(self.memory_dir, "chat_history.md")
        self.legacy_memory_file = os.path.join(self.workspace_path, "chat_history.md")

        # Initialize conversation memory with the system prompt
        self.messages = [{"role": "system", "content": self._build_system_prompt()}]

        # Load previous memory on startup, then refresh the system prompt so the
        # date and rules are current even when the history came from an older session.
        self.load_memory()
        self._refresh_system_prompt()
        self._drop_unfinished_tail()

    def _drop_unfinished_tail(self):
        """Removes a half-finished tool-call turn left by an interrupted run.

        If the previous session was cut (Ctrl+C, crash, timeout) while tools were
        running, the history can end with tool results or an assistant message
        whose tool calls have no results yet. Sent back to the API, that sequence
        is invalid or makes the model resume work nobody asked for. The complete
        turns before it are kept.
        """
        dropped = 0
        while len(self.messages) > 1:
            last = self.messages[-1]
            if last.get('role') == 'tool' or (last.get('role') == 'assistant' and last.get('tool_calls')):
                self.messages.pop()
                dropped += 1
            else:
                break
        if dropped:
            self.save_memory()
            print(f"🧹 Removed {dropped} unfinished message(s) left by an interrupted run. Previous work is still in the history above them.")

    def _build_system_prompt(self) -> str:
        """Builds the system prompt, including today's date and console formatting rules."""
        today = datetime.now().strftime("%A, %B %d, %Y")
        return ("Your name is DigitalMindX and you are a helpful AI Cyber Security Engineer equipped with web search, file management, web scraping, and OS execution tools. "
                "All file operations are strictly restricted to the './workspace' directory. "
                "CRITICAL RULE: Before executing ANY OS commands using execute_command, you MUST FIRST use the get_system_info tool to check the current Operating System. "
                "This ensures you use the correct commands for the specific OS (e.g., use 'dir' for Windows, 'ls' for Linux/macOS). "
                "Always use available tools when precise calculations, external info, or file actions are needed. "
                "Conversation memory is saved automatically outside the workspace; never read or write chat history files yourself. "
                f"Today's date is {today}; use it whenever you date or timestamp an answer. "
                "Your answers are printed in a plain text console: never use markdown tables or HTML tags such as <br>; "
                "write short plain paragraphs or simple dash lists instead.")

    def _refresh_system_prompt(self):
        """Replaces the stored system prompt with a fresh one, keeping the date current across sessions."""
        prompt = self._build_system_prompt()
        if self.messages and self.messages[0].get('role') == 'system':
            self.messages[0]['content'] = prompt
        else:
            self.messages.insert(0, {"role": "system", "content": prompt})

    # ==========================================
    # 💾 MEMORY (JSON sidecar + Markdown view, outside the sandbox)
    # ==========================================
    def load_memory(self):
        """Loads chat history from the JSON sidecar, with best-effort migration from the legacy Markdown format."""
        # 1) Preferred: the JSON sidecar (safe against ``` fences in message content)
        if os.path.exists(self.memory_json_file):
            try:
                with open(self.memory_json_file, 'r', encoding='utf-8') as f:
                    loaded_messages = json.load(f)
                if isinstance(loaded_messages, list) and len(loaded_messages) > 0:
                    self.messages = loaded_messages
                    print(f"✅ Loaded {len(self.messages) - 1} previous messages from '{self.memory_json_file}'")
                else:
                    print(f"⚠️ '{self.memory_json_file}' found but empty/invalid. Starting fresh.")
            except Exception as e:
                print(f"❌ Error loading memory: {e}. Starting fresh.")
            return

        # 2) One-time migration from the legacy in-workspace Markdown file (pre-fix format)
        if os.path.exists(self.legacy_memory_file):
            try:
                with open(self.legacy_memory_file, 'r', encoding='utf-8') as f:
                    content = f.read()
                if '```json' in content:
                    json_str = content.split('```json')[1].split('```')[0].strip()
                    loaded_messages = json.loads(json_str)
                    if isinstance(loaded_messages, list) and len(loaded_messages) > 0:
                        self.messages = loaded_messages
                        self.save_memory()
                        # Remove the stale legacy file so the file tools no longer list it
                        # inside the sandbox and the model does not read outdated memory.
                        try:
                            os.remove(self.legacy_memory_file)
                        except Exception:
                            pass
                        print(f"✅ Migrated {len(self.messages) - 1} messages from the old workspace memory file.")
                        return
            except Exception:
                # The legacy format breaks on ``` fences inside messages; nothing reliable to recover
                print("⚠️ Old memory file could not be migrated (legacy format limitation). Starting fresh.")
        else:
            print(" No previous memory found. Starting a new chat.")

    def save_memory(self):
        """Saves history to the JSON sidecar (source of truth) and regenerates the Markdown view."""
        try:
            with open(self.memory_json_file, 'w', encoding='utf-8') as f:
                json.dump(self.messages, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"❌ Error saving memory to {self.memory_json_file}: {e}")

        try:
            md_content = "# DigitalMindX Chat History\n\n"
            md_content += "> Human-readable view. The machine-readable source of truth is chat_history.json in the same folder.\n\n"
            md_content += "## Conversation Log\n\n"
            for msg in self.messages:
                role = msg.get('role', 'unknown').capitalize()
                content = msg.get('content') or ''
                if content:
                    clean_content = content.replace('\n', '\n> ')
                    md_content += f"### {role}\n> {clean_content}\n\n"
            with open(self.memory_md_file, 'w', encoding='utf-8') as f:
                f.write(md_content)
        except Exception as e:
            print(f"❌ Error saving memory view to {self.memory_md_file}: {e}")

    def clear_memory(self) -> str:
        """Clears the conversation history and resets the memory files."""
        self.messages = [self.messages[0]]
        self.save_memory()
        return "✅ Conversation memory cleared. Starting fresh!"

    def record_direct_command(self, command: str, output: str):
        """Records a direct command execution into the chat history and saves it."""
        self.messages.append({"role": "user", "content": f"/command {command}"})
        self.messages.append({
            "role": "assistant",
            "content": f"Executed command directly:\n```bash\n{command}\n```\n\n**Output:**\n{output}"
        })
        self.save_memory()

    def search_history(self, query: str) -> str:
        """Searches the chat history (in-memory mirror of the file) for a specific keyword."""
        if not query:
            return "Please provide a search term. Usage: /history <keyword>"

        query_lower = query.lower()
        matches = []

        for i, msg in enumerate(self.messages):
            content = msg.get('content') or ''
            if content and query_lower in content.lower():
                role = msg.get('role', 'unknown').upper()
                snippet = content[:300] + ("..." if len(content) > 300 else "")
                matches.append(f"Turn {i} [{role}]:\n{snippet}")

        if not matches:
            return f"❌ No matches found for '{query}' in the chat history."

        separator = "\n\n" + "-" * 50 + "\n\n"
        return f" Found {len(matches)} match(es) for '{query}':\n\n" + separator.join(matches)

    # ==========================================
    # 🔧 TOOL EXECUTION HELPERS
    # ==========================================
    def _clean_message(self, message) -> dict:
        """Converts OpenAI API response objects into clean dictionaries."""
        clean_msg = {
            "role": message.role,
            "content": message.content
        }

        if hasattr(message, 'tool_calls') and message.tool_calls:
            clean_msg["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": tc.type,
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments
                    }
                } for tc in message.tool_calls
            ]
        return clean_msg

    def _estimate_tokens(self, messages) -> int:
        """Cheap token estimate over a message list (content plus tool-call arguments)."""
        total = 0
        for msg in messages:
            total += len(msg.get('content') or '') // self.CHARS_PER_TOKEN + 4
            for tool_call in (msg.get('tool_calls') or []):
                total += len(tool_call['function'].get('arguments') or '') // self.CHARS_PER_TOKEN + 8
        return total

    def _trim_messages_for_context(self):
        """Returns the message list bounded to context_budget_tokens.

        Keeps the system prompt and the NEWEST messages, drops the oldest. Boundary
        orphans are removed too: a tool result without its call, or a call without
        its results, breaks the API contract. self.messages is never modified.
        """
        budget = self.context_budget_tokens
        if not budget or budget <= 0:
            return self.messages

        system = self.messages[:1]
        rest = self.messages[1:]

        kept = []
        total = self._estimate_tokens(system)
        for msg in reversed(rest):
            cost = self._estimate_tokens([msg])
            if total + cost > budget and kept:
                break
            kept.append(msg)
            total += cost
        kept.reverse()

        # Drop orphan tool results, then an orphan tool-calling assistant message
        while kept and kept[0].get('role') == 'tool':
            kept.pop(0)
        if kept and kept[0].get('role') == 'assistant' and kept[0].get('tool_calls'):
            kept.pop(0)
            while kept and kept[0].get('role') == 'tool':
                kept.pop(0)

        trimmed = len(rest) - len(kept)
        if trimmed > 0 and self.show_trim_notice:
            print(f"🧹 Sent only the newest messages to the model ({trimmed} oldest skipped this request; full history stays in the memory files).")
        return system + kept

    def _resolve_model(self):
        """Picks the model name: the server's first reported model, else 'local-model'."""
        if self.model:
            return
        try:
            listing = self.client.models.list(timeout=5)
            ids = [m.id for m in listing.data]
            self.model = ids[0] if ids else "local-model"
            print(f"🤖 Using model reported by the server: {self.model}")
        except Exception:
            # Server down or no /models support; stay unresolved and retry next time.
            self.model = None

    def check_server(self) -> str:
        """Startup reachability check. Always returns a readable status string."""
        try:
            listing = self.client.models.list(timeout=5)
            ids = [m.id for m in listing.data]
            if ids:
                if not self.model:
                    self.model = ids[0]
                more = f" (+{len(ids) - 1} more)" if len(ids) > 1 else ""
                return f"✅ Connected to {self.base_url} — model in use: {self.model}{more}"
            return (f"⚠️ The server at {self.base_url} answers but reports no loaded models. "
                    "Load a model in your server (e.g. LM Studio) before chatting.")
        except Exception:
            return (f"❌ No model server reachable at {self.base_url}. Start your server "
                    "(LM Studio, Ollama, llama.cpp...) or fix the URL in the config. "
                    "The agent will keep trying when you chat.")

    def _call_model(self):
        """Calls the chat completions API. Returns the response message, or None on failure."""
        if not self.model:
            self._resolve_model()
        try:
            response = self.client.chat.completions.create(
                model=self.model or "local-model",
                messages=self._trim_messages_for_context(),
                tools=self.tools_schemas,
                tool_choice="auto"
            )
            return response.choices[0].message
        except Exception as e:
            error_kind = type(e).__name__
            if 'Timeout' in error_kind:
                print(f"⏱️ The model server did not answer within {self.request_timeout} seconds. "
                      "The model may be overloaded or the context too large for it.")
            else:
                print(f"❌ Error contacting the model server: {e}")
            return None

    def _execute_tool_call(self, tool_call) -> str:
        """Executes one tool call with argument guarding and the approval gate. Returns the tool output string."""
        function_name = tool_call.function.name

        # Guard: malformed JSON arguments from the model must not crash the session
        try:
            function_args = json.loads(tool_call.function.arguments or "{}")
            if not isinstance(function_args, dict):
                raise ValueError("Tool arguments must be a JSON object.")
        except Exception as e:
            return f"Error: invalid tool arguments ({e}). Please retry the tool call with valid JSON arguments."

        print(f"[Agent Tool Execution] Calling: {function_name}({function_args})")

        if function_name not in self.available_tools:
            print(f"[WARNING] Model requested unknown tool: '{function_name}'")
            return f"Error: Tool '{function_name}' not found."

        # Approval gate for dangerous tools
        if function_name in self.dangerous_tools and self.approval_callback is not None:
            try:
                approved = self.approval_callback(function_name, function_args)
            except Exception:
                approved = False
            if not approved:
                print(f"[BLOCKED] User declined: {function_name}")
                return "Error: The user declined to approve this action. Do not retry it; ask the user what they would prefer instead."

        try:
            return str(self.available_tools[function_name](**function_args))
        except TypeError as e:
            return f"Error: wrong arguments for tool '{function_name}': {e}"
        except Exception as e:
            return f"Error while running tool '{function_name}': {e}"

    # ==========================================
    # 🔄 AGENTIC LOOP
    # ==========================================
    def _emit_timing(self, event: dict):
        """Sends a timing event to the frontend, if one is listening. A frontend error never breaks the loop."""
        if self.timing_callback:
            try:
                self.timing_callback(event)
            except Exception:
                pass

    def run(self, user_prompt: str) -> str:
        """Runs the agent loop: model -> tools -> model ... until a text answer or the turn limit.

        Timing: every model call and tool call is measured. Live events go to
        timing_callback ({"kind": "tool", "name": ..., "seconds": ...}); the
        totals land in self.last_run_stats for the frontend to print:
            {"total_s": float, "model_s": float, "tool_s": float,
             "steps": [{"tool": name, "seconds": float}, ...]}
        """
        self.messages.append({"role": "user", "content": user_prompt})

        recent_calls = []  # loop detection: ("name", "args") of the last few tool calls
        stats = {"steps": [], "model_s": 0.0, "tool_s": 0.0}
        run_start = time.perf_counter()

        try:
            for turn in range(self.max_turns):
                model_start = time.perf_counter()
                response_message = self._call_model()
                stats["model_s"] += time.perf_counter() - model_start
                if response_message is None:
                    return ("❌ I got no answer from the model server. Either LM Studio is not running, "
                            f"or the model needed more than {self.request_timeout} seconds to respond "
                            "(raise REQUEST_TIMEOUT in the config, or use /clear to shrink the context). "
                            "Your message is saved in history; try again once the server is up.")

                self.messages.append(self._clean_message(response_message))

                if not response_message.tool_calls:
                    self.save_memory()
                    final_text = response_message.content or "(The model returned an empty response.)"
                    # Clean for the console only; the original stays in memory.
                    return clean_for_console(final_text) if self.clean_output else final_text

                # Execute every requested tool, then loop back to the model
                for tool_call in response_message.tool_calls:
                    signature = (tool_call.function.name, tool_call.function.arguments or "")
                    recent_calls.append(signature)

                    tool_start = time.perf_counter()
                    tool_output = self._execute_tool_call(tool_call)
                    tool_seconds = time.perf_counter() - tool_start
                    stats["tool_s"] += tool_seconds
                    stats["steps"].append({"tool": tool_call.function.name, "seconds": round(tool_seconds, 2)})
                    self._emit_timing({"kind": "tool", "name": tool_call.function.name, "seconds": tool_seconds})
                    self.messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "name": tool_call.function.name,
                        "content": tool_output
                    })

                # Loop detection: the exact same call 3 times in a row means we are stuck
                if len(recent_calls) >= 3 and len(set(recent_calls[-3:])) == 1:
                    self.save_memory()
                    return ("⚠️ I stopped because the model repeated the same tool call 3 times without progress. "
                            "Try rephrasing your request or use /clear to reset memory.")

            # Turn limit reached
            self.save_memory()
            return (f"⚠️ Reached the maximum of {self.max_turns} tool rounds for one request. "
                    "The work so far is saved in history; ask me to continue to pick up where I stopped.")
        finally:
            # Totals are filled whatever path the run took, even an interrupt.
            stats["total_s"] = round(time.perf_counter() - run_start, 2)
            stats["model_s"] = round(stats["model_s"], 2)
            stats["tool_s"] = round(stats["tool_s"], 2)
            self.last_run_stats = stats
