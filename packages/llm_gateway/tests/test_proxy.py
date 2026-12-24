import time
from collections import Counter
from unittest.mock import patch

import httpx
import pytest
from llm_stack import chat, chunks_of, running_llm_stack, text_of

from llm_gateway.app import _completion_payload
from llm_gateway.errors import GatewayError
from mock_providers.app import Behavior

PLAIN = "Your refund was approved this morning and should arrive within three days."


def test_streams_chunks_as_they_arrive() -> None:
    with running_llm_stack() as stack:
        stack.primary.behavior = Behavior(text=PLAIN, token_interval=0.02)
        started = time.monotonic()
        first_content_at = None
        with httpx.stream(
            "POST", stack.url, json=chat(), headers=stack.headers, timeout=30
        ) as response:
            lines = []
            for line in response.iter_lines():
                lines.append(line)
                if first_content_at is None and text_of(chunks_of(iter([line]))):
                    first_content_at = time.monotonic() - started
        total = time.monotonic() - started

    assert text_of(chunks_of(iter(lines))) == PLAIN
    assert first_content_at is not None
    assert first_content_at < total / 3


def test_a_non_streaming_request_gets_the_provider_json() -> None:
    with running_llm_stack() as stack:
        stack.primary.behavior = Behavior(text=PLAIN)
        reply = httpx.post(stack.url, json=chat(stream=False), headers=stack.headers)
    assert reply.status_code == 200
    assert reply.json()["choices"][0]["message"]["content"] == PLAIN


def test_invalid_json_gets_invalid_request_in_the_common_shape() -> None:
    with running_llm_stack() as stack:
        reply = httpx.post(stack.url, content=b"{not json", headers=stack.headers)
    assert reply.status_code == 400
    assert set(reply.json()["error"]) == {"type", "code", "message", "request_id"}
    assert reply.json()["error"]["type"] == "invalid_request"


def test_an_unknown_route_has_the_same_error_shape() -> None:
    with running_llm_stack() as stack:
        reply = httpx.get(stack.url.replace("/chat/completions", "/models"))
    assert reply.status_code == 404
    assert set(reply.json()["error"]) == {"type", "code", "message", "request_id"}


def test_a_body_over_the_limit_is_request_too_large() -> None:
    with running_llm_stack(max_body_bytes=1024) as stack:
        reply = httpx.post(stack.url, json=chat(padding="x" * 2048), headers=stack.headers)
    assert reply.status_code == 413
    assert reply.json()["error"]["type"] == "request_too_large"


def test_a_client_disconnect_cancels_the_upstream_stream() -> None:
    with running_llm_stack() as stack:
        stack.primary.behavior = Behavior(text=PLAIN, repeat=50, token_interval=0.01)
        with httpx.stream(
            "POST", stack.url, json=chat(), headers=stack.headers, timeout=30
        ) as response:
            next(response.iter_lines())
        deadline = time.monotonic() + 5
        while not stack.primary.requests[-1].disconnected and time.monotonic() < deadline:
            time.sleep(0.05)
        seen = stack.primary.requests[-1]
    assert seen.disconnected
    assert not seen.finished


def test_chunk_fields_are_kept_and_the_stream_ends_with_done() -> None:
    with running_llm_stack() as stack:
        stack.primary.behavior = Behavior(text=PLAIN)
        with httpx.stream(
            "POST", stack.url, json=chat(), headers=stack.headers, timeout=30
        ) as response:
            lines = [line for line in response.iter_lines() if line]
    chunks = chunks_of(iter(lines))
    assert lines[-1] == "data: [DONE]"
    assert {chunk["system_fingerprint"] for chunk in chunks} == {"fp_primary"}
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
    assert text_of(chunks) == PLAIN


@pytest.mark.parametrize(
    "raw",
    [
        b"<html>private detail</html>",
        b"[]",
        b'{"error":{"message":"private detail"}}',
        b'{"error":"private detail","choices":[{"message":{}}]}',
        b"{}",
        b'{"choices":[]}',
        b'{"choices":42}',
        b'{"choices":[{"message":{}},null]}',
        b'{"choices":[{"message":"private detail"}]}',
    ],
)
def test_invalid_whole_reply_uses_the_generic_provider_error(raw: bytes) -> None:
    with pytest.raises(GatewayError) as caught:
        _completion_payload(raw)
    assert caught.value.status == 503
    assert caught.value.code == "no_provider_available"
    assert "private detail" not in str(caught.value.body("request"))


def test_whole_reply_allows_tool_calls_without_text() -> None:
    raw = b'{"error":null,"choices":[{"message":{"content":null,"tool_calls":[{"id":"a"}]}}]}'
    assert _completion_payload(raw)["choices"][0]["message"]["tool_calls"] == [{"id": "a"}]


def test_provider_error_in_a_200_reply_is_logged_as_a_failure(settlements: Counter[str]) -> None:
    bad = {"error": {"message": "private provider detail"}}
    with running_llm_stack() as stack, patch.object(stack.primary, "_completion", return_value=bad):
        reply = httpx.post(stack.url, json=chat(stream=False), headers=stack.headers)
        assert reply.status_code == 503
        assert "private provider detail" not in reply.text
        failure = reply.json()["error"]
        assert failure["type"] == "upstream_unavailable"
        assert settlements == {failure["request_id"]: 1}
        assert stack.logged() == [("primary", "primary:ok", "upstream_unavailable", 503, None)]
        assert not stack.backup.requests
