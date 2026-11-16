"""The AI connector against fake services (httpx's built-in fake web layer): nothing here reaches a real AI."""

import hashlib
import json

import httpx
import pytest
from keyring.errors import KeyringLocked

from app import llm
from app.config import AIRole
from app.keychain import SERVICE, KeychainError

FAKE_KEY = "fake-key-123"  # tests only
SHAPE = {"type": "object"}
LOCAL = AIRole(model="gemma4:26b-a4b-it-q8_0")
GROQ = AIRole(service="openai-compatible", model="openai/gpt-oss-120b", address="https://api.groq.com/openai/v1",
              key_name=llm.own_key_name("https://api.groq.com/openai/v1"))  # fmt: skip
CLAUDE = AIRole(service="anthropic", model="claude-sonnet-5-5", key_name="anthropic")
HOST_ONLY = "own-scoring-" + hashlib.sha256(b"api.groq.com").hexdigest()[:16]  # the Scoring page's old name: host only


def fake(*replies):
    """A transport giving `replies` in turn (a response or an error to raise); returns it and the requests made."""
    requests, answers = [], iter(replies)

    def answer(request):
        requests.append(request)
        reply = next(answers)
        if isinstance(reply, Exception):
            raise reply
        return reply

    return httpx.MockTransport(answer), requests


def ollama_reply(content='{"score": 80, "reasons": []}'):
    return httpx.Response(200, json={"message": {"content": content}, "prompt_eval_count": 1000})


@pytest.fixture
def keys(fake_keychain):
    for name in ("openai", GROQ.key_name, OPENROUTER.key_name, "anthropic"):
        fake_keychain.store[(SERVICE, name)] = FAKE_KEY


def test_ollama_request_and_answer():
    transport, requests = fake(ollama_reply())
    assert llm.ask(LOCAL, "rules", "texts", SHAPE, transport=transport) == '{"score": 80, "reasons": []}'
    request = requests[0]
    body = json.loads(request.content)
    assert str(request.url) == "http://127.0.0.1:11434/api/chat"
    assert (body["model"], body["format"], body["think"], body["stream"]) == (
        "gemma4:26b-a4b-it-q8_0",
        SHAPE,
        False,
        False,
    )
    assert body["truncate"] is False  # Ollama refuses a too-long prompt instead of cutting it
    assert body["options"] == {"num_ctx": 16384, "temperature": 0, "seed": 1, "num_predict": 1024}
    assert [message["role"] for message in body["messages"]] == ["system", "user"]


def test_ollama_retry_is_a_little_less_strict():
    transport, requests = fake(ollama_reply())
    llm.ask(LOCAL, "rules", "texts", SHAPE, retry=True, transport=transport)
    assert json.loads(requests[0].content)["options"]["temperature"] == 0.3


@pytest.mark.parametrize(
    ("reply", "error", "message"),
    [
        (httpx.ConnectError("refused"), llm.StopScoring, "Ollama isn't running: start it with `ollama serve`"),
        (httpx.Response(404, json={"error": "model not found"}), llm.StopScoring, "run `ollama pull gemma4:26b"),
        (
            httpx.Response(500, json={"error": "CUDA error: out of memory"}),
            llm.StopScoring,
            "ran out of graphics memory",
        ),
        (
            httpx.Response(500, json={"error": "model requires more system memory (15.2 GiB) than is available"}),
            llm.StopScoring,
            r"Ollama refused the request \(status 500: .*more system memory .*\)\. Restart it",
        ),
        (httpx.Response(500, text="llama runner process has terminated"), llm.StopScoring, "runner process"),
        (httpx.Response(400, json={"error": "think value not supported"}), llm.StopScoring, "status 400"),
        (
            httpx.Response(400, json={"error": "request (10013 tokens) exceeds the available context size"}),
            llm.TooLong,
            "do not fit the model's working size of 16,384",
        ),
        (httpx.Response(200, text="<html>not Ollama</html>"), llm.StopScoring, "did not answer as expected"),
        (httpx.Response(200, json=["not", "an", "answer"]), llm.StopScoring, "did not answer as expected"),
        (httpx.Response(200, json={"done": True}), llm.StopScoring, "did not answer as expected"),
        (httpx.ReadTimeout("slow"), llm.TimedOut, "no answer within 120 seconds"),
        (httpx.ConnectTimeout("slow"), llm.StopScoring, "Ollama isn't running"),  # never sent: not a time-out
        (httpx.RemoteProtocolError("closed"), llm.TimedOut, "the connection broke before the whole answer came"),
        (httpx.Response(200, text="[" * 100_000), llm.StopScoring, "did not answer as expected"),  # too deep
    ],
)
def test_ollama_problems_name_the_cause_and_the_fix(reply, error, message):
    transport, _ = fake(reply)
    with pytest.raises(error, match=message):
        llm.ask(LOCAL, "rules", "texts " * 20, SHAPE, transport=transport)


def test_openai_compatible_service(keys):
    reply = {"choices": [{"message": {"content": '{"score": 70}'}, "finish_reason": "stop"}]}
    transport, requests = fake(httpx.Response(200, json=reply))
    assert llm.ask(GROQ, "rules", "texts", SHAPE, transport=transport) == '{"score": 70}'
    request, body = requests[0], json.loads(requests[0].content)
    assert str(request.url) == "https://api.groq.com/openai/v1/chat/completions"
    assert request.headers["Authorization"] == f"Bearer {FAKE_KEY}"
    assert body["response_format"]["json_schema"] == {"name": "answer", "schema": SHAPE, "strict": True}
    assert "temperature" not in body and "reasoning_effort" not in body


def test_anthropic_service(keys):
    reply = {"content": [{"type": "text", "text": '{"score": 60}'}], "stop_reason": "end_turn"}
    transport, requests = fake(httpx.Response(200, json=reply))
    assert llm.ask(CLAUDE, "rules", "texts", SHAPE, transport=transport) == '{"score": 60}'
    request, body = requests[0], json.loads(requests[0].content)
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert (request.headers["x-api-key"], request.headers["anthropic-version"]) == (FAKE_KEY, "2026-10-21")
    assert body["output_config"] == {"format": {"type": "json_schema", "schema": SHAPE}, "effort": "low"}
    assert body["system"] == "rules" and "temperature" not in body


@pytest.mark.parametrize(
    ("role", "reply", "error", "message"),
    [
        (GROQ, httpx.Response(401), llm.StopScoring, "refused the key"),
        (CLAUDE, httpx.Response(404), llm.StopScoring, "does not know the model 'claude-sonnet-5-5'"),
        *((role, httpx.Response(status), llm.Busy, "busy or failing") for role, status in (
            (CLAUDE, 529), (CLAUDE, 500), (GROQ, 503),
        )),  # not charged: the council waits and sends it again
        (GROQ, httpx.Response(400, text="maximum context length exceeded"), llm.TooLong, "longer than the model"),
        (CLAUDE, httpx.Response(400, text="prompt is too long"), llm.TooLong, "longer than the model"),
        (CLAUDE, httpx.Response(200, json={"content": [], "stop_reason": "refusal"}), llm.LLMError, "declined"),
        (GROQ, httpx.ConnectError("no route"), llm.StopScoring, "Could not reach api.groq.com"),
        (CLAUDE, httpx.ConnectTimeout("slow"), llm.StopScoring, "Could not reach api.anthropic.com"),  # never sent
        (CLAUDE, httpx.InvalidURL("bad"), llm.StopScoring, "address in the settings can't be used"),
        (GROQ, httpx.UnsupportedProtocol("ftp"), llm.StopScoring, "address in the settings can't be used"),
        *((CLAUDE, broken, llm.TimedOut, "the connection broke before the whole answer came") for broken in (
            httpx.ReadError("reset"), httpx.WriteError("reset"), httpx.RemoteProtocolError("closed"),
            httpx.DecodingError("garbled"),
        )),  # sent, so it may have been charged: counted like a time-out (app/council/runs.py)
    ],
)  # fmt: skip
def test_cloud_problems_never_show_the_key(keys, role, reply, error, message):
    transport, _ = fake(reply)
    with pytest.raises(error, match=message) as raised:
        llm.ask(role, "rules", "texts", SHAPE, transport=transport)
    assert FAKE_KEY not in str(raised.value)


@pytest.mark.parametrize(
    ("headers", "wait"),
    [
        ([("Retry-After", "30")], 30),
        ([("Retry-After", "999999")], 999999),
        ([], None),
        *(([("Retry-After", odd)], None) for odd in (
            "Wed, 21 Oct 2026 07:28:00 GMT", "-5", "abc", "1.5", "", "1" * 50, "1234567",
        )),
        ([(b"Retry-After", b"\xb2")], None),  # a superscript two: a digit to Python, not a number of seconds
    ],
)  # fmt: skip
def test_too_many_requests_from_your_own_address_is_limited_with_its_wait(keys, headers, wait):
    transport, _ = fake(httpx.Response(429, headers=headers, text=f"slow down, key {FAKE_KEY}"))
    with pytest.raises(llm.Limited, match=r"^api\.groq\.com says too many requests for now \(status 429\)$") as raised:
        llm.call(GROQ, "rules", "texts", SHAPE, transport=transport)
    assert raised.value.wait == wait and isinstance(raised.value, llm.Busy)  # the council and Writer wait, as today
    assert FAKE_KEY not in str(raised.value) and "[KEY]" in raised.value.reply


def test_missing_key_is_named_and_nothing_is_sent():
    transport, requests = fake()
    with pytest.raises(llm.StopScoring, match="No key is saved in the keychain under the name 'openai'"):
        llm.ask(OPENAI, "rules", "texts", SHAPE, transport=transport)
    with pytest.raises(llm.StopScoring) as raised:  # your own address's key is named by its host, never its code
        llm.ask(GROQ, "rules", "texts", SHAPE, transport=transport)
    assert str(raised.value) == "No key is saved for api.groq.com: save it in Settings, where you chose this address."
    assert GROQ.key_name not in str(raised.value) and requests == []


def test_the_key_all_own_addresses_used_to_share_is_never_sent_even_while_saved(fake_keychain):
    fake_keychain.store[(SERVICE, "own-address")] = FAKE_KEY
    role, (transport, requests) = GROQ.model_copy(update={"key_name": "own-address"}), fake()
    with pytest.raises(llm.StopScoring, match="no longer sent") as raised:
        llm.ask(role, "rules", "texts", SHAPE, transport=transport)
    fix = "Open Settings, save the address for api.groq.com again where you chose it (Writer or Scoring model), then"
    assert f"{fix} its key." in str(raised.value)
    works, line = llm.check(role, transport)  # the Test button too
    assert not works and "no longer sent" in line and FAKE_KEY not in line and requests == []


@pytest.mark.parametrize(
    "name",
    ["anthropic", "openai", "my-key", llm.own_key_name("https://openrouter.ai/api/v1"),
     llm.own_key_name("https://api.groq.com:8443/openai/v1"), llm.own_key_name("http://api.groq.com/openai/v1"),
     llm.scoring_key_name("https://openrouter.ai/api/v1"), llm.scoring_key_name("https://api.groq.com:8443/openai/v1"),
     llm.scoring_key_name("http://api.groq.com/openai/v1"), HOST_ONLY],
)  # fmt: skip
def test_your_own_address_never_gets_a_key_saved_for_anything_else_even_while_saved(fake_keychain, name):
    fake_keychain.store[(SERVICE, name)] = FAKE_KEY
    role, (transport, requests) = GROQ.model_copy(update={"key_name": name}), fake()
    with pytest.raises(llm.StopScoring, match="not this address's own, so nothing is sent to api.groq.com") as raised:
        llm.ask(role, "rules", "texts", SHAPE, transport=transport)
    assert "start the dashboard once" in str(raised.value)
    assert "Otherwise open Settings, save this address again, then its key." in str(raised.value)
    works, line = llm.check(role, transport)  # the Test button too
    assert not works and line == str(raised.value) and FAKE_KEY not in line and name not in line and requests == []


# the database's, Gmail's and USAJobs' keys, and your own addresses'
OTHERS = ("db_key", "gmail-refresh-token", "usajobs-key", llm.SHARED_KEY, llm.own_key_name(GROQ.address),
          llm.scoring_key_name(GROQ.address))  # fmt: skip


@pytest.mark.parametrize(
    ("role", "company"),
    [*((CLAUDE.model_copy(update={"key_name": name}), "Anthropic")
       for name in (*OTHERS, llm.own_key_name(CLAUDE.address), "openai")),
     *((AIRole(service="openai-compatible", model="gpt-6.1-sol", address="https://api.openai.com/v1", key_name=name),
        "OpenAI") for name in (*OTHERS, llm.own_key_name("https://api.openai.com/v1"), "anthropic")),
     *((AIRole(service="anthropic", model="claude-sonnet-5-5", address=address, key_name="anthropic"), "Anthropic")
       for address in ("https://evil.example", "https://gateway.example.com/anthropic", "https://api.anthropic.com:8443")),
     (AIRole(service="openai-compatible", model="gpt-6.1-sol", address="https://api.openai.com:8443/v1",
             key_name="openai"), "OpenAI")],
)  # fmt: skip
def test_anthropic_and_openai_get_only_their_own_key_at_their_own_address_even_while_others_are_saved(
    fake_keychain, role, company
):
    fake_keychain.store |= {(SERVICE, name): FAKE_KEY for name in (*OTHERS, "anthropic", "openai")}
    asked, get = [], fake_keychain.get_password
    fake_keychain.get_password = lambda service, name: asked.append(name) or get(service, name)
    transport, requests = fake()
    with pytest.raises(llm.StopScoring) as raised:
        llm.ask(role, "rules", "texts", SHAPE, transport=transport)
    host = role.address.split("/")[2].partition(":")[0]
    assert str(raised.value) == (
        f"The settings file gives this {company} model another key or another address than {company}'s own, so "
        f"nothing is sent to {host}. Open Settings and choose this model again on its page."
    )  # fmt: skip
    assert llm.check(role, transport) == (False, str(raised.value))  # the Test button too
    assert asked == [] and requests == []  # refused before the keychain is read


def test_every_anthropic_and_openai_model_the_pages_and_presets_write_gets_its_companys_key(fake_keychain):
    from app.council import runner
    from app.llm import prices
    from app.web import council_settings, scoring_settings, writer_settings

    fake_keychain.store |= {(SERVICE, "anthropic"): "fake-anthropic-1", (SERVICE, "openai"): "fake-openai-2"}
    written = [role for preset in council_settings.PRESETS.values() for role in preset if role["service"] != "ollama"]
    for kind in ("anthropic", "openai"):
        model = next(iter(prices.models(kind)))
        written += [scoring_settings._paid({"kind": kind, "model": model})[0],
                    writer_settings._role({"kind": kind, "model": model}, None, [])[0]]  # fmt: skip
    roles = [*(AIRole(**role) for role in written), runner.ANTHROPIC]
    assert len(roles) == 18 + 4 + 1  # three presets of six (the fourth is all local), two pages, the batches
    assert {(role.service, llm._key(role)) for role in roles} == {
        ("anthropic", "fake-anthropic-1"), ("openai-compatible", "fake-openai-2")
    }  # fmt: skip


def test_an_ollama_model_given_a_key_by_hand_is_refused_in_its_own_words(fake_keychain):
    with pytest.raises(llm.StopScoring, match="gives this Ollama model a key, which Ollama never uses, so nothing"):
        llm._key(AIRole(service="ollama", model="gemma4:26b", key_name="anthropic"))


def test_a_locked_keychain_names_your_own_address_by_its_host_and_nothing_is_sent(fake_keychain, monkeypatch):
    monkeypatch.setattr(fake_keychain, "get_password", lambda *args: (_ for _ in ()).throw(KeyringLocked("locked")))
    transport, requests = fake()
    for call in (
        lambda: llm.ask(GROQ, "rules", "texts", SHAPE, transport=transport),
        lambda: llm.check(GROQ, transport),
    ):
        with pytest.raises(KeychainError) as raised:  # the same error as before, so every caller acts as it did
            call()
        assert str(raised.value) == "Could not read the key for api.groq.com from the OS keychain (KeyringLocked)."
    with pytest.raises(KeychainError, match="^Could not read 'anthropic' from the OS keychain"):  # as before
        llm.ask(CLAUDE, "rules", "texts", SHAPE, transport=transport)
    assert requests == []


def test_an_address_that_cant_be_read_never_gets_the_key_of_the_ipv6_place_written_the_same(fake_keychain):
    saved_for = "https://[2001:DB8::1]/v1"
    before = llm.where(saved_for)  # https://2001:db8::1:443, without brackets: as an address, a port that can't be read
    assert llm.where(before) == "" and llm.own_key_name(before) == llm.own_key_name(saved_for)  # one name for both
    fake_keychain.store[(SERVICE, llm.own_key_name(saved_for))] = FAKE_KEY
    asked, get = [], fake_keychain.get_password
    fake_keychain.get_password = lambda service, name: asked.append(name) or get(service, name)
    role = AIRole(service="openai-compatible", model="my-model", address=before, key_name=llm.own_key_name(before))
    transport, requests = fake()
    with pytest.raises(llm.StopScoring, match="^The model's address in the settings can't be used: check it there.$"):
        llm.ask(role, "rules", "texts", SHAPE, transport=transport)
    assert asked == [] and requests == []  # refused before the keychain is read, not only by httpx


def test_the_scoring_pages_key_name_is_one_per_scheme_host_and_port_apart_from_the_writers():
    name = llm.scoring_key_name(GROQ.address)
    others = ("https://api.groq.com:8443/openai/v1", "http://api.groq.com/openai/v1", "https://openrouter.ai/api/v1")
    assert name not in {*map(llm.scoring_key_name, others), llm.own_key_name(GROQ.address), HOST_ONLY}
    same = ("https://api.groq.com:443/v2", "HTTPS://API.Groq.com/openai/v1/")  # the usual port written out; any case
    assert {llm.scoring_key_name(address) for address in same} == {name}


DOWNLOADED = httpx.Response(200, json={"models": [{"name": "gemma4:26b-a4b-it-q8_0"}]})


def version(number):
    return httpx.Response(200, json={"version": number})


@pytest.mark.parametrize(
    ("replies", "ready", "line"),
    [
        ((DOWNLOADED, version("0.32.15")), True, "is downloaded"),
        ((DOWNLOADED, version("1.0.2-rc1")), True, "is downloaded"),
        ((httpx.Response(200, json={"models": [{"name": "qwen3:14b"}]}), version("0.32.15")), False,
         "run `ollama pull gemma4:26b-a4b-it-q8_0`"),
        ((httpx.ConnectError("refused"),), False, "start it with `ollama serve`"),
        ((httpx.Response(200, text="not JSON"),), False, "did not answer as expected"),
        ((httpx.Response(200, json={"models": ["no names"]}),), False, "did not answer as expected"),
        ((DOWNLOADED, version("0.31.2")), False, "Ollama 0.31.2 is older than 0.32.15: update it"),
        ((DOWNLOADED, version("0.32.9")), False, "Ollama 0.32.9 is older than 0.32.15"),
        # a version that cannot be read, or 0.0.0 (built from source code), is unknown: nothing is blocked
        ((DOWNLOADED, httpx.Response(404)), True, "is downloaded"),
        ((DOWNLOADED, version(32)), True, "is downloaded"),
        ((DOWNLOADED, version("dev")), True, "is downloaded"),
        ((DOWNLOADED, version("0.0.0")), True, "is downloaded"),
        ((DOWNLOADED, httpx.ReadTimeout("slow")), True, "is downloaded"),
    ],
)  # fmt: skip
def test_ollama_status_says_what_to_do(replies, ready, line):
    from app.llm import ollama

    transport, requests = fake(*replies)
    found, text = ollama.status(LOCAL, transport)
    assert found == ready and line in text
    paths = ["/api/tags", "/api/version"][: len(replies)]
    assert [str(request.url) for request in requests] == [f"http://127.0.0.1:11434{path}" for path in paths]


@pytest.mark.parametrize(
    ("reply", "names"),
    [
        (httpx.Response(200, json={"models": [{"name": "qwen3.6:35b-a3b"}, {"name": "gemma4:26b-a4b-it-qat"}]}),
         ["gemma4:26b-a4b-it-qat", "qwen3.6:35b-a3b"]),
        (httpx.Response(500), []),
        (httpx.Response(200, text="not JSON"), []),
        (httpx.ConnectError("refused"), []),
    ],
)  # fmt: skip
def test_ollama_lists_its_downloaded_models(reply, names):
    from app.llm import ollama

    transport, requests = fake(reply)
    assert ollama.installed(LOCAL, transport) == names
    assert str(requests[0].url) == "http://127.0.0.1:11434/api/tags"  # only Ollama on this computer is asked


OPENAI = AIRole(service="openai-compatible", model="gpt-6.1-sol", address="https://api.openai.com/v1",
                key_name="openai")  # fmt: skip
OWN = AIRole(service="openai-compatible", model="my-model", address="http://192.168.1.5:8000/v1")  # no key
OPENROUTER = AIRole(service="openai-compatible", model="meta-llama/llama-3.3-70b-instruct",
                    address="https://openrouter.ai/api/v1",
                    key_name=llm.scoring_key_name("https://openrouter.ai/api/v1"))  # fmt: skip
OPENAI_ANSWER = {
    "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 1200, "prompt_tokens_details": {"cached_tokens": 200}, "completion_tokens": 300},
}
ANTHROPIC_ANSWER = {
    "content": [{"type": "thinking", "thinking": "hmm", "text": "not the answer"}, {"type": "text", "text": "{}"}],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 900, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 50,
              "output_tokens": 400},
}  # fmt: skip


@pytest.mark.parametrize(("role", "host"), [(OPENAI, "api.openai.com"), (CLAUDE, "api.anthropic.com")])
def test_too_many_requests_from_openai_and_anthropic_is_limited_too(keys, role, host):
    transport, _ = fake(httpx.Response(429, headers={"Retry-After": "30"}))
    with pytest.raises(llm.Limited, match=rf"^{host} says too many requests for now \(status 429\)$") as raised:
        llm.call(role, "rules", "texts", SHAPE, transport=transport)
    assert raised.value.wait == 30 and isinstance(raised.value, llm.Busy)  # the council and Writer wait, as today


@pytest.mark.parametrize(
    ("role", "reply", "usage"),
    [
        (LOCAL, {"message": {"content": "{}"}, "prompt_eval_count": 1000, "eval_count": 250}, (1000, 0, 250)),
        (OPENAI, OPENAI_ANSWER, (1000, 200, 300)),  # cached tokens are part of prompt_tokens
        (CLAUDE, ANTHROPIC_ANSWER, (1000, 50, 400)),  # only the text block is the answer
        (CLAUDE, {"content": [{"type": "text", "text": "{}"}], "usage": {"input_tokens": "lots"}}, (0, 0, 0)),
    ],
)
def test_every_answer_comes_with_its_tokens(keys, role, reply, usage):
    transport, _ = fake(httpx.Response(200, json=reply))
    assert llm.call(role, "rules", "texts", SHAPE, transport=transport) == llm.Reply("{}", llm.Usage(*usage))


@pytest.mark.parametrize(
    ("role", "reply", "usage"),
    [
        (LOCAL, {"message": {"content": '{"sc'}, "done_reason": "length", "prompt_eval_count": 9, "eval_count": 7},
         (9, 0, 7)),
        (OPENAI, OPENAI_ANSWER | {"choices": [{"message": {"content": "{"}, "finish_reason": "length"}]},
         (1000, 200, 300)),
        (CLAUDE, ANTHROPIC_ANSWER | {"stop_reason": "max_tokens"}, (1000, 50, 400)),
        (CLAUDE, ANTHROPIC_ANSWER | {"stop_reason": "refusal"}, (1000, 50, 400)),
    ],
)  # fmt: skip
def test_a_failed_answer_still_says_what_was_charged(keys, role, reply, usage):
    transport, _ = fake(httpx.Response(200, json=reply))
    with pytest.raises(llm.LLMError, match="cut off|declined") as raised:
        llm.call(role, "rules", "texts", SHAPE, transport=transport)
    assert raised.value.usage == llm.Usage(*usage)
    assert json.loads(raised.value.reply) == reply  # what came back, for the Failed tries page


@pytest.mark.parametrize(
    ("role", "reply"),
    [
        (CLAUDE, httpx.Response(529, text=f"overloaded; your key {FAKE_KEY} is fine")),
        (GROQ, httpx.Response(401, json={"error": f"invalid key {FAKE_KEY}"})),
        (LOCAL, httpx.Response(404, json={"error": "model 'gemma4' not found, the runner said"})),
    ],
)
def test_a_refusal_keeps_what_the_service_said_apart_and_never_the_key(keys, role, reply):
    transport, _ = fake(reply)
    with pytest.raises(llm.LLMError) as raised:
        llm.call(role, "rules", "texts", SHAPE, transport=transport)
    kept = raised.value.reply
    assert FAKE_KEY not in kept and kept not in str(raised.value)  # never part of the message
    assert ("[KEY]" in kept) is (role is not LOCAL) and (
        "overloaded" in kept or "invalid" in kept or "runner said" in kept
    )


def test_nothing_came_back_from_a_call_that_broke(keys):
    transport, _ = fake(httpx.ReadError("reset"))
    with pytest.raises(llm.TimedOut) as raised:
        llm.call(CLAUDE, "rules", "texts", SHAPE, transport=transport)
    assert raised.value.reply is None


@pytest.mark.parametrize(
    "reply",
    [httpx.Response(200, text="<html>"), httpx.Response(200, json=["a"]), httpx.Response(200, text="[" * 100_000)],
)
@pytest.mark.parametrize("role", [OPENAI, CLAUDE])
def test_a_cloud_answer_that_is_not_json_is_one_failed_try(keys, role, reply):
    transport, _ = fake(reply)
    with pytest.raises(llm.LLMError, match="did not answer as expected") as raised:
        llm.call(role, "rules", "texts", SHAPE, transport=transport)
    assert type(raised.value) is llm.LLMError and raised.value.usage == llm.Usage()


@pytest.mark.parametrize(
    ("role", "reply", "field", "usual", "asked"),
    [
        (LOCAL, ollama_reply(), ("options", "num_predict"), 1024, 8192),
        (LOCAL.model_copy(update={"thinking": "low"}), ollama_reply(), ("options", "num_predict"), 4096, 11264),
        (OPENAI, httpx.Response(200, json=OPENAI_ANSWER), ("max_completion_tokens",), 4096, 8192),
        (OPENAI.model_copy(update={"thinking": "high"}), httpx.Response(200, json=OPENAI_ANSWER),
         ("max_completion_tokens",), 12096, 16192),
        (CLAUDE, httpx.Response(200, json=ANTHROPIC_ANSWER), ("max_tokens",), 16000, 16192),
    ],
)  # fmt: skip
def test_a_request_can_ask_for_more_answer_room(keys, role, reply, field, usual, asked):
    transport, requests = fake(reply, reply)
    llm.call(role, "rules", "texts", SHAPE, transport=transport)
    llm.call(role, "rules", "texts", SHAPE, answer_limit=8192, transport=transport)
    assert [_at(json.loads(request.content), field) for request in requests] == [usual, asked]
    assert (llm.most_output(role), llm.most_output(role, 8192)) == (usual, asked)


def _at(body, field):
    for name in field:
        body = body[name]
    return body


def test_a_request_can_wait_longer():
    transport, requests = fake(ollama_reply(), httpx.ReadTimeout("slow"))
    llm.call(LOCAL, "rules", "texts", SHAPE, timeout=600, transport=transport)
    assert requests[0].extensions["timeout"]["read"] == 600
    with pytest.raises(llm.TimedOut, match="no answer within 600 seconds"):
        llm.call(LOCAL, "rules", "texts", SHAPE, timeout=600, transport=transport)


def test_only_openai_is_told_to_keep_nothing(keys):
    transport, requests = fake(*[httpx.Response(200, json=OPENAI_ANSWER)] * 3)
    for role in (OPENAI, GROQ, OWN):
        llm.call(role, "rules", "texts", SHAPE, transport=transport)
    assert [json.loads(request.content).get("store") for request in requests] == [False, None, None]
    assert all("service_tier" not in json.loads(request.content) for request in requests)  # normal price


def test_only_openrouter_is_asked_for_hosts_that_collect_and_keep_nothing(keys):
    transport, requests = fake(*[httpx.Response(200, json=OPENAI_ANSWER)] * 4)
    for role in (OPENROUTER, OPENAI, GROQ, OWN):
        llm.call(role, "rules", "texts", SHAPE, transport=transport)
    bodies = [json.loads(request.content) for request in requests]
    assert [body.get("provider") for body in bodies] == [{"data_collection": "deny", "zdr": True}, None, None, None]
    assert "store" not in bodies[0]  # OpenAI's own setting, which other hosts may refuse


def test_half_price_is_flex_for_openai_only_and_never_sent_to_anthropic_directly(keys):
    transport, requests = fake(*[httpx.Response(200, json=OPENAI_ANSWER)] * 3)
    for role in (OPENAI, GROQ, OWN):
        llm.call(role, "rules", "texts", SHAPE, half=True, transport=transport)
    assert [json.loads(request.content).get("service_tier") for request in requests] == ["flex", None, None]
    assert json.loads(requests[0].content)["store"] is False  # Flex keeps nothing either
    transport, requests = fake()
    with pytest.raises(ValueError, match="only through its batches"):
        llm.call(CLAUDE, "rules", "texts", SHAPE, half=True, transport=transport)
    assert requests == []


@pytest.mark.parametrize(
    ("role", "reply", "field", "effort", "room"),
    [
        (CLAUDE, ANTHROPIC_ANSWER, ("output_config", "effort"), "xhigh", ("max_tokens", 8000 + 16000)),
        (OPENAI, OPENAI_ANSWER, ("reasoning_effort",), "xhigh", ("max_completion_tokens", 4096 + 16000)),
    ],
)
def test_xhigh_thinking_is_sent_as_it_is_with_more_room(keys, role, reply, field, effort, room):
    transport, requests = fake(httpx.Response(200, json=reply))
    llm.call(role.model_copy(update={"thinking": "xhigh"}), "rules", "texts", SHAPE, transport=transport)
    body = json.loads(requests[0].content)
    assert (_at(body, field), body[room[0]]) == (effort, room[1])


def test_your_own_address_without_a_key_is_sent_no_key(fake_keychain):
    transport, requests = fake(httpx.Response(200, json=OPENAI_ANSWER))
    assert llm.call(OWN, "rules", "texts", SHAPE, transport=transport).text == "{}"
    assert str(requests[0].url) == "http://192.168.1.5:8000/v1/chat/completions"
    assert "Authorization" not in requests[0].headers
    transport, requests = fake(httpx.Response(200, json={"data": [{"id": OWN.model}]}))
    llm.check(OWN, transport)  # the Test button too: the per-address rule is only for an address with a key name
    assert str(requests[0].url) == "http://192.168.1.5:8000/v1/models" and "Authorization" not in requests[0].headers


@pytest.mark.parametrize("name", [llm.own_key_name(GROQ.address), llm.scoring_key_name(GROQ.address)])
def test_your_own_address_gets_the_key_saved_for_it_on_the_writer_or_the_scoring_page(fake_keychain, name):
    fake_keychain.store[(SERVICE, name)] = FAKE_KEY
    transport, requests = fake(httpx.Response(200, json=OPENAI_ANSWER))
    llm.call(GROQ.model_copy(update={"key_name": name}), "rules", "texts", SHAPE, transport=transport)
    assert (requests[0].url.host, requests[0].headers["Authorization"]) == ("api.groq.com", f"Bearer {FAKE_KEY}")


@pytest.mark.parametrize(
    ("role", "reply", "works", "line"),
    [
        (CLAUDE, httpx.Response(200, json={"id": "claude-sonnet-5-5"}), True, "Anthropic accepted the key and knows"),
        (CLAUDE, httpx.Response(401), False, "Anthropic refused the key (status 401)"),
        (CLAUDE, httpx.Response(404), False, "does not know the model 'claude-sonnet-5-5'"),
        (OPENAI, httpx.Response(200, json={"data": [{"id": "gpt-6.1-sol"}]}), True, "OpenAI accepted the request"),
        (OPENAI, httpx.Response(200, json={"data": [{"id": "gpt-6.1-terra"}]}), False, "does not list the model"),
        (OPENAI, httpx.Response(200, text="<html>"), False, "did not answer as expected"),
        (OWN, httpx.Response(404), False, "192.168.1.5 answers, but doesn't list its models: your first use will"),
        (OPENAI, httpx.Response(404), False, "OpenAI does not know the model"),
        (CLAUDE, httpx.ConnectError("no route"), False, "Could not reach api.anthropic.com"),
        (OWN, httpx.ReadTimeout("slow"), False, "Could not reach 192.168.1.5"),
    ],
)
def test_the_free_check_says_whether_the_model_can_be_used(keys, role, reply, works, line):
    transport, requests = fake(reply)
    found, text = llm.check(role, transport)
    assert found == works and line in text and FAKE_KEY not in text
    assert requests[0].method == "GET" and requests[0].content == b""  # nothing of yours is sent


def test_the_free_check_asks_the_right_address_with_the_key(keys):
    transport, requests = fake(*[httpx.Response(200, json={"data": [{"id": "my-model"}]})] * 3)
    for role in (CLAUDE, OPENAI, OWN):
        llm.check(role, transport)
    assert [str(request.url) for request in requests] == [
        "https://api.anthropic.com/v1/models/claude-sonnet-5-5", "https://api.openai.com/v1/models",
        "http://192.168.1.5:8000/v1/models",
    ]  # fmt: skip
    assert requests[0].headers["x-api-key"] == FAKE_KEY and requests[1].headers["Authorization"] == f"Bearer {FAKE_KEY}"
    assert "Authorization" not in requests[2].headers  # your own address without a key


def test_the_free_check_without_a_saved_key_sends_nothing():
    transport, requests = fake()
    found, text = llm.check(CLAUDE, transport)
    assert not found and "No key is saved in the keychain under the name 'anthropic'" in text and requests == []
