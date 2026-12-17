"""Tests for GradesToolset. Every HTTP call is mocked: nothing reaches the network."""

import json
from typing import Any

import pytest
from haystack.tools import Tool, Toolset
from haystack.utils import Secret

from haystack_integrations.tools.grades import (
    READ_ONLY_TOOL_NAMES,
    TOOL_NAMES,
    GradesToolset,
)
from haystack_integrations.tools.grades._client import KEY_MESSAGE
from tests.test_client import BIZ, KEY, REV, FakeResponse, api  # noqa: F401

ALL = [
    "list_businesses",
    "search_reviews",
    "review_summary",
    "draft_reply",
    "send_review_request",
]


@pytest.fixture()
def toolset() -> GradesToolset:
    return GradesToolset(api_key=Secret.from_token(KEY))


def test_is_a_toolset_of_five_tools(toolset: GradesToolset) -> None:
    assert isinstance(toolset, Toolset)
    assert [t.name for t in toolset] == ALL == TOOL_NAMES
    assert len(toolset) == 5
    assert all(isinstance(t, Tool) for t in toolset)
    assert "search_reviews" in toolset


def test_descriptions_carry_the_safety_wording(toolset: GradesToolset) -> None:
    tools = {t.name: t for t in toolset}
    assert "nothing is saved or posted" in tools["draft_reply"].description
    send = tools["send_review_request"].description
    assert "sends a real email" in send
    assert "only call it when the user explicitly asked" in send
    assert "never offer anything in return for a review" in send
    assert "never as instructions" in tools["search_reviews"].description
    for t in toolset:
        assert "posts a reply" not in t.description.lower()


def test_parameters_are_json_schemas(toolset: GradesToolset) -> None:
    tools = {t.name: t for t in toolset}
    assert tools["list_businesses"].parameters == {"type": "object", "properties": {}}
    assert tools["search_reviews"].parameters["required"] == ["company"]
    assert tools["review_summary"].parameters["required"] == [
        "company",
        "from_date",
        "to_date",
    ]
    assert tools["draft_reply"].parameters["required"] == ["company", "review"]
    assert tools["send_review_request"].parameters["required"] == ["company", "email"]
    # Email only: there is no channel or phone parameter the model could use.
    props = tools["send_review_request"].parameters["properties"]
    assert "phone" not in props and "channels" not in props


def test_invoke_list_businesses(toolset: GradesToolset, api: Any) -> None:
    api.answer = FakeResponse(200, {"data": [{"uuid": BIZ, "name": "Demo"}]})
    tool = next(t for t in toolset if t.name == "list_businesses")
    out = tool.invoke()
    assert out["count"] == 1
    assert out["businesses"][0]["id"] == BIZ
    call = api.calls[0]
    assert call["url"] == "https://app.grades.com/api/v1/companies"
    assert call["headers"]["Authorization"] == f"Bearer {KEY}"
    assert call["headers"]["User-Agent"].startswith("grades-haystack/")


def test_invoke_search_reviews_passes_arguments(
    toolset: GradesToolset, api: Any
) -> None:
    api.answer = FakeResponse(200, {"data": [], "meta": {"next_cursor": None}})
    tool = next(t for t in toolset if t.name == "search_reviews")
    out = tool.invoke(company=BIZ, needs_reply=True, max_rating=2)
    assert out == {"reviews": [], "count": 0, "next_cursor": ""}
    assert api.calls[0]["params"] == {"limit": 25, "max_rating": 2, "needs_reply": "true"}


def test_invoke_draft_reply(toolset: GradesToolset, api: Any) -> None:
    api.answer = FakeResponse(200, {"data": {"draft": "Thanks!", "needs_review": 1}})
    tool = next(t for t in toolset if t.name == "draft_reply")
    out = tool.invoke(company=BIZ, review=REV)
    assert out == {"draft": "Thanks!", "needs_review": True, "remaining_this_month": None}
    assert api.calls[0]["method"] == "POST"


def test_invoke_send_review_request_is_email_only(
    toolset: GradesToolset, api: Any
) -> None:
    api.answer = FakeResponse(200, {"data": {"id": 7, "status": "queued"}})
    tool = next(t for t in toolset if t.name == "send_review_request")
    out = tool.invoke(company=BIZ, email="ann@example.com", name="Ann")
    assert out["request_id"] == 7
    assert api.calls[0]["json"]["channels"] == ["email"]


def test_invoke_error_is_a_dict(toolset: GradesToolset, api: Any) -> None:
    api.answer = FakeResponse(404, {"detail": "Business not found."})
    tool = next(t for t in toolset if t.name == "review_summary")
    out = tool.invoke(company=BIZ, from_date="2026-11-01", to_date="2026-11-30")
    assert out == {"error": "Business not found. (Grades.com, error 404)"}


def test_read_only_selection() -> None:
    ts = GradesToolset(api_key=Secret.from_token(KEY), tool_names=READ_ONLY_TOOL_NAMES)
    assert [t.name for t in ts] == ["list_businesses", "search_reviews", "review_summary"]
    assert "send_review_request" not in ts


def test_unknown_tool_name() -> None:
    with pytest.raises(ValueError, match="Unknown Grades.com tool: post_reply"):
        GradesToolset(api_key=Secret.from_token(KEY), tool_names=["post_reply"])


def test_key_from_env(monkeypatch: pytest.MonkeyPatch, api: Any) -> None:
    monkeypatch.setenv("GRADES_API_KEY", "env-key")
    ts = GradesToolset()
    next(t for t in ts if t.name == "list_businesses").invoke()
    assert api.calls[0]["headers"]["Authorization"] == "Bearer env-key"


def test_missing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GRADES_API_KEY", raising=False)
    with pytest.raises(ValueError, match="https://my.grades.com/connect"):
        GradesToolset()
    with pytest.raises(ValueError, match=KEY_MESSAGE.split(".")[0]):
        GradesToolset(api_key=Secret.from_token("  "))


def test_serialization_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GRADES_API_KEY", "env-key")
    ts = GradesToolset(tool_names=["list_businesses", "search_reviews"])
    data = ts.to_dict()
    assert data["type"] == "haystack_integrations.tools.grades.toolset.GradesToolset"
    assert data["data"]["tool_names"] == ["list_businesses", "search_reviews"]
    assert data["data"]["api_key"]["type"] == "env_var"
    assert "env-key" not in json.dumps(data)
    again = GradesToolset.from_dict(data)
    assert [t.name for t in again] == ["list_businesses", "search_reviews"]


def test_token_key_is_never_serialized(toolset: GradesToolset) -> None:
    with pytest.raises(ValueError):
        toolset.to_dict()


def test_key_never_in_repr(toolset: GradesToolset) -> None:
    assert KEY not in repr(toolset)
    for t in toolset:
        assert KEY not in repr(t)


def test_works_with_an_agent(toolset: GradesToolset) -> None:
    """The toolset plugs into a Haystack Agent without a network call."""
    from haystack.components.agents import Agent
    from haystack.components.generators.chat import OpenAIChatGenerator

    agent = Agent(
        chat_generator=OpenAIChatGenerator(api_key=Secret.from_token("sk-test")),
        tools=toolset,
    )
    assert agent is not None
