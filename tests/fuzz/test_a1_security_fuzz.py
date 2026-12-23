"""Hypothesis properties for A1 partial-frame memory bounds and tooltip escaping."""

from __future__ import annotations

import html
from html.parser import HTMLParser

from hypothesis import example, given
from hypothesis import strategies as st

from protobench.infrastructure.transports.worker import PartialAction, PartialFramePool
from protobench.presentation.connection.device_text import escape_tooltip


class _Parser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.data: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)

    def handle_data(self, data: str) -> None:
        self.data.append(data)


@given(
    max_frame=st.integers(min_value=1, max_value=256),
    max_peers=st.integers(min_value=1, max_value=12),
    max_total=st.integers(min_value=1, max_value=2048),
    ops=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=15),
            st.integers(min_value=0, max_value=4),
            st.integers(min_value=0, max_value=300),
        ),
        min_size=1,
        max_size=80,
    ),
)
@example(
    max_frame=65536,
    max_peers=64,
    max_total=65536 * 16,
    ops=[(0, 0, 65536)] * 256 + [(0, 0, 16), (0, 1, 8), (0, 1, 4), (0, 1, 4)],
)
@example(
    max_frame=1,
    max_peers=1,
    max_total=1,
    ops=[(0, 0, 2), (1, 0, 1), (2, 0, 1), (0, 1, 2), (0, 1, 1)],
)
def test_partial_frame_pool_invariants(
    max_frame: int, max_peers: int, max_total: int, ops: list[tuple[int, int, int]]
) -> None:
    pool = PartialFramePool(max_frame=max_frame, max_peers=max_peers, max_total=max_total)
    token = object()
    kept = {f"peer{i}" for i in range(16) if i % 2 == 0}
    previous_refusals = 0
    for peer_id, kind, size in ops:
        peer = f"peer{peer_id}"
        prev_len = len(pool.parts[peer].data) if peer in pool.parts else 0
        was_discarding = pool.is_discarding(peer)
        if kind == 0:
            action = pool.append_partial(peer, token, b"a" * size)
            if was_discarding:
                assert action is PartialAction.IGNORED
            elif action is PartialAction.REFUSED:
                assert pool.is_discarding(peer) and peer not in pool.parts
            elif action is PartialAction.BUFFERED:
                assert not pool.is_discarding(peer)
                assert len(pool.parts[peer].data) == prev_len + size
            else:
                raise AssertionError(f"unexpected action {action}")
        elif kind == 1:
            if pool.is_discarding(peer):
                pool.clear_peer(peer)
                assert not pool.is_discarding(peer) and peer not in pool.parts
            else:
                delivered = pool.complete(peer, b"b" * size)
                if delivered is None:
                    assert prev_len + size > max_frame and peer not in pool.parts
                else:
                    assert len(delivered) == prev_len + size
                    assert len(delivered) <= max_frame and peer not in pool.parts
        elif kind == 2:
            pool.clear_peer(peer)
            assert not pool.is_discarding(peer) and peer not in pool.parts
        elif kind == 3:
            pool.retain_peers(kept)
            assert set(pool.parts) <= kept and set(pool.discarding) <= kept
        else:
            pool.clear()
            assert not pool.parts and not pool.discarding

        retained = [len(p.data) for p in pool.parts.values()]
        assert len(pool.parts) <= max_peers
        assert all(n <= max_frame for n in retained)
        assert sum(retained) <= pool.max_total
        assert sum(retained) <= max_peers * max_frame
        assert len(pool.discarding) <= pool.max_discard
        assert not (set(pool.parts) & set(pool.discarding))
        assert pool.refusals >= previous_refusals
        previous_refusals = pool.refusals


@given(text=st.text(max_size=1024))
@example(text="<font color='#ff0000'>ZQXW9</font>")
@example(text="<font color='#ff0000'>QZX9P</font>")
@example(text="&lt;script&gt;&amp;&#39;<img src=x onerror=alert(1)>")
@example(text="")
def test_escape_tooltip_never_parses_as_markup_and_roundtrips(text: str) -> None:
    escaped = escape_tooltip(text)
    assert "<" not in escaped and ">" not in escaped
    parser = _Parser()
    parser.feed(escaped)
    parser.close()
    assert parser.tags == []
    assert "".join(parser.data) == text
    assert html.unescape(escaped) == text
