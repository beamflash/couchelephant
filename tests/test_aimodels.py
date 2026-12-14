from app import aimodels

AGY_SAMPLE = """Fetching available models...
gemini-4-neon-high\tGemini 4 Neon (High)
gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)
gemini-4-carbon-medium\tGemini 4 Carbon (Medium)
gemini-4-carbon-high\tGemini 4 Carbon (High)
gemini-4-hydrogen-medium\tGemini 4 Hydrogen (Medium)
gemini-pro-orchestrator-neon\tOrchestrator (Neon)
claude-opus-5-5-medium\tClaude Opus 5.5 (Medium)
claude-fable-6-0-medium\tClaude Fable 6.0 (Medium)
claude-sonnet-5-5-medium\tClaude Sonnet 5.5 (Medium)
claude-sonnet-4-5-medium\tClaude Sonnet 4.5 (Medium)
"""


def test_auto_constants():
    assert aimodels.AUTO_BALANCED == "auto:balanced"
    assert aimodels.AUTO_FAST == "auto:fast"


def test_agy_parser_never_defaults_to_flagship_and_picks_newest_mid_tier():
    models = aimodels.parse_cli_models("cli_agy", AGY_SAMPLE)
    assert aimodels.classify_tier("claude-fable-6-0-medium") == "flagship"
    assert aimodels.classify_tier("gemini-4-neon-high") == "flagship"
    assert aimodels.classify_tier("gemini-pro-orchestrator-neon") == "excluded"
    rec = aimodels.pick_default(models, role="balanced")
    fast = aimodels.pick_default(models, role="fast")
    assert rec in ("gemini-4-carbon-medium", "claude-sonnet-5-5-medium")
    assert fast == "gemini-4-hydrogen-medium"


def test_pinned_model_upgrades_within_same_family_and_never_escalates_to_flagship():
    models = aimodels.parse_api_models(
        "anthropic",
        {
            "data": [
                {"id": "claude-fable-6-0"},
                {"id": "claude-opus-5-5"},
                {"id": "claude-sonnet-5-5"},
            ]
        },
    )
    resolved, note = aimodels.resolve_model("claude-sonnet-4-5", models, role="balanced")
    assert resolved == "claude-sonnet-5-5" and note

    only_flagship = aimodels.parse_api_models("anthropic", {"data": [{"id": "claude-fable-6-0"}]})
    resolved2, reason = aimodels.resolve_model("claude-sonnet-4-5", only_flagship, role="balanced")
    assert resolved2 is None and reason


def test_all_unknown_models_do_not_guess_default():
    models = aimodels.parse_api_models("openai_compat", {"data": [{"id": "mystery-v9"}]})
    assert aimodels.pick_default(models, role="balanced") is None
    assert aimodels.pick_default(models, role="fast") is None


def test_classify_tier_variants():
    flagships = [
        "claude-fable-6-0-medium",
        "claude-opus-5-5-medium",
        "gemini-4-neon-high",
        "gemini-4-neon-xhigh",
        "gemini-4-carbon-xhigh",
        "gemini-2.5-pro",
        "gpt-5-pro",
        "gemini-1.5-ultra",
        "qwen-vl-max",
        "o1",
        "o1-mini",
        "o3",
        "o3-mini",
        "opus",
    ]
    for model_id in flagships:
        assert aimodels.classify_tier(model_id) == "flagship", model_id

    excluded = [
        "gemini-pro-orchestrator-neon",
        "text-embedding-3-large",
        "whisper-1",
        "tts-1",
        "dall-e-3",
        "imagen-3.0-generate-002",
        "omni-moderation-latest",
        "gpt-4o-realtime-preview",
        "gpt-4o-audio-preview",
        "gemini-2.5-flash-preview-tts",
        "gemini-2.5-flash-image",
        "nomic-embed-text:latest",
    ]
    for model_id in excluded:
        assert aimodels.classify_tier(model_id) == "excluded", model_id

    balanced = [
        "gemini-4-carbon-medium",
        "gemini-4-carbon-high",
        "claude-sonnet-5-5-medium",
        "claude-sonnet-4-5",
        "claude-sonnet-5-5-low",
        "gemini-2.5-flash",
        "gpt-4o",
        "gpt-5",
        "qwen2.5vl:7b",
        "qwen3-vl:8b",
    ]
    for model_id in balanced:
        assert aimodels.classify_tier(model_id) == "balanced", model_id

    fast = [
        "gemini-4-hydrogen-medium",
        "claude-haiku-4-5",
        "gemini-2.5-flash-lite",
        "gpt-5-mini",
        "gpt-4o-mini",
        "gpt-5-nano",
        "haiku",
    ]
    for model_id in fast:
        assert aimodels.classify_tier(model_id) == "fast", model_id

    assert aimodels.classify_tier("mystery-v9") == "unknown"
    assert aimodels.classify_tier("custom-local:latest") == "unknown"


def test_openai_catalog_parsing_and_defaults():
    payload = {
        "data": [
            {"id": "gpt-5-pro"},
            {"id": "gpt-5-mini"},
            {"id": "gpt-5-nano"},
            {"id": "text-embedding-3-large"},
            {"id": "whisper-1"},
        ]
    }
    models = aimodels.parse_api_models("openai", payload)
    ids = [m["id"] for m in models]
    assert "text-embedding-3-large" not in ids
    assert "whisper-1" not in ids
    assert "gpt-5-pro" in ids
    assert "gpt-5-mini" in ids
    assert aimodels.pick_default(models, role="fast") == "gpt-5-mini"
    assert aimodels.pick_default(models, role="balanced") == "gpt-5-mini"

    with_gpt4o = aimodels.parse_api_models(
        "openai",
        {"data": [{"id": "gpt-5-pro"}, {"id": "gpt-5-mini"}, {"id": "gpt-4o"}]},
    )
    assert aimodels.pick_default(with_gpt4o, role="fast") == "gpt-5-mini"
    assert aimodels.pick_default(with_gpt4o, role="balanced") == "gpt-4o"


def test_gemini_catalog_strips_prefix_and_filters():
    payload = {
        "models": [
            {
                "name": "models/gemini-2.5-pro",
                "displayName": "Gemini 2.5 Pro",
                "supportedGenerationMethods": ["generateContent"],
            },
            {
                "name": "models/gemini-2.5-flash",
                "displayName": "Gemini 2.5 Flash",
                "supportedGenerationMethods": ["generateContent"],
            },
            {
                "name": "models/gemini-2.5-flash-lite",
                "displayName": "Gemini 2.5 Flash-Lite",
                "supportedGenerationMethods": ["generateContent"],
            },
            {
                "name": "models/text-embedding-004",
                "displayName": "Text Embedding 004",
                "supportedGenerationMethods": ["embedContent"],
            },
        ]
    }
    models = aimodels.parse_api_models("gemini", payload)
    ids = [m["id"] for m in models]
    assert ids == ["gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.5-flash-lite"]
    assert aimodels.pick_default(models, role="balanced") == "gemini-2.5-flash"
    assert aimodels.pick_default(models, role="fast") == "gemini-2.5-flash-lite"


def test_ollama_tags_shape_parsing():
    payload = {
        "models": [
            {"name": "nomic-embed-text:latest"},
            {"name": "mystery-v9:latest"},
            {"name": "qwen2.5vl:7b"},
        ]
    }
    models = aimodels.parse_api_models("openai_compat", payload)
    ids = [m["id"] for m in models]
    assert ids == ["mystery-v9:latest", "qwen2.5vl:7b"]
    assert aimodels.pick_default(models, role="balanced") == "qwen2.5vl:7b"
    assert aimodels.pick_default(models, role="fast") == "qwen2.5vl:7b"


def test_default_cli_models_for_claude_and_codex():
    claude_models = aimodels.default_cli_models("cli_claude")
    assert [m["id"] for m in claude_models] == ["haiku", "sonnet", "opus"]
    assert aimodels.pick_default(claude_models, role="fast") == "haiku"
    assert aimodels.pick_default(claude_models, role="balanced") == "sonnet"

    codex_models = aimodels.default_cli_models("cli_codex")
    assert [m["id"] for m in codex_models] == ["gpt-5-mini", "gpt-4o-mini", "gpt-5"]
    assert aimodels.pick_default(codex_models, role="fast") == "gpt-5-mini"
    assert aimodels.pick_default(codex_models, role="balanced") == "gpt-5"

    assert aimodels.default_cli_models("cli_agy") == []
    assert aimodels.default_cli_models("anthropic") == []


def test_version_dates_and_effort_ranking():
    models = aimodels.parse_api_models(
        "anthropic",
        {
            "data": [
                {"id": "claude-sonnet-4-5-20250929"},
                {"id": "claude-sonnet-4-5"},
                {"id": "claude-sonnet-5-5-20260115"},
            ]
        },
    )
    by_id = {m["id"]: m for m in models}
    assert tuple(by_id["claude-sonnet-4-5-20250929"]["version"]) == (4, 5)
    assert tuple(by_id["claude-sonnet-5-5-20260115"]["version"]) == (5, 5)
    assert aimodels.pick_default(models, role="balanced") == "claude-sonnet-5-5-20260115"

    agy_effort = aimodels.parse_cli_models(
        "cli_agy",
        "\n".join(
            [
                "gemini-4-carbon-high\tGemini 4 Carbon (High)",
                "gemini-4-carbon-low\tGemini 4 Carbon (Low)",
                "gemini-4-carbon-medium\tGemini 4 Carbon (Medium)",
            ]
        ),
    )
    assert aimodels.pick_default(agy_effort, role="balanced") == "gemini-4-carbon-medium"


def test_resolve_model_auto_exact_and_non_escalation():
    models = aimodels.parse_cli_models(
        "cli_agy",
        "\n".join(
            [
                "gemini-5-neon-high\tGemini 5 Neon (High)",
                "gemini-5-carbon-high\tGemini 5 Carbon (High)",
                "gemini-5-carbon-medium\tGemini 5 Carbon (Medium)",
                "gemini-5-hydrogen-medium\tGemini 5 Hydrogen (Medium)",
                "claude-sonnet-5-5-medium\tClaude Sonnet 5.5 (Medium)",
            ]
        ),
    )

    assert aimodels.resolve_model(aimodels.AUTO_FAST, models, role="fast") == (
        "gemini-5-hydrogen-medium",
        None,
    )
    assert aimodels.resolve_model(aimodels.AUTO_BALANCED, models, role="balanced") == (
        "claude-sonnet-5-5-medium",
        None,
    )
    assert aimodels.resolve_model("", models, role="fast") == (
        "gemini-5-hydrogen-medium",
        None,
    )

    # Exact match allowed even if user explicitly pinned a flagship model
    assert aimodels.resolve_model("gemini-5-neon-high", models, role="balanced") == (
        "gemini-5-neon-high",
        None,
    )

    # Same-family, same-tier, same-effort upgrade
    resolved, note = aimodels.resolve_model("gemini-4-carbon-medium", models, role="balanced")
    assert resolved == "gemini-5-carbon-medium" and note

    # Retired fast model never upgrades to balanced or flagship
    no_fast = aimodels.parse_api_models(
        "anthropic",
        {"data": [{"id": "claude-sonnet-5-5"}, {"id": "claude-opus-5-5"}]},
    )
    res_haiku, reason = aimodels.resolve_model("claude-haiku-4-5", no_fast, role="fast")
    assert res_haiku is None and reason

    # Retired flagship never auto-upgrades to another flagship
    res_opus, reason2 = aimodels.resolve_model("claude-opus-4-5", no_fast, role="balanced")
    assert res_opus is None and reason2


def test_group_for_picker():
    models = aimodels.parse_cli_models("cli_agy", AGY_SAMPLE + "\nmystery-v9\tMystery v9\n")
    grouped = aimodels.group_for_picker(models)
    assert grouped["auto_fast"] == "gemini-4-hydrogen-medium"
    assert grouped["auto_balanced"] in ("gemini-4-carbon-medium", "claude-sonnet-5-5-medium")
    assert {m["id"] for m in grouped["fast"]} == {"gemini-4-hydrogen-medium"}
    assert {m["id"] for m in grouped["balanced"]} == {
        "gemini-4-carbon-medium",
        "gemini-4-carbon-high",
        "claude-sonnet-5-5-medium",
        "claude-sonnet-4-5-medium",
    }
    assert {m["id"] for m in grouped["flagship"]} == {
        "gemini-4-neon-high",
        "gemini-4-neon-xhigh",
        "claude-opus-5-5-medium",
        "claude-fable-6-0-medium",
    }
    assert {m["id"] for m in grouped["other"]} == {"mystery-v9"}


def test_zero_crash_on_malformed_inputs():
    assert aimodels.classify_tier(None, None) == "unknown"  # type: ignore[arg-type]
    assert aimodels.classify_tier("", "") == "unknown"
    assert aimodels.parse_api_models("openai", None) == []  # type: ignore[arg-type]
    assert aimodels.parse_api_models("openai", {}) == []
    assert aimodels.parse_api_models("openai", {"data": "not-a-list"}) == []  # type: ignore[dict-item]
    assert aimodels.parse_api_models("gemini", {"models": [None, 123, {}]}) == []  # type: ignore[list-item]
    assert aimodels.parse_cli_models("cli_agy", None) == []  # type: ignore[arg-type]
    assert aimodels.parse_cli_models("cli_agy", "\x1b[32mFetching...\x1b[0m\n\n---\n") == []
    assert aimodels.pick_default(None) is None  # type: ignore[arg-type]
    assert aimodels.pick_default([None, "bad", {}]) is None  # type: ignore[list-item]
    assert aimodels.resolve_model(None, None) == (None, "No safe non-flagship model available.")  # type: ignore[arg-type]
    grouped = aimodels.group_for_picker(None)  # type: ignore[arg-type]
    assert grouped == {
        "auto_balanced": None,
        "auto_fast": None,
        "balanced": [],
        "fast": [],
        "flagship": [],
        "other": [],
    }


def test_codex_astra_sol_terra_luna_spark_tiers():
    assert aimodels.classify_tier("gpt-6.3-astra") == "flagship"
    assert aimodels.classify_tier("gpt-6.2-sol") == "balanced"
    assert aimodels.classify_tier("gpt-6.1-terra") == "balanced"
    assert aimodels.classify_tier("gpt-6-luna") == "fast"
    assert aimodels.classify_tier("gpt-6-spark") == "fast"

    catalog = [
        {"id": "gpt-6.3-astra", "label": "GPT-6.3 Astra", "tier": aimodels.classify_tier("gpt-6.3-astra")},
        {"id": "gpt-6.2-sol", "label": "GPT-6.2 Sol", "tier": aimodels.classify_tier("gpt-6.2-sol")},
        {"id": "gpt-6.1-terra", "label": "GPT-6.1 Terra", "tier": aimodels.classify_tier("gpt-6.1-terra")},
        {"id": "gpt-6-luna", "label": "GPT-6 Luna", "tier": aimodels.classify_tier("gpt-6-luna")},
    ]
    assert aimodels.pick_default(catalog, role="fast") == "gpt-6-luna"
    assert aimodels.pick_default(catalog, role="balanced") == "gpt-6.2-sol"
    assert aimodels.resolve_model(aimodels.AUTO_FAST, catalog, role="fast")[0] == "gpt-6-luna"
    assert aimodels.resolve_model(aimodels.AUTO_BALANCED, catalog, role="balanced")[0] == "gpt-6.2-sol"

    for retired, expected in (
        ("gpt-5.1-sol", "gpt-6.2-sol"),
        ("gpt-5.1-terra", "gpt-6.1-terra"),
        ("gpt-5-luna", "gpt-6-luna"),
    ):
        resolved, note = aimodels.resolve_model(retired, catalog, role="balanced")
        assert resolved == expected and note

    assert aimodels._extract_family("gpt-6.3-astra") == "astra"
    assert aimodels._extract_family("gpt-6-spark") == "spark"
    assert aimodels.resolve_model("gpt-5-spark", [{"id": "gpt-6-spark", "label": "GPT-6 Spark", "tier": "fast"}], role="fast")[0] == "gpt-6-spark"
