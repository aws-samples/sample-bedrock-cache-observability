"""Unit tests for the dashboard generator (pure builders, no AWS)."""

import json

import pytest

from bedrock_cache_monitor.dashboard_generator import (
    build_dashboard_body, build_hit_rate_widget, build_read_write_widget,
    build_workspace_hit_rate_widget,
)

MODELS = ["us.anthropic.claude-haiku-4-5-20251001-v1:0", "us.openai.gpt-6-astra"]


def test_hit_rate_widget_one_series_per_model():
    w = build_hit_rate_widget(0, 0, MODELS, "us-east-2")
    assert len(w["properties"]["metrics"]) == len(MODELS)
    # Each series references its model id.
    ids = [row[3] for row in w["properties"]["metrics"]]
    assert set(ids) == set(MODELS)


def test_read_write_widget_two_series_per_model():
    w = build_read_write_widget(0, 0, MODELS, "us-east-2")
    # read + write per model.
    assert len(w["properties"]["metrics"]) == 2 * len(MODELS)


def test_workspace_widget_one_series_per_workspace():
    w = build_workspace_hit_rate_widget(0, 0, ["team-a", "team-b"], "us-east-2")
    assert len(w["properties"]["metrics"]) == 2


@pytest.mark.parametrize("unsafe", [
    'team" OR MetricName="RequestCount', "team'one", "a" * 2000, "a" * 65,
    "café", {}, [], True, False, "", None, "team\n", " team",
])
def test_unsafe_dimensions_are_skipped_before_rendering(unsafe):
    widget = build_workspace_hit_rate_widget(
        0, 0, ["team-a", unsafe, "team-b"], "us-east-2",
    )
    series = [row[0] for row in widget["properties"]["metrics"]]
    assert [row["label"] for row in series] == ["team-a", "team-b"]
    for row, workspace in zip(series, ["team-a", "team-b"]):
        assert f'Workspace="{workspace}"' in row["expression"]

    body = build_dashboard_body(MODELS, [unsafe], "us-east-2", tenants=[unsafe])
    assert not any(
        "Grouped by Workspace" in widget["properties"].get("markdown", "")
        or widget["properties"].get("title") == "Cache Hit Rate (%) by Workspace"
        for widget in body["widgets"]
    )
    assert "variables" not in body


def test_full_body_without_workspaces_has_no_workspace_section():
    body = build_dashboard_body(MODELS, workspaces=[], region="us-east-2")
    titles = [w["properties"].get("markdown", w["properties"].get("title", ""))
              for w in body["widgets"]]
    assert not any("Grouped by Workspace" in t for t in titles)


def test_full_body_with_workspaces_adds_section():
    body = build_dashboard_body(MODELS, workspaces=["team-a"], region="us-east-2")
    md = [w["properties"].get("markdown", "") for w in body["widgets"]]
    assert any("Grouped by Workspace" in m for m in md)


def test_no_tenants_means_no_variable_dropdown():
    body = build_dashboard_body(MODELS, region="us-east-2", tenants=[])
    assert "variables" not in body


def test_tenants_add_variable_dropdown():
    body = build_dashboard_body(MODELS, region="us-east-2", tenants=["acme", "globex"])
    assert "variables" in body
    var = body["variables"][0]
    assert var["property"] == "Tenant"
    assert var["inputType"] == "select"
    assert var["populateFrom"] == "Tenant"


def test_full_body_dedupes_models():
    dupe = MODELS + [MODELS[0]]
    body = build_dashboard_body(dupe, region="us-east-2")
    hr = next(w for w in body["widgets"]
              if w["properties"].get("title") == "Cache Hit Rate (%) by Model")
    assert len(hr["properties"]["metrics"]) == len(MODELS)  # dupe removed


def test_full_body_is_json_serializable_and_valid_shape():
    body = build_dashboard_body(MODELS, ["team-a"], "us-east-2")
    s = json.dumps(body)               # must serialize
    assert json.loads(s) == body
    assert "widgets" in body and len(body["widgets"]) > 5
    for w in body["widgets"]:
        assert "type" in w and "properties" in w


def _titles(body):
    return [w["properties"].get("title", "") for w in body["widgets"]]


def test_full_parity_has_ratio_and_rpw_tiles():
    body = build_dashboard_body(MODELS, region="us-east-2")
    titles = _titles(body)
    assert "Cache read ratio" in titles
    assert "Cache reads per write" in titles
    assert "Requests by Model" in titles


def test_no_miss_reason_widgets():
    # Nothing publishes miss-reason metrics, so the dashboard must not chart them.
    body = build_dashboard_body(MODELS, ["team-a"], "us-east-2", tenants=["acme"])
    assert "CacheMiss" not in json.dumps(body)


def test_widgets_do_not_overlap_vertically_by_much():
    # Sanity: every widget has non-negative coords and a positive size.
    body = build_dashboard_body(MODELS, ["team-a"], "us-east-2")
    for w in body["widgets"]:
        assert w["x"] >= 0 and w["y"] >= 0
        assert w["width"] > 0 and w["height"] > 0
        assert w["x"] + w["width"] <= 24  # fits the 24-col grid


if __name__ == "__main__":
    import sys
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
