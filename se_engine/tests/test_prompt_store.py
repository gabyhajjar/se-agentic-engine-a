"""Tests for the file-backed, hot-reloadable system prompt store."""

from __future__ import annotations

from se_engine.prompt_store import (
    DEFAULT_SYSTEM_PROMPT,
    PromptStore,
    get_prompt_store,
    reset_prompt_store,
)


def test_falls_back_to_default_when_file_absent(tmp_path):
    store = PromptStore(str(tmp_path / "missing.txt"))
    assert store.get() == DEFAULT_SYSTEM_PROMPT
    assert store.status()["source"] == "default"


def test_loads_file_when_present(tmp_path):
    f = tmp_path / "system_prompt.txt"
    f.write_text("You are a test assistant.\n", encoding="utf-8")
    store = PromptStore(str(f))
    assert store.get() == "You are a test assistant."  # stripped
    assert store.status()["source"] == "file"


def test_reload_picks_up_edits(tmp_path):
    f = tmp_path / "system_prompt.txt"
    f.write_text("v1", encoding="utf-8")
    store = PromptStore(str(f))
    assert store.get() == "v1"

    f.write_text("v2 — edited", encoding="utf-8")
    assert store.get() == "v1"  # not reloaded yet
    status = store.reload()
    assert store.get() == "v2 — edited"
    assert status["source"] == "file"
    assert status["chars"] == len("v2 — edited")


def test_empty_file_falls_back_to_default(tmp_path):
    f = tmp_path / "system_prompt.txt"
    f.write_text("   \n", encoding="utf-8")
    store = PromptStore(str(f))
    assert store.get() == DEFAULT_SYSTEM_PROMPT
    assert store.status()["source"] == "default"


def test_singleton_shared_across_callers(tmp_path):
    reset_prompt_store()
    try:
        f = tmp_path / "system_prompt.txt"
        f.write_text("shared", encoding="utf-8")
        a = get_prompt_store(str(f))
        b = get_prompt_store()  # later caller gets the same instance
        assert a is b
        assert b.get() == "shared"
    finally:
        reset_prompt_store()
