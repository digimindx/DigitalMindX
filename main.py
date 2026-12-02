import os
import json
from classes.agent import Agent
from classes.filemanager import FileManager
from classes.searchweb import SearchManager
from classes.Executer import Executer
from classes.webscrapper import WebScraper

# ==========================================
# ⚙️ CONFIGURATION MANAGEMENT
# ==========================================
DEFAULT_CONFIG = {
    "URL": "http://localhost:1234/v1",
    "API": "lm-studio",
    # Safety: ask before the agent runs any OS command. Set true only if you trust the model.
    "AUTO_APPROVE": False,
    # Maximum tool-call rounds per request before the agent stops and reports back.
    "MAX_TURNS": 8,
    # Seconds to wait for the model server before giving up. The openai SDK default
    # (600s plus retries) can leave the CLI silent for half an hour on a slow model.
    "REQUEST_TIMEOUT": 180,
    # Max tokens (estimated) sent to the model per request. Older messages are
    # skipped, never deleted. Lower this for small models; raise it if your
    # LM Studio context length setting is larger.
    "CONTEXT_BUDGET_TOKENS": 6000,
    # Print a line whenever older messages are skipped to fit the context
    # budget. Off by default so normal chats stay quiet.
    "SHOW_TRIM_NOTICE": False,
    # Clean up model replies for the console: <br> tags become line breaks and
    # markdown tables become dash lists. Set false to see the raw model output.
    "CLEAN_OUTPUT": True,
    # Show how long each run takes: one line per tool call, then a total
    # (model time vs tool time) after each answer. Set false to hide them.
    "SHOW_TIMING": True,
    # Model name sent to the server. Empty means auto-detect from the server
    # (recommended: works with LM Studio, Ollama, llama.cpp and others).
    "MODEL": ""
}


def load_or_create_config():
    """Loads config from ~/.digitalmindx/config.json or creates it with defaults."""
    # Resolves to C:\Users\{username} on Windows, /Users/{username} on Mac/Linux
    home_dir = os.path.expanduser("~")
    config_dir = os.path.join(home_dir, ".digitalmindx")
    config_file = os.path.join(config_dir, "config.json")

    # 1. Create the .digitalmindx folder if it doesn't exist
    if not os.path.exists(config_dir):
        os.makedirs(config_dir)
        print(f"📁 Created configuration directory: {config_dir}")

    # 2. Create config.json with default settings if it doesn't exist
    if not os.path.exists(config_file):
        with open(config_file, 'w', encoding='utf-8') as f:
            json.dump(DEFAULT_CONFIG, f, indent=4)
        print(f"🆕 Created default configuration file at: {config_file}")
        return dict(DEFAULT_CONFIG)
    else:
        # 3. Load existing config if it does exist
        try:
            with open(config_file, 'r', encoding='utf-8') as f:
                config = json.load(f)

            # Ensure required keys exist, fallback to defaults if the user deleted them
            changed = False
            for key, default_value in DEFAULT_CONFIG.items():
                if key not in config:
                    config[key] = default_value
                    changed = True
            if changed:
                with open(config_file, 'w', encoding='utf-8') as f:
                    json.dump(config, f, indent=4)
            print(f"✅ Loaded configuration from: {config_file}")
            return config

        except Exception as e:
            print(f"⚠️ Error reading config file: {e}. Recreating with defaults.")
            backup_file = config_file + ".bak"
            try:
                os.replace(config_file, backup_file)
                print(f"📦 Corrupted config backed up to: {backup_file}")
            except Exception:
                pass
            with open(config_file, 'w', encoding='utf-8') as f:
                json.dump(DEFAULT_CONFIG, f, indent=4)
            return dict(DEFAULT_CONFIG)


# Per-folder settings live in <working folder>/.digitalmindx/settings/settings.json
# and override the global config every time that folder is opened. This is the
# layout the planned desktop app will use (a picked folder with chats + settings).
def load_folder_settings(folder: str) -> dict:
    """Loads per-folder settings overrides; creates the settings folder if missing."""
    settings_dir = os.path.join(os.path.abspath(folder), ".digitalmindx", "settings")
    os.makedirs(settings_dir, exist_ok=True)
    settings_file = os.path.join(settings_dir, "settings.json")

    if not os.path.exists(settings_file):
        stub = {
            "_README": "Per-folder overrides for DigitalMindX. Any key here (URL, API, AUTO_APPROVE, MAX_TURNS) replaces the global ~/.digitalmindx/config.json value when this folder is opened."
        }
        with open(settings_file, 'w', encoding='utf-8') as f:
            json.dump(stub, f, indent=4)
        return {}

    try:
        with open(settings_file, 'r', encoding='utf-8') as f:
            settings = json.load(f)
        settings.pop("_README", None)
        if settings:
            print(f"✅ Loaded folder settings from: {settings_file}")
        return settings
    except Exception as e:
        print(f"⚠️ Error reading folder settings: {e}. Ignoring overrides.")
        return {}


def print_intro():
    """Clears the screen and prints a stylish intro box."""
    print("\033[H\033[J", end="")  # Clear screen

    # Box dimensions and styling
    width = 42
    print("╔" + "═" * width + "╗")
    print("║" + " " * width + "║")
    print("║" + " DIGITALMINDX AGENT ".center(width) + "║")
    print("║" + "Powered by Local LLM & Tools".center(width) + "║")
    print("║" + "Developed By:".center(width) + "║")
    print("║" + " A.elAzeez Mabrouk".center(width) + "║")
    print("║" + " " * width + "║")
    print("╚" + "═" * width + "╝")
    print()  # Empty line for spacing


def showHelp():
    print("/exit, /quit             : Terminate Agent.")
    print("/command <command>       : Execute direct command in the current path.")
    print("/history <keyword>       : Search the chat history for a keyword.")
    print("/approve                 : Toggle auto-approval of OS commands for this session.")
    print("/?                       : Show this help.")
    print("/cls                     : Clean screen.")
    print("/clear                   : Clear memory.")


if __name__ == "__main__":
    print_intro()

    # 1. Load global config, then apply this folder's overrides
    config = load_or_create_config()
    config.update(load_folder_settings("."))

    # 2. Initialize Managers
    search_manager = SearchManager()
    file_manager = FileManager(workspace_path="./workspace")
    executer_manager = Executer()
    scraper_manager = WebScraper()

    print(f"✅ Agent initialized. Workspace locked to: {file_manager.workspace_path}")

    # 3. Approval gate for OS commands.
    #    AUTO_APPROVE in config.json skips the prompt entirely (use with care).
    auto_approve = bool(config.get("AUTO_APPROVE", False))

    def approval_gate(tool_name: str, tool_args: dict) -> bool:
        """Asks the user before the agent runs a dangerous tool. Returns True to allow."""
        global auto_approve
        if auto_approve:
            return True

        command = str(tool_args.get("command", ""))
        print("\n⚠️  The agent wants to run an OS command:")
        print(f"    {command}")
        if executer_manager.is_dangerous(command):
            print("    ⛔ This command matches a DESTRUCTIVE pattern (delete/format/disk/power).")

        while True:
            answer = input("    Allow? [y]es once / [n]o / [a]lways this session: ").strip().lower()
            if answer in ("y", "yes"):
                return True
            if answer in ("a", "always"):
                auto_approve = True
                return True
            if answer in ("n", "no", ""):
                return False
            print("    Please answer y, n or a.")

    show_timing = bool(config.get("SHOW_TIMING", True))

    def timing_printer(event: dict):
        """Prints one compact timing line per tool call (frontend side of the core's timing events)."""
        if show_timing and event.get("kind") == "tool":
            print(f"⏱️ {event.get('name')}: {event.get('seconds', 0):.1f}s")

    # 4. Initialize Agent with Managers AND Dynamic Config from JSON
    try:
        max_turns = int(config.get("MAX_TURNS", 8))
    except (TypeError, ValueError):
        max_turns = 8
    try:
        request_timeout = int(config.get("REQUEST_TIMEOUT", 180))
    except (TypeError, ValueError):
        request_timeout = 180
    try:
        context_budget = int(config.get("CONTEXT_BUDGET_TOKENS", 6000))
    except (TypeError, ValueError):
        context_budget = 6000

    agent = Agent(
        base_url=config["URL"],
        api_key=config["API"],
        managers=[search_manager, file_manager, executer_manager, scraper_manager],
        max_turns=max_turns,
        approval_callback=approval_gate,
        request_timeout=request_timeout,
        context_budget_tokens=context_budget,
        model=str(config.get("MODEL", "") or ""),
        show_trim_notice=bool(config.get("SHOW_TRIM_NOTICE", False)),
        clean_output=bool(config.get("CLEAN_OUTPUT", True)),
        timing_callback=timing_printer
    )

    # Startup reachability check: one clear line instead of a later surprise
    print(agent.check_server())

    # 5. Run Interactive Loop
    print("Type '/quit' to exit, '/clear' to reset memory, '/cls' to clear screen.")
    print("Type '/command <cmd>' to execute shell commands directly without AI.\n")

    while True:
        print("---------------------------------------------------------------------")
        try:
            prompt = input("->> ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\nBye!")
            break
        print("---------------------------------------------------------------------")

        if prompt.lower() == "/quit" or prompt.lower() == "/exit":
            break

        elif prompt.lower() == "/cls":
            print("\033[H\033[J", end="")
            continue

        elif prompt.lower() == "/clear":
            print(agent.clear_memory())
            continue

        elif prompt.lower() == "/approve":
            auto_approve = not auto_approve
            state = "ON (agent runs OS commands without asking)" if auto_approve else "OFF (agent asks before every OS command)"
            print(f"✅ Auto-approval is now {state}")
            continue

        elif prompt.lower() == "/?" or prompt.lower() == "/help":
            showHelp()
            continue

        # Direct Command Execution (Bypasses AI)
        elif prompt.lower().startswith("/command "):
            cmd_to_run = prompt[9:].strip()
            if cmd_to_run:
                print(f"\n[Direct Execution] Running: {cmd_to_run}")
                result = executer_manager.execute_command(cmd_to_run)
                print(f"\nOutput:\n{result}\n")
                agent.record_direct_command(cmd_to_run, result)
            else:
                print("⚠️ Please provide a command. Usage: /command <your_command>\n")
            continue

        elif prompt.lower().startswith("/history "):
            search_query = prompt[9:].strip()
            if search_query:
                print(f"\n🔍 Searching history for: '{search_query}'")
                result = agent.search_history(search_query)
                print(f"\n{result}\n")
            else:
                print("⚠️ Please provide a search term. Usage: /history <keyword>\n")
            continue

        elif not prompt:
            print("I have nothing to do!\n")
            continue

        # Run the agent and get response
        try:
            result = agent.run(prompt)
        except KeyboardInterrupt:
            print("\n⏹️ Interrupted. The conversation so far is saved.")
            continue
        except Exception as e:
            print(f"\n❌ Unexpected agent error: {e}\n")
            continue
        print("=====================================================================")
        print(f"\nAgent: {result}\n")
        if show_timing and agent.last_run_stats:
            s = agent.last_run_stats
            print(f"⏱️ Total: {s['total_s']:.1f}s (model: {s['model_s']:.1f}s, tools: {s['tool_s']:.1f}s)\n")
