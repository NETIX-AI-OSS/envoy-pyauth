import base64
import json
import time
import tracemalloc
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from django.conf import settings
from django.http import HttpResponse, JsonResponse, StreamingHttpResponse
from django.test import RequestFactory

from envoy_pyauth import file_links
from envoy_pyauth.file_links import (
    FileLinkMiddleware,
    link_expiry,
    sign_link,
    strip_links,
)

OLD = "k1:" + base64.b64encode(b"o" * 32).decode()
NEW = "k2:" + base64.b64encode(b"n" * 32).decode()
KEY = "93705_25539f018113269a_image%20%281%29.png"
LINK = f"https://static.example.com/api/file/{KEY}"
NOW = 1_800_000_000


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    monkeypatch.setenv("FILE_LINK_KEYS", NEW)
    monkeypatch.setenv("FILE_LINK_HOSTS", "static.example.com")
    monkeypatch.setattr(file_links.time, "time", lambda: NOW)


def _token(link):
    return link.split("/s/")[1].split("/")[0]


def _call(response, *, host="cafm.api.example.com", envoy=None, **request):
    seen = {}

    def view(req):
        seen["request"] = req
        req.envoy = {"organization": 7} if envoy is None else envoy
        return response

    request.setdefault("method", "GET")
    req = RequestFactory().generic(request.pop("method"), request.pop("path", "/"), HTTP_HOST=host, **request)
    return FileLinkMiddleware(view)(req), seen["request"]


def test_a_signed_link_keeps_the_end_of_the_url_and_opens_only_its_own_file():
    signed = sign_link(LINK)
    assert signed.endswith(f"/api/file/{KEY}")
    assert signed == sign_link(LINK)
    decoded = "93705_25539f018113269a_image (1).png"
    expiry = link_expiry(_token(signed), decoded)
    assert 3 * 86400 <= expiry - NOW <= 4 * 86400
    assert link_expiry(_token(sign_link(LINK, days=30)), decoded) >= NOW + 30 * 86400
    assert link_expiry(_token(signed), "93706_other.png") is None
    key_id, _, signature = _token(signed).split("-", 2)
    for forged in ("", "x", f"{key_id}-{NOW * 2:08x}-{signature}", f"k9-{expiry:08x}-{signature}"):
        assert link_expiry(forged, decoded) is None


def test_rotation_keeps_old_links_until_the_old_key_is_removed(monkeypatch):
    monkeypatch.setenv("FILE_LINK_KEYS", OLD)
    token = _token(sign_link("https://static.example.com/api/file/1_a.pdf"))
    monkeypatch.setenv("FILE_LINK_KEYS", f"{NEW},{OLD}")
    assert link_expiry(token, "1_a.pdf")
    assert _token(sign_link("https://static.example.com/api/file/1_a.pdf")).startswith("k2-")
    monkeypatch.setenv("FILE_LINK_KEYS", NEW)
    assert link_expiry(token, "1_a.pdf") is None


@pytest.mark.parametrize("value", ["", "k1", "k1:short", "k1:" + base64.b64encode(b"x" * 31).decode()])
def test_without_a_usable_key_nothing_is_signed_or_accepted(monkeypatch, value):
    token = _token(sign_link(LINK))
    monkeypatch.setenv("FILE_LINK_KEYS", value)
    assert sign_link(LINK) == LINK
    assert link_expiry(token, "93705_25539f018113269a_image (1).png") is None


FOREIGN = [
    f"https://static.evil.example/api/file/{KEY}",
    f"https://static.example.com.evil.example/api/file/{KEY}",
    f"https://static.example.com@evil.example/api/file/{KEY}",
    f"https://user@static.example.com/api/file/{KEY}",
    f"https://user:pw@static.example.com/api/file/{KEY}",
    f"https://static.example.com./api/file/{KEY}",
    f"https://STATIC.example.com/api/file/{KEY}",
    f"https://xstatic.example.com/api/file/{KEY}",
    f"http://static.example.com/api/file/{KEY}",
    f"https://static.example.com:8443/api/file/{KEY}",
    f"//static.example.com/api/file/{KEY}",
    f"https://static.example.com/x/../api/file/{KEY}",
]
# Our own link, placed so that following the text sends it to somebody else.
EMBEDDED = [
    f"https://evil.example/?u={LINK}",
    f"https://evil.example/,{LINK}",
    f"{LINK},https://evil.example/",
    f'<img src="https://evil.example/?u= {LINK}">',
    f"<img src='https://evil.example/?u= src=\"{LINK}\"'>",
    f'https://evil.example/?u="{LINK}"',
    f"https://evil.example/\\n{LINK}",
    f'\\"{LINK}',
    f"see {LINK}",
    f"{LINK}?u=https://evil.example/",
    f"{LINK}\n",
]


@pytest.mark.parametrize("value", FOREIGN + EMBEDDED)
def test_only_a_value_that_is_nothing_but_our_links_is_signed(value):
    assert sign_link(value) == value
    row = {"text": value, value: 1, "list": [value], "nested": json.dumps([value])}
    response, _ = _call(JsonResponse(row))
    assert b"/s/k2-" not in response.content
    assert json.loads(response.content) == row


@pytest.mark.parametrize(
    "value",
    [LINK, f"{LINK},{LINK}", f"{LINK}, {LINK}", f",{LINK},{LINK}", f"{LINK},", json.dumps([LINK, LINK])],
)
def test_every_stored_shape_of_our_links_is_signed_and_stripped_back(value):
    response, _ = _call(JsonResponse({"a": value, "b": [value]}))
    signed = json.loads(response.content)
    assert signed["a"] == signed["b"][0] == value.replace(LINK, sign_link(LINK))
    assert strip_links(signed["a"]) == value
    assert strip_links(quote(signed["a"], safe="")) == quote(value, safe="")


@pytest.mark.parametrize(
    ("hosts", "signed", "plain"),
    [
        ("", None, "https://static.example.com"),
        ("static.example.com/x", None, "https://static.example.com"),
        ("Static.example.com", None, "https://static.example.com"),
        ("a.example, static.example.com:8443", "https://static.example.com:8443", "https://static.example.com"),
        ("http://localhost:8002", "http://localhost:8002", "https://localhost:8002"),
    ],
)
def test_hosts_come_from_the_configuration(monkeypatch, hosts, signed, plain):
    monkeypatch.setenv("FILE_LINK_HOSTS", hosts)
    assert sign_link(f"{plain}/api/file/1_a.png") == f"{plain}/api/file/1_a.png"
    if signed:
        assert sign_link(f"{signed}/api/file/1_a.png").startswith(f"{signed}/s/k2-")


def test_stripping_leaves_other_paths_alone():
    other = "https://static.example.com/s/page/api/file/1_a.png"
    assert strip_links(other) == other


def test_an_expired_token_that_was_stored_is_replaced_on_the_way_out(monkeypatch):
    monkeypatch.setattr(file_links.time, "time", lambda: NOW - 90 * 86400)
    stored = sign_link(LINK)
    monkeypatch.setattr(file_links.time, "time", lambda: NOW)
    assert sign_link(stored) == sign_link(LINK) != stored


def test_the_middleware_signs_json_for_signed_in_outside_callers():
    response, _ = _call(JsonResponse({"photo": LINK}))
    assert json.loads(response.content)["photo"] == sign_link(LINK)
    late = JsonResponse({"photo": LINK})
    late["Content-Length"] = str(len(late.content))
    response, _ = _call(late)
    assert response["Content-Length"] == str(len(response.content))


@pytest.mark.parametrize("host", ["cafm-backend:8000", "cafm-backend.backend:8000", "x.backend.svc.cluster.local"])
def test_calls_inside_the_cluster_get_plain_links(host):
    response, _ = _call(JsonResponse({"photo": LINK}), host=host)
    assert json.loads(response.content)["photo"] == LINK


def test_an_answer_to_an_anonymous_caller_is_not_signed():
    response, _ = _call(JsonResponse({"error": LINK}, status=400), envoy={})
    assert json.loads(response.content)["error"] == LINK


def test_other_and_streaming_answers_are_left_alone():
    page, _ = _call(HttpResponse(LINK, content_type="text/html"))
    assert page.content.decode() == LINK
    pulled = []

    def chunks():
        pulled.append(1)
        yield LINK.encode()

    stream, _ = _call(StreamingHttpResponse(chunks(), content_type="application/json"))
    assert not pulled
    assert b"".join(stream.streaming_content).decode() == LINK


def _multipart(link):
    return (
        '--b\r\nContent-Disposition: form-data; name="link"\r\n\r\n'
        f'{link}\r\n--b\r\nContent-Disposition: form-data; name="f"; filename="a.bin"\r\n\r\n'
    ).encode() + b"\x00\xff/s/k2-x\r\n--b--\r\n"


def test_tokens_are_stripped_from_every_kind_of_request():
    signed = sign_link(LINK)
    html = {"text": f'<img src="{signed}">'}
    _, request = _call(HttpResponse(), method="POST", data=json.dumps(html), content_type="application/json")
    assert json.loads(request.read()) == {"text": f'<img src="{LINK}">'}

    _, request = _call(HttpResponse(), method="PATCH", data=json.dumps(html), content_type="application/json")
    assert json.loads(request.body) == {"text": f'<img src="{LINK}">'}
    assert request.META["CONTENT_LENGTH"] == str(len(request.body))

    form = f"link={quote(signed, safe='')}"
    _, request = _call(HttpResponse(), method="POST", data=form, content_type="application/x-www-form-urlencoded")
    assert request.POST["link"] == LINK

    body = _multipart(signed)
    _, request = _call(HttpResponse(), method="POST", data=body, content_type="multipart/form-data; boundary=b")
    assert request.POST["link"] == LINK
    assert request.FILES["f"].read() == b"\x00\xff/s/k2-x"

    _, request = _call(HttpResponse(), path=f"/?url={quote(signed, safe='')}")
    assert request.GET["url"] == LINK


def test_a_body_that_was_already_read_is_stripped_too():
    request = RequestFactory().post("/", json.dumps({"a": sign_link(LINK)}), content_type="application/json")
    assert request.body
    FileLinkMiddleware(lambda req: HttpResponse()).process_request(request)
    assert json.loads(request.body) == json.loads(request.read()) == {"a": LINK}


def test_a_large_upload_is_not_read_into_memory(monkeypatch):
    monkeypatch.setattr(file_links, "_MAX_MULTIPART_BYTES", 10)
    request = RequestFactory().post("/", {"f": BytesIO(b"x" * 100)})
    stream = request._stream
    FileLinkMiddleware(lambda req: HttpResponse()).process_request(request)
    assert request._stream is stream
    assert not request._read_started


def test_django_size_limits_still_apply():
    limit = settings.DATA_UPLOAD_MAX_MEMORY_SIZE
    request = RequestFactory().post("/", b"[" + b" " * limit + b"]", content_type="application/json")
    FileLinkMiddleware(lambda req: HttpResponse()).process_request(request)
    assert len(request.read()) == limit + 2


def test_signing_a_large_list_is_cheap():
    row = {"id": 1, "text": "x" * 1500, "attachment_urls": ",".join([LINK] * 3)}
    content = json.dumps([row] * 5000).encode()
    signed_in = SimpleNamespace(META={"HTTP_HOST": "cafm.api.example.com"}, envoy={"organization": 7})
    response = HttpResponse(content, content_type="application/json")
    started = time.perf_counter()
    FileLinkMiddleware(lambda req: response).process_response(signed_in, response)
    assert time.perf_counter() - started < 5
    assert response.content.count(b"/s/k2-") == 15000
    tracemalloc.start()
    plain = HttpResponse(content.replace(b"/api/file/", b"/api/none/"), content_type="application/json")
    tracemalloc.reset_peak()
    before = tracemalloc.get_traced_memory()[0]
    FileLinkMiddleware(lambda req: plain).process_response(signed_in, plain)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak - before < 100_000
