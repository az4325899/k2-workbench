"""Tiny offline transport tests. No live Hugging Face or ComfyUI calls."""
from dataclasses import replace
import hashlib
import os
from threading import Event
from types import SimpleNamespace

import pytest
import requests

from model_catalog import Asset
from model_fetch import Cancelled, fetch, partial


PAYLOAD = b"123456789"
ASSET = Asset("demo", "models/demo.bin", "https://huggingface.co/org/demo/resolve/rev/demo.bin",
              len(PAYLOAD), hashlib.sha256(PAYLOAD).hexdigest())
CDN = "https://us.aws.cdn.hf.co/part?signature=PRIVATE"


class Reply:
    def __init__(self, code, *chunks, **headers):
        self.status_code = code
        self.headers = headers
        self.chunks = chunks
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def iter_content(self, chunk_size):
        assert 0 < chunk_size <= 4 * 1024 * 1024
        for item in self.chunks:
            if isinstance(item, Exception):
                raise item
            yield item


@pytest.fixture
def env(tmp_path, monkeypatch):
    dest = tmp_path / "demo.bin"
    event = Event()
    replies, calls, seen = [], [], []
    monkeypatch.setattr(event, "wait", lambda timeout: event.is_set())

    def get(session, url, *, headers, timeout, stream, allow_redirects):
        assert session.trust_env and timeout and stream and not allow_redirects
        assert headers["Accept-Encoding"] == "identity"
        calls.append((url, headers.get("Range")))
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(requests.Session, "get", get)
    return SimpleNamespace(dest=dest, part=partial(dest), event=event, calls=calls, replies=replies,
                           seen=seen, run=lambda: fetch(ASSET, dest, event, seen.append))


def test_resume_and_redirects(env):
    e = env
    assert e.part.name == "demo.bin.k2.part" and e.part.parent == e.dest.parent
    e.part.write_bytes(PAYLOAD[:3])
    replies = [Reply(307, Location="/resolve/cache"), Reply(302, Location=CDN),
               Reply(206, PAYLOAD[3:6], PAYLOAD[6:], **{"Content-Range": "bytes 3-8/9", "Content-Length": "6"})]
    e.replies.extend(replies)
    e.run()
    assert [url for url, _ in e.calls] == [ASSET.url, "https://huggingface.co/resolve/cache", CDN]
    assert all(value == "bytes=3-" for _, value in e.calls) and all(r.closed for r in replies)
    assert e.dest.read_bytes() == PAYLOAD and not e.part.exists() and e.seen == [3, 6, 9]


@pytest.mark.parametrize("rejected", [False, True])
def test_range_ignored_or_rejected(env, rejected):
    e = env
    e.part.write_bytes(b"abc")
    if rejected:
        e.replies.append(Reply(416))
    e.replies.append(Reply(200, PAYLOAD))
    e.run()
    assert e.seen == [3, 0, 9] and e.dest.read_bytes() == PAYLOAD
    assert [r for _, r in e.calls] == (["bytes=3-", None] if rejected else ["bytes=3-"])


def test_closed_stream_and_timeout_retry_from_last_byte(env):
    e = env
    e.replies.extend([Reply(200, PAYLOAD[:2], requests.Timeout(CDN)), Reply(503),
                      Reply(206, PAYLOAD[2:], **{"Content-Range": "bytes 2-8/9"})])
    e.run()
    assert e.dest.read_bytes() == PAYLOAD and e.seen == [0, 2, 9]
    assert [r for _, r in e.calls] == [None, "bytes=2-", "bytes=2-"]


def test_terminal_error_is_redacted_and_retry_bounded(env):
    env.replies.extend([requests.Timeout(CDN) for _ in range(3)])
    with pytest.raises(ValueError) as caught:
        env.run()
    assert len(env.calls) == 3 and "PRIVATE" not in str(caught.value) and not env.dest.exists()


@pytest.mark.parametrize("url", ["http://huggingface.co", "https://hf.co.evil.invalid/demo",
                                 "https://evil.invalid/a?x=.hf.co", "https://user@huggingface.co",
                                 "https://huggingface.co:9999/path"])
def test_never_follow_untrusted_redirects(env, url):
    env.replies.append(Reply(302, Location=url + "?signature=PRIVATE"))
    with pytest.raises(ValueError) as caught:
        env.run()
    assert env.calls == [(ASSET.url, None)] and "PRIVATE" not in str(caught.value)
    with pytest.raises(ValueError):
        fetch(replace(ASSET, url=CDN), env.dest, env.event, env.seen.append)
    assert len(env.calls) == 1


@pytest.mark.parametrize("reply", [Reply(206, b"x", **{"Content-Range": "bytes 0-0/9"}),
                                   Reply(206, b"x", **{"Content-Range": "bytes 3-3/12"}),
                                   Reply(200, b"x", **{"Content-Length": "10"}), Reply(206, b"x"),
                                   Reply(206, b"1234567", **{"Content-Range": "bytes 3-8/9"})])
def test_bad_responses_do_not_append(env, reply):
    env.part.write_bytes(b"123")
    env.replies.append(reply)
    with pytest.raises(ValueError):
        env.run()
    assert env.part.read_bytes() == b"123" and not env.dest.exists()


def test_hash_mismatch_never_installs(env):
    env.replies.append(Reply(200, b"x" * len(PAYLOAD)))
    with pytest.raises(ValueError, match="SHA-256"):
        env.run()
    assert not env.dest.exists() and not env.part.read_bytes()


def test_cancel_preserves_resume_file_then_verify_offline(env):
    e = env
    e.replies.append(Reply(200, PAYLOAD[:4], PAYLOAD[4:]))
    with pytest.raises(Cancelled):
        fetch(ASSET, e.dest, e.event, lambda n: e.event.set() if n == 4 else None)
    assert not e.dest.exists() and e.part.read_bytes() == PAYLOAD[:4]
    e.event.clear()
    e.replies.append(Reply(206, PAYLOAD[4:], **{"Content-Range": "bytes 4-8/9"}))
    with pytest.raises(Cancelled):
        fetch(ASSET, e.dest, e.event, lambda n: e.event.set() if n == 9 else None)
    assert not e.dest.exists() and e.part.read_bytes() == PAYLOAD
    e.event.clear()
    e.run()
    assert e.dest.read_bytes() == PAYLOAD and len(e.calls) == 2


def test_never_replace_an_existing_or_racing_file(env):
    e = env
    e.replies.append(Reply(200, PAYLOAD))
    with pytest.raises(ValueError):
        fetch(ASSET, e.dest, e.event, lambda n: e.dest.write_bytes(b"owner") if n else None)
    with pytest.raises(ValueError):
        e.run()
    assert e.dest.read_bytes() == b"owner" and e.part.read_bytes() == PAYLOAD


def test_refuse_hardlinked_partial(env, tmp_path):
    original = tmp_path / "important"
    original.write_bytes(b"original")
    os.link(original, env.part)
    with pytest.raises(ValueError):
        env.run()
    assert not env.calls and original.read_bytes() == b"original"


def test_refuse_link_or_dangling_link(env, tmp_path):
    original = tmp_path / "important"
    original.write_bytes(b"original")
    try:
        env.part.symlink_to(original)
        env.dest.symlink_to(tmp_path / "missing")
    except OSError:
        pytest.skip("host does not allow symlink creation")
    with pytest.raises(ValueError):
        env.run()
    env.dest.unlink()
    with pytest.raises(ValueError):
        env.run()
    assert not env.calls and original.read_bytes() == b"original"
