"""Deck chat says why it got no answer, and records the attempt as failed (#470)."""

import httpx
import pytest
from sqlalchemy import select
from src.decks import create_deck
from src.llm import (
    ChatAnswerFailed,
    ChatClient,
    LLMConfig,
    _chat_nonempty,
    _deck_chat_history,
    ai_deck_chat_response_worker,
)
from src.models import DeckChatMessage


class Model:
    """Stands in for ChatClient: plays back replies (or raises them), noting what it was sent."""

    def __init__(self, *replies, finish="stop"):
        self.replies, self.finish, self.calls = list(replies), finish, []
        self.last_finish_reason = None

    async def chat(self, messages, **kw):
        self.calls.append({"messages": messages, **kw})
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        self.last_finish_reason = self.finish
        return reply


async def _ask(session, monkeypatch, model, question="What should I cut?"):
    deck = await create_deck(session, "Test", "1 Sol Ring")
    session.add(DeckChatMessage(deck_id=deck.id, role="user", content=question))
    await session.commit()
    monkeypatch.setattr("src.llm.ChatClient", lambda cfg: model)
    return deck


async def _log(session, deck):
    return [(m.role, m.content) for m in (await session.scalars(
        select(DeckChatMessage).where(DeckChatMessage.deck_id == deck.id)
        .order_by(DeckChatMessage.id))).all()]


def _status_error(code):
    request = httpx.Request("POST", "http://llm.test/v1/chat/completions")
    return httpx.HTTPStatusError("bad", request=request,
                                 response=httpx.Response(code, request=request))


@pytest.mark.asyncio
@pytest.mark.parametrize(("failure", "said", "logged"), [
    (httpx.ReadTimeout("slow"), "took longer than", "timed out"),
    (_status_error(404), "HTTP 404", "HTTP 404"),
    (httpx.ConnectError("refused"), "could not reach", "could not reach"),
    (KeyError("choices"), "could not read", "unreadable reply"),
    (AttributeError("NoneType"), "could not read", "unreadable reply"),
    ("", "no text", "no text"),
])
async def test_a_failed_answer_says_why_and_fails_the_job(session, monkeypatch, caplog,
                                                          failure, said, logged):
    deck = await _ask(session, monkeypatch, Model(failure))
    with caplog.at_level("WARNING", logger="src.llm"), pytest.raises(ChatAnswerFailed) as raised:
        await ai_deck_chat_response_worker(session, deck.id, True, False)
    (_, question), (role, note) = await _log(session, deck)
    assert role == "assistant" and note.startswith("(No answer: ") and said in note
    assert "try again)" not in note
    assert logged in caplog.text
    if not isinstance(failure, str):
        assert logged in str(raised.value)


@pytest.mark.asyncio
async def test_a_good_answer_is_stored_and_the_job_succeeds(session, monkeypatch):
    deck = await _ask(session, monkeypatch, Model("Cut the tapped lands."))
    assert await ai_deck_chat_response_worker(session, deck.id, True, False) is not None
    assert (await _log(session, deck))[-1] == ("assistant", "Cut the tapped lands.")


@pytest.mark.asyncio
async def test_failure_notes_are_not_sent_back_to_the_model(session, monkeypatch):
    deck = await _ask(session, monkeypatch, Model(""))
    with pytest.raises(ChatAnswerFailed):
        await ai_deck_chat_response_worker(session, deck.id, True, False)
    session.add_all([
        DeckChatMessage(deck_id=deck.id, role="assistant",
                        content="(the AI endpoint didn't respond — try again)"),  # pre-#470 note
        DeckChatMessage(deck_id=deck.id, role="user", content="Again: what should I cut?"),
    ])
    await session.commit()
    asked, prior = await _deck_chat_history(session, deck.id)
    assert asked.content == "Again: what should I cut?"
    assert [(m.role, m.content) for m in prior] == [("user", "What should I cut?")]


@pytest.mark.asyncio
async def test_an_answer_cut_off_by_the_token_limit_is_retried_with_more_room():
    model = Model("", "", "Here you go.", finish="length")
    assert await _chat_nonempty(model, [], retries=2, max_tokens=2000) == "Here you go."
    assert [c["max_tokens"] for c in model.calls] == [2000, 4000, 8000]

    plain = Model("", "ok", finish="stop")       # empty for another reason: same budget again
    await _chat_nonempty(plain, [], retries=2, max_tokens=2000)
    assert [c["max_tokens"] for c in plain.calls] == [2000, 2000]


@pytest.mark.asyncio
async def test_null_content_is_an_empty_answer_and_the_timeout_is_configurable(monkeypatch):
    seen = {}

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            return httpx.Response(200, json={"choices": [
                {"finish_reason": "length", "message": {"role": "assistant", "content": None}}]})

    real = httpx.AsyncClient

    def client(**kw):
        seen.update(kw)
        return real(transport=Transport(), **kw)

    async def allowed(url):
        return None

    monkeypatch.setattr("src.llm.httpx.AsyncClient", client)
    monkeypatch.setattr("src.llm.ensure_endpoint_allowed", allowed)
    from src.config import get_settings
    monkeypatch.setattr(get_settings(), "llm_timeout_seconds", 45)
    chat = ChatClient(LLMConfig(base_url="http://llm.test/v1", api_key="", chat_model="m",
                                embed_model="e", enabled=True))
    assert await chat.chat([{"role": "user", "content": "hi"}]) == ""
    assert chat.last_finish_reason == "length" and seen["timeout"] == 45
