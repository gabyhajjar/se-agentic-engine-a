"""vega_guard: the LLM owns the view, never the data."""

from __future__ import annotations

import pytest

from se_engine.dashboards.vega_guard import (
    MAX_SPEC_BYTES,
    VegaSpecError,
    validate_vega_lite,
)

OK_FRAGMENT = {
    "mark": {"type": "bar"},
    "encoding": {
        "x": {"field": "stage", "type": "nominal"},
        "y": {"field": "sum_value", "type": "quantitative"},
    },
}


def test_plain_bar_fragment_passes() -> None:
    validate_vega_lite(OK_FRAGMENT)


def test_layer_facet_params_pass() -> None:
    validate_vega_lite(
        {
            "facet": {"field": "engine", "type": "nominal", "columns": 3},
            "spec": {
                "layer": [
                    {"mark": "line", "encoding": {"x": {"field": "d"}, "y": {"field": "v"}}},
                    {"mark": "rule", "encoding": {"y": {"datum": 100}}},
                ],
            },
            "params": [{"name": "hover", "select": {"type": "point", "on": "pointerover"}}],
        }
    )


@pytest.mark.parametrize(
    "fragment",
    [
        {"mark": "bar", "data": {"url": "https://evil.example/x.json"}},
        {"mark": "bar", "data": {"values": [{"a": 1}]}},
        {"mark": "bar", "datasets": {"x": []}},
        {"layer": [{"mark": "bar", "data": {"name": "other"}}]},
        {"mark": "bar", "transform": [{"lookup": "k", "from": {"data": {"url": "http://x"}, "key": "k"}}]},
        {"mark": "bar", "encoding": {"x": {"field": "a"}}, "usermeta": {"x": 1}},
    ],
)
def test_data_paths_rejected_anywhere(fragment: dict) -> None:
    with pytest.raises(VegaSpecError):
        validate_vega_lite(fragment)


def test_config_is_platform_owned() -> None:
    with pytest.raises(VegaSpecError, match="top-level keys not allowed"):
        validate_vega_lite({**OK_FRAGMENT, "config": {"background": "red"}})


def test_unknown_top_level_key_rejected() -> None:
    with pytest.raises(VegaSpecError):
        validate_vega_lite({**OK_FRAGMENT, "onerror": "x"})


def test_size_cap() -> None:
    big = {**OK_FRAGMENT, "description": "x" * (MAX_SPEC_BYTES + 1)}
    with pytest.raises(VegaSpecError, match="too large"):
        validate_vega_lite(big)


def test_non_dict_and_empty_rejected() -> None:
    with pytest.raises(VegaSpecError):
        validate_vega_lite([])
    with pytest.raises(VegaSpecError):
        validate_vega_lite({})
    with pytest.raises(VegaSpecError):
        validate_vega_lite("mark: bar")


def test_view_intent_required() -> None:
    with pytest.raises(VegaSpecError, match="declare a view"):
        validate_vega_lite({"title": "no chart here", "width": 400})
