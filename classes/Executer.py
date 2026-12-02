import subprocess
import platform
import os
import re

# ==========================================
# ⚙️ EXECUTER MANAGER
# ==========================================
class Executer:
    """
    Handles execution of OS shell commands and system information retrieval.

    Commands run with the user's own permissions, so this manager also
    classifies obviously destructive commands (DANGEROUS_PATTERNS) so the
    approval layer can warn the user properly. The classification is a
    warning aid, not a sandbox: approval still gates every execution.
    """

    # Obvious self-harm patterns (definitely not exhaustive; approval is the real gate)
    DANGEROUS_PATTERNS = [
        r"\brm\s+(-[a-zA-Z]*[rf][a-zA-Z]*\s+).*[/~]",      # rm -rf / rm -fr with absolute/home paths
        r"\brmdir\s+/s\b",                                  # Windows recursive delete
        r"\bdel\s+/[fsq]",                                  # Windows force delete
        r"\bformat\s+[a-zA-Z]:",                            # Windows format drive
        r"\bmkfs\b",                                        # Linux format filesystem
        r"\bdd\s+.*\bof=/dev/",                             # raw disk write
        r"\bshutdown\b|\breboot\b|\bpoweroff\b|\bhalt\b",   # power state
        r":\(\)\s*\{\s*:\|:&\s*\}\s*;:",                    # fork bomb
        r"\breg\s+delete\b",                                # Windows registry delete
        r"\bbcdedit\b|\bdiskpart\b",                        # Windows boot/disk tools
        r"\b(netsh\s+.*firewall|iptables\s+-F)\b",          # firewall changes
    ]

    def get_system_info(self) -> str:
        """Retrieves current OS and environment details."""
        try:
            info = {
                "OS": platform.system(),
                "Platform": platform.platform(),
                "Architecture": platform.machine(),
                "Current Directory": os.getcwd()
            }
            return "System Information:\n" + "\n".join([f"- {k}: {v}" for k, v in info.items()])
        except Exception as e:
            return f"Error getting system info: {str(e)}"

    def is_dangerous(self, command: str) -> bool:
        """Returns True if the command matches a known destructive pattern (warning aid only)."""
        lowered = command.lower()
        return any(re.search(pattern, lowered) for pattern in self.DANGEROUS_PATTERNS)

    def execute_command(self, command: str, timeout: int = 10) -> str:
        try:
            result = subprocess.run(
                command,
                shell=True,
                capture_output=True,
                text=True,
                timeout=timeout,
                encoding='utf-8',
                errors='replace'
            )

            output = result.stdout.strip()
            error = result.stderr.strip()

            if result.returncode == 0:
                if not output:
                    return "Command executed successfully. (No output)"
                return f"Command executed successfully.\nOutput:\n{output}"
            else:
                return f"Command failed with return code {result.returncode}.\nError:\n{error}"

        except subprocess.TimeoutExpired:
            return f"Error: Command timed out after {timeout} seconds. The process was killed."
        except Exception as e:
            return f"Error executing command: {str(e)}"

    @property
    def schemas(self) -> list:
        return [
            {
                "type": "function",
                "function": {
                    "name": "get_system_info",
                    "description": "Retrieves the current Operating System, architecture, and environment details. MUST be called before executing any OS commands.",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "required": []
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "execute_command",
                    "description": "Executes a shell command on the operating system. WARNING: Use only for safe, necessary system operations.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "command": {
                                "type": "string",
                                "description": "The exact shell command to execute (e.g., 'ls -la', 'ping -c 3 google.com', 'python --version')."
                            },
                            "timeout": {
                                "type": "integer",
                                "description": "Maximum time in seconds to wait for the command to finish before killing it.",
                                "default": 10
                            }
                        },
                        "required": ["command"]
                    }
                }
            }
        ]

    @property
    def tools(self) -> dict:
        return {
            "get_system_info": self.get_system_info,
            "execute_command": self.execute_command
        }
