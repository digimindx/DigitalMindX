import json
import os
import platform
import re
import shlex
import subprocess
import time
from datetime import datetime, timezone

# ==========================================
# ⚙️ EXECUTER MANAGER (HARDENED)
# ==========================================
#
# Security model (defense in depth):
#   1. NO shell            -> subprocess runs an argv list, shell=False
#   2. Allowlist           -> only known diagnostic/probing programs run
#   3. Permanent denylist  -> interpreters, shells, downloaders never run
#   4. Argument guard      -> blocks file-writing / state-changing flags
#   5. Human approval      -> every command needs explicit confirmation
#   6. Fixed working dir   -> always the agent workspace, never the project
#   7. Clamped timeout     -> the model cannot hang the agent
#   8. Audit log           -> JSONL outside the workspace, tamper-resistant
#
# This is NOT a replacement for OS-level isolation (container / VM / sandbox).
# A binary on the allowlist can still have side effects; the allowlist only
# removes arbitrary command execution and shell injection.

# Programs allowed by default: read-only network/system diagnostics.
# File reading is intentionally excluded (use the FileManager tools instead),
# because `type C:\...\secret` would bypass the workspace sandbox.
DEFAULT_ALLOWED_COMMANDS = (
    "arp",
    "date",
    "dig",
    "getmac",
    "hostname",
    "ifconfig",
    "ipconfig",
    "nmap",
    "nslookup",
    "netstat",
    "ping",
    "ps",
    "route",
    "ss",
    "systeminfo",
    "tasklist",
    "traceroute",
    "tracert",
    "uname",
    "uptime",
    "whoami",
    "whois",
)

# Never allowed, even if the user adds them to the allowlist: these can run
# code, spawn a shell, move data, or open remote connections.
ALWAYS_DENIED_COMMANDS = {
    "at", "bash", "bitsadmin", "cscript", "cmd", "curl", "fish", "ftp",
    "git", "java", "javaw", "mshta", "ncat", "nc", "net", "node", "nodejs",
    "npm", "npx", "perl", "php", "pip", "powershell", "psexec", "pwsh",
    "py", "python", "python3", "reg", "regsvr32", "ruby", "rundll32", "sc",
    "schtasks", "scp", "sh", "socat", "ssh", "telnet", "wget", "wmic",
    "wscript", "zsh",
}

# Flags that are dangerous even on an allowed program: they can execute
# scripts, write outside the workspace, or reconfigure the network.
DENIED_ARGUMENTS = {
    "nmap": (
        "--script", "--script-args", "--datadir", "--stylesheet", "--webxml",
        "-oN", "-oX", "-oG", "-oA", "-oS",
    ),
    "ipconfig": (
        "/release", "/renew", "/reset", "/registerdns", "/setclassid",
    ),
    "route": ("add", "delete", "change", "flush"),
    "arp": ("-s", "-d", "/s", "/d"),
}

# Shell operators are rejected outright: with shell=False they would be passed
# as literal arguments, and rejecting them keeps intent obvious and reviewable.
SHELL_OPERATORS = "|&;<>`\n\r\x00"

# Catches versioned interpreter names such as python3.13 / node18 / pwsh7.
BLOCKED_NAME_PATTERN = re.compile(
    r"^(?:python|py|node|pwsh|powershell|cmd|bash|sh|zsh|fish|perl|ruby|php|"
    r"java|wscript|cscript|mshta|rundll32|regsvr32|curl|wget|nc|ncat|socat|"
    r"ssh|scp|telnet|ftp|npm|npx|pip|git)\d*(?:\.\d+)*$"
)

# Only a minimal environment is passed to child processes, so API keys and
# other secrets from the parent process do not leak into diagnostics.
ENV_WHITELIST = (
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
    "TEMP", "TMP", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
    "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ",
)


class Executer:
    """
    Executes allowlisted OS commands and returns their output as text.

    Every call is validated, approved, executed without a shell, and audited.
    Errors are returned as strings (never raised) so the model can adapt.
    """

    def __init__(
        self,
        workspace_path: str = "./workspace",
        allowed_commands=None,
        approval_callback=None,
        auto_approve: bool = False,
        audit_log_path: str = None,
        max_timeout: int = 120,
    ):
        self.workspace_path = os.path.abspath(workspace_path)
        try:
            os.makedirs(self.workspace_path, exist_ok=True)
        except OSError:
            pass  # reported later, when a command actually needs the directory

        if allowed_commands is None:
            allowed_commands = DEFAULT_ALLOWED_COMMANDS
        elif isinstance(allowed_commands, str):
            allowed_commands = [allowed_commands]
        self.allowed_commands = {
            self._normalize_name(str(name)) for name in allowed_commands
        } - ALWAYS_DENIED_COMMANDS

        self.approval_callback = approval_callback
        self.auto_approve = bool(auto_approve)
        self.max_timeout = max(1, int(max_timeout))

        if audit_log_path is None:
            audit_log_path = os.path.join(
                os.path.expanduser("~"), ".digitalmindx", "audit.log"
            )
        self.audit_log_path = audit_log_path

    # ------------------------------------------------------------------ #
    # Public tools
    # ------------------------------------------------------------------ #
    def get_system_info(self) -> str:
        """Retrieves current OS and environment details."""
        try:
            info = {
                "OS": platform.system(),
                "Platform": platform.platform(),
                "Architecture": platform.machine(),
                "Current Directory": os.getcwd(),
                "Agent Workspace": self.workspace_path,
            }
            return "System Information:\n" + "\n".join(
                f"- {k}: {v}" for k, v in info.items()
            )
        except Exception as e:
            return f"Error getting system info: {str(e)}"

    def execute_command(self, command: str, timeout: int = 10) -> str:
        argv, reason = self._validate(command)
        if argv is None:
            self._audit({
                "event": "denied_by_policy",
                "command": command,
                "reason": reason,
            })
            return (
                f"Denied by security policy: {reason}. "
                f"Allowed programs: {', '.join(sorted(self.allowed_commands))}. "
                "Use the file tools for reading/writing files."
            )

        approved, approver = self._approve(command, argv)
        if not approved:
            self._audit({
                "event": "denied_by_approval",
                "command": command,
                "argv": argv,
                "approved_by": approver,
            })
            return (
                "Execution denied: the user did not approve this command. "
                "Do not retry it; ask the user how they want to proceed."
            )

        try:
            timeout = int(timeout)
        except (TypeError, ValueError):
            timeout = 10
        timeout = max(1, min(timeout, self.max_timeout))

        started = time.perf_counter()
        try:
            result = subprocess.run(
                argv,
                shell=False,                 # key protection: no shell parsing
                cwd=self.workspace_path,     # never run in the project directory
                env=self._safe_env(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            duration_ms = round((time.perf_counter() - started) * 1000)
            self._audit({
                "event": "timeout",
                "command": command,
                "argv": argv,
                "approved_by": approver,
                "timeout": timeout,
                "duration_ms": duration_ms,
            })
            return (
                f"Error: Command timed out after {timeout} seconds. "
                "The process was killed."
            )
        except FileNotFoundError:
            duration_ms = round((time.perf_counter() - started) * 1000)
            self._audit({
                "event": "not_found",
                "command": command,
                "argv": argv,
                "approved_by": approver,
                "duration_ms": duration_ms,
            })
            return (
                f"Error: Program '{argv[0]}' was not found. "
                "Check that it is installed and on PATH."
            )
        except OSError as e:
            duration_ms = round((time.perf_counter() - started) * 1000)
            self._audit({
                "event": "os_error",
                "command": command,
                "argv": argv,
                "approved_by": approver,
                "error": str(e),
                "duration_ms": duration_ms,
            })
            return f"Error executing command: {e}"

        duration_ms = round((time.perf_counter() - started) * 1000)
        output = (result.stdout or "").strip()
        error = (result.stderr or "").strip()

        self._audit({
            "event": "executed",
            "command": command,
            "argv": argv,
            "approved_by": approver,
            "returncode": result.returncode,
            "duration_ms": duration_ms,
        })

        if result.returncode == 0:
            if not output:
                return "Command executed successfully. (No output)"
            return f"Command executed successfully.\nOutput:\n{output}"

        parts = [f"Command failed with return code {result.returncode}."]
        if error:
            parts.append(f"Error:\n{error}")
        if output:
            parts.append(f"Output:\n{output}")
        return "\n".join(parts)

    # ------------------------------------------------------------------ #
    # Policy helpers
    # ------------------------------------------------------------------ #
    @staticmethod
    def _normalize_name(name: str) -> str:
        name = os.path.basename(name.strip().lower())
        if name.endswith(".exe"):
            name = name[:-4]
        return name

    @staticmethod
    def _is_permanently_blocked(name: str) -> bool:
        if name in ALWAYS_DENIED_COMMANDS:
            return True
        return bool(BLOCKED_NAME_PATTERN.match(name))

    @staticmethod
    def _resolve_program(name: str):
        """Finds an executable on PATH, excluding the current directory."""
        cwd = os.path.normcase(os.path.abspath(os.curdir))
        extensions = (".exe", ".com") if os.name == "nt" else ("",)
        for directory in os.environ.get("PATH", "").split(os.pathsep):
            directory = directory.strip().strip('"')
            if not directory:
                continue
            absolute = os.path.abspath(directory)
            if os.path.normcase(absolute) == cwd:
                continue
            for extension in extensions:
                candidate = os.path.join(absolute, name + extension)
                if os.path.isfile(candidate):
                    return candidate
        return None

    def _validate(self, command):
        """Returns (argv, "") when allowed, or (None, reason) when denied."""
        if not isinstance(command, str) or not command.strip():
            return None, "empty command"

        if any(op in command for op in SHELL_OPERATORS):
            return None, (
                "shell operators, pipes and redirections (| & ; < > `) are "
                "not supported; run one program per call"
            )

        try:
            argv = shlex.split(command, posix=(os.name != "nt"))
        except ValueError as e:
            return None, f"could not parse the command ({e})"

        if not argv:
            return None, "empty command"

        raw_name = argv[0].strip("\"'")
        if os.path.dirname(raw_name):
            return None, (
                "command must be a bare program name from the allowlist, "
                "not an absolute or relative path"
            )

        name = self._normalize_name(raw_name)
        if self._is_permanently_blocked(name):
            return None, (
                f"'{name}' is permanently blocked because it can execute code, "
                "spawn a shell, transfer data, or change system state"
            )
        if name not in self.allowed_commands:
            return None, f"'{name}' is not in the allowlist"

        for arg in argv[1:]:
            lowered = arg.lower()
            for prefix in DENIED_ARGUMENTS.get(name, ()):
                if lowered == prefix or lowered.startswith(prefix):
                    return None, f"argument '{arg}' is blocked for '{name}'"

        # Resolve against PATH manually, skipping the current directory, so a
        # planted binary next to the app cannot be executed. Windows searches
        # the current directory first in some APIs; this bypasses that.
        resolved = self._resolve_program(name)
        if resolved is None:
            return None, f"'{name}' is not installed or not on PATH"
        argv[0] = resolved

        return argv, ""

    def _approve(self, command, argv):
        """Returns (approved, approved_by). Fails closed."""
        if self.auto_approve:
            return True, "auto"
        if self.approval_callback is None:
            return False, "none"
        try:
            approved = bool(
                self.approval_callback(command, list(argv), self.workspace_path)
            )
        except Exception:
            return False, "error"
        return approved, "user"

    @staticmethod
    def _safe_env():
        env = {}
        for key in ENV_WHITELIST:
            value = os.environ.get(key)
            if value is not None:
                env[key] = value
        return env

    def _audit(self, record):
        """Appends one JSON line; auditing must never break execution."""
        if not self.audit_log_path:
            return
        try:
            directory = os.path.dirname(self.audit_log_path)
            if directory:
                os.makedirs(directory, exist_ok=True)
            entry = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                **record,
            }
            with open(self.audit_log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass

    # ------------------------------------------------------------------ #
    # Tool schemas
    # ------------------------------------------------------------------ #
    @property
    def schemas(self) -> list:
        return [
            {
                "type": "function",
                "function": {
                    "name": "get_system_info",
                    "description": (
                        "Retrieves the current Operating System, architecture, "
                        "and environment details. MUST be called before "
                        "executing any OS commands."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "required": [],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "execute_command",
                    "description": (
                        "Runs ONE allowlisted diagnostic/probing program "
                        "(e.g. 'nmap -p 80,443 example.com', 'ping -c 3 example.com') "
                        "inside the agent workspace. It runs without a shell: pipes, "
                        "redirection and chaining are rejected. The user must approve "
                        "each command, and every execution is audited. File reading, "
                        "writing and deletion must use the file tools instead."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "command": {
                                "type": "string",
                                "description": (
                                    "One command line using an allowlisted program, "
                                    "without shell operators (e.g. 'nmap -p 80 example.com')."
                                ),
                            },
                            "timeout": {
                                "type": "integer",
                                "description": (
                                    "Maximum seconds to wait before killing the "
                                    "process (1-120)."
                                ),
                                "default": 10,
                            },
                        },
                        "required": ["command"],
                    },
                },
            },
        ]

    @property
    def tools(self) -> dict:
        return {
            "get_system_info": self.get_system_info,
            "execute_command": self.execute_command,
        }
