"""server_mode.ps1 elevates with `powershell` (Windows PowerShell 5.1), so it must not use PowerShell 7-only options."""
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "server_mode.ps1"


def test_no_powershell7_only_parameters():
    text = SCRIPT.read_text(encoding="utf-8")
    # Start-Transcript -UseMinimalHeader is PowerShell 6.2+: in 5.1 the elevated run died before writing its log
    assert "-UseMinimalHeader" not in text


def test_ascii_only():
    """5.1 reads a file without a BOM in the system code page (cp949 on Korean Windows): keep it plain ASCII."""
    assert SCRIPT.read_bytes().isascii()


def test_viewers_get_normal_priority_and_the_tests_do_not():
    text = SCRIPT.read_text(encoding="utf-8")
    prio = dict(re.findall(r'"(Live Translator \w+)" = (\d)', text.split("$Priority = @{", 1)[1].split("}", 1)[0]))
    assert prio == {"Live Translator Server": "4", "Live Translator Tunnel": "4", "Live Translator Update": "7"}
    assert "-Priority $Priority[$name]" in text


@pytest.mark.skipif(sys.platform != "win32" or not shutil.which("powershell"), reason="Windows PowerShell 5.1 only")
def test_windows_powershell_5_parses_it():
    check = ("$e=$null; [System.Management.Automation.Language.Parser]::ParseFile("
             f"'{SCRIPT}', [ref]$null, [ref]$e) | Out-Null; $e.Count")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", check], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "0", out.stdout + out.stderr
