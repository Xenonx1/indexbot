import unittest

from utils import (
    extract_hashtags,
    make_hashtags,
    make_meta,
    make_search_text,
    parse_query,
)


class HashtagSearchTests(unittest.TestCase):
    def test_explicit_hashtags_are_normalized_and_adjacent_tags_work(self):
        self.assertEqual(
            extract_hashtags("Title #Hindi#Action #Hindi"),
            ["hindi", "action"],
        )

    def test_auto_tags_are_bare_and_read_filename(self):
        tags = make_hashtags(
            "A movie caption",
            "Sample.2024.1080p.WEB-DL.x265.mkv",
            "Sample movie",
        )
        for tag in ("1080p", "webdl", "x265", "2024"):
            self.assertIn(tag, tags)
        self.assertTrue(all(not tag.startswith("#") for tag in tags))

    def test_all_caption_lines_and_filename_are_searchable(self):
        text = make_search_text(
            "First line",
            "Film_Name.1080p.mkv",
            ["hindi", "1080p"],
            "First line\nSecond secret line #Hindi",
        )
        tokens = text.split()
        for token in ("second", "secret", "film", "hindi"):
            self.assertIn(token, tokens)

    def test_untitled_video_gets_notitle_tag(self):
        title, _ = make_meta("", None)
        tags = make_hashtags("", None, title)
        self.assertEqual(title, "Untitled")
        self.assertIn("notitle", tags)

    def test_query_parsing_supports_adjacent_tags_and_prefix(self):
        self.assertEqual(
            parse_query("#Hindi#Action big buck*"),
            (["hindi", "action"], [("big", False), ("buck", True)]),
        )


if __name__ == "__main__":
    unittest.main()
