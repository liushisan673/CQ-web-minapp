"""OpenAI 兼容消息格式：内部 tool_calls → 厂商 wire format。"""

from __future__ import annotations

import json

from cangqing_product.runtime.kernel.llm.openai_compatible import _messages_payload, _wire_name


def test_tool_call_messages_are_openai_compatible():
    messages = [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call-1",
                    "name": "erpnext.search_documents",
                    "args": {"doctype": "Customer", "query": "上海"},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call-1",
            "name": "erpnext.search_documents",
            "content": '{"count": 1}',
        },
    ]
    out = _messages_payload(messages)
    call = out[0]["tool_calls"][0]
    assert call["type"] == "function"
    assert call["function"]["name"] == "erpnext_search_documents"
    assert json.loads(call["function"]["arguments"]) == {"doctype": "Customer", "query": "上海"}
    assert out[0]["content"] == ""
    assert out[1]["name"] == "erpnext_search_documents"
    assert out[1]["tool_call_id"] == "call-1"
    assert _wire_name("crm.customer_search") == "crm_customer_search"
