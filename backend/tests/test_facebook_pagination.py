"""Deterministic mock-provider pagination & discovery tests for FacebookProvider."""

import json
import threading
from pathlib import Path
from typing import Any
from unittest.mock import patch

from xakumedia.models.media import MediaFormatInfo, MediaType
from xakumedia.models.post import Post, ScanOptions
from xakumedia.providers.base import make_media_item, make_post
from xakumedia.providers.gallerydl import GalleryDlProvider, _DiscoveryState
from xakumedia.providers.platforms.facebook import (
    ALBUM_VIEW_ROOT_QUERY_NAME,
    ALBUMS_PAGINATION_QUERY_NAME,
    GRID_PAGINATION_QUERY_NAME,
    PHOTOS_PAGINATION_QUERY_NAME,
    REELS_PAGINATION_QUERY_NAME,
    STORIES_CONTENT_QUERY_NAME,
    TIMELINE_FEED_QUERY_NAME,
    TIMELINE_REFETCH_QUERY_NAME,
    VIDEOS_PAGINATION_QUERY_NAME,
    FacebookProvider,
)


class FakeResponse:
    def __init__(self, text: str, status_code: int = 200) -> None:
        self.text = text
        self.status_code = status_code


class FakeExtractor:
    """Mock gallery-dl extractor supporting GET HTML pages and POST /api/graphql/."""

    def __init__(
        self,
        pages: dict[str, FakeResponse],
        graphql_handler: Any = None,
    ) -> None:
        self.pages = pages
        self.graphql_handler = graphql_handler
        self.cookies: list[Any] = []
        self.graphql_calls: list[dict[str, Any]] = []

    def request(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        data: dict[str, Any] | None = None,
        fatal: bool = False,
    ) -> FakeResponse:
        if method == "POST" and "/api/graphql/" in url:
            call = {
                "friendly_name": (data or {}).get("fb_api_req_friendly_name"),
                "doc_id": (data or {}).get("doc_id"),
                "variables": json.loads((data or {}).get("variables", "{}")),
            }
            self.graphql_calls.append(call)
            if self.graphql_handler is not None:
                return self.graphql_handler(call)
            return FakeResponse("", status_code=500)
        return self.pages.get(url, FakeResponse("", status_code=404))


def _tokens_html(extra_json: str) -> str:
    return (
        '<html><title>Creator One | Facebook</title>'
        '"DTSGInitialData",[],{"token":"dtsg_tok"},'
        '"LSD",[],{"token":"lsd_tok"},'
        f'{extra_json}'
        "</html>"
    )


def _reel_edge(vid: str, title: str, pub_ts: int) -> dict[str, Any]:
    return {
        "profile_reel_node": {
            "node": {
                "tracking": json.dumps({"publish_time": pub_ts}),
                "actors": [{"name": "Creator One"}],
                "attachments": [
                    {
                        "media": {
                            "id": vid,
                            "__typename": "Video",
                            "permalink_url": f"https://www.facebook.com/reel/{vid}",
                            "playable_url_quality_hd": f"https://cdn.example.com/reel_{vid}.mp4",
                            "length_in_second": 32,
                            "message": {"text": title},
                            "preferred_thumbnail": {
                                "image": {"uri": f"https://cdn.example.com/thumb_{vid}.jpg"}
                            },
                        }
                    }
                ],
            }
        }
    }


def _video_edge(vid: str) -> dict[str, Any]:
    return {"node": {"__typename": "Video", "id": vid}}


def _stub_video_post(video_url: str, *args: Any, **kwargs: Any) -> list[Post]:
    vid = video_url.rstrip("/").rsplit("/", 1)[-1].split("v=")[-1]
    media = make_media_item(
        provider="gallerydl",
        source_url=video_url,
        media_url=f"https://cdn.example.com/vid_{vid}.mp4",
        media_type=MediaType.VIDEO,
        post_id=vid,
        title=f"Video {vid}",
        author="Creator One",
        format_info=MediaFormatInfo(
            format_id="hd",
            container="mp4",
            resolution="720p",
            is_direct_stream=True,
            url=f"https://cdn.example.com/vid_{vid}.mp4",
        ),
        provider_media_id=vid,
    )
    return [
        make_post(
            provider="gallerydl",
            source_url=video_url,
            post_key=f"facebook:video:{vid}",
            provider_post_id=vid,
            author="Creator One",
            title=f"Video {vid}",
            media_items=[media],
        )
    ]


def test_reels_pagination_handles_empty_cursor_page_duplicates_and_resume() -> None:
    provider = FacebookProvider()
    profile_base = "https://www.facebook.com/creator1"
    initial_conn = {
        "edges": [_reel_edge("101", "Newest Reel", 1700000300)],
        "page_info": {"has_next_page": True, "end_cursor": "cur_p2"},
    }
    html = _tokens_html(
        json.dumps({"id": "col_reels", "aggregated_fb_shorts": initial_conn})[1:-1]
    )

    def gql(call: dict[str, Any]) -> FakeResponse:
        assert call["friendly_name"] == REELS_PAGINATION_QUERY_NAME
        cur = call["variables"].get("cursor")
        if cur == "cur_p2":
            # Empty edges with valid advancing cursor must continue pagination!
            return FakeResponse(
                json.dumps(
                    {
                        "data": {
                            "node": {
                                "aggregated_fb_shorts": {
                                    "edges": [],
                                    "page_info": {"has_next_page": True, "end_cursor": "cur_p3"},
                                }
                            }
                        }
                    }
                )
            )
        if cur == "cur_p3":
            return FakeResponse(
                json.dumps(
                    {
                        "data": {
                            "node": {
                                "aggregated_fb_shorts": {
                                    "edges": [
                                        # Duplicate 101 + older reel 100
                                        _reel_edge("101", "Duplicate Reel", 1700000300),
                                        _reel_edge("100", "Older Reel", 1600000100),
                                        # Malformed edge without media ID is safely skipped
                                        {"profile_reel_node": {"node": {"attachments": []}}},
                                    ],
                                    "page_info": {"has_next_page": False, "end_cursor": None},
                                }
                            }
                        }
                    }
                )
            )
        return FakeResponse("", status_code=400)

    extractor = FakeExtractor({f"{profile_base}/reels": FakeResponse(html)}, gql)
    warnings: list[str] = []
    pages_seen: list[int] = []
    seen_ids: set[str] = set()
    state = _DiscoveryState(options=ScanOptions())
    resume_state: dict[str, str | None] = {}

    with patch.object(provider, "_extract_single_facebook_video", return_value=[]):
        posts = list(
            provider._iter_paginated_reels(
                profile_base,
                extractor,
                threading.Event(),
                warnings.append,
                lambda p, _t=None: pages_seen.append(p),
                state,
                seen_ids,
                resume_state=resume_state,
            )
        )

    assert [p.provider_post_id for p in posts] == ["101", "100"]
    assert len(pages_seen) >= 2
    assert warnings == []
    assert resume_state.get("cursor") is None

    # Verify interrupted resume starts cleanly from "cur_p3" without re-fetching "101"
    seen_resume: set[str] = {"101"}
    state_resume = _DiscoveryState(options=ScanOptions())
    with patch.object(provider, "_extract_single_facebook_video", return_value=[]):
        resumed = list(
            provider._iter_paginated_reels(
                profile_base,
                extractor,
                threading.Event(),
                warnings.append,
                None,
                state_resume,
                seen_resume,
                resume_cursor="cur_p3",
            )
        )
    assert [p.provider_post_id for p in resumed] == ["100"]


def test_personal_profile_videos_by_pagination_discovers_older_videos() -> None:
    provider = FacebookProvider()
    profile_base = "https://www.facebook.com/personaluser"
    videos_html = "<html><title>Personal User | Facebook</title><div>no all_videos</div></html>"
    vb_conn = {
        "edges": [_video_edge("301")],
        "page_info": {"has_next_page": True, "end_cursor": "vb_cur_2"},
    }
    vb_html = _tokens_html(
        json.dumps({"id": "col_vb_99", "pageItems": vb_conn})[1:-1]
    )

    def gql(call: dict[str, Any]) -> FakeResponse:
        assert call["friendly_name"] in (
            GRID_PAGINATION_QUERY_NAME,
            VIDEOS_PAGINATION_QUERY_NAME,
        )
        cur = call["variables"].get("cursor")
        if cur == "vb_cur_2":
            return FakeResponse(
                json.dumps(
                    {
                        "data": {
                            "node": {
                                "pageItems": {
                                    "edges": [
                                        # Attachment-nested Video layout on older feed
                                        {
                                            "node": {
                                                "node": {
                                                    "id": "story-x",
                                                    "attachments": [
                                                        {
                                                            "media": {
                                                                "__typename": "Video",
                                                                "id": "205",
                                                            }
                                                        }
                                                    ],
                                                }
                                            }
                                        }
                                    ],
                                    "page_info": {"has_next_page": False, "end_cursor": None},
                                }
                            }
                        }
                    }
                )
            )
        return FakeResponse("", status_code=500)

    extractor = FakeExtractor(
        {
            f"{profile_base}/videos": FakeResponse(videos_html),
            f"{profile_base}/videos_by": FakeResponse(vb_html),
        },
        gql,
    )
    seen_ids: set[str] = set()
    warnings: list[str] = []
    state = _DiscoveryState(options=ScanOptions())

    with patch.object(provider, "_extract_single_facebook_video", side_effect=_stub_video_post):
        posts = list(
            provider._iter_paginated_videos(
                profile_base,
                extractor,
                threading.Event(),
                warnings.append,
                None,
                state,
                seen_ids,
            )
        )

    assert [p.provider_post_id for p in posts] == ["301", "205"]
    assert warnings == []


def test_pagination_failure_and_cursor_loop_emit_explicit_warnings() -> None:
    provider = FacebookProvider()
    profile_base = "https://www.facebook.com/pageerr"
    init_conn = {
        "edges": [_video_edge("501")],
        "page_info": {"has_next_page": True, "end_cursor": "stuck_cursor"},
    }
    html = _tokens_html(json.dumps({"id": "page_99", "all_videos": init_conn})[1:-1])

    # Case 1: GraphQL returns persistent HTTP 500 -> warns incomplete pagination, keeps initial 501
    extractor_fail = FakeExtractor(
        {f"{profile_base}/videos": FakeResponse(html)},
        lambda _call: FakeResponse("server error", status_code=500),
    )
    warnings_fail: list[str] = []
    with (
        patch.object(provider, "_extract_single_facebook_video", side_effect=_stub_video_post),
        patch(
            "xakumedia.providers.platforms.facebook._resolve_doc_id_from_bundles",
            return_value="1",
        ),
        patch("time.sleep"),
    ):
        posts_fail = list(
            provider._iter_paginated_videos(
                profile_base,
                extractor_fail,
                threading.Event(),
                warnings_fail.append,
                None,
                _DiscoveryState(options=ScanOptions()),
                set(),
            )
        )
    assert [p.provider_post_id for p in posts_fail] == ["501"]
    assert any("stopped early" in w.lower() for w in warnings_fail)

    # Case 2: Repeated cursor loop detected and halted cleanly with warning
    extractor_loop = FakeExtractor(
        {f"{profile_base}/videos": FakeResponse(html)},
        lambda _call: FakeResponse(
            json.dumps(
                {
                    "data": {
                        "node": {
                            "all_videos": {
                                "edges": [_video_edge("501")],
                                "page_info": {"has_next_page": True, "end_cursor": "stuck_cursor"},
                            }
                        }
                    }
                }
            )
        ),
    )
    warnings_loop: list[str] = []
    with (
        patch.object(provider, "_extract_single_facebook_video", side_effect=_stub_video_post),
        patch(
            "xakumedia.providers.platforms.facebook._resolve_doc_id_from_bundles",
            return_value="1",
        ),
    ):
        list(
            provider._iter_paginated_videos(
                profile_base,
                extractor_loop,
                threading.Event(),
                warnings_loop.append,
                None,
                _DiscoveryState(options=ScanOptions()),
                set(),
            )
        )
    assert any("repeated cursor" in w.lower() for w in warnings_loop)


def test_albums_and_photos_pagination_discovers_older_carousel_and_photos() -> None:
    provider = FacebookProvider()
    profile_base = "https://www.facebook.com/photouser"
    old_album_url = "https://www.facebook.com/media/set/?set=a.9999"

    albums_conn = {
        "edges": [],
        "page_info": {"has_next_page": True, "end_cursor": "alb_cur_2"},
    }
    albums_html = _tokens_html(
        json.dumps({"id": "col_albums", "pageItems": albums_conn})[1:-1]
    )

    photos_conn = {
        "edges": [
            {
                "node": {
                    "id": "p_new",
                    "url": "https://www.facebook.com/photo/?fbid=p_new",
                    "image": {
                        "uri": "https://cdn.example.com/p_new.jpg",
                        "width": 1200,
                        "height": 900,
                    },
                }
            }
        ],
        "page_info": {"has_next_page": True, "end_cursor": "ph_cur_2"},
    }
    photos_html = _tokens_html(
        json.dumps({"id": "col_photos", "pageItems": photos_conn})[1:-1]
    )

    def gql(call: dict[str, Any]) -> FakeResponse:
        if call["friendly_name"] == ALBUMS_PAGINATION_QUERY_NAME:
            return FakeResponse(
                json.dumps(
                    {
                        "data": {
                            "node": {
                                "pageItems": {
                                    "edges": [
                                        {"node": {"node": {"url": old_album_url}}}
                                    ],
                                    "page_info": {"has_next_page": False, "end_cursor": None},
                                }
                            }
                        }
                    }
                )
            )
        if call["friendly_name"] == PHOTOS_PAGINATION_QUERY_NAME:
            return FakeResponse(
                json.dumps(
                    {
                        "data": {
                            "node": {
                                "pageItems": {
                                    "edges": [
                                        {
                                            "node": {
                                                "id": "p_old",
                                                "url": "https://www.facebook.com/photo/?fbid=p_old",
                                                "image": {
                                                    "uri": "https://cdn.example.com/p_old.jpg",
                                                    "width": 1000,
                                                    "height": 800,
                                                },
                                            }
                                        }
                                    ],
                                    "page_info": {"has_next_page": False, "end_cursor": None},
                                }
                            }
                        }
                    }
                )
            )
        return FakeResponse("", status_code=400)

    extractor = FakeExtractor(
        {
            f"{profile_base}/photos_albums": FakeResponse(albums_html),
            f"{profile_base}/photos_by": FakeResponse(photos_html),
        },
        gql,
    )

    carousel_items = [
        make_media_item(
            provider="gallerydl",
            source_url=old_album_url,
            media_url=f"https://cdn.example.com/alb_{i}.jpg",
            media_type=MediaType.IMAGE,
            post_id="album:9999",
            attachment_index=i,
            provider_media_id=f"alb_img_{i}",
        )
        for i in range(3)
    ]
    carousel_post = make_post(
        provider="gallerydl",
        source_url=old_album_url,
        post_key="album:9999",
        provider_post_id="album:9999",
        author="photouser",
        title="Album 9999",
        media_items=carousel_items,
    )

    def fake_base_discover(
        self: Any,
        safe_url: str,
        cancel_event: threading.Event,
        warn: Any,
        on_page: Any,
        state: _DiscoveryState,
        depth: int = 0,
    ) -> Any:
        if safe_url == old_album_url:
            state.posts_emitted += 1
            state.media_count += len(carousel_items)
            yield carousel_post
            return
        # Simulate gallery-dl base tab finding only p_new on page 1 before broken chain
        if safe_url.endswith("/photos"):
            p1 = make_post(
                provider="gallerydl",
                source_url=safe_url,
                post_key="facebook:photo:p_new",
                provider_post_id="p_new",
                author="photouser",
                title="Photo p_new",
                media_items=[
                    make_media_item(
                        provider="gallerydl",
                        source_url=safe_url,
                        media_url="https://cdn.example.com/p_new.jpg",
                        media_type=MediaType.IMAGE,
                        post_id="p_new",
                        provider_media_id="p_new",
                    )
                ],
            )
            state.posts_emitted += 1
            state.media_count += 1
            yield p1

    warnings: list[str] = []
    state = _DiscoveryState(options=ScanOptions())
    with (
        patch.object(provider, "_warm_facebook_session", return_value=extractor),
        patch.object(GalleryDlProvider, "_discover", new=fake_base_discover),
    ):
        posts = list(
            provider._iter_profile_photos_and_albums(
                profile_base,
                include_photos_tab=True,
                include_albums_tab=True,
                include_avatar=False,
                cancel_event=threading.Event(),
                warn=warnings.append,
                on_page=None,
                state=state,
            )
        )

    post_ids = [p.provider_post_id for p in posts]
    # p_new (not duplicated!), 3-image older carousel album:9999, and paginated older p_old!
    assert "p_new" in post_ids
    assert "album:9999" in post_ids
    assert "p_old" in post_ids
    assert post_ids.count("p_new") == 1
    album_post = next(p for p in posts if p.provider_post_id == "album:9999")
    assert len(album_post.media_items) == 3
    assert warnings == []


def test_photos_fallback_runs_gallerydl_when_graphql_stops_early() -> None:
    provider = FacebookProvider()
    profile_base = "https://www.facebook.com/fallbackuser"

    photos_conn = {
        "edges": [],
        "page_info": {"has_next_page": True, "end_cursor": "bad_cur"},
    }
    photos_html = _tokens_html(
        json.dumps({"id": "col_photos", "pageItems": photos_conn})[1:-1]
    )
    extractor = FakeExtractor({f"{profile_base}/photos_by": FakeResponse(photos_html)})

    def fake_base_discover(
        self: Any,
        safe_url: str,
        cancel_event: threading.Event,
        warn: Any,
        on_page: Any,
        state: _DiscoveryState,
        depth: int = 0,
    ) -> Any:
        if safe_url.endswith("/photos"):
            p1 = make_post(
                provider="gallerydl",
                source_url=safe_url,
                post_key="facebook:photo:gdl_1",
                provider_post_id="gdl_1",
                author="fallbackuser",
                title="Fallback Photo",
                media_items=[
                    make_media_item(
                        provider="gallerydl",
                        source_url=safe_url,
                        media_url="https://cdn.example.com/gdl_1.jpg",
                        media_type=MediaType.IMAGE,
                        post_id="gdl_1",
                        provider_media_id="gdl_1",
                    )
                ],
            )
            state.posts_emitted += 1
            state.media_count += 1
            yield p1

    warnings: list[str] = []
    state = _DiscoveryState(options=ScanOptions())
    with (
        patch.object(provider, "_warm_facebook_session", return_value=extractor),
        patch.object(GalleryDlProvider, "_discover", new=fake_base_discover),
    ):
        posts = list(
            provider._iter_profile_photos_and_albums(
                profile_base,
                include_photos_tab=True,
                include_albums_tab=False,
                include_avatar=False,
                cancel_event=threading.Event(),
                warn=warnings.append,
                on_page=None,
                state=state,
            )
        )

    assert [p.provider_post_id for p in posts] == ["gdl_1"]
    assert any("stopped early" in w.lower() for w in warnings)


def test_guest_lsd_pagination_and_session_expiry_warning() -> None:
    """Public GraphQL works with LSD when DTSG is empty, and expired c_user warns."""
    provider = FacebookProvider()
    profile_base = "https://www.facebook.com/guestuser"
    guest_html = (
        '<html><title>Guest User | Facebook</title>'
        '"DTSGInitialData",[],{"token":""},'
        '"LSD",[],{"token":"lsd_only_tok"},'
        + json.dumps(
            {
                "id": "col_photos",
                "pageItems": {
                    "edges": [],
                    "page_info": {"has_next_page": True, "end_cursor": "cur_g2"},
                },
            }
        )[1:-1]
        + "</html>"
    )

    def gql(call: dict[str, Any]) -> FakeResponse:
        if call["friendly_name"] == PHOTOS_PAGINATION_QUERY_NAME:
            return FakeResponse(
                json.dumps(
                    {
                        "data": {
                            "node": {
                                "pageItems": {
                                    "edges": [
                                        {
                                            "node": {
                                                "id": "g_p1",
                                                "url": "https://www.facebook.com/photo/?fbid=g_p1",
                                                "image": {
                                                    "uri": "https://cdn.example.com/g_p1.jpg",
                                                    "width": 800,
                                                    "height": 600,
                                                },
                                            }
                                        }
                                    ],
                                    "page_info": {"has_next_page": False, "end_cursor": None},
                                }
                            }
                        }
                    }
                )
            )
        return FakeResponse("", status_code=400)

    extractor = FakeExtractor({f"{profile_base}/photos_by": FakeResponse(guest_html)}, gql)
    warnings: list[str] = []
    state = _DiscoveryState(options=ScanOptions())
    posts = list(
        provider._iter_paginated_photo_collections(
            profile_base,
            include_photos_tab=True,
            include_albums_tab=False,
            cancel_event=threading.Event(),
            warn=warnings.append,
            on_page=None,
            state=state,
            seen_photo_keys=set(),
            extractor=extractor,
        )
    )
    assert [p.provider_post_id for p in posts] == ["g_p1"]
    assert warnings == []

    # Session expiry detection when c_user vanishes during warm request
    class CookieObj:
        def __init__(self, name: str, value: str) -> None:
            self.name = name
            self.value = value

    class ExpiringExtractor:
        def __init__(self) -> None:
            self.cookies = [CookieObj("c_user", "12345"), CookieObj("xs", "abc")]

        def request(self, _url: str, fatal: bool = False) -> FakeResponse:
            _ = fatal
            self.cookies = []
            return FakeResponse("", status_code=200)

    exp_ext = ExpiringExtractor()
    with patch.object(provider, "_prepare_extractor", return_value=exp_ext):
        warmed = provider._warm_facebook_session(profile_base)
    assert getattr(warmed, "_xaku_session_expired", False) is True


def test_story_creation_time_and_canonical_saved_source() -> None:
    """Story cards preserve creation_time, and saved FB URLs canonicalize to profile root."""
    from xakumedia.providers.platforms.facebook import (
        _extract_caption_and_timestamp,
        canonicalize_facebook_source_url,
    )

    cap, ts = _extract_caption_and_timestamp(
        {"creation_time": 1775857398, "message": {"text": "Highlight"}},
        {"id": "1270594668542803", "__typename": "Photo"},
    )
    assert cap == "Highlight"
    assert ts == 1775857398.0

    # Offline stripping of /reels, /photos, and ?sk= tabs
    u1, a1, _ = canonicalize_facebook_source_url(
        "https://www.facebook.com/61593500591830/reels", fetch_remote=False
    )
    assert u1 == "https://www.facebook.com/61593500591830"
    assert a1 == "61593500591830"

    u2, a2, _ = canonicalize_facebook_source_url(
        "https://www.facebook.com/slkemneakag66/photos_by", fetch_remote=False
    )
    assert u2 == "https://www.facebook.com/slkemneakag66"
    assert a2 == "slkemneakag66"

    # Remote resolution of album /media/set/?set=... to owner's vanity profile URL
    fake_ext = FakeExtractor(
        {
            "https://www.facebook.com/media/set/?set=a.100182548917360&type=3": FakeResponse(
                '<html><title>NI CH | Facebook</title>'
                '"owner":{"__typename":"User","id":"100067768440349",'
                '"url":"https://www.facebook.com/100067768440349"}</html>'
            ),
            "https://www.facebook.com/100067768440349": FakeResponse(
                '<html><title>NI CH | Facebook</title>'
                '<link rel="canonical" href="https://www.facebook.com/slkemneakag66/" />'
                '</html>'
            ),
        }
    )
    u3, a3, t3 = canonicalize_facebook_source_url(
        "https://www.facebook.com/media/set/?set=a.100182548917360&type=3",
        fetch_remote=True,
        extractor=fake_ext,
    )
    assert u3 == "https://www.facebook.com/slkemneakag66"
    assert a3 == "slkemneakag66"
    assert t3 == "NI CH"

    # Singular subtabs /photo, /photo_by, /reel also canonicalize offline
    assert (
        canonicalize_facebook_source_url(
            "https://www.facebook.com/61557041364418/reel", fetch_remote=False
        )[0]
        == "https://www.facebook.com/61557041364418"
    )
    assert (
        canonicalize_facebook_source_url(
            "https://www.facebook.com/61557041364418/photo_by", fetch_remote=False
        )[0]
        == "https://www.facebook.com/61557041364418"
    )

    # Numeric profile.php?id=... without a username must keep its real ID URL and NEVER
    # grab another user's vanity/profile_url (e.g. a friend/commenter in page HTML).
    numeric_html = (
        '<html><title>Facebook</title>'
        '<link rel="canonical" href="https://www.facebook.com/profile.php?id=100065861130788" />'
        '"profile_url":"https://www.facebook.com/apple.gril.92",'
        '"vanity":"apple.gril.92"</html>'
    )
    num_ext = FakeExtractor(
        {"https://www.facebook.com/100065861130788": FakeResponse(numeric_html)}
    )
    u_num, a_num, t_num = canonicalize_facebook_source_url(
        "https://www.facebook.com/profile.php?id=100065861130788",
        fetch_remote=True,
        extractor=num_ext,
    )
    assert u_num == "https://www.facebook.com/100065861130788"
    assert a_num == "100065861130788"
    assert t_num is None

    # Only match a JSON vanity if it is scoped to the matching user ID node.
    scoped_html = (
        '<html><title>Real Creator | Facebook</title>'
        '"other":{"id":"99999","vanity":"apple.gril.92"},'
        '"target":{"id":"100065861130788","vanity":"real.creator.slug"}</html>'
    )
    scoped_ext = FakeExtractor(
        {"https://www.facebook.com/100065861130788": FakeResponse(scoped_html)}
    )
    u_sc, a_sc, t_sc = canonicalize_facebook_source_url(
        "https://www.facebook.com/profile.php?id=100065861130788",
        fetch_remote=True,
        extractor=scoped_ext,
    )
    assert u_sc == "https://www.facebook.com/real.creator.slug"
    assert a_sc == "real.creator.slug"
    assert t_sc == "Real Creator"


def test_photos_of_and_album_grid_graphql_pagination() -> None:
    """`/photos_of` and `/media/set/?set=a....` paginate completely via GraphQL."""
    from xakumedia.providers.platforms.facebook import (
        ALBUM_GRID_PAGINATION_QUERY_NAME,
        ALBUM_VIEW_ROOT_QUERY_NAME,
        ALBUMS_PAGINATION_QUERY_NAME,
    )

    provider = FacebookProvider()
    profile_base = "https://www.facebook.com/sampleuser"
    album_url = "https://www.facebook.com/media/set/?set=a.777777&type=3"

    photos_by_html = _tokens_html(
        json.dumps(
            {
                "id": "col_by",
                "pageItems": {
                    "edges": [
                        {
                            "node": {
                                "id": "ph_by_1",
                                "viewer_image": {"uri": "https://cdn.example.com/by_1.jpg"},
                            }
                        }
                    ],
                    "page_info": {"has_next_page": False, "end_cursor": None},
                },
            }
        )[1:-1]
    )
    photos_of_html = _tokens_html(
        json.dumps(
            {
                "id": "col_of",
                "pageItems": {
                    "edges": [
                        {
                            "node": {
                                "id": "ph_of_1",
                                "viewer_image": {"uri": "https://cdn.example.com/of_1.jpg"},
                            }
                        }
                    ],
                    "page_info": {"has_next_page": False, "end_cursor": None},
                },
            }
        )[1:-1]
    )
    albums_html = _tokens_html(
        json.dumps(
            {
                "id": "col_albums",
                "pageItems": {
                    "edges": [{"node": {"url": album_url}}],
                    "page_info": {"has_next_page": False, "end_cursor": None},
                },
            }
        )[1:-1]
    )
    album_html = _tokens_html(
        '"adp_ProfileCometLegacyAlbumViewRootQueryRelayPreloader_1",'
        '"queryID":"123456","variables":{"mediaSetToken":"a.777777"}'
    )

    gql_responses = {
        ALBUM_VIEW_ROOT_QUERY_NAME: {
            "data": {
                "__isMediaSet": "Album",
                "id": "777777",
                "grid_media": {
                    "edges": [
                        {
                            "node": {
                                "__typename": "Photo",
                                "id": "alb_1",
                                "viewer_image": {"uri": "https://cdn.example.com/alb_1.jpg"},
                            }
                        }
                    ],
                    "page_info": {"has_next_page": True, "end_cursor": "cur_alb_2"},
                },
            }
        },
        ALBUM_GRID_PAGINATION_QUERY_NAME: {
            "data": {
                "node": {
                    "grid_media": {
                        "edges": [
                            {
                                "node": {
                                    "__typename": "Photo",
                                    "id": "alb_2",
                                    "viewer_image": {"uri": "https://cdn.example.com/alb_2.jpg"},
                                }
                            }
                        ],
                        "page_info": {"has_next_page": False, "end_cursor": None},
                    }
                }
            }
        },
        ALBUMS_PAGINATION_QUERY_NAME: {"data": {}},
    }

    def handle_gql(call: dict[str, Any]) -> FakeResponse:
        fname = call.get("friendly_name") or ""
        return FakeResponse(json.dumps(gql_responses.get(fname, {"data": {}})))

    extractor = FakeExtractor(
        {
            f"{profile_base}/photos_by": FakeResponse(photos_by_html),
            f"{profile_base}/photos_of": FakeResponse(photos_of_html),
            f"{profile_base}/photos_albums": FakeResponse(albums_html),
            album_url: FakeResponse(album_html),
        },
        graphql_handler=handle_gql,
    )

    gdl_calls: list[str] = []

    def fail_gdl(self: Any, safe_url: str, *args: Any, **kwargs: Any) -> Any:
        gdl_calls.append(safe_url)
        return iter(())

    state = _DiscoveryState(options=ScanOptions(include_images=True, include_videos=False))
    warnings: list[str] = []
    with (
        patch.object(provider, "_warm_facebook_session", return_value=extractor),
        patch.object(GalleryDlProvider, "_discover", new=fail_gdl),
    ):
        posts = list(
            provider._iter_profile_photos_and_albums(
                profile_base,
                include_photos_tab=True,
                include_albums_tab=True,
                include_avatar=False,
                cancel_event=threading.Event(),
                warn=warnings.append,
                on_page=None,
                state=state,
            )
        )

    ids = [p.provider_post_id for p in posts]
    assert ids == ["ph_by_1", "ph_of_1", "alb_1", "alb_2"]
    assert gdl_calls == []
    assert warnings == []


def test_highlights_skip_direct_message_thread_bucket_and_fb_notes() -> None:
    """Profile Notes buckets & Note overlay cards must never be emitted as PFP highlights."""
    provider = FacebookProvider()
    profile_base = "https://www.facebook.com/creator"

    highlights_html = _tokens_html(
        '"featured_highlights":{"edges":['
        '{"node":{"__typename":"DirectMessageThreadBucket",'
        '"__isStoryBucket":"DirectMessageThreadBucket","id":"999000111"}},'
        '{"node":{"__typename":"StoryBucket","__isStoryBucket":"FeaturedStoryBucket",'
        '"id":"111000222","url":"https://www.facebook.com/stories/highlights/111000222/"}}'
        ']},'
        '"adp_StoriesSuspenseContentPaneRootWithEntryPointQueryRelayPreloader_1",'
        '"queryID":"555555","variables":'
        '{"bucketID":"111000222","initialBucketID":"111000222","isFbNotesIncluded":true}'
        ',"queryName":"StoriesSuspenseContentPaneRootWithEntryPointQuery"'
    )
    hl_page_html = _tokens_html(
        '"adp_StoriesSuspenseContentPaneRootWithEntryPointQueryRelayPreloader_2",'
        '"queryID":"555555","variables":'
        '{"bucketID":"111000222","initialBucketID":"111000222","isFbNotesIncluded":true}'
        ',"queryName":"StoriesSuspenseContentPaneRootWithEntryPointQuery"'
    )

    def handle_gql(call: dict[str, Any]) -> FakeResponse:
        if call.get("friendly_name") == STORIES_CONTENT_QUERY_NAME:
            return FakeResponse(
                json.dumps(
                    {
                        "data": {
                            "bucket": {
                                "id": "111000222",
                                "__isStoryBucket": "FeaturedStoryBucket",
                                "story_bucket_owner": {"name": "Creator One"},
                                "unified_stories": {
                                    "edges": [
                                        {
                                            "node": {
                                                "id": "note_card_1",
                                                "story_overlays": [
                                                    {
                                                        "__typename": "StoryOverlayFBNotesSticker",
                                                        "msgr_user_rich_status": {"text": "mood"},
                                                    }
                                                ],
                                                "attachments": [
                                                    {
                                                        "media": {
                                                            "__typename": "Photo",
                                                            "id": "pfp_img_999",
                                                            "image": {
                                                                "uri": "https://cdn.example.com/pfp_note.jpg"
                                                            },
                                                        }
                                                    }
                                                ],
                                            }
                                        },
                                        {
                                            "node": {
                                                "id": "hl_card_1",
                                                "attachments": [
                                                    {
                                                        "media": {
                                                            "__typename": "Photo",
                                                            "id": "hl_img_111",
                                                            "image": {
                                                                "uri": "https://cdn.example.com/hl_photo.jpg"
                                                            },
                                                        }
                                                    }
                                                ],
                                            }
                                        },
                                    ]
                                },
                            }
                        }
                    }
                )
            )
        return FakeResponse(json.dumps({"data": {}}))

    extractor = FakeExtractor(
        {
            profile_base: FakeResponse(highlights_html),
            "https://www.facebook.com/stories/111000222": FakeResponse(hl_page_html),
        },
        graphql_handler=handle_gql,
    )
    state = _DiscoveryState(options=ScanOptions(include_images=True, include_videos=True))
    posts = list(
        provider._iter_profile_highlights(
            profile_base,
            extractor,
            options=ScanOptions(include_images=True, include_videos=True),
            cancel_event=threading.Event(),
            warn=lambda _m: None,
            on_page=None,
            state=state,
            seen_video_ids=set(),
        )
    )

    assert [p.provider_post_id for p in posts] == ["hl_img_111"]
    assert all(
        call["variables"].get("isFbNotesIncluded") is False
        for call in extractor.graphql_calls
        if call.get("friendly_name") == STORIES_CONTENT_QUERY_NAME
    )


def test_timeline_media_skips_shared_attached_story_layout_and_profile_photo() -> None:
    """Timeline discovery must ignore shared posts, Notes, PFPs, and nested comment page_info."""
    provider = FacebookProvider()
    profile_base = "https://www.facebook.com/creator"

    profile_html = _tokens_html(
        '"adp_ProfileCometTimelineFeedQueryRelayPreloader_1",'
        '"queryID":"777001","variables":{"userID":"1001","nested":{"ok":true}},'
        '"queryName":"ProfileCometTimelineFeedQuery",'
        '"ProfileCometTimelineFeedRefetchQuery":"777002"'
    )

    page1_payload = {
        "data": {
            "timeline_list_feed_units": {
                "page_info": {"has_next_page": False, "end_cursor": None},
                "edges": [
                    {
                        "node": {
                            "comet_sections": {
                                "content": {
                                    "story": {
                                        "attached_story_layout": {
                                            "attachments": [
                                                {
                                                    "media": {
                                                        "__typename": "Photo",
                                                        "id": "shared_ph_1",
                                                        "owner": {
                                                            "id": "1001",
                                                            "name": "Creator One",
                                                        },
                                                        "viewer_image": {
                                                            "uri": "https://cdn.example.com/shared.jpg"
                                                        },
                                                    }
                                                }
                                            ]
                                        },
                                        "feedback": {
                                            "comments": {
                                                "page_info": {
                                                    "has_next_page": True,
                                                    "end_cursor": "comment_cur_should_ignore",
                                                }
                                            }
                                        },
                                    }
                                }
                            },
                            "profilePhoto": {
                                "__typename": "Photo",
                                "id": "pfp_header_1",
                                "owner": {"id": "1001"},
                                "viewer_image": {"uri": "https://cdn.example.com/pfp.jpg"},
                            },
                            "own_attachment_media": {
                                "__typename": "Photo",
                                "id": "own_ph_1",
                                "owner": {"id": "1001", "name": "Creator One"},
                                "viewer_image": {"uri": "https://cdn.example.com/own.jpg"},
                            },
                        }
                    }
                ],
            }
        }
    }

    def handle_gql(call: dict[str, Any]) -> FakeResponse:
        if call.get("friendly_name") == TIMELINE_FEED_QUERY_NAME:
            return FakeResponse(json.dumps(page1_payload))
        raise AssertionError(f"Unexpected GraphQL refetch call: {call}")

    extractor = FakeExtractor(
        {profile_base: FakeResponse(profile_html)},
        graphql_handler=handle_gql,
    )
    state = _DiscoveryState(options=ScanOptions(include_images=True, include_videos=True))
    posts = list(
        provider._iter_profile_timeline_media(
            profile_base,
            extractor,
            options=ScanOptions(include_images=True, include_videos=True),
            cancel_event=threading.Event(),
            warn=lambda _m: None,
            on_page=None,
            state=state,
            seen_video_ids=set(),
            seen_photo_keys=set(),
        )
    )

    assert [p.provider_post_id for p in posts] == ["own_ph_1"]
    assert len(extractor.graphql_calls) == 1
    assert extractor.graphql_calls[0]["friendly_name"] == TIMELINE_FEED_QUERY_NAME


def test_album_nested_preloader_json_and_clean_empty_album_skip_gdl_fallback() -> None:
    """Nested preloader variables and valid empty GraphQL albums must not run slow gallery-dl."""
    provider = FacebookProvider()
    profile_base = "https://www.facebook.com/creator"
    empty_album_url = "https://www.facebook.com/media/set/?set=a.888888&type=3"

    albums_html = _tokens_html(
        json.dumps(
            {
                "node": {
                    "id": "col_alb_empty",
                    "pageItems": {
                        "edges": [{"node": {"url": empty_album_url}}],
                        "page_info": {"has_next_page": False, "end_cursor": None},
                    },
                }
            }
        )
    )
    empty_album_html = _tokens_html(
        '"adp_ProfileCometLegacyAlbumViewRootQueryRelayPreloader_1",'
        '"queryID":"40309059012073760","variables":{"mediaSetToken":"a.888888","nested":{"a":1}},'
        '"queryName":"ProfileCometLegacyAlbumViewRootQuery"'
    )

    def handle_gql(call: dict[str, Any]) -> FakeResponse:
        if call.get("friendly_name") == ALBUM_VIEW_ROOT_QUERY_NAME:
            return FakeResponse(
                json.dumps(
                    {
                        "data": {
                            "__isMediaSet": "Album",
                            "id": "888888",
                            "grid_media": {
                                "edges": [],
                                "page_info": {"has_next_page": False, "end_cursor": None},
                            },
                        }
                    }
                )
            )
        return FakeResponse(json.dumps({"data": {}}))

    extractor = FakeExtractor(
        {
            f"{profile_base}/photos_albums": FakeResponse(albums_html),
            empty_album_url: FakeResponse(empty_album_html),
        },
        graphql_handler=handle_gql,
    )
    gdl_calls: list[str] = []

    def fail_gdl(self: Any, safe_url: str, *args: Any, **kwargs: Any) -> Any:
        gdl_calls.append(safe_url)
        return iter(())

    state = _DiscoveryState(options=ScanOptions(include_images=True, include_videos=False))
    warnings: list[str] = []
    with (
        patch.object(provider, "_warm_facebook_session", return_value=extractor),
        patch.object(GalleryDlProvider, "_discover", new=fail_gdl),
    ):
        posts = list(
            provider._iter_profile_photos_and_albums(
                profile_base,
                include_photos_tab=False,
                include_albums_tab=True,
                include_avatar=False,
                cancel_event=threading.Event(),
                warn=warnings.append,
                on_page=None,
                state=state,
            )
        )

    assert posts == []
    assert gdl_calls == []
    assert warnings == []
    assert any(
        call.get("friendly_name") == ALBUM_VIEW_ROOT_QUERY_NAME
        and call.get("variables", {}).get("nested") == {"a": 1}
        for call in extractor.graphql_calls
    )


def test_capabilities_for_and_session_expiry_detection() -> None:
    """capabilities_for reflects saved Facebook cookies and _warm_facebook_session detects logout."""  # noqa: E501
    provider = FacebookProvider()
    with patch(
        "xakumedia.providers.platforms.facebook.lookup_cookie_profile",
        return_value=object(),
    ):
        prof_caps = provider.capabilities_for("https://www.facebook.com/slkemneakag66")
        hl_caps = provider.capabilities_for("https://www.facebook.com/stories/highlights/123")
    assert prof_caps.has_cookies is True
    assert prof_caps.requires_auth is False
    assert hl_caps.has_cookies is True
    assert hl_caps.requires_auth is False

    with patch(
        "xakumedia.providers.platforms.facebook.lookup_cookie_profile",
        return_value=None,
    ):
        no_cookie_caps = provider.capabilities_for("https://www.facebook.com/slkemneakag66")
    assert no_cookie_caps.has_cookies is False
    assert no_cookie_caps.requires_auth is True

    cookie_obj = type("Cookie", (), {"name": "c_user", "value": "1000725"})()
    extractor = FakeExtractor(
        {"https://www.facebook.com/slkemneakag66/photos_by": FakeResponse('"ACCOUNT_ID":"0"')}
    )
    extractor.cookies = [cookie_obj]
    with patch.object(provider, "_prepare_extractor", return_value=extractor):
        warmed = provider._warm_facebook_session("https://www.facebook.com/slkemneakag66")
    assert getattr(warmed, "_xaku_session_expired", False) is True
    assert TIMELINE_REFETCH_QUERY_NAME  # ensure imported symbol exercised


def test_facebook_multi_cookie_prioritizes_friend_profile_and_fails_over(tmp_path) -> None:
    """When one Facebook cookie sees a locked profile, friend account cookie runs and succeeds."""
    provider = FacebookProvider()
    profile_base = "https://www.facebook.com/locked_girl"
    c1 = str(tmp_path / "fb_stranger.txt")
    c2 = str(tmp_path / "fb_friend.txt")

    stranger_ex = FakeExtractor(
        {
            f"{profile_base}/photos_by": FakeResponse(
                '<html><title>Locked | Facebook</title><body>She locked her profile</body></html>'
            )
        }
    )
    friend_ex = FakeExtractor(
        {
            f"{profile_base}/photos_by": FakeResponse(
                _tokens_html(
                    json.dumps(
                        {
                            "node": {
                                "id": "col_friend_ph",
                                "pageItems": {
                                    "edges": [
                                        {
                                            "node": {
                                                "__typename": "Photo",
                                                "id": "pfp_friend_view",
                                                "image": {
                                                    "uri": "https://cdn.example.com/friend_pfp.jpg"
                                                },
                                            }
                                        }
                                    ],
                                    "page_info": {"has_next_page": False, "end_cursor": None},
                                },
                            }
                        }
                    )
                )
            )
        }
    )

    warm_order: list[str | None] = []

    def fake_warm(pb: str, cookie_file_override: str | None = None) -> FakeExtractor:
        warm_order.append(cookie_file_override)
        return friend_ex if cookie_file_override == c2 else stranger_ex

    # Ensure locked stranger probe marks _xaku_profile_locked cleanly when probed
    setattr(stranger_ex, "_xaku_profile_locked", True)
    setattr(stranger_ex, "_xaku_has_photo_edges", False)
    setattr(friend_ex, "_xaku_profile_locked", False)
    setattr(friend_ex, "_xaku_has_photo_edges", True)

    with (
        patch.object(provider, "_candidate_cookie_paths", return_value=[c1, c2]),
        patch.object(provider, "_warm_facebook_session", side_effect=fake_warm),
        patch.object(provider, "_iter_paginated_reels", return_value=iter(())),
        patch.object(provider, "_iter_paginated_videos", return_value=iter(())),
        patch.object(provider, "_iter_profile_highlights", return_value=iter(())),
        patch.object(provider, "_iter_profile_timeline_media", return_value=iter(())),
        patch.object(GalleryDlProvider, "_discover", return_value=iter(())),
    ):
        posts = list(
            provider.iter_posts(
                profile_base,
                ScanOptions(include_images=True, include_videos=False),
                threading.Event(),
            )
        )

    assert warm_order == [c1, c2]
    assert [p.provider_post_id for p in posts] == ["pfp_friend_view"]


def test_facebook_multi_cookie_skips_dead_duplicates_and_scopes_override(tmp_path) -> None:
    """Multi-cookie skips duplicate/logged-out accounts and isolates warnings + cookie override."""
    from xakumedia.exceptions.base import MediaUnavailableError

    provider = FacebookProvider()
    profile_base = "https://www.facebook.com/private_target"
    c_exp = str(tmp_path / "fb_expired.txt")
    c_anon = str(tmp_path / "fb_anon.txt")
    c_valid = str(tmp_path / "fb_valid.txt")
    c_dup = str(tmp_path / "fb_valid_dup.txt")

    def _make_ex(html_text: str, cookies: list[Any] | None = None) -> FakeExtractor:
        ex = FakeExtractor({f"{profile_base}/photos_by": FakeResponse(html_text)})
        ex.cookies = cookies or []  # type: ignore[attr-defined]
        return ex

    class CookieObj:
        def __init__(self, name: str, value: str) -> None:
            self.name = name
            self.value = value

    # 1. Verify _warm_facebook_session flags logged-out cookie even without c_user
    anon_ex = _make_ex('<html><script>"ACCOUNT_ID":"0"</script></html>', [])
    with patch.object(provider, "_prepare_extractor", return_value=anon_ex):
        warmed_anon = provider._warm_facebook_session(profile_base, cookie_file_override=c_anon)
    assert getattr(warmed_anon, "_xaku_session_logged_out", False) is True
    assert getattr(warmed_anon, "_xaku_session_expired", False) is False

    # 2. Verify active cookie + duplicate + expired skips duplicate & dead sessions accurately
    exp_ex = _make_ex("", [CookieObj("c_user", "222")])
    setattr(exp_ex, "_xaku_session_expired", True)
    setattr(exp_ex, "_xaku_session_logged_out", True)
    setattr(exp_ex, "_xaku_profile_locked", True)
    setattr(exp_ex, "_xaku_c_user_id", "222")

    anon_warm = _make_ex('<html>"ACCOUNT_ID":"0"</html>', [])
    setattr(anon_warm, "_xaku_session_logged_out", True)
    setattr(anon_warm, "_xaku_profile_locked", True)
    setattr(anon_warm, "_xaku_c_user_id", "")

    valid_ex = _make_ex("", [CookieObj("c_user", "111")])
    setattr(valid_ex, "_xaku_profile_locked", True)
    setattr(valid_ex, "_xaku_has_photo_edges", False)
    setattr(valid_ex, "_xaku_c_user_id", "111")

    dup_ex = _make_ex("", [CookieObj("c_user", "111")])
    setattr(dup_ex, "_xaku_profile_locked", True)
    setattr(dup_ex, "_xaku_has_photo_edges", False)
    setattr(dup_ex, "_xaku_c_user_id", "111")

    mapping = {c_exp: exp_ex, c_anon: anon_warm, c_valid: valid_ex, c_dup: dup_ex}
    tried_cookies: list[str | None] = []
    warnings: list[str] = []

    def fake_photos_and_albums(*args, **kwargs):
        _ = args
        tried_cookies.append(provider._current_cookie_override())
        kwargs["warn"]("temporary tab error")
        return iter(())

    with (
        patch.object(
            provider, "_candidate_cookie_paths", return_value=[c_exp, c_anon, c_valid, c_dup]
        ),
        patch.object(
            provider,
            "_warm_facebook_session",
            side_effect=lambda pb, cookie_file_override=None: mapping[cookie_file_override],
        ),
        patch.object(provider, "_iter_paginated_reels", return_value=iter(())),
        patch.object(provider, "_iter_paginated_videos", return_value=iter(())),
        patch.object(provider, "_iter_profile_highlights", return_value=iter(())),
        patch.object(
            provider, "_iter_profile_photos_and_albums", side_effect=fake_photos_and_albums
        ),
        patch.object(provider, "_iter_profile_timeline_media", return_value=iter(())),
    ):
        try:
            list(
                provider.iter_posts(
                    profile_base,
                    ScanOptions(include_images=True, include_videos=False),
                    threading.Event(),
                    on_warning=warnings.append,
                )
            )
            raise AssertionError("Expected MediaUnavailableError")
        except MediaUnavailableError:
            pass

    # Only the 1 active unique account ran; duplicate c_dup and dead c_exp/c_anon were skipped.
    assert tried_cookies == [c_valid]
    assert len(warnings) == 1
    assert "1 active Facebook cookie profile(s)" in warnings[0]
    assert "2 other saved profile(s) expired or logged out" in warnings[0]

    # 3. Verify winning second cookie suppresses prior warnings & keeps _current_cookie_override
    c_acc1 = str(tmp_path / "fb_acc1.txt")
    c_acc2 = str(tmp_path / "fb_acc2.txt")
    ex1 = _make_ex("", [CookieObj("c_user", "111")])
    setattr(ex1, "_xaku_profile_locked", False)
    setattr(ex1, "_xaku_has_photo_edges", False)
    setattr(ex1, "_xaku_c_user_id", "111")
    ex2 = _make_ex("", [CookieObj("c_user", "333")])
    setattr(ex2, "_xaku_profile_locked", False)
    setattr(ex2, "_xaku_has_photo_edges", False)
    setattr(ex2, "_xaku_c_user_id", "333")
    map2 = {c_acc1: ex1, c_acc2: ex2}
    discover_overrides: list[str | None] = []
    warnings2: list[str] = []

    def fake_discover(self_obj, tab_url, cancel_ev, w_cb, on_page_cb, state_obj, depth=0):
        _ = (cancel_ev, on_page_cb, depth)
        discover_overrides.append(provider._current_cookie_override())
        if provider._current_cookie_override() == c_acc1:
            w_cb("cookie1 failed warning")
            return iter(())
        from xakumedia.models.media import MediaType
        from xakumedia.providers.base import make_media_item, make_post

        state_obj.posts_emitted += 1
        return iter(
            [
                make_post(
                    provider="facebook",
                    source_url=tab_url,
                    post_key="fb_post_acc2",
                    provider_post_id="fb_post_acc2",
                    author="friend",
                    title="ok",
                    media_items=[
                        make_media_item(
                            provider="facebook",
                            source_url=tab_url,
                            media_url="https://cdn.example.com/ok.jpg",
                            media_type=MediaType.IMAGE,
                            post_id="fb_post_acc2",
                            provider_media_id="fb_post_acc2",
                        )
                    ],
                )
            ]
        )

    with (
        patch.object(provider, "_candidate_cookie_paths", return_value=[c_acc1, c_acc2]),
        patch.object(
            provider,
            "_warm_facebook_session",
            side_effect=lambda pb, cookie_file_override=None: map2[cookie_file_override],
        ),
        patch.object(provider, "_iter_paginated_reels", return_value=iter(())),
        patch.object(provider, "_iter_paginated_videos", return_value=iter(())),
        patch.object(provider, "_iter_profile_highlights", return_value=iter(())),
        patch.object(provider, "_iter_paginated_photo_collections", return_value=iter(())),
        patch.object(provider, "_iter_profile_timeline_media", return_value=iter(())),
        patch.object(GalleryDlProvider, "_discover", new=fake_discover),
    ):
        ok_posts = list(
            provider.iter_posts(
                profile_base,
                ScanOptions(include_images=True, include_videos=False),
                threading.Event(),
                on_warning=warnings2.append,
            )
        )

    assert [p.provider_post_id for p in ok_posts] == ["fb_post_acc2"]
    assert c_acc2 in discover_overrides
    assert warnings2 == []


def test_lazy_cookie_failover_does_not_probe_unused_cookies(tmp_path: Path) -> None:
    from types import SimpleNamespace

    c_acc1 = str(tmp_path / "fb_acc1.txt")
    c_acc2 = str(tmp_path / "fb_acc2.txt")
    Path(c_acc1).write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    Path(c_acc2).write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")

    provider = FacebookProvider()
    warmed: list[str | None] = []
    profile_base = "https://www.facebook.com/samplecreator"

    ex1 = SimpleNamespace(
        _xaku_profile_locked=False,
        _xaku_has_photo_edges=True,
        _xaku_c_user_id="1001",
    )

    def fake_warm(pb: str, cookie_file_override: str | None = None):
        _ = pb
        warmed.append(cookie_file_override or provider._current_cookie_override())
        return ex1

    def fake_discover(self_obj, tab_url, cancel_ev, w_cb, on_page_cb, state_obj, depth=0):
        _ = (self_obj, cancel_ev, w_cb, on_page_cb, depth)
        state_obj.posts_emitted += 1
        return iter(
            [
                make_post(
                    provider="gallerydl",
                    source_url=tab_url,
                    post_url=f"{profile_base}/photos/1",
                    post_key="fb_post_1",
                    provider_post_id="fb_post_1",
                    author="Sample Creator",
                    title="Photo 1",
                    media_items=[
                        make_media_item(
                            provider="gallerydl",
                            source_url=tab_url,
                            media_url="https://scontent.example.com/1.jpg",
                            media_type=MediaType.IMAGE,
                            post_id="fb_post_1",
                            provider_media_id="m1",
                            author="Sample Creator",
                        )
                    ],
                )
            ]
        )

    with (
        patch.object(provider, "_candidate_cookie_paths", return_value=[c_acc1, c_acc2]),
        patch.object(provider, "_warm_facebook_session", side_effect=fake_warm),
        patch.object(provider, "_iter_paginated_reels", return_value=iter(())),
        patch.object(provider, "_iter_paginated_videos", return_value=iter(())),
        patch.object(provider, "_iter_profile_highlights", return_value=iter(())),
        patch.object(provider, "_iter_paginated_photo_collections", return_value=iter(())),
        patch.object(provider, "_iter_profile_timeline_media", return_value=iter(())),
        patch.object(GalleryDlProvider, "_discover", new=fake_discover),
    ):
        posts = list(
            provider.iter_posts(
                profile_base,
                ScanOptions(include_images=True, include_videos=False),
                threading.Event(),
            )
        )

    assert warmed == [c_acc1]
    assert len(posts) == 1
    assert posts[0].author == "samplecreator"
    assert posts[0].media_items[0].author == "samplecreator"
    assert posts[0].media_items[0].metadata_extra["profile_slug"] == "samplecreator"
    assert posts[0].media_items[0].metadata_extra["author_display_name"] == "Sample Creator"


def test_partial_cookie_without_photo_edges_defers_to_friend_cookie(tmp_path: Path) -> None:
    from types import SimpleNamespace

    c_partial = str(tmp_path / "fb_partial.txt")
    c_friend = str(tmp_path / "fb_friend.txt")
    Path(c_partial).write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    Path(c_friend).write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")

    provider = FacebookProvider()
    profile_base = "https://www.facebook.com/semiprivate"
    ex_partial = SimpleNamespace(
        _xaku_profile_locked=False,
        _xaku_has_photo_edges=False,
        _xaku_c_user_id="1001",
    )
    ex_friend = SimpleNamespace(
        _xaku_profile_locked=False,
        _xaku_has_photo_edges=True,
        _xaku_c_user_id="2002",
    )

    def fake_warm(pb: str, cookie_file_override: str | None = None):
        _ = pb
        return ex_friend if cookie_file_override == c_friend else ex_partial

    ran_cookies: list[str | None] = []

    def fake_discover(self_obj, tab_url, cancel_ev, w_cb, on_page_cb, state_obj, depth=0):
        _ = (self_obj, cancel_ev, w_cb, on_page_cb, depth)
        cur = provider._current_cookie_override()
        ran_cookies.append(cur)
        state_obj.posts_emitted += 1
        pid = "friend_full" if cur == c_friend else "partial_only"
        return iter(
            [
                make_post(
                    provider="gallerydl",
                    source_url=tab_url,
                    post_url=f"{profile_base}/photos/{pid}",
                    post_key=pid,
                    provider_post_id=pid,
                    author="Semi Private",
                    title=pid,
                    media_items=[
                        make_media_item(
                            provider="gallerydl",
                            source_url=tab_url,
                            media_url=f"https://scontent.example.com/{pid}.jpg",
                            media_type=MediaType.IMAGE,
                            post_id=pid,
                            provider_media_id=pid,
                        )
                    ],
                )
            ]
        )

    with (
        patch.object(provider, "_candidate_cookie_paths", return_value=[c_partial, c_friend]),
        patch.object(provider, "_warm_facebook_session", side_effect=fake_warm),
        patch.object(provider, "_iter_paginated_reels", return_value=iter(())),
        patch.object(provider, "_iter_paginated_videos", return_value=iter(())),
        patch.object(provider, "_iter_profile_highlights", return_value=iter(())),
        patch.object(provider, "_iter_paginated_photo_collections", return_value=iter(())),
        patch.object(provider, "_iter_profile_timeline_media", return_value=iter(())),
        patch.object(GalleryDlProvider, "_discover", new=fake_discover),
    ):
        posts = list(
            provider.iter_posts(
                profile_base,
                ScanOptions(include_images=True, include_videos=False),
                threading.Event(),
            )
        )

    assert ran_cookies and all(c == c_friend for c in ran_cookies)
    assert [p.provider_post_id for p in posts] == ["friend_full"]


def test_non_friend_cookie_defers_to_friend_cookie_even_with_public_photos(tmp_path: Path) -> None:
    from types import SimpleNamespace

    c_non_friend = str(tmp_path / "fb_public.txt")
    c_friend = str(tmp_path / "fb_friend.txt")
    Path(c_non_friend).write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    Path(c_friend).write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")

    provider = FacebookProvider()
    profile_base = "https://www.facebook.com/slkemneakag66"
    ex_public = SimpleNamespace(
        _xaku_profile_locked=False,
        _xaku_has_photo_edges=True,
        _xaku_is_friend=False,
        _xaku_non_friend=True,
        _xaku_c_user_id="1001",
    )
    ex_friend = SimpleNamespace(
        _xaku_profile_locked=False,
        _xaku_has_photo_edges=True,
        _xaku_is_friend=True,
        _xaku_non_friend=False,
        _xaku_c_user_id="2002",
    )

    def fake_warm(pb: str, cookie_file_override: str | None = None):
        _ = pb
        return ex_friend if cookie_file_override == c_friend else ex_public

    ran_cookies: list[str | None] = []

    def fake_discover(self_obj, tab_url, cancel_ev, w_cb, on_page_cb, state_obj, depth=0):
        _ = (self_obj, cancel_ev, w_cb, on_page_cb, depth)
        cur = provider._current_cookie_override()
        ran_cookies.append(cur)
        state_obj.posts_emitted += 1
        pid = "friend_383" if cur == c_friend else "public_79"
        return iter(
            [
                make_post(
                    provider="gallerydl",
                    source_url=tab_url,
                    post_url=f"{profile_base}/photos/{pid}",
                    post_key=pid,
                    provider_post_id=pid,
                    author="slkemneakag66",
                    title=pid,
                    media_items=[
                        make_media_item(
                            provider="gallerydl",
                            source_url=tab_url,
                            media_url=f"https://scontent.example.com/{pid}.jpg",
                            media_type=MediaType.IMAGE,
                            post_id=pid,
                            provider_media_id=pid,
                        )
                    ],
                )
            ]
        )

    with (
        patch.object(provider, "_candidate_cookie_paths", return_value=[c_non_friend, c_friend]),
        patch.object(provider, "_warm_facebook_session", side_effect=fake_warm),
        patch.object(provider, "_iter_paginated_reels", return_value=iter(())),
        patch.object(provider, "_iter_paginated_videos", return_value=iter(())),
        patch.object(provider, "_iter_profile_highlights", return_value=iter(())),
        patch.object(provider, "_iter_paginated_photo_collections", return_value=iter(())),
        patch.object(provider, "_iter_profile_timeline_media", return_value=iter(())),
        patch.object(GalleryDlProvider, "_discover", new=fake_discover),
    ):
        posts = list(
            provider.iter_posts(
                profile_base,
                ScanOptions(include_images=True, include_videos=False),
                threading.Event(),
            )
        )

    assert ran_cookies and all(c == c_friend for c in ran_cookies)
    assert [p.provider_post_id for p in posts] == ["friend_383"]


def test_photos_scope_defers_non_friend_cookie_to_friend_cookie(tmp_path: Path) -> None:
    from types import SimpleNamespace

    c_non_friend = str(tmp_path / "fb_public.txt")
    c_friend = str(tmp_path / "fb_friend.txt")
    Path(c_non_friend).write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    Path(c_friend).write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")

    provider = FacebookProvider()
    profile_base = "https://www.facebook.com/slkemneakag66"
    ex_public = SimpleNamespace(
        _xaku_profile_locked=False,
        _xaku_has_photo_edges=True,
        _xaku_is_friend=False,
        _xaku_non_friend=True,
        _xaku_c_user_id="1001",
    )
    ex_friend = SimpleNamespace(
        _xaku_profile_locked=False,
        _xaku_has_photo_edges=True,
        _xaku_is_friend=True,
        _xaku_non_friend=False,
        _xaku_c_user_id="2002",
    )

    def fake_warm(pb: str, cookie_file_override: str | None = None):
        _ = pb
        return ex_friend if cookie_file_override == c_friend else ex_public

    ran_extractors: list[Any] = []

    def fake_photos_and_albums(
        pb: str,
        *,
        extractor: Any = None,
        state: _DiscoveryState | None = None,
        **kwargs: Any,
    ):
        _ = (pb, kwargs)
        ran_extractors.append(extractor)
        assert state is not None
        pid = "friend_photo" if extractor is ex_friend else "public_photo"
        state.posts_emitted += 1
        yield make_post(
            provider="gallerydl",
            source_url=f"{profile_base}/photos",
            post_url=f"{profile_base}/photos/{pid}",
            post_key=pid,
            provider_post_id=pid,
            author="slkemneakag66",
            title=pid,
            media_items=[
                make_media_item(
                    provider="gallerydl",
                    source_url=f"{profile_base}/photos",
                    media_url=f"https://scontent.example.com/{pid}.jpg",
                    media_type=MediaType.IMAGE,
                    post_id=pid,
                    provider_media_id=pid,
                )
            ],
        )

    with (
        patch.object(provider, "_candidate_cookie_paths", return_value=[c_non_friend, c_friend]),
        patch.object(provider, "_warm_facebook_session", side_effect=fake_warm),
        patch.object(
            provider,
            "_iter_profile_photos_and_albums",
            side_effect=fake_photos_and_albums,
        ),
    ):
        posts = list(
            provider.iter_posts(
                f"{profile_base}/photos",
                ScanOptions(include_images=True, include_videos=False),
                threading.Event(),
            )
        )

    assert ran_extractors == [ex_friend]
    assert [p.provider_post_id for p in posts] == ["friend_photo"]


def test_graphql_post_raw_includes_jazoest_and_cors_headers() -> None:
    from xakumedia.providers.platforms.facebook import (
        _jazoest_for_dtsg,
        clear_facebook_session_guards,
    )

    clear_facebook_session_guards()
    captured: list[dict[str, Any]] = []

    class RecordingExtractor:
        cookies: list[Any] = []

        def request(self, url: str, **kwargs: Any) -> FakeResponse:
            captured.append({"url": url, **kwargs})
            return FakeResponse('{"data":{"ok":true}}', 200)

    provider = FacebookProvider()
    ex = RecordingExtractor()
    raw = provider._graphql_post_raw(
        ex,
        fb_dtsg="NAf_Test:12:34",
        lsd="lsd_tok",
        friendly_name="SampleQuery",
        doc_id="12345",
        variables={"count": 10},
        referer="https://www.facebook.com/sample/reels",
    )
    assert raw == '{"data":{"ok":true}}'
    assert len(captured) == 1
    req = captured[0]
    assert req["headers"]["Sec-Fetch-Dest"] == "empty"
    assert req["headers"]["Sec-Fetch-Mode"] == "cors"
    assert req["headers"]["Sec-Fetch-Site"] == "same-origin"
    assert req["data"]["jazoest"] == _jazoest_for_dtsg("NAf_Test:12:34")


def test_facebook_circuit_breaker_halts_immediately_on_security_signals(tmp_path: Path) -> None:
    from types import SimpleNamespace

    import pytest

    from xakumedia.providers.platforms.facebook import (
        FacebookSessionHaltedError,
        clear_facebook_session_guards,
    )

    c1 = str(tmp_path / "fb_main.txt")
    c2 = str(tmp_path / "fb_backup.txt")
    Path(c1).write_text(
        "# Netscape HTTP Cookie File\n.facebook.com\tTRUE\t/\tTRUE\t0\tc_user\t111\n",
        encoding="utf-8",
    )
    Path(c2).write_text(
        "# Netscape HTTP Cookie File\n.facebook.com\tTRUE\t/\tTRUE\t0\tc_user\t222\n",
        encoding="utf-8",
    )

    cases = [
        FakeResponse("rate limited", 429),
        type("RedirectResp", (), {"status_code": 200, "text": "<html></html>", "url": "https://www.facebook.com/checkpoint/123"})(),
        FakeResponse("<html>We suspect automated behavior on your account</html>", 200),
        FakeResponse('{"error":1357004,"errorSummary":"Sorry, something went wrong"}', 200),
        FakeResponse('<html>"ACCOUNT_ID":"0"</html>', 200),
    ]

    for resp_obj in cases:
        clear_facebook_session_guards()
        calls: list[str] = []

        class HaltingExtractor:
            def __init__(self, cpath: str) -> None:
                self._xaku_cookie_path = cpath
                self.cookies = [SimpleNamespace(name="c_user", value="111")]

            def request(self, url: str, **kwargs: Any) -> Any:
                _ = kwargs
                calls.append(url)
                return resp_obj

        provider = FacebookProvider()
        with pytest.raises(FacebookSessionHaltedError):
            provider._graphql_post_raw(
                HaltingExtractor(c1),
                fb_dtsg="dtsg",
                lsd="lsd",
                friendly_name="SampleQuery",
                doc_id="12345",
                variables={},
                referer="https://www.facebook.com/user/reels",
            )
        # Never retry HTTP 429 or flagged responses
        assert len(calls) == 1

    # Also verify _iter_prioritized_facebook_cookies does NOT fail over to c2 after halt
    clear_facebook_session_guards()
    warmed_cookies: list[str | None] = []

    def fake_warm(pb: str, cookie_file_override: str | None = None):
        _ = pb
        warmed_cookies.append(cookie_file_override)
        ex = SimpleNamespace(
            _xaku_profile_locked=False,
            _xaku_has_photo_edges=True,
            _xaku_is_friend=True,
            _xaku_non_friend=False,
            _xaku_c_user_id="111",
        )
        return ex

    def halting_runner(_cpath: str | None, _ex: Any, _warn: Any):
        raise FacebookSessionHaltedError("Facebook rate-limited this session (HTTP 429).")
        yield  # pragma: no cover

    provider = FacebookProvider()
    state = _DiscoveryState(options=ScanOptions())
    with (
        patch.object(provider, "_candidate_cookie_paths", return_value=[c1, c2]),
        patch.object(provider, "_warm_facebook_session", side_effect=fake_warm),
    ):
        with pytest.raises(FacebookSessionHaltedError):
            list(
                provider._iter_prioritized_facebook_cookies(
                    "https://www.facebook.com/user",
                    "https://www.facebook.com/user",
                    [c1, c2],
                    state=state,
                    cancel_event=threading.Event(),
                    warn=lambda _m: None,
                    runner=halting_runner,
                )
            )
    assert warmed_cookies == [c1]
    clear_facebook_session_guards()


def test_emit_video_ids_never_spawns_ytdlp_session() -> None:
    provider = FacebookProvider()
    ytdlp_flags: list[bool] = []

    def fake_single(
        video_url: str,
        extractor: Any,
        *,
        allow_ytdlp_fallback: bool = True,
        **kwargs: Any,
    ):
        _ = (video_url, extractor, kwargs)
        ytdlp_flags.append(allow_ytdlp_fallback)
        return []

    state = _DiscoveryState(options=ScanOptions())
    with patch.object(provider, "_extract_single_facebook_video", side_effect=fake_single):
        list(
            provider._emit_video_ids(
                ["100200300"],
                FakeExtractor({}),
                author_fallback="creator",
                cancel_event=threading.Event(),
                warn=lambda _m: None,
                state=state,
                seen_video_ids=set(),
            )
        )

    assert ytdlp_flags and all(flag is False for flag in ytdlp_flags)


def test_hydrate_chronological_dates_skips_bulk_and_runs_sequentially(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    from xakumedia.core.config import default_config
    from xakumedia.db.repository import MediaRepository
    from xakumedia.downloader.manager import DownloadManager

    monkeypatch.setattr(default_config, "chronological_date_naming", True)
    mgr = DownloadManager(repository=MediaRepository(tmp_path / "dl.db"))

    # >5 missing dates skips live Facebook probing completely
    bulk_items = [
        make_media_item(
            provider="gallerydl",
            source_url="https://www.facebook.com/user",
            media_url=f"https://scontent.example.com/{i}.jpg",
            media_type=MediaType.IMAGE,
            post_id=f"p{i}",
            post_url=f"https://www.facebook.com/photo/?fbid={i}",
        )
        for i in range(6)
    ]
    with patch(
        "xakumedia.providers.platforms.facebook.FacebookProvider._prepare_extractor"
    ) as prep_mock:
        mgr._hydrate_chronological_dates(bulk_items)
        assert prep_mock.call_count == 0

    # Small batch (<=5) prepares ONE single extractor and hydrates sequentially
    small_items = bulk_items[:3]
    seen_extractors: list[Any] = []
    shared_ex = object()

    with (
        patch(
            "xakumedia.providers.platforms.facebook.FacebookProvider._prepare_extractor",
            return_value=shared_ex,
        ) as prep_mock,
        patch(
            "xakumedia.providers.platforms.facebook.FacebookProvider.hydrate_media_timestamp",
            side_effect=lambda _it, *, extractor=None: seen_extractors.append(extractor),
        ),
    ):
        mgr._hydrate_chronological_dates(small_items)
    assert prep_mock.call_count == 1
    assert seen_extractors == [shared_ex, shared_ex, shared_ex]
