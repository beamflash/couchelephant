"""Tests for app/aiservices.py: HTTP/CLI adapters, budgets, auth, version tracking, circuit breaker."""

import base64
import io
import json
import os
import stat
import sys
import time
from pathlib import Path

import httpx
import pytest
from PIL import Image

from app import aimodels, aiservices, db, paths


def _make_jpeg_bytes(w: int = 120, h: int = 80) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (40, 80, 120)).save(buf, format="JPEG")
    return buf.getvalue()


def _make_jwt(exp: int) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
    pay = base64.urlsafe_b64encode(json.dumps({"sub": "u1", "exp": exp}).encode()).decode().rstrip("=")
    return f"{hdr}.{pay}.sig"


def _write_exe(path: Path, body: str) -> str:
    path.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IRUSR)
    return str(path)


SAMPLE_SCHEMA = {
    "type": "object",
    "properties": {"breaks": {"type": "array"}},
    "required": ["breaks"],
}


def test_providers_labels_and_crud(tmp_path):
    assert aiservices.PROVIDERS == (
        "anthropic",
        "openai",
        "gemini",
        "openrouter",
        "openai_compat",
        "cli_claude",
        "cli_codex",
        "cli_agy",
        "cli_opencode",
    )
    for pid in aiservices.PROVIDERS:
        label = aiservices.PROVIDER_LABELS[pid]
        assert label
        assert "harness" not in label.lower()

    aiservices.save_provider(
        "cli_opencode",
        cli_path=str(tmp_path / "opencode"),
        daily_tokens_in_limit=50000,
        daily_tokens_out_limit=5000,
        extra_args="--agent vision",
        prompt_prefix="Strict JSON only.",
    )
    items = {p["id"]: p for p in aiservices.list_providers()}
    assert len(items) == len(aiservices.PROVIDERS)
    oc = items["cli_opencode"]
    assert oc["label"] == "OpenCode"
    assert oc["daily_tokens_in_limit"] == 50000
    assert oc["daily_tokens_out_limit"] == 5000
    assert oc["extra"]["extra_args"] == "--agent vision"
    assert oc["extra"]["prompt_prefix"] == "Strict JSON only."

    aiservices.disconnect_provider("cli_opencode")
    items2 = {p["id"]: p for p in aiservices.list_providers()}
    assert items2["cli_opencode"]["cli_path"] == ""
    assert items2["cli_opencode"]["daily_tokens_in_limit"] == 0
    assert items2["cli_opencode"]["extra"] == {}


def test_http_adapters_shapes_usage_and_conservative_fallback(monkeypatch):
    captured: list[tuple[str, str, dict, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode()) if request.content else {}
        captured.append((request.method, str(request.url), dict(request.headers), body))
        url = str(request.url)

        if "api.anthropic.com/v1/models" in url:
            return httpx.Response(200, json={"data": [{"id": "claude-haiku-4-5"}]})
        if "api.anthropic.com/v1/messages" in url:
            return httpx.Response(
                200,
                json={
                    "content": [{"type": "text", "text": '```json\n{"breaks":[{"start_s":10,"end_s":60}]}\n```'}],
                    "usage": {"input_tokens": 310, "output_tokens": 42},
                },
            )
        if "api.openai.com/v1/models" in url:
            return httpx.Response(200, json={"data": [{"id": "gpt-5-mini"}]})
        if "api.openai.com/v1/chat/completions" in url:
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": '{"breaks":[]}'}}],
                    "usage": {"prompt_tokens": 220, "completion_tokens": 18},
                },
            )
        if "generativelanguage.googleapis.com/v1beta/models/" in url and url.endswith(":generateContent"):
            return httpx.Response(
                200,
                json={
                    "candidates": [{"content": {"parts": [{"text": '{"breaks":[{"start_s":5,"end_s":35}]}'}]}}],
                    "usageMetadata": {"promptTokenCount": 400, "candidatesTokenCount": 25},
                },
            )
        if "generativelanguage.googleapis.com/v1beta/models" in url:
            return httpx.Response(
                200,
                json={"models": [{"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]}]},
            )
        if "127.0.0.1:11434/v1/models" in url:
            return httpx.Response(404, json={"error": "not found"})
        if "127.0.0.1:11434/api/tags" in url:
            return httpx.Response(200, json={"models": [{"name": "qwen2.5vl:7b"}]})
        if "127.0.0.1:11434/v1/chat/completions" in url:
            # Deliberately omit usage to exercise conservative estimate fallback.
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"breaks":[]}'}}]})
        return httpx.Response(404, json={"error": "unexpected"})

    monkeypatch.setattr(aiservices, "_transport", httpx.MockTransport(handler))
    db.set_setting("timezone", "America/Chicago")

    img = _make_jpeg_bytes(750, 100)  # (750*100)/750 = 100 image tokens

    aiservices.save_provider("anthropic", api_key="sk-ant-secret")
    res_ant = aiservices.analyze_vision("anthropic", "auto:fast", img, "Find ads", SAMPLE_SCHEMA)
    assert res_ant == {"breaks": [{"start_s": 10, "end_s": 60}]}
    assert aiservices.today_usage("anthropic")["tokens_in"] == 310
    assert aiservices.today_usage("anthropic")["tokens_out"] == 42

    aiservices.save_provider("openai", api_key="sk-oai-secret")
    res_oai = aiservices.analyze_vision("openai", "auto:fast", img, "Find ads", SAMPLE_SCHEMA)
    assert res_oai == {"breaks": []}
    assert aiservices.today_usage("openai")["tokens_in"] == 220
    assert aiservices.today_usage("openai")["tokens_out"] == 18

    aiservices.save_provider("gemini", api_key="AIza-secret")
    res_gem = aiservices.analyze_vision("gemini", "auto:fast", img, "Find ads", SAMPLE_SCHEMA)
    assert res_gem == {"breaks": [{"start_s": 5, "end_s": 35}]}
    assert aiservices.today_usage("gemini")["tokens_in"] == 400
    assert aiservices.today_usage("gemini")["tokens_out"] == 25

    aiservices.save_provider("openai_compat", base_url="http://127.0.0.1:11434")
    res_oll = aiservices.analyze_vision("openai_compat", "auto:fast", img, "Find ads", SAMPLE_SCHEMA)
    assert res_oll == {"breaks": []}
    oll_usage = aiservices.today_usage("openai_compat")
    assert oll_usage["tokens_in"] >= 100
    assert oll_usage["tokens_out"] >= 1
    assert oll_usage["calls"] == 1

    # Verify exact request shapes and reply limits on POST vision calls.
    posts = [c for c in captured if c[0] == "POST"]
    assert len(posts) == 4
    ant_post, oai_post, gem_post, oll_post = posts
    assert ant_post[2]["x-api-key"] == "sk-ant-secret"
    assert ant_post[3]["max_tokens"] == 1024
    assert ant_post[3]["messages"][0]["content"][0]["type"] == "image"
    assert oai_post[2]["authorization"] == "Bearer sk-oai-secret"
    # GPT-5 and the o-series refuse max_tokens; thinking needs room.
    assert oai_post[3]["max_completion_tokens"] == aiservices.THINKING_OUTPUT_TOKENS
    assert "max_tokens" not in oai_post[3]
    assert oai_post[3]["messages"][0]["content"][1]["type"] == "image_url"
    assert gem_post[2]["x-goog-api-key"] == "AIza-secret"
    assert gem_post[3]["generationConfig"]["maxOutputTokens"] == aiservices.THINKING_OUTPUT_TOKENS
    assert "inline_data" in gem_post[3]["contents"][0]["parts"][1]
    assert oll_post[1] == "http://127.0.0.1:11434/v1/chat/completions"
    assert oll_post[3]["max_tokens"] == 1024


def test_daily_token_budget_and_reset(monkeypatch):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if str(request.url).endswith("/v1/models"):
            return httpx.Response(200, json={"data": [{"id": "gpt-5-mini"}]})
        calls += 1
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"breaks":[]}'}}], "usage": {"prompt_tokens": 600, "completion_tokens": 50}},
        )

    monkeypatch.setattr(aiservices, "_transport", httpx.MockTransport(handler))
    aiservices.save_provider("openai", api_key="sk-test", daily_tokens_in_limit=0)
    img = _make_jpeg_bytes()

    # 0 = unlimited allows multiple calls.
    aiservices.analyze_vision("openai", "auto:fast", img, "Find ads", SAMPLE_SCHEMA)
    aiservices.analyze_vision("openai", "auto:fast", img, "Find ads", SAMPLE_SCHEMA)
    assert calls == 2
    assert aiservices.today_usage("openai")["tokens_in"] == 1200

    # Set daily cap below current usage -> blocks BEFORE network call.
    aiservices.save_provider("openai", daily_tokens_in_limit=1000)
    with pytest.raises(aiservices.AIError) as exc:
        aiservices.analyze_vision("openai", "auto:fast", img, "Find ads", SAMPLE_SCHEMA)
    assert exc.value.kind == "limit"
    assert calls == 2

    # Reset unblocks.
    aiservices.reset_today_usage("openai")
    aiservices.analyze_vision("openai", "auto:fast", img, "Find ads", SAMPLE_SCHEMA)
    assert calls == 3

    # Output token cap also blocks before any network call.
    aiservices.save_provider("openai", daily_tokens_in_limit=0, daily_tokens_out_limit=40)
    with pytest.raises(aiservices.AIError) as exc_out:
        aiservices.analyze_vision("openai", "auto:fast", img, "Find ads", SAMPLE_SCHEMA)
    assert exc_out.value.kind == "limit"
    assert calls == 3


def test_usage_day_uses_server_timezone(monkeypatch):
    # 2026-12-15 02:00:00 UTC is still 2026-12-14 20:00:00 CST in America/Chicago.
    ts_utc_next_day = 1797300000  # 2026-12-15T02:00:00Z
    monkeypatch.setattr(aiservices, "_now", lambda: ts_utc_next_day)
    db.set_setting("timezone", "America/Chicago")
    assert aiservices.today_usage("openai")["day"] == "2026-12-14"
    db.set_setting("timezone", "UTC")
    assert aiservices.today_usage("openai")["day"] == "2026-12-15"


def test_cli_env_strips_secrets_and_sets_docker_ai_home(tmp_path, monkeypatch):
    fake_ai = tmp_path / "data" / "ai"
    monkeypatch.setattr(paths, "_in_container", lambda: True)
    monkeypatch.setenv("COUCHELEPHANT_AI_HOME", str(fake_ai))
    monkeypatch.setenv("PLEX_TOKEN", "plex-secret")
    monkeypatch.setenv("TMDB_KEY", "tmdb-secret")
    monkeypatch.setenv("SPORTSDB_KEY", "sdb-secret")
    monkeypatch.setenv("PGPASSWORD", "pg-secret")
    monkeypatch.setenv("COUCHELEPHANT_DB", "/data/couchelephant.db")
    monkeypatch.setenv("COUCHELEPHANT_REPORT_API_KEY", "rep-secret")

    assert aiservices.ai_home() == str(fake_ai)
    assert (fake_ai / ".local" / "bin").is_dir()
    assert (fake_ai / "npm-global" / "bin").is_dir()
    assert (fake_ai / ".claude").is_dir()
    assert (fake_ai / ".codex").is_dir()

    env = aiservices.cli_env()
    for secret_key in (
        "PLEX_TOKEN",
        "TMDB_KEY",
        "SPORTSDB_KEY",
        "PGPASSWORD",
        "COUCHELEPHANT_DB",
        "COUCHELEPHANT_REPORT_API_KEY",
    ):
        assert secret_key not in env
    assert env["HOME"] == str(fake_ai)
    assert env["CLAUDE_CONFIG_DIR"] == str(fake_ai / ".claude")
    assert env["CODEX_HOME"] == str(fake_ai / ".codex")
    assert env["npm_config_prefix"] == str(fake_ai / "npm-global")
    assert str(fake_ai / ".local" / "bin") in env["PATH"]


def test_cli_adapters_claude_codex_agy_and_opencode(tmp_path, monkeypatch):
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    monkeypatch.setenv("PLEX_TOKEN", "should-be-stripped")
    monkeypatch.setenv("COUCHELEPHANT_SECRET", "also-stripped")

    claude_bin = _write_exe(
        tmp_path / "fake_claude",
        f"""
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["--version"]:
    print("claude 2.1.0")
    sys.exit(0)
if args[:2] == ["auth", "status"]:
    print(json.dumps({{"loggedIn": True}}))
    sys.exit(0)
Path({str(log_dir)!r}, "claude.json").write_text(json.dumps({{
    "args": args,
    "cwd": os.getcwd(),
    "cwd_mode": oct(os.stat(os.getcwd()).st_mode & 0o777),
    "has_sheet": os.path.exists("sheet.jpg"),
    "has_plex": "PLEX_TOKEN" in os.environ,
    "has_ce": any(k.startswith("COUCHELEPHANT_") for k in os.environ),
}}))
print(json.dumps({{
    "type": "result",
    "structured_output": {{"breaks": [{{"start_s": 120, "end_s": 240}}]}},
    "usage": {{"input_tokens": 500, "output_tokens": 30}},
}}))
""",
    )

    codex_bin = _write_exe(
        tmp_path / "fake_codex",
        f"""
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["--version"]:
    print("codex 0.9.1")
    sys.exit(0)
if args[:2] == ["login", "status"]:
    print("Logged in")
    sys.exit(0)
Path({str(log_dir)!r}, "codex.json").write_text(json.dumps({{
    "args": args,
    "cwd": os.getcwd(),
    "has_sheet": os.path.exists("sheet.jpg"),
    "has_schema": os.path.exists("schema.json"),
}}))
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": '{{"breaks":[]}}'}}}}))
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 111, "output_tokens": 22}}}}))
""",
    )

    agy_bin = _write_exe(
        tmp_path / "fake_agy",
        f"""
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["--version"]:
    print("agy 1.2.3")
    sys.exit(0)
if args[:2] == ["auth", "status"]:
    print("Authenticated")
    sys.exit(0)
if args == ["models"]:
    print("Fetching available models...")
    print("gemini-4-neon-high\\tGemini 4 Neon (High)")
    print("gemini-4-hydrogen-medium\\tGemini 4 Hydrogen (Medium)")
    sys.exit(0)
Path({str(log_dir)!r}, "agy.json").write_text(json.dumps({{"args": args, "cwd": os.getcwd()}}))
print(json.dumps({{"response": '{{"breaks":[{{"start_s":10,"end_s":40}}]}}', "usage": {{"input_tokens": 80, "output_tokens": 12}}}}))
""",
    )

    opencode_bin = _write_exe(
        tmp_path / "fake_opencode",
        f"""
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["--version"]:
    print("opencode 0.4.0")
    sys.exit(0)
if args[:2] == ["auth", "list"]:
    print("Logged in")
    sys.exit(0)
if args == ["models"]:
    print("anthropic/claude-haiku-4-5\\tClaude Haiku 4.5")
    sys.exit(0)
rec = json.loads(Path({str(log_dir)!r}, "opencode.json").read_text()) if Path({str(log_dir)!r}, "opencode.json").exists() else []
rec.append({{"args": args, "cwd": os.getcwd()}})
Path({str(log_dir)!r}, "opencode.json").write_text(json.dumps(rec))
print(json.dumps({{"type": "text", "part": {{"type": "text", "text": '{{"breaks":[{{"start_s":50,"end_s":90}}]}}'}}}}))
print(json.dumps({{"type": "step_finish", "part": {{"tokens": {{"input": 150, "output": 20}}}}}}))
""",
    )

    img = _make_jpeg_bytes()

    # cli_claude
    aiservices.save_provider("cli_claude", cli_path=claude_bin)
    r_c = aiservices.analyze_vision("cli_claude", "auto:fast", img, "Find ads", SAMPLE_SCHEMA)
    assert r_c == {"breaks": [{"start_s": 120, "end_s": 240}]}
    c_log = json.loads((log_dir / "claude.json").read_text())
    assert c_log["cwd_mode"] == "0o700"
    assert not os.path.exists(c_log["cwd"])
    assert c_log["has_sheet"] is True
    assert c_log["has_plex"] is False
    assert c_log["has_ce"] is False
    assert "--model" in c_log["args"] and "haiku" in c_log["args"]
    assert aiservices.today_usage("cli_claude")["tokens_in"] == 500

    # cli_codex
    aiservices.save_provider("cli_codex", cli_path=codex_bin)
    r_x = aiservices.analyze_vision("cli_codex", "auto:fast", img, "Find ads", SAMPLE_SCHEMA)
    assert r_x == {"breaks": []}
    x_log = json.loads((log_dir / "codex.json").read_text())
    assert not os.path.exists(x_log["cwd"])
    assert x_log["args"][0] == "exec" and x_log["args"][1] == "-i"
    assert "--ephemeral" in x_log["args"] and "--skip-git-repo-check" in x_log["args"]
    assert x_log["has_schema"] is True
    assert aiservices.today_usage("cli_codex")["tokens_in"] == 111

    # cli_agy
    aiservices.save_provider("cli_agy", cli_path=agy_bin)
    r_a = aiservices.analyze_vision("cli_agy", "auto:fast", img, "Find ads", SAMPLE_SCHEMA)
    assert r_a == {"breaks": [{"start_s": 10, "end_s": 40}]}
    a_log = json.loads((log_dir / "agy.json").read_text())
    assert not os.path.exists(a_log["cwd"])
    assert "gemini-4-hydrogen-medium" in a_log["args"]
    assert "--disable-slash-commands" in a_log["args"]
    assert "--add-dir" in a_log["args"]

    # cli_opencode: default omits --model, includes extra_args & prompt_prefix; custom passes --model.
    aiservices.save_provider(
        "cli_opencode",
        cli_path=opencode_bin,
        extra_args="--agent fast-vision",
        prompt_prefix="PREFIX:",
    )
    r_o1 = aiservices.analyze_vision("cli_opencode", "opencode_default", img, "Find ads", SAMPLE_SCHEMA)
    assert r_o1 == {"breaks": [{"start_s": 50, "end_s": 90}]}
    r_o2 = aiservices.analyze_vision("cli_opencode", "custom/my-vl-model", img, "Find ads", SAMPLE_SCHEMA)
    assert r_o2 == {"breaks": [{"start_s": 50, "end_s": 90}]}
    oc_logs = json.loads((log_dir / "opencode.json").read_text())
    assert "--model" not in oc_logs[0]["args"]
    assert oc_logs[0]["args"][:3] == ["run", "--agent", "fast-vision"]
    assert "--file" in oc_logs[0]["args"] and "--format" in oc_logs[0]["args"]
    assert oc_logs[0]["args"][-1].startswith("PREFIX:")
    assert "--model" in oc_logs[1]["args"] and "custom/my-vl-model" in oc_logs[1]["args"]
    assert not os.path.exists(oc_logs[0]["cwd"])
    assert aiservices.today_usage("cli_opencode")["tokens_in"] == 300


def _pid_dead(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.exists():
        try:
            content = stat_path.read_text(encoding="utf-8", errors="replace")
            rparen = content.rfind(")")
            if rparen != -1:
                state = content[rparen + 1 :].lstrip()[:1]
                if state == "Z":
                    return True
        except OSError:
            return True
    return False


def test_cli_timeout_kills_process_group_and_cleans_tempdir(tmp_path):
    pid_file = tmp_path / "child.pid"
    cwd_file = tmp_path / "cwd.txt"
    slow_bin = _write_exe(
        tmp_path / "slow_claude",
        f"""
import os, subprocess, sys, time
from pathlib import Path
if sys.argv[1:] == ["--version"]:
    print("claude 1.0")
    sys.exit(0)
Path({str(cwd_file)!r}).write_text(os.getcwd())
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path({str(pid_file)!r}).write_text(str(child.pid))
time.sleep(60)
""",
    )
    aiservices.save_provider("cli_claude", cli_path=slow_bin)
    with pytest.raises(aiservices.AIError) as exc:
        aiservices.analyze_vision("cli_claude", "auto:fast", _make_jpeg_bytes(), "Find ads", SAMPLE_SCHEMA, timeout=0.4)
    assert exc.value.kind == "runtime"

    # Temp dir removed in finally.
    temp_dir = cwd_file.read_text().strip()
    assert not os.path.exists(temp_dir)

    # Grandchild in process group was killed cleanly (including zombie in container).
    child_pid = int(pid_file.read_text().strip())
    deadline = time.time() + 2.0
    while time.time() < deadline:
        if _pid_dead(child_pid):
            break
        time.sleep(0.05)
    else:
        pytest.fail(f"Child process {child_pid} survived timeout")


def test_model_not_found_auto_refreshes_once_and_never_escalates_to_flagship(monkeypatch):
    catalog_version = 1

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal catalog_version
        url = str(request.url)
        if url.endswith("/v1/models"):
            if catalog_version == 1:
                return httpx.Response(200, json={"data": [{"id": "claude-sonnet-4-5"}, {"id": "claude-fable-6-0"}]})
            return httpx.Response(200, json={"data": [{"id": "claude-sonnet-5-5"}, {"id": "claude-fable-6-0"}]})
        body = json.loads(request.content.decode())
        if body["model"] == "claude-sonnet-4-5":
            catalog_version = 2
            return httpx.Response(404, json={"error": {"type": "not_found_error", "message": "model_not_found: claude-sonnet-4-5"}})
        if body["model"] == "claude-sonnet-5-5":
            return httpx.Response(
                200,
                json={"content": [{"type": "text", "text": '{"breaks":[]}'}], "usage": {"input_tokens": 10, "output_tokens": 5}},
            )
        return httpx.Response(400, json={"error": {"message": "unexpected model"}})

    monkeypatch.setattr(aiservices, "_transport", httpx.MockTransport(handler))
    aiservices.save_provider("anthropic", api_key="sk-ant")
    aiservices.refresh_models("anthropic")

    res = aiservices.analyze_vision("anthropic", "claude-sonnet-4-5", _make_jpeg_bytes(), "Find ads", SAMPLE_SCHEMA)
    assert res == {"breaks": []}

    # Now remove sonnet completely -> only fable/opus remain -> NEVER escalate to flagship.
    def flagship_only(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/v1/models"):
            return httpx.Response(200, json={"data": [{"id": "claude-fable-6-0"}, {"id": "claude-opus-5-5"}]})
        return httpx.Response(404, json={"error": {"message": "model_not_found"}})

    monkeypatch.setattr(aiservices, "_transport", httpx.MockTransport(flagship_only))
    with pytest.raises(aiservices.AIError) as exc:
        aiservices.analyze_vision("anthropic", "claude-sonnet-5-5", _make_jpeg_bytes(), "Find ads", SAMPLE_SCHEMA)
    assert exc.value.kind == "config"
    assert aiservices.is_paused("anthropic") == "config"


def test_circuit_breaker_auth_expired_backoff_and_test_provider_recovery(monkeypatch):
    fake_now = 1_700_000_000
    monkeypatch.setattr(aiservices, "_now", lambda: fake_now)

    mode = "401"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/v1/models"):
            if mode == "401":
                return httpx.Response(401, json={"error": "invalid api key"})
            return httpx.Response(200, json={"data": [{"id": "gpt-5-mini"}]})
        if mode == "401":
            return httpx.Response(401, json={"error": "invalid api key"})
        if mode == "429":
            return httpx.Response(429, json={"error": "rate limit"})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"ok":true}'}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}},
        )

    monkeypatch.setattr(aiservices, "_transport", httpx.MockTransport(handler))
    aiservices.save_provider("openai", api_key="sk-bad")
    # Pre-seed model cache so vision call runs directly.
    with db.tx() as c:
        c.execute("UPDATE ai_providers SET models_json = ? WHERE id = 'openai'", (json.dumps([{"id": "gpt-5-mini", "label": "gpt-5-mini", "tier": "fast"}]),))

    with pytest.raises(aiservices.AIError) as exc:
        aiservices.analyze_vision("openai", "auto:fast", _make_jpeg_bytes(), "Find ads", SAMPLE_SCHEMA)
    assert exc.value.kind == "auth_expired"
    assert aiservices.is_paused("openai") == "auth_expired"

    # Re-save clears pause; test transient 429 backoff: 5m -> 30m -> 2h.
    mode = "429"
    aiservices.save_provider("openai", api_key="sk-good")
    assert aiservices.is_paused("openai") is None

    # Fail 1 -> 5 min (300s)
    with pytest.raises(aiservices.AIError) as exc1:
        aiservices.analyze_vision("openai", "auto:fast", _make_jpeg_bytes(), "Find ads", SAMPLE_SCHEMA)
    assert exc1.value.kind == "quota"
    assert aiservices.is_paused("openai", now=fake_now + 299) == "quota"
    assert aiservices.is_paused("openai", now=fake_now + 301) is None

    # Fail 2 -> 30 min (1800s)
    fake_now += 301
    with pytest.raises(aiservices.AIError):
        aiservices.analyze_vision("openai", "auto:fast", _make_jpeg_bytes(), "Find ads", SAMPLE_SCHEMA)
    assert aiservices.is_paused("openai", now=fake_now + 1799) == "quota"
    assert aiservices.is_paused("openai", now=fake_now + 1801) is None

    # Fail 3 -> 2 hours (7200s)
    fake_now += 1801
    with pytest.raises(aiservices.AIError):
        aiservices.analyze_vision("openai", "auto:fast", _make_jpeg_bytes(), "Find ads", SAMPLE_SCHEMA)
    assert aiservices.is_paused("openai", now=fake_now + 7199) == "quota"
    row = db.one("SELECT consecutive_fails FROM ai_providers WHERE id = 'openai'")
    assert row["consecutive_fails"] == 3

    # test_provider() clears paused state on pass.
    mode = "ok"
    res = aiservices.test_provider("openai")
    assert res["ok"] is True
    assert aiservices.is_paused("openai") is None
    row2 = db.one("SELECT consecutive_fails, paused_reason, auth_state FROM ai_providers WHERE id = 'openai'")
    assert row2["consecutive_fails"] == 0
    assert row2["paused_reason"] == ""
    assert row2["auth_state"] == "ready"


def test_expiry_detection_update_needed_and_version_tracking(tmp_path, monkeypatch):
    fake_now = 1_700_000_000
    monkeypatch.setattr(aiservices, "_now", lambda: fake_now)

    ai_home_dir = tmp_path / "ai_home"
    monkeypatch.setenv("COUCHELEPHANT_AI_HOME", str(ai_home_dir))
    codex_home = ai_home_dir / ".codex"
    codex_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    (codex_home / "auth.json").write_text(
        json.dumps({"tokens": {"access_token": _make_jwt(fake_now + 12 * 3600)}}),
        encoding="utf-8",
    )
    codex_bin = _write_exe(
        tmp_path / "codex_exp",
        """
import sys
if sys.argv[1:] == ["--version"]:
    sys.exit(1)  # --version failure must never fail auth
if sys.argv[1:3] == ["login", "status"]:
    print("Logged in using ChatGPT")
    sys.exit(0)
""",
    )
    aiservices.save_provider("cli_codex", cli_path=codex_bin)
    auth_info = aiservices.check_auth("cli_codex")
    assert auth_info["auth_state"] == "expiring"

    # Needs-update / changed-flags detection + silent version tracking on cli_agy.
    ver_file = tmp_path / "agy_ver.txt"
    ver_file.write_text("1.0.0", encoding="utf-8")
    models_calls = 0
    mode_file = tmp_path / "agy_mode.txt"
    mode_file.write_text("ok", encoding="utf-8")

    agy_bin = _write_exe(
        tmp_path / "agy_upd",
        f"""
import json, sys
from pathlib import Path
args = sys.argv[1:]
ver = Path({str(ver_file)!r}).read_text().strip()
mode = Path({str(mode_file)!r}).read_text().strip()
if args == ["--version"]:
    print(f"agy {{ver}}")
    sys.exit(0)
if args[:2] == ["auth", "status"]:
    print("Ready")
    sys.exit(0)
if args == ["models"]:
    print(f"gemini-4-hydrogen-medium\\tGemini 4 Hydrogen ({{ver}})")
    sys.exit(0)
if mode == "bad_flag":
    sys.stderr.write("error: unknown option '--disable-slash-commands'\\n")
    sys.exit(2)
print(json.dumps({{"response": '{{"breaks":[]}}'}}))
""",
    )
    aiservices.save_provider("cli_agy", cli_path=agy_bin)
    auth1 = aiservices.check_auth("cli_agy")
    assert auth1["cli_version"] == "agy 1.0.0"
    assert db.one("SELECT cli_version FROM ai_providers WHERE id = 'cli_agy'")["cli_version"] == "agy 1.0.0"

    # Bump version -> check_auth silently refreshes model catalog.
    ver_file.write_text("1.1.0", encoding="utf-8")
    auth2 = aiservices.check_auth("cli_agy")
    assert auth2["cli_version"] == "agy 1.1.0"
    cached_models = json.loads(db.one("SELECT models_json FROM ai_providers WHERE id = 'cli_agy'")["models_json"])
    assert any("1.1.0" in m["label"] for m in cached_models)

    # Unknown option triggers AIError(kind="update_needed") with friendly label and zero "harness".
    mode_file.write_text("bad_flag", encoding="utf-8")
    with pytest.raises(aiservices.AIError) as exc:
        aiservices.analyze_vision("cli_agy", "auto:fast", _make_jpeg_bytes(), "Find ads", SAMPLE_SCHEMA)
    assert exc.value.kind == "update_needed"
    assert "AGY CLI" in str(exc.value)
    assert "harness" not in str(exc.value).lower()
    assert aiservices.is_paused("cli_agy") == "update_needed"
    _ = models_calls


def test_malformed_http_200_html_and_bad_json_shapes_raise_runtime_aierror(monkeypatch):
    # (a) HTML 200 body from openai_compat / anthropic / gemini -> AIError(kind="runtime") + records failure.
    for pid, setup_kw, cached_model in (
        ("openai_compat", {"base_url": "http://127.0.0.1:11434"}, "qwen2.5vl:7b"),
        ("anthropic", {"api_key": "sk-ant"}, "claude-haiku-4-5"),
        ("gemini", {"api_key": "AIza-gem"}, "gemini-2.5-flash"),
    ):
        monkeypatch.setattr(
            aiservices,
            "_transport",
            httpx.MockTransport(lambda req: httpx.Response(200, text="<html><body>Login</body></html>")),
        )
        aiservices.save_provider(pid, **setup_kw)
        with db.tx() as c:
            c.execute(
                "UPDATE ai_providers SET models_json = ? WHERE id = ?",
                (json.dumps([{"id": cached_model, "label": cached_model, "tier": "fast"}]), pid),
            )
        with pytest.raises(aiservices.AIError) as exc:
            aiservices.analyze_vision(pid, "auto:fast", _make_jpeg_bytes(), "Find ads", SAMPLE_SCHEMA)
        assert exc.value.kind == "runtime"
        assert aiservices.is_paused(pid) == "runtime"

        # HTML 200 on refresh_models also raises AIError(kind="runtime"), never JSONDecodeError.
        with pytest.raises(aiservices.AIError) as m_exc:
            aiservices.refresh_models(pid)
        assert m_exc.value.kind == "runtime"

    # (b) null / [] / {"choices": [None]} / malformed nested shapes -> AIError(kind="runtime").
    bad_bodies = [
        ("openai", {"api_key": "sk-oai"}, "gpt-5-mini", "null"),
        ("openai", {"api_key": "sk-oai"}, "gpt-5-mini", "[]"),
        ("openai", {"api_key": "sk-oai"}, "gpt-5-mini", '{"choices": [null]}'),
        ("openai", {"api_key": "sk-oai"}, "gpt-5-mini", '{"choices": [{"message": null}]}'),
        ("anthropic", {"api_key": "sk-ant"}, "claude-haiku-4-5", '{"content": null}'),
        ("gemini", {"api_key": "AIza-gem"}, "gemini-2.5-flash", '{"candidates": [{"content": null}]}'),
    ]
    for pid, setup_kw, cached_model, raw_body in bad_bodies:
        monkeypatch.setattr(
            aiservices,
            "_transport",
            httpx.MockTransport(lambda req, b=raw_body: httpx.Response(200, text=b)),
        )
        aiservices.save_provider(pid, **setup_kw)
        with db.tx() as c:
            c.execute(
                "UPDATE ai_providers SET models_json = ? WHERE id = ?",
                (json.dumps([{"id": cached_model, "label": cached_model, "tier": "fast"}]), pid),
            )
        with pytest.raises(aiservices.AIError) as exc:
            aiservices.analyze_vision(pid, "auto:fast", _make_jpeg_bytes(), "Find ads", SAMPLE_SCHEMA)
        assert exc.value.kind == "runtime"


def test_models_404_model_not_found_never_leaks_internal_exception(monkeypatch):
    # (c) 404 with "model not found" from /models -> raises AIError, never _ModelNotFoundError.
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": {"message": "model not found"}})

    monkeypatch.setattr(aiservices, "_transport", httpx.MockTransport(handler))
    for pid, setup_kw in (
        ("openai", {"api_key": "sk-oai"}),
        ("anthropic", {"api_key": "sk-ant"}),
        ("gemini", {"api_key": "AIza-gem"}),
        ("openai_compat", {"base_url": "http://127.0.0.1:11434"}),
    ):
        aiservices.save_provider(pid, **setup_kw)
        with pytest.raises(aiservices.AIError) as exc:
            aiservices.refresh_models(pid)
        assert exc.value.kind == "config"
        with pytest.raises(aiservices.AIError) as exc_v:
            aiservices.analyze_vision(pid, "auto:fast", _make_jpeg_bytes(), "Find ads", SAMPLE_SCHEMA)
        assert exc_v.value.kind == "config"


def test_codex_models_cache_parsing_and_tiering(tmp_path, monkeypatch):
    ai_home_dir = tmp_path / "ai_home"
    monkeypatch.setenv("COUCHELEPHANT_AI_HOME", str(ai_home_dir))
    codex_home = ai_home_dir / ".codex"
    codex_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    (codex_home / "models_cache.json").write_text(
        json.dumps(
            {
                "models": [
                    {
                        "slug": "gpt-6.3-astra",
                        "display_name": "GPT-6.3 Astra",
                        "visibility": "list",
                        "input_modalities": ["text", "image"],
                    },
                    {
                        "slug": "gpt-6.2-sol",
                        "display_name": "GPT-6.2 Sol",
                        "visibility": "list",
                        "input_modalities": ["text", "image"],
                    },
                    {
                        "slug": "gpt-6.1-terra",
                        "display_name": "GPT-6.1 Terra",
                        "visibility": "list",
                        "input_modalities": ["text", "image"],
                    },
                    {
                        "slug": "gpt-6-luna",
                        "display_name": "GPT-6 Luna",
                        "visibility": "list",
                        "input_modalities": ["text", "image"],
                    },
                    {
                        "slug": "gpt-6-hidden",
                        "display_name": "Hidden",
                        "visibility": "hide",
                        "input_modalities": ["text", "image"],
                    },
                    {
                        "slug": "gpt-6-text-only",
                        "display_name": "Text Only",
                        "visibility": "list",
                        "input_modalities": ["text"],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    codex_bin = _write_exe(
        tmp_path / "fake_codex_cache",
        """
import sys
if sys.argv[1:] == ["--version"]:
    print("codex 0.10.0")
    sys.exit(0)
sys.stderr.write("models subcommand should not be called when cache exists\\n")
sys.exit(2)
""",
    )
    aiservices.save_provider("cli_codex", cli_path=codex_bin)
    models = aiservices.refresh_models("cli_codex")
    by_id = {m["id"]: m for m in models}
    assert set(by_id) == {"gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna"}
    assert by_id["gpt-6.3-astra"]["tier"] == "flagship"
    assert by_id["gpt-6.2-sol"]["tier"] == "balanced"
    assert by_id["gpt-6.1-terra"]["tier"] == "balanced"
    assert by_id["gpt-6-luna"]["tier"] == "fast"
    assert aimodels.pick_default(models, role="fast") == "gpt-6-luna"
    assert aimodels.pick_default(models, role="balanced") == "gpt-6.2-sol"


def test_codex_auth_refresh_token_stays_ready_vs_missing_expires(tmp_path, monkeypatch):
    fake_now = 1_700_000_000
    monkeypatch.setattr(aiservices, "_now", lambda: fake_now)

    ai_home_dir = tmp_path / "ai_home"
    monkeypatch.setenv("COUCHELEPHANT_AI_HOME", str(ai_home_dir))
    codex_home = ai_home_dir / ".codex"
    codex_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    codex_bin = _write_exe(
        tmp_path / "codex_auth",
        """
import sys
if sys.argv[1:] == ["--version"]:
    print("codex 0.10.0")
    sys.exit(0)
if sys.argv[1:3] == ["login", "status"]:
    print("Logged in using ChatGPT")
    sys.exit(0)
sys.exit(1)
""",
    )
    aiservices.save_provider("cli_codex", cli_path=codex_bin)

    # Short-lived access_token JWT with refresh_token stays ready.
    (codex_home / "auth.json").write_text(
        json.dumps(
            {
                "tokens": {
                    "access_token": _make_jwt(fake_now + 60),
                    "refresh_token": "rt_valid_token",
                }
            }
        ),
        encoding="utf-8",
    )
    ready_info = aiservices.check_auth("cli_codex")
    assert ready_info["auth_state"] == "ready"
    assert ready_info["expires_at"] is None

    # Same short-lived access_token without refresh_token warns as expiring.
    (codex_home / "auth.json").write_text(
        json.dumps({"tokens": {"access_token": _make_jwt(fake_now + 60)}}),
        encoding="utf-8",
    )
    exp_info = aiservices.check_auth("cli_codex")
    assert exp_info["auth_state"] == "expiring"
    assert exp_info["expires_at"] == fake_now + 60


def test_agy_check_auth_probes_models_and_fallback_accepts_unexpected_argument(tmp_path):
    agy_calls = tmp_path / "agy_calls.json"
    agy_bin = _write_exe(
        tmp_path / "agy_models_only",
        f"""
import json, sys
from pathlib import Path
args = sys.argv[1:]
calls_p = Path({str(agy_calls)!r})
calls = json.loads(calls_p.read_text()) if calls_p.exists() else []
calls.append(args)
calls_p.write_text(json.dumps(calls))
if args == ["--version"]:
    print("agy 1.2.4")
    sys.exit(0)
if args[:1] == ["auth"]:
    sys.stderr.write("error: unexpected argument 'auth'\\n")
    sys.exit(2)
if args == ["models"]:
    print("gemini-4-hydrogen-medium\\tGemini 4 Hydrogen (Medium)")
    sys.exit(0)
sys.exit(1)
""",
    )
    aiservices.save_provider("cli_agy", cli_path=agy_bin)
    info = aiservices.check_auth("cli_agy")
    assert info["auth_state"] == "ready"
    recorded = json.loads(agy_calls.read_text())
    assert ["models"] in recorded
    assert all(call[:1] != ["auth"] for call in recorded)

    # Multi-command fallback accepts "unexpected argument" as an unsupported first subcommand.
    oc_calls = tmp_path / "oc_calls.json"
    oc_bin = _write_exe(
        tmp_path / "oc_unexpected",
        f"""
import json, sys
from pathlib import Path
args = sys.argv[1:]
calls_p = Path({str(oc_calls)!r})
calls = json.loads(calls_p.read_text()) if calls_p.exists() else []
calls.append(args)
calls_p.write_text(json.dumps(calls))
if args == ["--version"]:
    print("opencode 0.4.1")
    sys.exit(0)
if args[:2] == ["auth", "list"]:
    sys.stderr.write("error: unexpected argument 'list'\\n")
    sys.exit(2)
if args == ["models"]:
    print("anthropic/claude-haiku-4-5\\tClaude Haiku 4.5")
    sys.exit(0)
sys.exit(1)
""",
    )
    aiservices.save_provider("cli_opencode", cli_path=oc_bin)
    oc_info = aiservices.check_auth("cli_opencode")
    assert oc_info["auth_state"] == "ready"
    oc_recorded = json.loads(oc_calls.read_text())
    assert ["auth", "list"] in oc_recorded and ["models"] in oc_recorded


def test_cli_flag_ordering_codex_default_omission_and_claude_cache_tokens(tmp_path):
    log_dir = tmp_path / "logs"
    log_dir.mkdir()

    claude_bin = _write_exe(
        tmp_path / "claude_flags",
        f"""
import json, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["--version"]:
    print("claude 2.1.5")
    sys.exit(0)
if args[:2] == ["auth", "status"]:
    print(json.dumps({{"loggedIn": True}}))
    sys.exit(0)
Path({str(log_dir)!r}, "claude_args.json").write_text(json.dumps(args))
print(json.dumps({{
    "type": "result",
    "structured_output": {{"breaks": []}},
    "usage": {{
        "input_tokens": 500,
        "cache_creation_input_tokens": 120,
        "cache_read_input_tokens": 80,
        "output_tokens": 25,
    }},
}}))
""",
    )
    agy_bin = _write_exe(
        tmp_path / "agy_flags",
        f"""
import json, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["--version"]:
    print("agy 1.2.4")
    sys.exit(0)
if args == ["models"]:
    print("gemini-4-hydrogen-medium\\tGemini 4 Hydrogen (Medium)")
    sys.exit(0)
Path({str(log_dir)!r}, "agy_args.json").write_text(json.dumps(args))
print(json.dumps({{"response": '{{"breaks":[]}}', "usage": {{"input_tokens": 40, "output_tokens": 10}}}}))
""",
    )
    codex_bin = _write_exe(
        tmp_path / "codex_flags",
        f"""
import json, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["--version"]:
    print("codex 0.10.0")
    sys.exit(0)
rec_p = Path({str(log_dir)!r}, "codex_args.json")
rec = json.loads(rec_p.read_text()) if rec_p.exists() else []
rec.append(args)
rec_p.write_text(json.dumps(rec))
Path({str(log_dir)!r}, "codex_schema.json").write_text(Path(args[args.index("--output-schema") + 1]).read_text())
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": '{{"breaks":[]}}'}}}}))
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 50, "output_tokens": 10}}}}))
""",
    )

    img = _make_jpeg_bytes()

    # Claude places -- before prompt and sums cache_creation + cache_read input tokens.
    aiservices.save_provider("cli_claude", cli_path=claude_bin)
    aiservices.analyze_vision("cli_claude", "auto:fast", img, "Find ads", SAMPLE_SCHEMA)
    c_args = json.loads((log_dir / "claude_args.json").read_text())
    assert c_args[-2] == "--"
    assert c_args[-1].startswith("The picture is sheet.jpg")
    assert c_args.index("--allowedTools") < c_args.index("--")
    # Read is the only tool Claude has: with Bash on offer, Haiku tried a
    # script, was refused, and stopped with no answer (2026-12-16).
    assert c_args[c_args.index("--tools") + 1] == "Read"
    assert aiservices.CLI_RULE in c_args[-1]
    assert aiservices.today_usage("cli_claude")["tokens_in"] == 700
    assert aiservices.today_usage("cli_claude")["tokens_out"] == 25

    # AGY places -p <prompt> at the end so -p never eats --model.
    aiservices.save_provider("cli_agy", cli_path=agy_bin)
    aiservices.analyze_vision("cli_agy", "auto:fast", img, "Find ads", SAMPLE_SCHEMA)
    a_args = json.loads((log_dir / "agy_args.json").read_text())
    assert a_args[-2] == "-p"
    assert a_args[-1].startswith("The picture is sheet.jpg")
    assert a_args.index("--model") < a_args.index("-p")
    assert aiservices.CLI_RULE in a_args[-1]

    # Codex omits -m when model is empty or codex_default, and includes -m when set.
    aiservices.save_provider("cli_codex", cli_path=codex_bin)
    row = aiservices._get_row("cli_codex")
    aiservices._call_cli_vision("cli_codex", row, "", img, "Find ads", SAMPLE_SCHEMA, 10.0)
    aiservices._call_cli_vision("cli_codex", row, "codex_default", img, "Find ads", SAMPLE_SCHEMA, 10.0)
    aiservices._call_cli_vision("cli_codex", row, "gpt-6-luna", img, "Find ads", SAMPLE_SCHEMA, 10.0)
    # Codex sends the schema in OpenAI's strict mode: every object needs
    # additionalProperties false, or every call fails with HTTP 400.
    sent = json.loads((log_dir / "codex_schema.json").read_text())
    assert sent["additionalProperties"] is False
    assert aiservices.CLI_RULE in json.loads((log_dir / "codex_args.json").read_text())[-1][-1]
    x_runs = json.loads((log_dir / "codex_args.json").read_text())
    assert "-m" not in x_runs[0]
    assert "-m" not in x_runs[1]
    assert "-m" in x_runs[2] and "gpt-6-luna" in x_runs[2]


def test_quota_markers_ignore_timing_429ms_and_persistent_dir_strips_whitespace(monkeypatch):
    err_timing = aiservices._classify_cli_failure("cli_claude", "", "completed in 429ms: bad json", 1)
    assert err_timing.kind == "runtime"

    for msg in ("HTTP 429", "status 429", "error 429", "(429)", "429 too many", "failed with 429"):
        err_quota = aiservices._classify_cli_failure("cli_claude", "", msg, 1)
        assert err_quota.kind == "quota", msg

    monkeypatch.setattr(aiservices.paths, "_in_container", lambda: False)
    monkeypatch.setenv("COUCHELEPHANT_AI_HOME", "   ")
    assert aiservices._using_persistent_ai_dir() is False


OPENROUTER_MODELS = {"data": [
    {"id": "openai/gpt-6-luna", "name": "GPT-6 Luna",
     "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]}},
    {"id": "openai/gpt-6-luna:batch", "name": "GPT-6 Luna (batch)",
     "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]}},
    {"id": "deepseek/text-only-mini", "name": "Text only",
     "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]}},
    {"id": "google/gemini-nano-banana-3", "name": "Makes pictures",
     "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["image", "text"]}},
]}


def test_openrouter_lists_only_models_that_read_pictures_and_answer_in_text(monkeypatch):
    from app import aimodels
    ids = [m["id"] for m in aimodels.parse_api_models("openrouter", OPENROUTER_MODELS)]
    assert ids == ["openai/gpt-6-luna"]


def test_openrouter_end_to_end(monkeypatch):
    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        body = json.loads(request.content) if request.content else None
        captured.append((request.method, url, dict(request.headers), body))
        if url == "https://openrouter.ai/api/v1/models":
            return httpx.Response(200, json=OPENROUTER_MODELS)
        if url == "https://openrouter.ai/api/v1/key":
            return httpx.Response(200, json={"data": {"label": "x"}})
        if url == "https://openrouter.ai/api/v1/chat/completions":
            return httpx.Response(200, json={
                "choices": [{"message": {"content": '{"breaks":[]}'}}],
                "usage": {"prompt_tokens": 300, "completion_tokens": 20}})
        return httpx.Response(404, json={"error": "unexpected"})

    monkeypatch.setattr(aiservices, "_transport", httpx.MockTransport(handler))
    aiservices.save_provider("openrouter", api_key="sk-or-secret")
    assert aiservices.check_auth("openrouter")["auth_state"] == "ready"
    res = aiservices.analyze_vision("openrouter", "auto:fast", _make_jpeg_bytes(), "Find ads", SAMPLE_SCHEMA)
    assert res == {"breaks": []}
    post = [c for c in captured if c[0] == "POST"][0]
    assert post[3]["model"] == "openai/gpt-6-luna"
    assert post[2]["authorization"] == "Bearer sk-or-secret"
    assert post[2]["x-title"] == "CouchElephant"
    assert post[3]["response_format"] == {"type": "json_object"}
    assert aiservices.today_usage("openrouter")["tokens_in"] == 300


def test_openrouter_bad_key_is_caught_though_models_are_public(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/v1/models"):
            return httpx.Response(200, json=OPENROUTER_MODELS)
        return httpx.Response(401, json={"error": {"message": "No auth credentials found"}})

    monkeypatch.setattr(aiservices, "_transport", httpx.MockTransport(handler))
    aiservices.save_provider("openrouter", api_key="sk-or-wrong")
    assert aiservices.check_auth("openrouter")["auth_state"] != "ready"


def test_out_of_credit_is_a_quota_error(monkeypatch):
    monkeypatch.setattr(aiservices, "_transport", httpx.MockTransport(
        lambda req: httpx.Response(402, json={"error": {"message": "Insufficient credits"}})))
    with pytest.raises(aiservices.AIError) as e:
        with aiservices._http_client(5) as c:
            aiservices._check_http_error(c.get("https://openrouter.ai/api/v1/key"), "openrouter")
    assert e.value.kind == "quota"


def test_gemini_wrong_key_reads_as_rejected(monkeypatch):
    monkeypatch.setattr(aiservices, "_transport", httpx.MockTransport(lambda req: httpx.Response(
        400, json={"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.",
                             "status": "INVALID_ARGUMENT",
                             "details": [{"reason": "API_KEY_INVALID"}]}})))
    with pytest.raises(aiservices.AIError) as e:
        aiservices._fetch_http_models("gemini", {"api_key": "wrong", "base_url": ""})
    assert e.value.kind == "auth_expired"


def test_strict_schema_closes_every_object():
    from app import advision
    for schema in (advision.PASS1_SCHEMA, advision.PASS2_SCHEMA, advision.EXPAND_SCHEMA):
        strict = aiservices._strict_schema(schema)

        def walk(node):
            if isinstance(node, dict):
                if node.get("type") == "object":
                    assert node["additionalProperties"] is False
                    assert set(node["required"]) == set(node["properties"])
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)
        walk(strict)
    assert "additionalProperties" not in advision.PASS1_SCHEMA   # the original is untouched
