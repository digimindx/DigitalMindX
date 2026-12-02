# DigitalMindX User Guide

This guide covers everything you need to run DigitalMindX: installation, LM Studio setup, the folder layout it creates, every slash command, the approval system, and every configuration key.

## 1. Requirements

- Python 3.10 or newer
- LM Studio (free, from lmstudio.ai) with a model that supports tool calling
- Internet access only for the web search and page reading tools (the chat itself is fully local)

## 2. Installation

Clone or download the repository, open a terminal in its folder, then run:

```
pip install -r requirements.txt
```

This installs the four libraries the agent needs: openai, ddgs, requests, beautifulsoup4.

## 3. Model server setup (LM Studio, Ollama, llama.cpp)

DigitalMindX talks to any OpenAI-compatible server and does not need to know which model you use: it asks the server which models are loaded and uses the first one automatically. LM Studio is the default and needs no configuration at all.

### LM Studio (default, zero config)

1. Open LM Studio.
2. Download a model that supports tool calling (function calling). Instruct models from the Qwen 2.5 or Llama 3 families work well.
3. Load the model.
4. Open the Developer tab.
5. Start the local server. The default address is:

```
http://localhost:1234
```

6. Leave the server running while you use DigitalMindX.

### Ollama

Start Ollama with your model, then set the URL in the config (see section 8) to:

```
http://localhost:11434/v1
```

### llama.cpp server

Start llama-server, then set the URL to its address, for example:

```
http://localhost:8080/v1
```

### Any other OpenAI-compatible server

Set `URL` to its `/v1` endpoint, `API` to its API key (any string when the server ignores it), and `MODEL` to the exact model name if the server hosts several. Leave `MODEL` empty to auto-detect.

Every startup prints one line telling you whether the server is reachable and which model will be used, so configuration mistakes show up immediately instead of mid-conversation.

## 4. First run

From the folder where you want to work, run:

```
python main.py
```

On the first run the agent creates two things:

- A global config file in your home directory
- A per-folder memory and settings structure in the current folder

If LM Studio is not running, the agent tells you it cannot reach the model server instead of crashing.

## 5. The folder layout

Every folder you run DigitalMindX in becomes a self-contained workspace:

```
your-folder/
├── workspace/                  <- the sandbox: the only place the model's file tools can touch
├── .digitalmindx/
│   ├── chats/
│   │   ├── chat_history.json   <- the conversation memory (machine-readable, source of truth)
│   │   └── chat_history.md     <- the same history as a readable document
│   └── settings/
│       └── settings.json       <- optional per-folder overrides
```

Two rules worth knowing:

- The model can read, create, edit and delete files only inside `workspace/`. It cannot touch its own memory or anything outside the sandbox.
- Delete the `.digitalmindx` folder and the agent forgets everything about this folder. Copy the whole folder somewhere else and the memory travels with it.

## 6. Slash commands

Type these at the `->>` prompt instead of a normal message:

| Command | What it does |
|---|---|
| `/quit` or `/exit` | Close the agent |
| `/command <cmd>` | Run a shell command directly, without asking the model. The command and its output are recorded in history |
| `/history <word>` | Search the conversation history for a keyword |
| `/clear` | Erase this folder's conversation memory and start fresh |
| `/approve` | Toggle auto-approval of OS commands for this session only |
| `/cls` | Clear the screen |
| `/?` or `/help` | Show the command list |

Anything that is not a slash command goes to the model, which decides on its own whether it needs tools.

## 7. Approval prompts

Before the model runs any OS command, you see:

```
The agent wants to run an OS command:
    <the exact command>
Allow? [y]es once / [n]o / [a]lways this session:
```

- `y` runs this command once. The next command asks again.
- `n` blocks it. The model is told you declined and will not retry on its own.
- `a` approves all commands for the rest of this session.

If the command matches a known destructive pattern (deleting trees, formatting disks, changing power state, firewall changes), the prompt shows an extra warning line before you answer. The pattern list is a warning aid, not a guarantee: read the command itself before you approve.

Direct commands you type yourself with `/command` never ask, because you already typed them.

## 8. Configuration

The global config lives at:

```
~/.digitalmindx/config.json
```

| Key | Default | Meaning |
|---|---|---|
| `URL` | `http://localhost:1234/v1` | The OpenAI-compatible endpoint the agent talks to |
| `API` | `lm-studio` | The API key sent to the server (LM Studio ignores it; any string works) |
| `AUTO_APPROVE` | `false` | `true` skips the approval prompt for OS commands. Leave it `false` unless you trust the model |
| `MAX_TURNS` | `8` | Maximum tool-call rounds per request before the agent stops and reports back |
| `REQUEST_TIMEOUT` | `180` | Seconds to wait for the model server before giving up with a clear message |
| `CONTEXT_BUDGET_TOKENS` | `6000` | Estimated token cap per request; older messages are skipped (never deleted) when the history grows past it |
| `SHOW_TRIM_NOTICE` | `false` | Print a line whenever older messages are skipped to fit the context budget; off keeps the chat quiet |
| `CLEAN_OUTPUT` | `true` | Clean model replies for the console: `<br>` tags become line breaks and markdown tables become dash lists; set `false` for raw model output |
| `SHOW_TIMING` | `true` | Show one timing line per tool call and a total after each answer (model time vs tool time) |
| `MODEL` | empty | Model name sent to the server. Empty auto-detects the server's first loaded model; set it when the server hosts several models |

Missing keys are added automatically on the next run, so old config files keep working. The per-folder `settings.json` next to your project is the config that travels with the folder; the global one in your home directory applies everywhere else.

### Per-folder overrides

The file `.digitalmindx/settings/settings.json` inside a working folder can override any of these keys for that folder only. Example: one project talks to a server on another machine while everything else stays local. The folder file wins over the global file every time the folder is opened.

## 9. Building a standalone executable

To share the agent as a single .exe (no Python needed on the target machine):

```
pip install pyinstaller
```

```
pyinstaller DigitalMindX.spec
```

The executable appears in the `dist/` folder.

## 10. Troubleshooting

- "Could not reach the model server": LM Studio is not running or the local server is stopped. Start it and try again; your message is kept in history.
- The model prints tool calls as text instead of acting: the loaded model does not support tool calling. Load a model that does.
- "Repeated the same tool call 3 times": the model is stuck in a loop. Rephrase your request, or use `/clear` to reset its memory.
- "Reached the maximum of 8 tool rounds": the task needs more steps than one request allows. Ask the agent to continue; the work so far is saved. Raise `MAX_TURNS` if this happens often.
- The agent forgot this folder's history: check that `.digitalmindx/chats/chat_history.json` still exists and is valid JSON. If it is corrupted, the agent starts fresh rather than crashing.
