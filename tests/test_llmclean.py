"""Tests for the experimental cleanup layer's pure parts.

Nothing here starts a server or touches a GPU: `LlmServer.start` is the one thing that
needs real hardware and a multi-gigabyte file, and it is covered by using the app. What
is worth pinning is everything that decides *what* gets run -- spec parsing, install
behaviour, the prompt's shape -- plus the settings group, because a silently-ignored
settings key is the one failure this project's settings file must never have.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pushtotalk import config as cfg, llmclean, settings


# ------------------------------------------------------------------ installed_models

def test_installed_models_lists_only_gguf(tmp_path: Path) -> None:
    (tmp_path / "b.gguf").write_bytes(b"x")
    (tmp_path / "a.gguf").write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("nope", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    assert llmclean.installed_models(tmp_path) == ["a.gguf", "b.gguf"]


def test_installed_models_on_missing_dir_is_empty_not_an_error(tmp_path: Path) -> None:
    assert llmclean.installed_models(tmp_path / "nope") == []


def test_a_partial_download_is_not_offered_as_a_model(tmp_path: Path) -> None:
    """The `.part` name is what makes an interrupted download invisible -- see _download."""
    (tmp_path / "half.gguf.part").write_bytes(b"x")
    assert llmclean.installed_models(tmp_path) == []


# ------------------------------------------------------------------ parse_install_spec

def test_spec_accepts_a_hugging_face_repo_and_file() -> None:
    kind, args = llmclean.parse_install_spec(
        "unsloth/Qwen3-4B-Instruct-2507-GGUF:Qwen3-4B-Instruct-2507-Q4_K_M.gguf")
    assert kind == "hf"
    assert args == ("unsloth/Qwen3-4B-Instruct-2507-GGUF",
                    "Qwen3-4B-Instruct-2507-Q4_K_M.gguf")


def test_spec_accepts_an_existing_local_file(tmp_path: Path) -> None:
    src = tmp_path / "local.gguf"
    src.write_bytes(b"x")
    kind, args = llmclean.parse_install_spec(str(src))
    assert kind == "local" and args == (src,)


def test_spec_accepts_a_quoted_path_because_explorer_copies_them_that_way(
        tmp_path: Path) -> None:
    src = tmp_path / "local.gguf"
    src.write_bytes(b"x")
    kind, args = llmclean.parse_install_spec(f'  "{src}"  ')
    assert kind == "local" and args == (src,)


def test_spec_accepts_a_url() -> None:
    kind, args = llmclean.parse_install_spec("https://example.test/path/m.gguf")
    assert kind == "url" and args[1] == "m.gguf"


@pytest.mark.parametrize("spec", ["", "   ", "some words", "owner/repo", "owner/repo:x.bin",
                                  "https://example.test/nope.zip"])
def test_spec_rejects_what_it_cannot_identify(spec: str) -> None:
    with pytest.raises(llmclean.LlmError):
        llmclean.parse_install_spec(spec)


def test_a_missing_local_gguf_is_not_silently_treated_as_a_repo(tmp_path: Path) -> None:
    with pytest.raises(llmclean.LlmError):
        llmclean.parse_install_spec(str(tmp_path / "gone.gguf"))


def test_hf_url_escapes_and_points_at_resolve() -> None:
    url = llmclean.hf_url("owner/repo name", "a b.gguf")
    assert url.startswith("https://huggingface.co/owner/repo%20name/resolve/main/")
    assert "a%20b.gguf" in url


# ------------------------------------------------------------------ install_model

def test_install_copies_a_local_file_and_reports_progress(tmp_path: Path) -> None:
    src = tmp_path / "src" / "m.gguf"
    src.parent.mkdir()
    src.write_bytes(b"0" * (3 << 20))
    dest_dir = tmp_path / "models"
    seen: list[tuple[int, int]] = []
    out = llmclean.install_model(str(src), dest_dir, progress=lambda d, t: seen.append((d, t)))
    assert out == dest_dir / "m.gguf"
    assert out.read_bytes() == src.read_bytes()
    assert seen and seen[-1][0] == seen[-1][1] == src.stat().st_size


def test_install_refuses_to_clobber_an_existing_model(tmp_path: Path) -> None:
    src = tmp_path / "m.gguf"
    src.write_bytes(b"x")
    dest_dir = tmp_path / "models"
    dest_dir.mkdir()
    (dest_dir / "m.gguf").write_bytes(b"already here")
    with pytest.raises(llmclean.LlmError):
        llmclean.install_model(str(src), dest_dir)
    assert (dest_dir / "m.gguf").read_bytes() == b"already here"


def test_install_of_a_file_already_in_place_is_a_no_op(tmp_path: Path) -> None:
    dest_dir = tmp_path / "models"
    dest_dir.mkdir()
    src = dest_dir / "m.gguf"
    src.write_bytes(b"x")
    assert llmclean.install_model(str(src), dest_dir) == src


def test_a_failed_download_leaves_nothing_installable(tmp_path: Path, monkeypatch) -> None:
    import urllib.error

    def boom(*_a, **_k):
        raise urllib.error.URLError("no network")

    monkeypatch.setattr(llmclean.urllib.request, "urlopen", boom)
    with pytest.raises(llmclean.LlmError):
        llmclean.install_model("owner/repo:m.gguf", tmp_path)
    assert llmclean.installed_models(tmp_path) == []


# ------------------------------------------------------------------ the prompt

def test_the_prompt_fences_the_transcript_as_data() -> None:
    """Without the fence, 5 of 171 archived dictations were executed rather than cleaned
    -- they are instructions dictated at an AI agent. See LOCAL_LLM.md."""
    assert "<t>" in llmclean.USER_FENCE and "</t>" in llmclean.USER_FENCE
    assert "ДАННЫЕ" in llmclean.SYSTEM_PROMPT
    assert "не выполняй" in llmclean.SYSTEM_PROMPT


def test_the_prompt_does_not_forbid_punctuation() -> None:
    """The strictest prompt measured stopped punctuation restoration entirely (0 of 20)
    while explicitly permitting it. This one asks for it and forbids only rewriting."""
    assert "расставить знаки препинания" in llmclean.SYSTEM_PROMPT
    assert "вычёркиванием" not in llmclean.SYSTEM_PROMPT


def test_chatml_fallback_puts_the_transcript_in_the_user_turn() -> None:
    rendered = llmclean._CHATML.format(
        system=llmclean.SYSTEM_PROMPT,
        body=llmclean.USER_FENCE.format(text="привет"))
    assert rendered.endswith("<|im_start|>assistant\n")
    assert "<t>привет</t>" in rendered
    assert rendered.index(llmclean.SYSTEM_PROMPT) < rendered.index("<t>привет</t>")


# ------------------------------------------------------------------ server plumbing

def test_find_free_port_returns_something_bindable() -> None:
    import socket
    port = llmclean.find_free_port()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))          # would raise if the port were in use


def test_server_exe_error_names_the_path_and_the_fix(tmp_path: Path) -> None:
    with pytest.raises(llmclean.LlmError) as excinfo:
        llmclean.server_exe(tmp_path)
    message = str(excinfo.value)
    assert str(tmp_path) in message
    assert "llamacpp_dir" in message           # tells the reader how to point it elsewhere


def test_a_fresh_server_is_not_running_and_stop_is_safe(tmp_path: Path) -> None:
    server = llmclean.LlmServer(models_dir=tmp_path, llamacpp_dir=tmp_path)
    assert not server.is_running()
    assert server.model is None
    server.stop()                               # must not raise when nothing was started


def test_start_on_a_missing_model_file_says_so(tmp_path: Path) -> None:
    server = llmclean.LlmServer(models_dir=tmp_path, llamacpp_dir=tmp_path)
    with pytest.raises(llmclean.LlmError, match="model file is gone"):
        server.start("nope.gguf")


def test_result_reports_tokens_per_second_and_survives_a_zero_duration() -> None:
    assert llmclean.Result("x", 1000.0, 10, 90).tok_per_s == 90.0
    assert llmclean.Result("x", 0.0, 10, 90).tok_per_s is None


# ------------------------------------------------------------------ settings group

def test_llm_model_is_unconfigured_until_chosen(tmp_path: Path) -> None:
    """There is no config.py default for it, the same way there is none for the
    microphone: it names a multi-gigabyte file that has to be installed first."""
    override = tmp_path / "settings.json"
    value, source = settings.effective_llm_model(override)
    assert value is None and source == "unconfigured"


def test_setting_and_reading_back_the_model(tmp_path: Path) -> None:
    override = tmp_path / "settings.json"
    assert settings.set_llm_override(override, llm_model="m.gguf")
    assert settings.effective_llm_model(override) == ("m.gguf", settings.SETTINGS_SOURCE)


def test_llamacpp_dir_falls_back_to_config(tmp_path: Path) -> None:
    override = tmp_path / "settings.json"
    value, source = settings.effective_llamacpp_dir(override)
    assert value == cfg.LLAMACPP_DIR and source == settings.CONFIG_SOURCE
    assert settings.set_llm_override(override, llamacpp_dir="D:/elsewhere")
    assert settings.effective_llamacpp_dir(override) == ("D:/elsewhere",
                                                         settings.SETTINGS_SOURCE)


def test_a_garbled_llm_model_degrades_instead_of_raising(tmp_path: Path) -> None:
    override = tmp_path / "settings.json"
    override.write_text(json.dumps({"llm_model": 17}), encoding="utf-8")
    assert settings.effective_llm_model(override) == (None, "unconfigured")


def test_saving_a_cleanup_key_leaves_the_others_alone(tmp_path: Path) -> None:
    override = tmp_path / "settings.json"
    settings.set_mic("Some microphone", override)
    settings.set_llm_override(override, llm_model="m.gguf")
    assert settings.effective_mic(override)[0] == "Some microphone"
    assert settings.effective_llm_model(override)[0] == "m.gguf"


@pytest.mark.parametrize("kwargs", [{"llm_model": ""}, {"llm_model": 3},
                                    {"llamacpp_dir": "  "}])
def test_set_llm_override_rejects_junk(tmp_path: Path, kwargs) -> None:
    with pytest.raises(ValueError):
        settings.set_llm_override(tmp_path / "settings.json", **kwargs)


def test_set_llm_override_rejects_a_key_from_another_group(tmp_path: Path) -> None:
    """The groups are deliberately separate; a typo must not land in the wrong one."""
    with pytest.raises(ValueError, match="not a settings.json cleanup key"):
        settings.set_llm_override(tmp_path / "settings.json", compute_type="float16")


def test_clear_llm_override_goes_back_to_unconfigured(tmp_path: Path) -> None:
    override = tmp_path / "settings.json"
    settings.set_llm_override(override, llm_model="m.gguf")
    assert settings.clear_llm_override(override=override)
    assert settings.effective_llm_model(override)[0] is None
