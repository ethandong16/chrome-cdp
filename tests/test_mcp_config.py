"""Unit tests for MCP path resolution, config printing, client installation, and doctor checks."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from chrome_cdp import cli, server
from chrome_cdp.cli import lifecycle, mcp_cmd, mcp_config


def _make_exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_resolve_self_command_preserves_symlink_shim(tmp_path: Path) -> None:
    name = "chrome-cdp.exe" if sys.platform == "win32" else "chrome-cdp"
    target = _make_exe(tmp_path / "share" / "uv" / "tools" / "chrome-cdp" / "bin" / name)
    shim = tmp_path / ".local" / "bin" / name
    shim.parent.mkdir(parents=True, exist_ok=True)
    try:
        shim.symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows requires the Create symbolic links privilege or Developer Mode")
        raise

    inv = mcp_config.resolve_self_command(
        argv0=str(shim),
        python_executable=str(tmp_path / "python"),
    )
    assert inv.executable == str(shim)
    assert inv.argv == [str(shim)]
    assert inv.in_service_path is False
    assert inv.ephemeral is False
    assert inv.warning is None


def test_is_in_service_path_linux_macos_and_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert mcp_config.is_in_service_path("/usr/local/bin/chrome-cdp") is True
    assert mcp_config.is_in_service_path("/usr/bin/chrome-cdp") is True
    assert mcp_config.is_in_service_path("/home/alice/.local/bin/chrome-cdp") is False

    monkeypatch.setattr(sys, "platform", "darwin")
    assert mcp_config.is_in_service_path("/usr/bin/chrome-cdp") is True
    assert mcp_config.is_in_service_path("/opt/homebrew/bin/chrome-cdp") is False
    assert mcp_config.is_in_service_path("/Users/alice/.local/bin/chrome-cdp") is False

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    assert mcp_config.is_in_service_path(r"C:\Windows\System32\chrome-cdp.exe") is True
    assert mcp_config.is_in_service_path(r"C:\Users\alice\.local\bin\chrome-cdp.exe") is False


def test_custom_uv_cache_is_ephemeral(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = tmp_path / "custom cache"
    monkeypatch.setenv("UV_CACHE_DIR", str(cache))
    executable = _make_exe(cache / "archive-v0" / "example" / "Scripts" / "chrome-cdp.exe")
    uvx = _make_exe(tmp_path / "uvx.exe")
    monkeypatch.setattr(shutil, "which", lambda name: str(uvx) if name == "uvx" else None)
    invocation = mcp_config.resolve_self_command(argv0=str(executable))
    assert invocation.ephemeral and invocation.warning
    assert invocation.argv == [str(uvx), "chrome-cdp"]
    assert not mcp_config.is_ephemeral_path(str(tmp_path / "archive-v0" / "chrome-cdp.exe"))


def test_resolve_self_command_ephemeral_uvx_prefers_installed_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ephemeral_bin = _make_exe(
        tmp_path / ".cache" / "uv" / "archive-v0" / "abc123" / "bin" / "chrome-cdp"
    )
    installed = _make_exe(tmp_path / ".local" / "bin" / "chrome-cdp")
    monkeypatch.setattr(
        shutil, "which", lambda name: str(installed) if name == "chrome-cdp" else None
    )

    inv = mcp_config.resolve_self_command(
        argv0=str(ephemeral_bin),
        python_executable=str(tmp_path / "python"),
    )
    assert inv.executable == str(installed)
    assert inv.argv == [str(installed)]
    assert inv.ephemeral is False
    assert inv.warning is not None
    assert "ephemeral cache" in inv.warning


def test_resolve_self_command_ephemeral_uvx_falls_back_to_uvx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ephemeral_bin = _make_exe(
        tmp_path / ".cache" / "uv" / "archive-v0" / "abc123" / "bin" / "chrome-cdp"
    )
    uvx_bin = _make_exe(tmp_path / ".local" / "bin" / "uvx")
    monkeypatch.setattr(shutil, "which", lambda name: str(uvx_bin) if name == "uvx" else None)

    inv = mcp_config.resolve_self_command(
        argv0=str(ephemeral_bin),
        python_executable=str(tmp_path / "python"),
    )
    assert inv.executable == str(uvx_bin)
    assert inv.argv == [str(uvx_bin), "chrome-cdp"]
    assert inv.ephemeral is True
    assert inv.warning is not None
    assert "uv tool install chrome-cdp" in inv.warning


def test_resolve_self_command_module_invocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    venv_bin = tmp_path / "venv" / "bin"
    py_exe = _make_exe(venv_bin / "python")

    inv_mod = mcp_config.resolve_self_command(
        argv0="-m",
        python_executable=str(py_exe),
    )
    assert inv_mod.executable == str(py_exe)
    assert inv_mod.argv == [str(py_exe), "-m", "chrome_cdp.cli"]
    assert inv_mod.ephemeral is False

    sibling = _make_exe(venv_bin / "chrome-cdp")
    inv_sib = mcp_config.resolve_self_command(
        argv0="-m",
        python_executable=str(py_exe),
    )
    assert inv_sib.executable == str(sibling)
    assert inv_sib.argv == [str(sibling)]


def test_mcp_print_config_clients_and_flag_forwarding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exe = _make_exe(tmp_path / "dir with spaces" / "chrome-cdp")
    inv = mcp_config.CliInvocation(
        argv=[str(exe)],
        executable=str(exe),
        in_service_path=False,
        ephemeral=False,
    )
    monkeypatch.setattr(mcp_config, "resolve_self_command", lambda: inv)

    assert cli.main(["mcp", "--print-config", "opencode"]) == 0
    out = capsys.readouterr().out.strip()
    assert out == mcp_config.format_command(
        ["opencode", "mcp", "add", "--global", "chrome-cdp", "--", str(exe), "mcp", "--native"]
    )
    expected_quoted = f'"{exe}"' if sys.platform == "win32" else f"'{exe}'"
    assert expected_quoted in out

    assert (
        cli.main(
            [
                "mcp",
                "--slim",
                "--name",
                "work",
                "--port",
                "0",
                "--auto-restart",
                "--max-memory",
                "2048",
                "--extra-arg=--lang=en-US",
                "--print-config",
                "claude",
            ]
        )
        == 0
    )
    assert capsys.readouterr().out.strip() == mcp_config.format_command(
        [
            "claude",
            "mcp",
            "add",
            "--scope",
            "user",
            "chrome-cdp",
            "--",
            str(exe),
            "mcp",
            "--slim",
            "--name",
            "work",
            "--port",
            "0",
            "--auto-restart",
            "--max-memory",
            "2048",
            "--extra-arg=--lang=en-US",
        ]
    )

    assert cli.main(["mcp", "--native", "--attach", "9222", "--print-config", "codex"]) == 0
    assert capsys.readouterr().out.strip() == mcp_config.format_command(
        [
            "codex",
            "mcp",
            "add",
            "chrome-cdp",
            "--",
            str(exe),
            "mcp",
            "--native",
            "--attach",
            "http://127.0.0.1:9222",
        ]
    )

    for json_client in ("claude-desktop", "cursor", "json"):
        assert cli.main(["mcp", "--print-config", json_client]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload == {
            "mcpServers": {
                "chrome-cdp": {
                    "command": str(exe),
                    "args": ["mcp", "--native"],
                }
            }
        }


def test_mcp_print_config_devtools_forwards_args_and_warns_off_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exe = _make_exe(tmp_path / ".local" / "bin" / "chrome-cdp")
    npx_exe = _make_exe(tmp_path / ".nvm" / "bin" / "npx")
    inv = mcp_config.CliInvocation(
        argv=[str(exe)],
        executable=str(exe),
        in_service_path=False,
        ephemeral=False,
        warning="test ephemeral notice",
    )
    monkeypatch.setattr(mcp_config, "resolve_self_command", lambda: inv)
    monkeypatch.delenv("CHROME_CDP_MCP_BIN", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: str(npx_exe) if name == "npx" else None)

    rc = cli.main(
        [
            "mcp",
            "--devtools",
            "--mcp-package",
            "chrome-devtools-mcp@1.15.0",
            "--print-config",
            "opencode",
            "--",
            "--isolated",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == mcp_config.format_command(
        [
            "opencode",
            "mcp",
            "add",
            "--global",
            "chrome-cdp",
            "--",
            str(exe),
            "mcp",
            "--devtools",
            "--mcp-package",
            "chrome-devtools-mcp@1.15.0",
            "--",
            "--isolated",
        ]
    )
    assert "warning: test ephemeral notice" in captured.err
    assert "outside the default service PATH" in captured.err


def test_mcp_install_dry_run_exec_and_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exe = _make_exe(tmp_path / ".local" / "bin" / "chrome-cdp")
    inv = mcp_config.CliInvocation(
        argv=[str(exe)],
        executable=str(exe),
        in_service_path=False,
        ephemeral=False,
    )
    monkeypatch.setattr(mcp_config, "resolve_self_command", lambda: inv)

    # --dry-run without --install fails cleanly.
    assert cli.main(["mcp", "--dry-run"]) == 1
    assert "--dry-run can only be used with --install" in capsys.readouterr().err

    # Invalid settings fail before calling the installer.
    assert cli.main(["mcp", "--attach", "9222", "--supervise", "--install", "opencode"]) == 1
    assert "--attach cannot be combined" in capsys.readouterr().err

    # --dry-run prints exact command and never invokes subprocess.run.
    called: list[list[str]] = []

    def fail_run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise AssertionError("subprocess.run must not be called in --dry-run")

    monkeypatch.setattr(subprocess, "run", fail_run)
    assert cli.main(["mcp", "--slim", "--install", "opencode", "--dry-run"]) == 0
    assert capsys.readouterr().out.strip() == mcp_config.format_command(
        [
            "opencode",
            "mcp",
            "add",
            "--global",
            "chrome-cdp",
            "--",
            str(exe),
            "mcp",
            "--slim",
        ]
    )

    # Missing client CLI prints actionable manual command.
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert cli.main(["mcp", "--install", "opencode"]) == 1
    err = capsys.readouterr().err
    assert "'opencode' CLI not found in PATH" in err
    assert str(exe) in err

    # Present client CLI delegates via subprocess.run and propagates exit code.
    client_bin = _make_exe(tmp_path / "bin" / "claude")
    monkeypatch.setattr(shutil, "which", lambda name: str(client_bin) if name == "claude" else None)

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        called.append(cmd)
        return subprocess.CompletedProcess(args=cmd, returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert cli.main(["mcp", "--native", "--install", "claude"]) == 0
    assert called == [
        [
            str(client_bin),
            "mcp",
            "add",
            "--scope",
            "user",
            "chrome-cdp",
            "--",
            str(exe),
            "mcp",
            "--native",
        ]
    ]
    assert f"registered chrome-cdp in claude ({exe})" in capsys.readouterr().out

    def fake_fail_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=cmd, returncode=2)

    monkeypatch.setattr(subprocess, "run", fake_fail_run)
    assert cli.main(["mcp", "--install", "claude"]) == 2
    assert "claude exited with status 2" in capsys.readouterr().err


def test_mcp_devtools_missing_npx_error_mentions_service_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CHROME_CDP_MCP_BIN", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    args = cli.build_parser().parse_args(["mcp", "--devtools"])
    with pytest.raises(server.ServerError, match="systemd/launchd"):
        mcp_cmd.build_mcp_argv(args, "http://127.0.0.1:9222")


def test_doctor_reports_cli_path_and_service_path_hint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CHROME_CDP_HOME", str(home))
    monkeypatch.delenv("CHROME_CDP_MCP_BIN", raising=False)
    monkeypatch.setattr(server, "find_chrome", lambda _c=None: "/usr/bin/google-chrome")
    monkeypatch.setattr(lifecycle, "probe_chrome_version", lambda _p: "Google Chrome 130.0")
    monkeypatch.setattr(server, "port_available", lambda _p, _b="127.0.0.1": True)
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    off_path_inv = mcp_config.CliInvocation(
        argv=["/home/alice/.local/bin/chrome-cdp"],
        executable="/home/alice/.local/bin/chrome-cdp",
        in_service_path=False,
        ephemeral=False,
    )
    monkeypatch.setattr(mcp_config, "resolve_self_command", lambda: off_path_inv)

    assert cli.main(["doctor"]) == 0
    text_out = capsys.readouterr().out
    assert "outside default service PATH" in text_out
    assert "/home/alice/.local/bin/chrome-cdp" in text_out

    assert cli.main(["doctor", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["cli"] == {
        "path": "/home/alice/.local/bin/chrome-cdp",
        "argv": ["/home/alice/.local/bin/chrome-cdp"],
        "in_service_path": False,
        "ephemeral": False,
        "warning": None,
    }


def test_resolve_candidate_path_with_tilde_and_os_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    bin_path = _make_exe(fake_home / ".local" / "bin" / "chrome-cdp")
    monkeypatch.setenv("HOME", str(fake_home))
    if sys.platform == "win32":
        monkeypatch.setenv("USERPROFILE", str(fake_home))

    inv = mcp_config.resolve_self_command(
        argv0=os.path.join("~", ".local", "bin", "chrome-cdp"),
        python_executable=str(tmp_path / "python"),
    )
    assert inv.executable == str(bin_path)
    assert inv.ephemeral is False


def test_format_command_posix_and_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert (
        mcp_config.format_command(["/home/a b/chrome-cdp", "mcp", "--native"])
        == "'/home/a b/chrome-cdp' mcp --native"
    )

    monkeypatch.setattr(sys, "platform", "win32")
    assert (
        mcp_config.format_command([r"C:\Program Files\chrome-cdp.exe", "mcp", "--native"])
        == r'"C:\Program Files\chrome-cdp.exe" mcp --native'
    )
