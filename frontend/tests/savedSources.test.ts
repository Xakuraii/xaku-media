import assert from "node:assert/strict";
import test from "node:test";
import type { SavedSourceRecord, SourceCollectionRecord } from "../../desktop/shared/types";
import type { PostWithScan } from "../src/components/bulk-scan/types";
import {
  canonicalAlbumKey,
  chooseFormat,
  decodeNonAsciiUri,
  decodePercentText,
  formatScanSourceLabel,
  isAlbumSourceUrl,
  platformLabelForUrl,
  sanitizeAlbumFolderName,
  suggestAlbumFolderName,
} from "../src/components/bulk-scan/utils";
import {
  buildCollectionTree,
  buildCollectionViews,
  classifySourcePlatform,
  formatSourceAuthorHandle,
  getCollectionBreadcrumb,
  getCollectionColorPreset,
  getEligibleSubfolderOptions,
  getInvalidParentIds,
  groupSourcesByPlatform,
} from "../src/components/savedSourcesUtils";

const makeSource = (
  id: string,
  url: string,
  platform?: string | null,
  isFavorite = false
): SavedSourceRecord => ({
  id,
  url,
  title: id,
  platform: platform ?? null,
  tags: [],
  is_favorite: isFavorite,
  last_item_count: 0,
  created_at: "2026-12-03T00:00:00Z",
  updated_at: "2026-12-03T00:00:00Z",
});

test("groupSourcesByPlatform separates sources cleanly by platform order", () => {
  const sources = [
    makeSource("yt1", "https://www.youtube.com/@chan", "Youtube", true),
    makeSource("fb1", "https://www.facebook.com/100065861130788", "Facebook", true),
    makeSource("tt1", "https://www.tiktok.com/@creator", "Tiktok", true),
    makeSource("ig1", "https://www.instagram.com/art/", "Instagram", false),
    makeSource("ot1", "https://example.org/gallery", null, false),
  ];

  assert.equal(classifySourcePlatform(sources[1]), "facebook");
  const groups = groupSourcesByPlatform(sources);
  assert.deepEqual(
    groups.map((g) => [g.platform, g.sources.map((s) => s.id)]),
    [
      ["facebook", ["fb1"]],
      ["instagram", ["ig1"]],
      ["tiktok", ["tt1"]],
      ["youtube", ["yt1"]],
      ["others", ["ot1"]],
    ]
  );
});

test("formatSourceAuthorHandle displays numeric IDs cleanly without leading @", () => {
  assert.equal(formatSourceAuthorHandle("100065861130788"), "ID: 100065861130788");
  assert.equal(formatSourceAuthorHandle("@alice"), "@alice");
  assert.equal(formatSourceAuthorHandle("bob"), "@bob");
  assert.equal(formatSourceAuthorHandle(null), null);
});

test("formatScanSourceLabel shows creator name or ID instead of bare platform domain", () => {
  assert.equal(
    formatScanSourceLabel("https://www.tiktok.com/@nich1246"),
    "@nich1246"
  );
  assert.equal(
    formatScanSourceLabel("https://www.facebook.com/profile.php?id=100065861130788"),
    "ID: 100065861130788"
  );
  assert.equal(
    formatScanSourceLabel("https://www.facebook.com/somnang.votey.3", {
      savedTitle: "Pich Votey",
    }),
    "Pich Votey"
  );
  const discoveredPost = {
    author: "Real Creator",
    media_items: [],
  } as unknown as PostWithScan;
  assert.equal(
    formatScanSourceLabel("https://www.facebook.com/profile.php?id=100065861130788", {
      posts: [discoveredPost],
    }),
    "Real Creator"
  );
});

test("decodes international handles and URLs across Chinese and other scripts", () => {
  const cnUrl = "https://www.youtube.com/@%E4%B8%AD%E6%96%87%E9%A2%91%E9%81%93/videos";
  assert.equal(decodeNonAsciiUri(cnUrl), "https://www.youtube.com/@中文频道/videos");
  assert.equal(
    decodeNonAsciiUri("https://example.com/a%2Fb?q=1%202&name=%E6%97%A5%E6%9C%AC%E8%AA%9E"),
    "https://example.com/a%2Fb?q=1%202&name=日本語"
  );
  assert.equal(decodePercentText("@%ED%95%9C%EA%B5%AD%EC%96%B4"), "@한국어");
  assert.equal(formatScanSourceLabel(cnUrl), "@中文频道");
  assert.equal(formatSourceAuthorHandle("%E1%9E%81%E1%9F%92%E1%9E%98%E1%9F%82%E1%9E%9A"), "@ខ្មែរ");
});

test("chooseFormat avoids HLS playlist manifests when direct streams exist", () => {
  const picked = chooseFormat(
    {
      id: "yt-short",
      source_url: "https://www.youtube.com/shorts/abc",
      media_type: "video",
      original_url: "https://www.youtube.com/shorts/abc",
      available_formats: [
        {
          format_id: "614",
          container: "mp4",
          resolution: "1080p",
          video_codec: "vp09.00.40.08",
          height: 1080,
          width: 1920,
          is_direct_stream: false,
          requires_merge: true,
          url: "https://manifest.googlevideo.com/api/manifest/hls_playlist/expire/123",
        },
        {
          format_id: "137",
          container: "mp4",
          resolution: "1080p",
          video_codec: "avc1.640028",
          height: 1080,
          width: 1920,
          filesize_bytes: 5000000,
          is_direct_stream: false,
          requires_merge: true,
          url: "https://rr3.googlevideo.com/videoplayback?itag=137",
        },
      ],
    },
    "1080p"
  );
  assert.equal(picked?.format_id, "137");
});

test("chooseFormat selects highest progressive MP4 when codec metadata is null", () => {
  const picked = chooseFormat(
    {
      id: "ph-vid",
      source_url: "https://www.pornhub.com/view_video.php?viewkey=abc",
      media_type: "video",
      original_url: "https://cdn.example.com/1080p.mp4",
      available_formats: [
        {
          format_id: "720p",
          container: "mp4",
          resolution: "720p",
          height: 720,
          is_direct_stream: true,
          requires_merge: false,
          url: "https://cdn.example.com/720p.mp4",
        },
        {
          format_id: "1080p",
          container: "mp4",
          resolution: "1080p",
          height: 1080,
          is_direct_stream: true,
          requires_merge: false,
          url: "https://cdn.example.com/1080p.mp4",
        },
        {
          format_id: "hls-3330",
          container: "mp4",
          resolution: "1080p",
          video_codec: "avc1.640028",
          audio_codec: "mp4a.40.2",
          height: 1080,
          is_direct_stream: true,
          requires_merge: false,
          url: "https://cdn.example.com/index.m3u8",
        },
      ],
    },
    "best"
  );
  assert.equal(picked?.format_id, "1080p");
});

test("buildCollectionViews groups cross-platform creators and filters favorites cleanly", () => {
  const s1 = makeSource("tt1", "https://www.tiktok.com/@gamer1", "Tiktok", true);
  const s2 = makeSource("yt1", "https://www.youtube.com/@gamer2", "Youtube", false);
  const s3 = makeSource("ig1", "https://www.instagram.com/artist1/", "Instagram", true);

  const cols: SourceCollectionRecord[] = [
    {
      id: "col-gaming",
      name: "Gaming Squad",
      color: "emerald",
      source_ids: [s1.id, s2.id],
      member_count: 2,
      favorite_count: 1,
      created_at: "2026-12-13T00:00:00Z",
      updated_at: "2026-12-13T00:00:00Z",
    },
    {
      id: "col-art",
      name: "Art Illustrators",
      color: "violet",
      source_ids: [s3.id],
      member_count: 1,
      favorite_count: 1,
      created_at: "2026-12-13T00:00:00Z",
      updated_at: "2026-12-13T00:00:00Z",
    },
  ];

  const savedViews = buildCollectionViews(cols, [s1, s2, s3], { favoritesOnly: false });
  assert.equal(savedViews.length, 2);
  assert.deepEqual(
    savedViews[0].members.map((m) => m.id),
    ["tt1", "yt1"]
  );
  assert.deepEqual(savedViews[0].platforms, ["tiktok", "youtube"]);

  const favViews = buildCollectionViews(cols, [s1, s3], { favoritesOnly: true });
  assert.deepEqual(
    favViews[0].favoriteMembers.map((m) => m.id),
    ["tt1"]
  );

  // Searching collection name reveals its members cleanly
  const searchMatch = buildCollectionViews(cols, [s1, s2, s3], {
    favoritesOnly: false,
    searchQuery: "gaming",
  });
  assert.equal(searchMatch.length, 1);
  assert.equal(searchMatch[0].collection.id, "col-gaming");
  assert.equal(getCollectionColorPreset("unknown-color").id, "amber");
});

test("buildCollectionTree keeps root folders compact and nests subfolders cleanly", () => {
  const favInChild = makeSource("tt1", "https://www.tiktok.com/@cos_sub", "Tiktok", true);
  const nonFavRoot = makeSource("yt1", "https://www.youtube.com/@root_only", "Youtube", false);

  const rootCol: SourceCollectionRecord = {
    id: "col-root",
    name: "Reference Root",
    color: "amber",
    parent_id: null,
    source_ids: [nonFavRoot.id],
    member_count: 1,
    favorite_count: 0,
    created_at: "2026-12-14T00:00:00Z",
    updated_at: "2026-12-14T00:00:00Z",
  };
  const subCol: SourceCollectionRecord = {
    id: "col-sub",
    name: "Cosplay TikTok",
    color: "rose",
    parent_id: "col-root",
    source_ids: [favInChild.id],
    member_count: 1,
    favorite_count: 1,
    created_at: "2026-12-14T00:00:00Z",
    updated_at: "2026-12-14T00:00:00Z",
  };

  const savedTree = buildCollectionTree([rootCol, subCol], [favInChild, nonFavRoot], {
    favoritesOnly: false,
  });
  assert.equal(savedTree.roots.length, 1);
  assert.equal(savedTree.roots[0].subfolderCount, 1);
  assert.deepEqual(
    savedTree.roots[0].treeMembers.map((m) => m.id),
    ["yt1", "tt1"]
  );

  // Favorites mode keeps parent root visible when nested subfolder contains favorite creators
  const favTree = buildCollectionTree([rootCol, subCol], [favInChild], {
    favoritesOnly: true,
  });
  assert.equal(favTree.roots.length, 1);
  assert.deepEqual(
    favTree.roots[0].treeFavoriteMembers.map((m) => m.id),
    ["tt1"]
  );

  // Cycle protection & breadcrumb helpers
  const invalidParents = getInvalidParentIds("col-root", [rootCol, subCol]);
  assert.deepEqual(Array.from(invalidParents).sort(), ["col-root", "col-sub"]);
  const map = new Map([
    [rootCol.id, rootCol],
    [subCol.id, subCol],
  ]);
  assert.deepEqual(
    getCollectionBreadcrumb("col-sub", map).map((c) => c.name),
    ["Reference Root", "Cosplay TikTok"]
  );

  // Eligible subfolder picker excludes self/ancestors and shows root folders first
  const otherRoot: SourceCollectionRecord = {
    ...rootCol,
    id: "col-other",
    name: "Friends",
    parent_id: null,
    source_ids: [],
  };
  const opts = getEligibleSubfolderOptions([rootCol, subCol, otherRoot], {
    editingId: "col-root",
  });
  assert.deepEqual(
    opts.map((o) => [o.collection.id, o.currentParentName]),
    [
      ["col-other", null],
      ["col-sub", "Reference Root"],
    ]
  );
});

test("album source detection, canonical keys, and folder sanitization behave cleanly", () => {
  const urlA = "https://sexy.pixibb.com/dongeuran-arrest-restraint-189-photos/";
  const urlB = "https://sexy.pixibb.com/dongeuran-party-256-photos/";

  assert.notEqual(canonicalAlbumKey(urlA), canonicalAlbumKey(urlB));
  assert.equal(
    canonicalAlbumKey(urlA),
    "https://sexy.pixibb.com/dongeuran-arrest-restraint-189-photos"
  );
  assert.notEqual(
    canonicalAlbumKey("https://www.facebook.com/media/set/?set=a.111"),
    canonicalAlbumKey("https://www.facebook.com/media/set/?set=a.222")
  );

  // Generic web galleries and platform album URLs prompt for album destination
  assert.equal(
    isAlbumSourceUrl(urlA, [
      {
        id: "1",
        source_url: urlA,
        media_type: "image",
        original_url: "https://cdn.example.com/1.jpg",
        available_formats: [],
        metadata_extra: { extractor: "web" },
      },
    ]),
    true
  );
  assert.equal(isAlbumSourceUrl("https://www.facebook.com/media/set/?set=a.111"), true);
  assert.equal(isAlbumSourceUrl("https://www.facebook.com/media/set/?set=pcb.222"), true);
  assert.equal(isAlbumSourceUrl("https://www.facebook.com/user/posts/999"), true);
  assert.equal(
    isAlbumSourceUrl("https://www.facebook.com/permalink.php?story_fbid=101&id=9"),
    true
  );
  assert.equal(isAlbumSourceUrl("https://www.instagram.com/p/C12345/"), true);
  assert.equal(isAlbumSourceUrl("https://www.instagram.com/stories/highlights/12345/"), true);
  assert.equal(isAlbumSourceUrl("https://www.tiktok.com/@creator/playlist/mix-123"), true);
  assert.equal(isAlbumSourceUrl("https://www.tiktok.com/@creator/collection/fav-456"), true);
  assert.equal(isAlbumSourceUrl("https://www.tiktok.com/@creator/photo/789"), true);
  assert.equal(isAlbumSourceUrl("https://x.com/i/lists/123456"), true);
  assert.equal(
    isAlbumSourceUrl("https://x.com/creator/status/123", [
      { id: "1", source_url: "https://x.com/creator/status/123", media_type: "image", original_url: "https://a", available_formats: [] },
      { id: "2", source_url: "https://x.com/creator/status/123", media_type: "image", original_url: "https://b", available_formats: [] },
    ]),
    true
  );
  assert.equal(isAlbumSourceUrl("https://www.youtube.com/playlist?list=PL123"), true);
  assert.equal(isAlbumSourceUrl("https://imgur.com/a/abc123"), true);

  // Distinct platform labels use exact hostnames (xvideos.com must be Others, not X)
  assert.equal(platformLabelForUrl("https://www.facebook.com/media/set/?set=a.111"), "Facebook");
  assert.equal(platformLabelForUrl("https://www.instagram.com/p/C12345/"), "Instagram");
  assert.equal(platformLabelForUrl("https://www.tiktok.com/@creator/playlist/mix-123"), "Tiktok");
  assert.equal(platformLabelForUrl("https://x.com/i/lists/123456"), "X");
  assert.equal(platformLabelForUrl("https://www.youtube.com/playlist?list=PL123"), "Youtube");
  assert.equal(platformLabelForUrl("https://www.xvideos.com/video.123/test"), "Others");

  // Direct creator profiles and single videos do not prompt
  assert.equal(isAlbumSourceUrl("https://www.youtube.com/@creator"), false);
  assert.equal(isAlbumSourceUrl("https://www.tiktok.com/@creator"), false);
  assert.equal(isAlbumSourceUrl("https://www.tiktok.com/@creator/video/123"), false);
  assert.equal(isAlbumSourceUrl("https://x.com/creator"), false);
  assert.equal(isAlbumSourceUrl("https://www.instagram.com/creator/"), false);
  assert.equal(isAlbumSourceUrl("https://www.facebook.com/creator"), false);
  assert.equal(
    isAlbumSourceUrl("https://picazor.com/en/h___rvn", [
      {
        id: "1",
        source_url: "https://picazor.com/en/h___rvn",
        media_type: "video",
        original_url: "https://picazor.com/uploads/clip.mp4",
        available_formats: [],
        metadata_extra: { extractor: "web" },
      },
    ]),
    false
  );
  assert.equal(
    isAlbumSourceUrl("https://example.com/model/creator-name", [
      {
        id: "1",
        source_url: "https://example.com/model/creator-name",
        media_type: "image",
        original_url: "https://cdn.example.com/1.jpg",
        available_formats: [],
        metadata_extra: { extractor: "web" },
      },
    ]),
    false
  );
  assert.equal(
    isAlbumSourceUrl("https://example.com/user/alice", [
      {
        id: "1",
        source_url: "https://example.com/user/alice",
        media_type: "image",
        original_url: "https://cdn.example.com/1.jpg",
        available_formats: [],
        metadata_extra: { extractor: "web" },
      },
    ]),
    false
  );
  assert.equal(
    isAlbumSourceUrl("https://x.com/creator/status/123", [
      { id: "1", source_url: "https://x.com/creator/status/123", media_type: "image", original_url: "https://a", available_formats: [] },
    ]),
    false
  );

  // Windows-safe folder name handling and reserved-name rejection
  assert.equal(suggestAlbumFolderName(urlB), "dongeuran party 256 photos");
  assert.equal(suggestAlbumFolderName(urlB, "Party: 256 Photos?"), "Party_ 256 Photos_");
  assert.equal(sanitizeAlbumFolderName("Images"), "");
  assert.equal(sanitizeAlbumFolderName("Collections"), "");
  assert.equal(sanitizeAlbumFolderName(".."), "");
});
