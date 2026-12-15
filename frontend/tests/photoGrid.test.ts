import assert from "node:assert/strict";
import test from "node:test";
import type { DiscoveredMediaItem } from "../../desktop/shared/types";
import type { PostWithScan } from "../src/components/bulk-scan/types";
import {
  avatarThumbFor,
  buildScanThumbnailCandidates,
  isAlbumImagePost,
  partitionImagePosts,
} from "../src/components/bulk-scan/utils";

function makeImageItem(id: string): DiscoveredMediaItem {
  return {
    id,
    media_type: "image",
    original_url: `https://cdn.example.com/${id}.jpg`,
    available_formats: [],
  };
}

function makeVideoItem(id: string): DiscoveredMediaItem {
  return {
    id,
    media_type: "video",
    original_url: `https://cdn.example.com/${id}.mp4`,
    available_formats: [],
  };
}

function makePost(
  id: string,
  provider: string,
  postUrl: string,
  mediaItems: DiscoveredMediaItem[]
): PostWithScan {
  return {
    id,
    _job_id: "job-1",
    provider,
    source_url: postUrl,
    post_url: postUrl,
    post_key: id,
    author: "creator",
    title: `Post ${id}`,
    media_items: mediaItems,
  };
}

test("partitionImagePosts groups standalone single photos across all platforms into one flat grid list while keeping albums separate", () => {
  const fbSingle = makePost("fb-1", "gallerydl", "https://www.facebook.com/photo/?fbid=1", [
    makeImageItem("fb-img-1"),
  ]);
  const igSingle = makePost("ig-1", "gallerydl", "https://www.instagram.com/p/AAA/", [
    makeImageItem("ig-img-1"),
  ]);
  const ttSingle = makePost("tt-1", "ytdlp", "https://www.tiktok.com/@u/photo/2", [
    makeImageItem("tt-img-1"),
  ]);
  const xSingle = makePost("x-1", "gallerydl", "https://x.com/u/status/3", [
    makeImageItem("x-img-1"),
  ]);
  const igCarousel = makePost("ig-carousel", "gallerydl", "https://www.instagram.com/p/BBB/", [
    makeImageItem("ig-c1"),
    makeImageItem("ig-c2"),
  ]);
  const xMulti = makePost("x-multi", "gallerydl", "https://x.com/u/status/4", [
    makeImageItem("x-m1"),
    makeImageItem("x-m2"),
    makeImageItem("x-m3"),
  ]);
  const fbAlbumSetSingle = makePost(
    "fb-album-1",
    "gallerydl",
    "https://www.facebook.com/media/set/?set=a.999&type=3",
    [makeImageItem("fb-a1")]
  );
  const videoOnly = makePost("vid-1", "ytdlp", "https://www.youtube.com/watch?v=1", [
    makeVideoItem("yt-v1"),
  ]);

  const posts = [
    fbSingle,
    igSingle,
    ttSingle,
    xSingle,
    igCarousel,
    xMulti,
    fbAlbumSetSingle,
    videoOnly,
  ];

  assert.equal(isAlbumImagePost(fbSingle), false);
  assert.equal(isAlbumImagePost(igCarousel), true);
  assert.equal(isAlbumImagePost(fbAlbumSetSingle), true);

  const { standalonePhotos, albumGroups } = partitionImagePosts(posts, "all");
  assert.deepEqual(
    standalonePhotos.map((entry) => entry.item.id),
    ["fb-img-1", "ig-img-1", "tt-img-1", "x-img-1"]
  );
  assert.deepEqual(
    albumGroups.map((group) => group.post.id),
    ["ig-carousel", "x-multi", "fb-album-1"]
  );
  assert.deepEqual(
    albumGroups[0].items.map((item) => item.id),
    ["ig-c1", "ig-c2"]
  );
});

test("partitionImagePosts respects video filter and itemMatchesView while preserving album identity", () => {
  const carousel = makePost("ig-carousel", "gallerydl", "https://www.instagram.com/p/CCC/", [
    makeImageItem("keep-me"),
    makeImageItem("hide-me"),
  ]);
  const standalone = makePost("x-single", "gallerydl", "https://x.com/u/status/9", [
    makeImageItem("single-keep"),
  ]);

  const videoResult = partitionImagePosts([carousel, standalone], "video");
  assert.equal(videoResult.standalonePhotos.length, 0);
  assert.equal(videoResult.albumGroups.length, 0);

  // Even when only 1 item inside a multi-image carousel matches the active view filter,
  // it remains part of its album group instead of leaking into standalone photos.
  const partialView = partitionImagePosts(
    [carousel, standalone],
    "image",
    (item) => item.id !== "hide-me"
  );
  assert.deepEqual(
    partialView.standalonePhotos.map((entry) => entry.item.id),
    ["single-keep"]
  );
  assert.deepEqual(
    partialView.albumGroups.map((group) => ({
      postId: group.post.id,
      itemIds: group.items.map((i) => i.id),
    })),
    [{ postId: "ig-carousel", itemIds: ["keep-me"] }]
  );
});

test("avatarThumbFor prefers the video or image thumbnail over default profile author_avatar", () => {
  const ttVideo: DiscoveredMediaItem = {
    id: "tt-vid-1",
    media_type: "video",
    original_url: "https://cdn.example.com/clip.mp4",
    thumbnail_url: "https://p16-sign-sg.tiktokcdn.com/tos-alisg-p-0037/video_cover.jpg",
    metadata_extra: {
      author_avatar: "https://p16-sign-sg.tiktokcdn.com/tos-alisg-avt-0068/default_pfp.jpg",
    },
    available_formats: [],
  };
  assert.equal(avatarThumbFor(ttVideo), ttVideo.thumbnail_url);

  const ttPhoto: DiscoveredMediaItem = {
    id: "tt-img-1",
    media_type: "image",
    original_url: "https://p16-sign-sg.tiktokcdn.com/tos-alisg-i-photomode/slide.jpg",
    thumbnail_url: null,
    metadata_extra: {
      author_avatar: "https://p16-sign-sg.tiktokcdn.com/tos-alisg-avt-0068/default_pfp.jpg",
    },
    available_formats: [],
  };
  assert.equal(avatarThumbFor(ttPhoto), ttPhoto.original_url);

  const fallbackOnly: DiscoveredMediaItem = {
    id: "tt-fallback",
    media_type: "video",
    original_url: "",
    thumbnail_url: null,
    metadata_extra: {
      author_avatar: "https://p16-sign-sg.tiktokcdn.com/tos-alisg-avt-0068/default_pfp.jpg",
    },
    available_formats: [],
  };
  assert.equal(
    avatarThumbFor(fallbackOnly),
    "https://p16-sign-sg.tiktokcdn.com/tos-alisg-avt-0068/default_pfp.jpg"
  );
});

test("buildScanThumbnailCandidates falls back from thumbnail_url to original_url & format URLs for photos", () => {
  const fbPhoto: DiscoveredMediaItem = {
    id: "fb-photo-1",
    media_type: "image",
    thumbnail_url: "https://scontent.xx.fbcdn.net/thumb.jpg",
    original_url: "https://scontent.xx.fbcdn.net/full.jpg",
    available_formats: [
      {
        format_id: "src",
        url: "https://scontent.xx.fbcdn.net/alt.jpg",
        http_headers: { Referer: "https://www.facebook.com/" },
      },
      {
        format_id: "thumb_dup",
        url: "https://scontent.xx.fbcdn.net/thumb.jpg",
      },
    ],
  };
  const cands = buildScanThumbnailCandidates(fbPhoto);
  assert.deepEqual(
    cands.map((c) => c.url),
    [
      "https://scontent.xx.fbcdn.net/thumb.jpg",
      "https://scontent.xx.fbcdn.net/full.jpg",
      "https://scontent.xx.fbcdn.net/alt.jpg",
    ]
  );
  assert.equal(cands[0].headers?.Referer, "https://www.facebook.com/");

  const vid: DiscoveredMediaItem = {
    id: "vid-1",
    media_type: "video",
    thumbnail_url: "https://cdn.example.com/poster.jpg",
    original_url: "https://cdn.example.com/video.mp4",
    available_formats: [{ format_id: "mp4", url: "https://cdn.example.com/stream.mp4" }],
  };
  assert.deepEqual(
    buildScanThumbnailCandidates(vid).map((c) => c.url),
    ["https://cdn.example.com/poster.jpg"]
  );
});
