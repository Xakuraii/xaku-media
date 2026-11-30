"""Unit tests for sequential filename generation, gap compaction, and collision logic."""

from pathlib import Path

from xakumedia.models.media import MediaType
from xakumedia.utils.naming import (
    compact_sequence_numbers,
    extract_sequence_number,
    format_sequential_filename,
    get_next_sequence_number,
    resequence_chronological_files,
    sanitize_username,
)


def test_sanitize_username() -> None:
    assert sanitize_username("normal_user") == "normal_user"
    assert sanitize_username("bad:user/name*?test") == "bad_user_name_test"
    assert sanitize_username("..leading.and.trailing..") == "leading.and.trailing"
    assert sanitize_username("   whitespace   ") == "whitespace"
    assert sanitize_username("") == "media"
    assert sanitize_username(None) == "media"
    assert sanitize_username(":::***???") == "media"


def test_format_sequential_filename() -> None:
    assert (
        format_sequential_filename("xakuraii", MediaType.VIDEO, 1, "mp4")
        == "xakuraii-vdo-1.mp4"
    )
    assert (
        format_sequential_filename("xakuraii", MediaType.VIDEO, 25, "webm")
        == "xakuraii-vdo-25.webm"
    )

    assert (
        format_sequential_filename("photographer", MediaType.IMAGE, 7, ".jpg")
        == "photographer-img-7.jpg"
    )
    assert (
        format_sequential_filename("photographer", MediaType.IMAGE, 99, "PNG")
        == "photographer-img-99.png"
    )

    # Numbers are never truncated once they pass 999.
    assert (
        format_sequential_filename("creator", MediaType.VIDEO, 1000, "mkv")
        == "creator-vdo-1000.mkv"
    )
    assert (
        format_sequential_filename("creator", MediaType.IMAGE, 10500, "webp")
        == "creator-img-10500.webp"
    )


def test_extract_sequence_number() -> None:
    assert extract_sequence_number("xakuraii-vdo-1.mp4", "xakuraii", MediaType.VIDEO) == 1
    assert extract_sequence_number("xakuraii-img-42.jpg", "xakuraii", MediaType.IMAGE) == 42

    # A username that itself contains a hyphen still parses from the right.
    assert extract_sequence_number(
        "some-user-name-vdo-7.mp4", "some-user-name", MediaType.VIDEO
    ) == 7

    # Different user or prefix should return None
    assert extract_sequence_number("other-vdo-1.mp4", "xakuraii", MediaType.VIDEO) is None
    assert extract_sequence_number("xakuraii-img-1.jpg", "xakuraii", MediaType.VIDEO) is None
    assert extract_sequence_number("random_filename.mp4", "xakuraii", MediaType.VIDEO) is None


def test_get_next_sequence_number(tmp_path: Path) -> None:
    assert get_next_sequence_number(tmp_path, "artist", MediaType.VIDEO) == 1

    (tmp_path / "artist-vdo-1.mp4").touch()
    (tmp_path / "artist-vdo-2.webm").touch()
    assert get_next_sequence_number(tmp_path, "artist", MediaType.VIDEO) == 3

    (tmp_path / "artist-vdo-9.mp4").touch()
    assert get_next_sequence_number(tmp_path, "artist", MediaType.VIDEO) == 10

    # Videos and images have independent sequences.
    assert get_next_sequence_number(tmp_path, "artist", MediaType.IMAGE) == 1
    (tmp_path / "artist-img-1.jpg").touch()
    assert get_next_sequence_number(tmp_path, "artist", MediaType.IMAGE) == 2

    # Different usernames have independent sequences.
    assert get_next_sequence_number(tmp_path, "other_creator", MediaType.VIDEO) == 1


def test_compact_sequence_numbers_closes_gaps(tmp_path: Path) -> None:
    (tmp_path / "artist-vdo-1.mp4").touch()
    (tmp_path / "artist-vdo-3.mp4").touch()
    (tmp_path / "artist-vdo-7.mp4").touch()
    (tmp_path / "artist-img-1.jpg").touch()
    (tmp_path / "unrelated.mp4").touch()

    renamed = compact_sequence_numbers(tmp_path, "artist", MediaType.VIDEO)

    assert [new.name for _, new in renamed] == ["artist-vdo-2.mp4", "artist-vdo-3.mp4"]
    assert sorted(p.name for p in tmp_path.glob("artist-vdo-*.mp4")) == [
        "artist-vdo-1.mp4",
        "artist-vdo-2.mp4",
        "artist-vdo-3.mp4",
    ]
    # The image sequence and unrelated files are untouched.
    assert (tmp_path / "artist-img-1.jpg").exists()
    assert (tmp_path / "unrelated.mp4").exists()
    assert get_next_sequence_number(tmp_path, "artist", MediaType.VIDEO) == 4


def test_compact_sequence_numbers_is_a_noop_when_contiguous(tmp_path: Path) -> None:
    (tmp_path / "artist-vdo-1.mp4").touch()
    (tmp_path / "artist-vdo-2.mp4").touch()

    assert compact_sequence_numbers(tmp_path, "artist", MediaType.VIDEO) == []


def test_compact_sequence_numbers_handles_duplicates(tmp_path: Path) -> None:
    (tmp_path / "artist-img-1.jpg").touch()
    (tmp_path / "artist-img-1.png").touch()

    renamed = compact_sequence_numbers(tmp_path, "artist", MediaType.IMAGE)

    assert len(renamed) == 1
    assert sorted(p.name for p in tmp_path.glob("artist-img-*")) == [
        "artist-img-1.jpg",
        "artist-img-2.png",
    ]


def test_chronological_date_filename_and_retroactive_resequencing(tmp_path: Path) -> None:
    assert (
        format_sequential_filename("user", MediaType.IMAGE, 1, "jpg", "2026-05-15")
        == "user-img-1-2026-05-15.jpg"
    )
    assert extract_sequence_number("user-img-1-2026-05-15.jpg", "user", MediaType.IMAGE) == 1

    # Simulate downloading July & August posts first, then an older March post later
    f_jul = tmp_path / "user-img-1-2026-07-01.jpg"
    f_aug = tmp_path / "user-img-2-2026-08-15.jpg"
    f_mar = tmp_path / "user-img-3-2026-03-10.jpg"
    f_jul.write_bytes(b"jul")
    f_aug.write_bytes(b"aug")
    f_mar.write_bytes(b"mar")

    renamed = resequence_chronological_files(
        tmp_path,
        "user",
        MediaType.IMAGE,
        {
            f_mar.name: 1773100800.0,  # 2026-03-10
            f_jul.name: 1782864000.0,  # 2026-07-01
            f_aug.name: 1786752000.0,  # 2026-08-15
        },
    )
    assert len(renamed) == 3
    assert (tmp_path / "user-img-1-2026-03-10.jpg").read_bytes() == b"mar"
    assert (tmp_path / "user-img-2-2026-07-01.jpg").read_bytes() == b"jul"
    assert (tmp_path / "user-img-3-2026-08-15.jpg").read_bytes() == b"aug"


def test_download_manager_chronological_resequence_on_late_earlier_post(
    tmp_path: Path,
) -> None:
    from xakumedia.core.config import default_config
    from xakumedia.db.repository import MediaRepository
    from xakumedia.downloader.layout import destination_directory
    from xakumedia.downloader.manager import DownloadManager
    from xakumedia.models.media import MediaFormatInfo, MediaItem

    db_path = tmp_path / "chron.db"
    repo = MediaRepository(db_path)
    orig_dl_dir = default_config.download_dir
    orig_mode = default_config.chronological_date_naming
    default_config.download_dir = tmp_path / "downloads"
    default_config.chronological_date_naming = True
    try:
        mgr = DownloadManager(repository=repo, use_rust_worker=False)

        # Download a July post first, then a March post late into the same folder
        item_jul = MediaItem(
            id="chron-jul",
            source_url="https://example.com/u",
            original_url="https://cdn.example.com/jul.jpg",
            media_type=MediaType.IMAGE,
            author="chronuser",
            provider="facebook",
            provider_media_id="jul_1",
            available_formats=[
                MediaFormatInfo(
                    format_id="original",
                    container="jpg",
                    url="https://cdn.example.com/jul.jpg",
                )
            ],
            metadata_extra={"published_timestamp": 1782864000.0},  # 2026-07-01
        )
        item_mar = MediaItem(
            id="chron-mar",
            source_url="https://example.com/u",
            original_url="https://cdn.example.com/mar.jpg",
            media_type=MediaType.IMAGE,
            author="chronuser",
            provider="facebook",
            provider_media_id="mar_1",
            available_formats=[
                MediaFormatInfo(
                    format_id="original",
                    container="jpg",
                    url="https://cdn.example.com/mar.jpg",
                )
            ],
            metadata_extra={"published_timestamp": 1773100800.0},  # 2026-03-10
        )

        # Simulate completed first download (July -> seq 1)
        folder = destination_directory(item_jul)
        folder.mkdir(parents=True, exist_ok=True)
        jul_dest = folder / "chronuser-img-1-2026-07-01.jpg"
        jul_dest.write_bytes(b"jul")
        from xakumedia.downloader.library import record_download

        record_download(item_jul, jul_dest)

        # Now download older March post later and run _prepare_sequence_folder after record
        mar_dest = folder / "chronuser-img-2-2026-03-10.jpg"
        mar_dest.write_bytes(b"mar")
        record_download(item_mar, mar_dest)
        mapping = mgr._prepare_sequence_folder(folder, "chronuser", MediaType.IMAGE)

        assert mapping
        assert (folder / "chronuser-img-1-2026-03-10.jpg").read_bytes() == b"mar"
        assert (folder / "chronuser-img-2-2026-07-01.jpg").read_bytes() == b"jul"
    finally:
        default_config.download_dir = orig_dl_dir
        default_config.chronological_date_naming = orig_mode
