"""Hermes provider profile for a local OmO Native process."""
import asyncio
from types import SimpleNamespace

from providers import register_provider
from providers.base import ProviderProfile


NAME = "omo-native"
BASE_URL = "omo://native"


def _complete(messages, tools=None, **kwargs):
    from .chat_bridge import complete
    # These are SDK transport options. They are never part of the model prompt.
    for key in ("stream_options", "timeout", "extra_headers", "extra_query"):
        kwargs.pop(key, None)
    return complete(messages, tools, **kwargs)


def _format(result, stream, include_usage):
    from openai.types.chat import ChatCompletion, ChatCompletionChunk

    reply = ChatCompletion.model_validate(result)
    if not stream:
        return reply

    def chunks():
        identity = dict(id=reply.id, model=reply.model, created=reply.created, object="chat.completion.chunk")
        for choice in reply.choices:
            delta = choice.message.model_dump(exclude_none=True)
            for i, tool in enumerate(delta.get("tool_calls", [])):
                tool["index"] = i
            yield ChatCompletionChunk(**identity, choices=[{"index": choice.index, "delta": delta}])
            yield ChatCompletionChunk(**identity, choices=[
                {"index": choice.index, "delta": {}, "finish_reason": choice.finish_reason}
            ])
        if reply.usage is not None and include_usage:
            yield ChatCompletionChunk(**identity, choices=[], usage=reply.usage)

    return chunks()


class SyncCompletions:
    def create(self, *, messages, tools=None, stream=False, **kwargs):
        include_usage = (kwargs.get("stream_options") or {}).get("include_usage", False)
        return _format(_complete(messages, tools, **kwargs), stream, include_usage)


class AsyncCompletions:
    async def create(self, *, stream=False, **kwargs):
        response = await asyncio.to_thread(SyncCompletions().create, stream=stream, **kwargs)
        if not stream:
            return response

        async def chunks():
            for chunk in response:
                yield chunk

        return chunks()


class AsyncClient:
    SUPPORTS_HERMES_TOOL_CALLS = True
    HERMES_SKIP_TRANSPORT_WRAP = True

    def __init__(self, client):
        self.base_url = client.base_url
        self.api_key = client.api_key
        self.chat = SimpleNamespace(completions=AsyncCompletions())

    async def close(self):
        pass


class Client:
    SUPPORTS_HERMES_TOOL_CALLS = True
    HERMES_SKIP_TRANSPORT_WRAP = True
    HERMES_ASYNC_CLIENT = AsyncClient

    def __init__(self):
        self.base_url = BASE_URL
        self.api_key = NAME
        self.chat = SimpleNamespace(completions=SyncCompletions())

    def close(self):
        pass


class OmOProfile(ProviderProfile):
    def create_client(self, **client_kwargs):
        if client_kwargs.get("api_key") not in (None, "", NAME):
            raise ValueError("OmO Native uses its own active account. Hermes credential pools are unsupported.")
        return Client()


register_provider(OmOProfile(
    name=NAME,
    display_name="OmO Native",
    description="OmO Native inference over a local process",
    auth_type="external_process",
    process_command="omo",
    base_url=BASE_URL,
    strict_client=True,
    supports_streaming=True,
    supports_model_listing=False,
    supports_health_check=False,
    default_aux_model=NAME,
    fallback_models=(NAME,),
    static_models=(NAME,),
))
