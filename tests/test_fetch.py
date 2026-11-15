"""Downloads, tested against httpx's built-in fake web layer; nothing here reaches the internet."""

import hashlib
import threading
import time
from itertools import pairwise

import httpx
import pytest

from app import fetch

LEVER = "https://api.lever.co/v0/postings/acme?mode=json"
GREENHOUSE = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"


pytestmark = pytest.mark.usefixtures("no_waiting")


def fake_web(*replies):
    """A Fetcher whose web layer gives `replies` in turn (a response or an error); returns it and the requests."""
    requests = []
    answers = iter(replies)

    def answer(request):
        requests.append(request)
        reply = next(answers)
        if isinstance(reply, Exception):
            raise reply
        return reply

    return fetch.Fetcher(httpx.MockTransport(answer)), requests


def test_returns_data_and_version_tag_and_says_who_it_is():
    fetcher, requests = fake_web(httpx.Response(200, json=[{"id": 1}], headers={"ETag": '"v1"'}))
    assert fetcher.get_json(LEVER) == ([{"id": 1}], '"v1"')
    assert requests[0].headers["User-Agent"] == fetch.USER_AGENT


@pytest.mark.parametrize(
    "url",
    [
        "http://api.lever.co/v0/postings/acme",
        "https://simplify.jobs/p/123",
        "https://api.lever.co.evil.example/x",
        "https://someone@api.lever.co/x",
        "https://[not a url",
        "http://jobs.lever.co/acme/1/apply",
        "https://jobs.lever.co.evil.example/acme/1/apply",
        "https://news.ycombinator.com/item?id=1",
        "http://hacker-news.firebaseio.com/v0/item/1.json",
        "https://hacker-news.firebaseio.com.evil.com/",
        "https://user@hacker-news.firebaseio.com/",
        "https://www.remoteok.com/api",  # the feed's own address only: a redirect there isn't followed either
        "https://remoteok.com.evil.example/api",
        "http://remoteok.com/api",
        "http://data.usajobs.gov/api/search",
        "https://data.usajobs.gov.evil.example/api/search",
        "https://www.usajobs.gov/GetJob/ViewDetails/1",  # the listing pages are yours to open, never the app's
    ],
)
def test_only_https_to_the_allowed_hosts(url):
    fetcher, requests = fake_web()
    with pytest.raises(fetch.FetchError, match="address not allowed"):
        fetcher.get_json(url)
    assert requests == []


def test_lever_application_pages_may_be_read_but_are_no_collection_site():
    fetcher, requests = fake_web(httpx.Response(200, text="<form></form>"))
    assert fetcher.get_text("https://jobs.lever.co/acme/1/apply") == "<form></form>"
    assert len(requests) == 1 and "jobs.lever.co" not in fetch.COLLECT_HOSTS


def test_hacker_news_api_may_be_read_but_is_no_collection_site():
    fetcher, requests = fake_web(httpx.Response(200, json={"id": 1}))
    assert fetcher.get_json("https://hacker-news.firebaseio.com/v0/item/1.json")[0] == {"id": 1}
    assert len(requests) == 1 and fetch.HN_API not in fetch.COLLECT_HOSTS


def test_a_feed_may_be_read_but_is_no_collection_site():
    fetcher, requests = fake_web(httpx.Response(200, json=[]))
    assert fetcher.get_json("https://remoteok.com/api")[0] == []
    assert len(requests) == 1 and not fetch.FEED_HOSTS & fetch.COLLECT_HOSTS


USAJOBS = "https://data.usajobs.gov/api/search?Keyword=ML"
SECRET_KEY, SECRET_MAIL = "fake-key-1234", "sam.fake@example.com"
SECRETS = {"Authorization-Key": SECRET_KEY, "User-Agent": SECRET_MAIL}


def test_a_requests_own_headers_replace_the_apps_for_that_request_only():
    fetcher, requests = fake_web(httpx.Response(200, json={}), httpx.Response(200, json={}))
    fetcher.get_json(USAJOBS, headers=SECRETS)
    fetcher.get_json(USAJOBS)
    assert (requests[0].headers["Authorization-Key"], requests[0].headers["User-Agent"]) == (SECRET_KEY, SECRET_MAIL)
    assert "Authorization-Key" not in requests[1].headers and requests[1].headers["User-Agent"] == fetch.USER_AGENT


def test_guarded_passes_headers_and_a_version_tag_goes_with_them():
    fetcher, requests = fake_web(httpx.Response(200, json={}))
    fetch.Guarded(fetcher, lambda: None).get_json(USAJOBS, "tag", headers=SECRETS)
    assert requests[0].headers["If-None-Match"] == "tag"
    assert requests[0].headers["Authorization-Key"] == SECRET_KEY


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(401),
        httpx.Response(403),
        httpx.Response(404),
        httpx.Response(429),
        httpx.Response(500),
        httpx.Response(301, headers={"Location": "https://elsewhere.example/"}),
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("no route"),
    ],
)
def test_no_failure_says_the_key_or_the_e_mail_and_no_address_holds_them(reply):
    fetcher, requests = fake_web(*[reply] * 5)
    with pytest.raises(fetch.FetchError) as error:
        fetcher.get_json(USAJOBS, headers=SECRETS)
    assert SECRET_KEY not in str(error.value) and SECRET_MAIL not in str(error.value)
    assert not [request for request in requests if SECRET_KEY in str(request.url) or SECRET_MAIL in str(request.url)]


@pytest.mark.parametrize("status", [401, 403])
def test_a_refusal_of_who_is_asking_has_its_own_kind(status):
    fetcher, _ = fake_web(httpx.Response(status))
    with pytest.raises(fetch.Refused, match=f"refused \\(status {status}\\)"):
        fetcher.get_json(USAJOBS)


def test_a_redirect_never_carries_the_key_to_another_host():
    fetcher, requests = fake_web(httpx.Response(302, headers={"Location": "https://elsewhere.example/"}))
    with pytest.raises(fetch.Moved):
        fetcher.get_json(USAJOBS, headers=SECRETS)
    assert [request.url.host for request in requests] == ["data.usajobs.gov"]


def test_usajobs_may_be_read_but_is_no_collection_site():
    fetcher, requests = fake_web(httpx.Response(200, json={}))
    fetcher.get_json(USAJOBS)
    assert len(requests) == 1 and "data.usajobs.gov" in fetch.FEED_HOSTS
    assert "data.usajobs.gov" not in fetch.COLLECT_HOSTS


def test_redirect_is_reported_not_followed():
    fetcher, requests = fake_web(httpx.Response(301, headers={"Location": "https://elsewhere.example/"}))
    with pytest.raises(fetch.FetchError, match="moved to another address"):
        fetcher.get_json(LEVER)
    assert len(requests) == 1


def test_not_found_is_not_retried():
    fetcher, requests = fake_web(httpx.Response(404))
    with pytest.raises(fetch.NotFound, match=r"not found \(404\)"):
        fetcher.get_json(LEVER)
    assert len(requests) == 1


def test_busy_site_is_retried_with_growing_waits(no_waiting):
    fetcher, _ = fake_web(httpx.Response(429), httpx.Response(503), httpx.Response(200, json=[]))
    assert fetcher.get_json(LEVER) == ([], None)
    assert no_waiting.waits == [2, 4]


def test_timeouts_and_dropped_connections_are_retried():
    fetcher, _ = fake_web(httpx.ReadTimeout("slow"), httpx.ConnectError("dropped"), httpx.Response(200, json={}))
    assert fetcher.get_json(LEVER) == ({}, None)


def test_repeated_timeouts_are_reported_as_timed_out():
    fetcher, _ = fake_web(*[httpx.ConnectTimeout("slow")] * 4)
    with pytest.raises(fetch.FetchError, match="timed out; gave up after 3 retries"):
        fetcher.get_json(LEVER)


def test_broken_compression_is_retried():
    fetcher, _ = fake_web(httpx.DecodingError("bad gzip"), httpx.Response(200, json=[]))
    assert fetcher.get_json(LEVER) == ([], None)


def test_absurdly_nested_json_is_refused():
    fetcher, _ = fake_web(httpx.Response(200, content=b"[" * 100_000 + b"]" * 100_000))
    with pytest.raises(fetch.FetchError, match="not JSON"):
        fetcher.get_json(LEVER)


def test_gives_up_after_three_retries_with_the_reason():
    fetcher, requests = fake_web(*[httpx.Response(500)] * 4)
    with pytest.raises(fetch.FetchError, match=r"status 500\); gave up after 3 retries"):
        fetcher.get_json(LEVER)
    assert len(requests) == 4


def test_site_requested_wait_is_used_but_capped(no_waiting):
    fetcher, _ = fake_web(
        httpx.Response(429, headers={"Retry-After": "3600"}),
        httpx.Response(429, headers={"Retry-After": "5"}),
        httpx.Response(200, json=[]),
    )
    fetcher.get_json(LEVER)
    assert no_waiting.waits == [fetch.MAX_RETRY_AFTER, 5]


def test_oversized_reply_is_refused(monkeypatch):
    monkeypatch.setattr(fetch, "MAX_BYTES", 10)
    fetcher, _ = fake_web(httpx.Response(200, content=b"[" + b"1," * 10 + b"1]"))
    with pytest.raises(fetch.FetchError, match="larger than"):
        fetcher.get_json(LEVER)


def test_unchanged_file_is_not_downloaded():
    fetcher, requests = fake_web(httpx.Response(304))
    assert fetcher.get_json(LEVER, etag='"v1"') is None
    assert requests[0].headers["If-None-Match"] == '"v1"'


def test_reply_that_is_not_json_is_refused():
    fetcher, _ = fake_web(httpx.Response(200, content=b"<html>maintenance</html>"))
    with pytest.raises(fetch.FetchError, match="not JSON"):
        fetcher.get_json(LEVER)


def test_one_request_per_second_per_website(no_waiting):
    fetcher, _ = fake_web(*[httpx.Response(200, json=[])] * 3)
    fetcher.get_json(LEVER)
    fetcher.get_json(GREENHOUSE)  # another website: no wait
    fetcher.get_json(LEVER)
    assert no_waiting.waits == [fetch.MIN_GAP_SECONDS]


def test_downloads_running_at_the_same_time_still_start_a_gap_apart(monkeypatch):
    monkeypatch.setattr(fetch, "time", time)  # real waiting, with a short gap
    monkeypatch.setattr(fetch, "MIN_GAP_SECONDS", 0.05)
    starts = []

    def answer(request):
        starts.append(time.monotonic())
        return httpx.Response(200, json=[])

    fetcher = fetch.Fetcher(httpx.MockTransport(answer))
    downloads = [threading.Thread(target=fetcher.get_json, args=(LEVER,)) for _ in range(4)]
    for download in downloads:
        download.start()
    for download in downloads:
        download.join()
    gaps = [later - earlier for earlier, later in pairwise(sorted(starts))]
    assert len(gaps) == 3
    assert min(gaps) >= 0.045  # a little slack for coarse system clocks


def test_more_requests_per_second_means_a_shorter_gap(no_waiting):
    fetcher, _ = fake_web(*[httpx.Response(200, json=[])] * 2)
    fetcher.per_second = 4
    fetcher.get_json(LEVER)
    fetcher.get_json(LEVER)
    assert no_waiting.waits == [0.25]


def test_common_crawl_is_asked_slowly_and_its_lines_are_read_as_text(no_waiting):
    index = "https://index.commoncrawl.org/CC-MAIN-2026-40-index?url=jobs.lever.co/*&output=json&fl=url"
    fetcher, _ = fake_web(*[httpx.Response(200, text='{"url": "a"}\n{"url": "b"}\n')] * 2)
    assert fetcher.get_text(index) == '{"url": "a"}\n{"url": "b"}\n'
    fetcher.get_text(index)
    assert no_waiting.waits == [fetch.COMMON_CRAWL_GAP_SECONDS]


def test_reachable_means_any_answer_and_only_allowed_sites_are_asked():
    fetcher, requests = fake_web(httpx.Response(404), httpx.ConnectError("down"))
    assert fetcher.reachable("api.lever.co") is True  # even an error page is an answer
    assert fetcher.reachable("api.ashbyhq.com") is False
    assert [request.method for request in requests] == ["HEAD", "HEAD"]
    with pytest.raises(fetch.FetchError, match="address not allowed"):
        fetcher.reachable("simplify.jobs")


def test_no_answer_at_all_is_reported_as_unreachable_with_the_blocking_hint():
    fetcher, _ = fake_web(*[httpx.ConnectError("down")] * 4)
    with pytest.raises(fetch.Unreachable, match="network may be blocking it"):
        fetcher.get_json(LEVER)
    fetcher, _ = fake_web(*[httpx.Response(503)] * 4)
    with pytest.raises(fetch.FetchError) as error:
        fetcher.get_json(LEVER)
    assert not isinstance(error.value, fetch.Unreachable)  # the site answered; it is just failing


CONTENT = b"fake model bytes"
SHA256 = hashlib.sha256(CONTENT).hexdigest()
MODEL = "https://huggingface.co/fake/model.onnx"


def download(tmp_path, *replies):
    """Download the fake setup file through `replies`; returns its path and the requests made."""
    fetcher, requests = fake_web(*replies)
    path = tmp_path / "model.onnx"
    fetcher.download_file(MODEL, path, len(CONTENT), SHA256)
    return path, requests


def moved(location):
    return httpx.Response(302, headers={"Location": location})


def test_setup_file_follows_redirects_between_approved_hosts(tmp_path):
    path, requests = download(
        tmp_path,
        httpx.Response(307, headers={"Location": "/api/resolve-cache/model.onnx"}),  # same site, short form
        moved("https://us.aws.cdn.hf.co/xet/abc?signature=1"),
        httpx.Response(200, content=CONTENT),
    )
    assert path.read_bytes() == CONTENT
    assert [str(request.url) for request in requests] == [
        MODEL,
        "https://huggingface.co/api/resolve-cache/model.onnx",
        "https://us.aws.cdn.hf.co/xet/abc?signature=1",
    ]
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(
    ("location", "host"),
    [
        ("https://cdn.example.net/model.onnx", "cdn.example.net"),
        ("http://us.aws.cdn.hf.co/model.onnx", "us.aws.cdn.hf.co"),  # not https
        ("https://api.lever.co/model.onnx", "api.lever.co"),  # a job site is not a setup host
    ],
)
def test_setup_file_refuses_a_redirect_elsewhere(tmp_path, location, host):
    with pytest.raises(fetch.FetchError, match=f"sent to {host}, which is not on the approved list"):
        download(tmp_path, moved(location))
    assert list(tmp_path.iterdir()) == []


def test_setup_file_stops_after_two_redirects(tmp_path):
    with pytest.raises(fetch.FetchError, match="sent on more than 2 times"):
        download(tmp_path, moved(MODEL), moved(MODEL), moved(MODEL))


def test_setup_file_with_the_wrong_fingerprint_is_refused(tmp_path):
    with pytest.raises(fetch.FetchError, match="did not match its fingerprint"):
        download(tmp_path, httpx.Response(200, content=b"other model bytes"[: len(CONTENT)]))
    assert list(tmp_path.iterdir()) == []


def test_setup_file_larger_than_expected_is_refused(tmp_path):
    with pytest.raises(fetch.FetchError, match="larger than expected"):
        download(tmp_path, httpx.Response(200, content=CONTENT + b" and more"))
    assert list(tmp_path.iterdir()) == []


def test_busy_site_or_incomplete_file_is_tried_again(tmp_path, no_waiting):
    path, _ = download(
        tmp_path, httpx.Response(503), httpx.Response(200, content=CONTENT[:5]), httpx.Response(200, content=CONTENT)
    )
    assert path.read_bytes() == CONTENT
    assert no_waiting.waits == [2, 4]


def test_setup_file_gives_up_after_three_retries(tmp_path):
    with pytest.raises(fetch.FetchError, match="connection failed .ConnectError.; gave up after 3 retries, try again"):
        download(tmp_path, *[httpx.ConnectError("no route to host")] * 4)
    assert list(tmp_path.iterdir()) == []


def test_interrupted_setup_download_leaves_no_file(tmp_path):
    def stopped_halfway():
        yield CONTENT[:5]
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        download(tmp_path, httpx.Response(200, content=stopped_halfway()))
    assert list(tmp_path.iterdir()) == []
