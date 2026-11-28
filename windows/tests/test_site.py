"""Parsing tests with small copies of both the old and the current site markup."""

import unittest
from unittest.mock import patch

from kinoki import site

LISTING = """
<article class="card poster-card">
  <a class="card-info" href="/123-test-film.html"><h3 class="card-primary-title">ტესტი &amp; ფილმი</h3></a>
  <img src="/thumbs/test.jpg" srcset="/thumbs/test.jpg 1x, /thumbs/test2.jpg 2x">
  <div class="card-poster-year">2024</div><div class="card-poster-rating">7.9</div>
</article>
<!-- <article class="card poster-card"><a class="card-info" href="/stale.html">
     <h3 class="card-primary-title">ძველი</h3></a></article> -->
"""

GENRES = """
<select name="cat"><option value="ყველა">ყველა</option>
<option value="/f/cat=drama/">დრამა</option><option value="/f/cat=comedy/">კომედია</option></select>
"""

OLD_MOVIE = """
<div class="language-player-panel" data-player-id="movie-geo">
  movie: [{"label":"ქართული","sources":[{"file":"https://cdn/old.m3u8"}]}];
</div>
<div class="language-player-panel" data-player-id="movie-rus">
  movie: [{"label":"Русский","sources":[{"file":"https://cdn/ru.m3u8"}]}];
</div>
"""

NEW_MOVIE = """
<div class="language-player-panel" data-player-id="dubleaudio">
  playlist: {"1":[{"title":"ფილმი","languages":[
    {"label":"ჩვენი გახმოვანება","sources":[{"file":"https://cdn/new.m3u8"}]},
    {"label":"Dub","sources":[{"file":"https://cdn/dub.m3u8"}]}]}]};
</div>
<div class="language-player-panel" data-player-id="movie-rus">
  playlist: {"1":[{"title":"ფილმი","languages":[
    {"label":"Русский","sources":[{"file":"https://cdn/ru.m3u8"}]}]}]};
</div>
"""

LAZY_MOVIE = """
<div class="language-player-panel" data-player-id="movie-geo">
  movie: [{"_lazyMovie":"token-geo"}];
</div>
<div class="language-player-panel" data-player-id="movie-rus">
  movie: [{"label":"Русский","sources":[{"file":"https://cdn/ru.m3u8"}]}];
</div>
"""

LAZY_SERIES = """
<div class="language-player-panel" data-player-id="series-geo">
  playlist: {"1":[{"title":"სერია 1","languages":[],"_lazyEpisode":"token-e1"},
                 {"title":"სერია 2","languages":[],"_lazyEpisode":"token-e2"}]};
</div>
"""

SERIES = """
<div class="language-player-panel" data-player-id="series-geo">
  playlist: {"2":[{"title":"სერია 1","languages":[{"label":"ქართული",
    "sources":[{"file":"https://cdn/s2e1.m3u8"}]}]}],
    "1":[{"title":"სერია 1","languages":[{"label":"ქართული",
    "sources":[{"file":"https://cdn/s1e1.m3u8"}]}]},
        {"title":"სერია 2","languages":[{"label":"ქართული",
    "sources":[{"file":"https://cdn/s1e2.m3u8"}]}]}]};
</div>
<div class="language-player-panel" data-player-id="series-rus">
  playlist: {"1":[{"title":"Серия 1","languages":[{"label":"Русский",
    "sources":[{"file":"https://cdn/ru.m3u8"}]}]}]};
</div>
"""


class SiteTest(unittest.TestCase):
    def test_titles_skip_comments_and_read_extras(self):
        titles = site.parse_titles(LISTING)
        self.assertEqual(len(titles), 1)
        title = titles[0]
        self.assertEqual(title.name, "ტესტი & ფილმი")
        self.assertEqual(title.url, "https://mykadri.ai/123-test-film.html")
        self.assertEqual(title.poster, "https://mykadri.ai/thumbs/test.jpg")
        self.assertEqual(title.year, "2024")
        self.assertEqual(title.rating, "7.9")

    def test_genres(self):
        genres = site.parse_genres(GENRES)
        self.assertEqual([genre.name for genre in genres], ["დრამა", "კომედია"])
        self.assertEqual(genres[0].url, "https://mykadri.ai/f/cat=drama/")

    def test_search_url_encodes_georgian(self):
        self.assertIn("%E1%83%A1", site.search_url("სერიალი"))

    def test_old_movie_markup(self):
        item = site.parse_item(OLD_MOVIE)
        self.assertEqual(item.movie_url, "https://cdn/old.m3u8")
        self.assertEqual(item.seasons, [])

    def test_new_movie_markup_prefers_georgian_track(self):
        item = site.parse_item(NEW_MOVIE)
        self.assertEqual(item.movie_url, "https://cdn/new.m3u8")
        self.assertEqual(item.seasons, [])

    def test_lazy_movie_token_is_resolved(self):
        languages = [{"label": "ქართული", "sources": [{"file": "https://cdn/lazy.m3u8"}]}]
        with patch.object(site, "_request_languages", return_value=languages) as request:
            item = site.parse_item(LAZY_MOVIE)
        self.assertEqual(item.movie_url, "https://cdn/lazy.m3u8")
        request.assert_called_once_with("token-geo")

    def test_lazy_series_tokens_are_resolved(self):
        languages = {
            "token-e1": [{"label": "ქართული", "sources": [{"file": "https://cdn/e1.m3u8"}]}],
            "token-e2": [{"label": "ქართული", "sources": [{"file": "https://cdn/e2.m3u8"}]}],
        }
        with patch.object(site, "_request_languages", side_effect=languages.get) as request:
            item = site.parse_item(LAZY_SERIES)
        self.assertEqual([episode.url for episode in item.seasons[0].episodes],
                         ["https://cdn/e1.m3u8", "https://cdn/e2.m3u8"])
        self.assertEqual(request.call_count, 2)

    def test_series_markup_sorts_seasons_numerically(self):
        item = site.parse_item(SERIES)
        self.assertIsNone(item.movie_url)
        self.assertEqual([season.name for season in item.seasons], ["1", "2"])
        self.assertEqual([episode.title for episode in item.seasons[0].episodes], ["სერია 1", "სერია 2"])
        self.assertEqual(item.seasons[1].episodes[0].url, "https://cdn/s2e1.m3u8")

    def test_balanced_json_with_braces_inside_strings(self):
        text = 'x = {"a":"}", "b":[1,2]} tail'
        self.assertEqual(site._extract_balanced(text, 4), '{"a":"}", "b":[1,2]}')

    def test_first_source_url_falls_back_without_georgian(self):
        self.assertEqual(
            site._first_source_url([{"label": "EN", "sources": [{"file": "u"}]}]), "u"
        )
        self.assertIsNone(site._first_source_url([]))


if __name__ == "__main__":
    unittest.main()
