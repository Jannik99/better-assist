"""Small client for OpenAI-compatible chat completions (streaming, no extra packages)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
import json
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN, LOGGER


class ModelError(HomeAssistantError):
    """Talking to the model failed."""


class ModelAuthError(ModelError):
    """The key was refused."""


class ModelRateLimited(ModelError):
    """The server answered 429 (rate limit or quota of the server)."""


@dataclass(slots=True)
class StreamEvent:
    """One event from a completion: text, finished tool calls or usage."""

    text: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    usage: dict[str, Any] | None = None
    # Web search sources (lumo-gate's "lumo_sources"; other servers send none).
    sources: list[dict[str, str]] | None = None


def clean_sources(value: Any) -> list[dict[str, str]]:
    """[{title, url, domain}] from "lumo_sources": only http(s), each URL once, at most 20."""
    if not isinstance(value, list):
        return []
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("url"), str):
            continue
        url = item["url"].strip()
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or url in seen:
            continue
        seen.add(url)
        domain = parsed.hostname.removeprefix("www.")
        title = " ".join(str(item.get("title") or "").split())[:200] or domain
        result.append({"title": title, "url": url[:2000], "domain": domain})
        if len(result) >= 20:
            break
    return result


@dataclass(slots=True)
class _ToolCallBuffer:
    id: str = ""
    name: str = ""
    arguments: list[str] = field(default_factory=list)


class ModelClient:
    """OpenAI-compatible endpoint: /models and /chat/completions."""

    def __init__(self, hass: HomeAssistant, base_url: str, api_key: str | None) -> None:
        """Store the endpoint; the shared HA session is used for requests."""
        self.hass = hass
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key or None

    @property
    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    async def async_list_models(self, timeout: float = 10) -> list[str]:
        """Return the model ids the endpoint offers."""
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                f"{self.base_url}/models",
                headers=self._headers,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                await self._raise_for_status(resp)
                body = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, json.JSONDecodeError) as err:
            raise ModelError(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err) or type(err).__name__},
            ) from err
        return sorted(
            str(item["id"])
            for item in (body.get("data") or [])
            if isinstance(item, dict) and item.get("id")
        )

    @staticmethod
    async def _raise_for_status(resp: aiohttp.ClientResponse) -> None:
        if resp.status < 400:
            return
        text = (await resp.text())[:300]
        placeholders = {"status": str(resp.status), "error": text}
        if resp.status in (401, 403):
            raise ModelAuthError(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
                translation_placeholders=placeholders,
            )
        if resp.status == 429:
            raise ModelRateLimited(
                translation_domain=DOMAIN,
                translation_key="rate_limited",
                translation_placeholders=placeholders,
            )
        raise ModelError(
            translation_domain=DOMAIN,
            translation_key="model_error",
            translation_placeholders=placeholders,
        )

    async def async_stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        stream: bool = True,
        timeout: float = 60,
        max_tokens: int | None = None,
        thinking: bool = False,
    ) -> AsyncIterator[StreamEvent]:
        """Run one chat completion and yield text as it arrives."""
        body: dict[str, Any] = {"model": model, "messages": messages, "stream": stream}
        if max_tokens:
            body["max_tokens"] = max_tokens
        if thinking:
            body["reasoning_effort"] = "high"
        if stream:
            body["stream_options"] = {"include_usage": True}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        session = async_get_clientsession(self.hass)
        try:
            async with session.post(
                f"{self.base_url}/chat/completions",
                headers=self._headers,
                json=body,
                timeout=aiohttp.ClientTimeout(total=timeout, sock_read=timeout),
            ) as resp:
                await self._raise_for_status(resp)
                if "text/event-stream" in resp.headers.get("Content-Type", ""):
                    async for event in self._read_sse(resp):
                        yield event
                else:
                    for event in self._read_json(await resp.json(content_type=None)):
                        yield event
        except (aiohttp.ClientError, TimeoutError) as err:
            raise ModelError(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err) or type(err).__name__},
            ) from err

    @staticmethod
    def _read_json(body: dict[str, Any]) -> list[StreamEvent]:
        events: list[StreamEvent] = []
        message = ((body.get("choices") or [{}])[0] or {}).get("message") or {}
        if message.get("content"):
            events.append(StreamEvent(text=message["content"]))
        if message.get("tool_calls"):
            events.append(
                StreamEvent(
                    tool_calls=[
                        {
                            "id": call.get("id") or "",
                            "name": (call.get("function") or {}).get("name", ""),
                            "arguments": (call.get("function") or {}).get("arguments") or "{}",
                        }
                        for call in message["tool_calls"]
                    ]
                )
            )
        if sources := clean_sources(message.get("lumo_sources")):
            events.append(StreamEvent(sources=sources))
        if body.get("usage"):
            events.append(StreamEvent(usage=body["usage"]))
        return events

    @staticmethod
    async def _read_sse(resp: aiohttp.ClientResponse) -> AsyncIterator[StreamEvent]:
        calls: dict[int, _ToolCallBuffer] = {}
        buffer = b""
        async for chunk in resp.content.iter_any():
            buffer += chunk
            while b"\n" in buffer:
                raw, buffer = buffer.split(b"\n", 1)
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    buffer = b""
                    break
                try:
                    data = json.loads(payload)
                except json.JSONDecodeError:
                    LOGGER.debug("Ignoring malformed stream line: %s", payload[:200])
                    continue
                if data.get("error"):
                    raise ModelError(
                        translation_domain=DOMAIN,
                        translation_key="model_error",
                        translation_placeholders={
                            "status": "stream",
                            "error": str(data["error"])[:300],
                        },
                    )
                if data.get("usage"):
                    yield StreamEvent(usage=data["usage"])
                for choice in data.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        yield StreamEvent(text=delta["content"])
                    if sources := clean_sources(delta.get("lumo_sources")):
                        yield StreamEvent(sources=sources)
                    for call in delta.get("tool_calls") or []:
                        buf = calls.setdefault(int(call.get("index", 0)), _ToolCallBuffer())
                        if call.get("id"):
                            buf.id = call["id"]
                        function = call.get("function") or {}
                        if function.get("name"):
                            buf.name += function["name"]
                        if function.get("arguments"):
                            buf.arguments.append(function["arguments"])
        if calls:
            yield StreamEvent(
                tool_calls=[
                    {"id": buf.id, "name": buf.name, "arguments": "".join(buf.arguments) or "{}"}
                    for _, buf in sorted(calls.items())
                ]
            )
