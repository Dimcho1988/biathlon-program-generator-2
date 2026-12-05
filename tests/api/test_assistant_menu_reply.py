import json

import pytest

from apps.api.assistant_provider import AssistantProviderError, OpenAIAssistantProvider, OpenAIProviderConfig


def test_menu_requires_concrete_meals_after_energy_read():
    provider = OpenAIAssistantProvider(OpenAIProviderConfig(api_key="test"))
    energy = {"query_kind": "energy", "data": {"days": [{"targets": {"kcal": 2500}}]}}
    context = {"answer_focus": "nutrition", "results": [energy], "completed_queries": [{"kind": "energy"}]}
    capabilities = {"read": ["energy", "day"], "write": []}
    def schema(request):
        payload = provider._payload([{"role": "user", "content": request}], context, capabilities)
        return payload["tools"][0]["parameters"]["properties"]["message"]

    assert schema("Може ли меню за утре?")["required"] == ["meals", "summary"]
    assert schema("Само хранителната цел, без меню.")["type"] == "string"

    def parse(message):
        call = {"type": "function_call", "name": "onflows_reply", "arguments": json.dumps(
            {"message": message, "query": None, "command": None})}
        return provider._parse({"status": "completed", "output": [call]}, menu_answer=True)

    assert "Овес 60 г" in parse({"meals": ["Овес 60 г"], "summary": "Общо за деня"})["text"]
    with pytest.raises(AssistantProviderError):
        parse("Целта е 2500 kcal")


def test_dated_menu_reads_missing_plan_once_before_model_call():
    provider = OpenAIAssistantProvider(OpenAIProviderConfig(api_key="test"))
    messages = [{"role": "user", "content": "Какво да ям днес?"}]
    row = {"day": "2026-12-05", "targets": {"kcal": 2500}}
    context = {"answer_focus": "nutrition", "results": [{"query_kind": "energy", "data": {"days": [row]}}]}
    capabilities = {"read": ["energy", "day"], "write": []}
    read = provider.complete(messages, context, capabilities)
    assert read == {"query": {"kind": "day", "date": row["day"]}, "usage": {"model_calls": 0}}
    context["completed_queries"] = [{"kind": "energy"}, read["query"]]
    context["results"].append({"query_kind": "day", "sessions": []})
    with pytest.raises(AssistantProviderError, match="budget_unavailable"):
        provider.complete(messages, context, capabilities)
