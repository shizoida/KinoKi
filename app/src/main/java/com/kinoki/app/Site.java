package com.kinoki.app;

import android.text.Html;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.URLEncoder;
import java.net.Proxy;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import okhttp3.Call;
import okhttp3.EventListener;
import okhttp3.OkHttpClient;
import okhttp3.Protocol;
import okhttp3.Request;
import okhttp3.Response;
import okio.BufferedSource;

/** Fetches and scrapes mykadri.tv: category listings and the player data embedded in each title's page. */
final class Site {

    static final String BASE_URL = "https://mykadri.tv";
    static final String USER_AGENT = "Mozilla/5.0 (Linux; Android 11; TV) AppleWebKit/537.36 (KHTML, like Gecko) "
            + "Chrome/120.0 Safari/537.36";

    private static final int CONNECT_TIMEOUT_MS = 10_000;
    private static final int READ_TIMEOUT_MS = 20_000;

    private static final FallbackDns DNS = new FallbackDns();

    /** Shared by page fetches, images and video playback, so all of them get the DNS fallback. */
    private static final OkHttpClient CLIENT = new OkHttpClient.Builder()
            .connectTimeout(CONNECT_TIMEOUT_MS, TimeUnit.MILLISECONDS)
            .readTimeout(READ_TIMEOUT_MS, TimeUnit.MILLISECONDS)
            .dns(DNS)
            .eventListener(new EventListener() {
                @Override
                public void connectFailed(Call call, InetSocketAddress address, Proxy proxy, Protocol protocol,
                                          IOException failure) {
                    DNS.markUnreachable(call.request().url().host());
                }
            })
            .build();

    private static final Pattern COMMENT = Pattern.compile("<!--.*?-->", Pattern.DOTALL);
    private static final Pattern CARD = Pattern.compile(
            "<a class=\"card-info\" href=\"([^\"]+)\"[^>]*>\\s*<h3 class=\"card-primary-title\">(.*?)</h3>",
            Pattern.DOTALL);
    private static final Pattern CARD_BLOCK = Pattern.compile(
            "<article class=\"card poster-card\">(.*?)</article>", Pattern.DOTALL);
    private static final Pattern SRCSET = Pattern.compile("srcset=\"([^\"]+)\"");
    private static final Pattern IMG_SRC = Pattern.compile("<img\\s[^>]*?src=\"([^\"]+)\"");
    private static final Pattern CARD_YEAR = Pattern.compile("card-poster-year\">([^<]*)<");
    private static final Pattern CARD_RATING = Pattern.compile("card-poster-rating\">([^<]*)<");
    private static final Pattern META_DESCRIPTION = Pattern.compile(
            "<meta name=\"description\" content=\"([^\"]*)\"");
    private static final Pattern OG_IMAGE = Pattern.compile("<meta property=\"og:image\" content=\"([^\"]+)\"");
    private static final Pattern POSTER_IMG = Pattern.compile(
            "class=\"fullstory-poster\">.*?<img\\s[^>]*?src=\"([^\"]+)\"", Pattern.DOTALL);
    /** The page's JSON-LD carries the genres as one comma-separated string, a few kilobytes into the head. */
    private static final Pattern GENRES = Pattern.compile("\"genre\"\\s*:\\s*\"([^\"]*)\"");
    /** The synopsis is in the page head and the poster a little further down, so only the start of the page is read. */
    private static final int HEAD_BYTES = 48 * 1024;
    /**
     * Old pages used movie-geo/series-geo; the current site uses dubleaudio for films and
     * series-geo/series-rus/series-eng for shows. Match any id and rank it separately.
     */
    private static final Pattern PANEL = Pattern.compile(
            "language-player-panel\"\\s+data-player-id=\"([^\"]+)\"");
    private static final Pattern MOVIE_JSON = Pattern.compile("\\bmovie:\\s*\\[");
    private static final Pattern SERIES_JSON = Pattern.compile("\\bplaylist:\\s*\\{");
    private static final Pattern GENRE_SELECT = Pattern.compile(
            "<select name=\"cat\"[^>]*>(.*?)</select>", Pattern.DOTALL);
    private static final Pattern GENRE_OPTION = Pattern.compile(
            "<option value=\"([^\"]+)\">([^<]*)</option>");
    private static final String FILTER_SUFFIX = "/sort=date/order=desc/";
    /** The first option of a genre list is "all movies / all anime", which is just the unfiltered category. */
    private static final String ALL_PREFIX = "ყველა";

    private static final String GEORGIAN_LABEL = "ქართ";

    private Site() {
    }

    static final class Title {
        final String name;
        final String url;
        /** Poster image, release year and rating as shown on the listing card; null when the card has none. */
        final String poster;
        final String year;
        final String rating;

        Title(String name, String url, String poster, String year, String rating) {
            this.name = name;
            this.url = url;
            this.poster = poster;
            this.year = year;
            this.rating = rating;
        }
    }

    static final class Episode {
        final String title;
        final String url;

        Episode(String title, String url) {
            this.title = title;
            this.url = url;
        }
    }

    static final class Season {
        final String name;
        final List<Episode> episodes;

        Season(String name, List<Episode> episodes) {
            this.name = name;
            this.episodes = episodes;
        }
    }

    /** A genre filter: {@code url} is a listing page (ending in '/') that paginates like a category. */
    static final class Genre {
        final String name;
        final String url;

        Genre(String name, String url) {
            this.name = name;
            this.url = url;
        }
    }

    /** What a title's page contains: either one movie stream or a list of seasons. Both empty if nothing playable. */
    static final class Item {
        String movieUrl;
        final List<Season> seasons = new ArrayList<>();
    }

    /**
     * Genres from the filter on a category page. Movie and series pages identify genres by numeric category id
     * (served through the filter plugin), anime pages by a plain sub-category path.
     */
    static List<Genre> parseGenres(String html) {
        List<Genre> genres = new ArrayList<>();
        Matcher select = GENRE_SELECT.matcher(COMMENT.matcher(html).replaceAll(""));
        if (!select.find()) {
            return genres;
        }
        Matcher option = GENRE_OPTION.matcher(select.group(1));
        while (option.find()) {
            String value = option.group(1);
            String name = plain(option.group(2));
            if (name.startsWith(ALL_PREFIX)) {
                continue;
            }
            String url = value.startsWith("/") ? BASE_URL + value : BASE_URL + "/f/cat=" + value + FILTER_SUFFIX;
            genres.add(new Genre(name, url));
        }
        return genres;
    }

    static String searchUrl(String query) throws IOException {
        return BASE_URL + "/?do=search&subaction=search&story=" + URLEncoder.encode(query, "UTF-8");
    }

    static OkHttpClient client() {
        return CLIENT;
    }

    /**
     * Runs a request, retrying once if it fails. A failed connection tells the DNS fallback to look the host up through
     * DNS-over-HTTPS too, so the second attempt can use addresses the first one did not have.
     */
    static Response execute(Request request) throws IOException {
        try {
            return CLIENT.newCall(request).execute();
        } catch (IOException first) {
            return CLIENT.newCall(request).execute();
        }
    }

    static String fetch(String url) throws IOException {
        Request request = new Request.Builder().url(url).header("User-Agent", USER_AGENT).build();
        try (Response response = execute(request)) {
            if (!response.isSuccessful() || response.body() == null) {
                throw new IOException("HTTP " + response.code());
            }
            return response.body().string();
        }
    }

    /** Extras from a title's own page: the synopsis, poster and genres. Any of them may be empty. */
    static final class Details {
        final String description;
        final String poster;
        final String genres;

        Details(String description, String poster, String genres) {
            this.description = description;
            this.poster = poster;
            this.genres = genres;
        }
    }

    /** Reads the synopsis, poster and genres from a title's page, downloading only the first part of it. */
    static Details fetchDetails(String url) throws IOException {
        Request request = new Request.Builder().url(url).header("User-Agent", USER_AGENT).build();
        try (Response response = execute(request)) {
            if (!response.isSuccessful() || response.body() == null) {
                throw new IOException("HTTP " + response.code());
            }
            BufferedSource source = response.body().source();
            source.request(HEAD_BYTES);
            String head = source.getBuffer().readUtf8(Math.min(source.getBuffer().size(), HEAD_BYTES));

            String description = firstGroup(META_DESCRIPTION, head);
            if (description != null) {
                description = plain(description);
            }
            String poster = firstGroup(POSTER_IMG, head);
            if (poster == null) {
                // The social-sharing image is a wide backdrop; ask TMDB for a thumbnail-sized version.
                poster = firstGroup(OG_IMAGE, head);
                if (poster != null) {
                    poster = poster.replace("/w1280/", "/w342/");
                }
            }
            String genres = firstGroup(GENRES, head);
            return new Details(description == null ? "" : description, resolveUrl(url, poster),
                    genres == null ? "" : genres);
        }
    }

    /**
     * Titles listed on a category or search page, with the poster, year and rating shown on each card. The site also
     * keeps old cards in HTML comments; those are ignored.
     */
    static List<Title> parseTitles(String html) {
        List<Title> titles = new ArrayList<>();
        String page = COMMENT.matcher(html).replaceAll("");
        Matcher blocks = CARD_BLOCK.matcher(page);
        while (blocks.find()) {
            String block = blocks.group(1);
            Matcher card = CARD.matcher(block);
            if (!card.find()) {
                continue;
            }
            String name = plain(card.group(2));
            titles.add(new Title(name,
                    resolveUrl(BASE_URL, card.group(1)),
                    resolveUrl(BASE_URL, posterUrl(block)),
                    firstGroup(CARD_YEAR, block),
                    firstGroup(CARD_RATING, block)));
        }
        if (titles.isEmpty()) {
            // Unfamiliar markup: still list the titles, just without the extras.
            Matcher matcher = CARD.matcher(page);
            while (matcher.find()) {
                String name = plain(matcher.group(2));
                titles.add(new Title(name, resolveUrl(BASE_URL, matcher.group(1)), null, null, null));
            }
        }
        return titles;
    }

    private static String plain(String value) {
        CharSequence decoded = Html.fromHtml(value, Html.FROM_HTML_MODE_LEGACY);
        return (decoded == null ? value : decoded.toString()).trim();
    }

    private static String firstGroup(Pattern pattern, String text) {
        Matcher matcher = pattern.matcher(text);
        if (!matcher.find()) {
            return null;
        }
        String value = matcher.group(1).trim();
        return value.isEmpty() ? null : value;
    }

    /** Turns site-relative links into absolute ones, leaving already absolute URLs untouched. */
    private static String resolveUrl(String base, String value) {
        if (value == null) {
            return null;
        }
        String url = value.trim();
        if (url.isEmpty()) {
            return null;
        }
        if (url.startsWith("//")) {
            return "https:" + url;
        }
        if (url.startsWith("http://") || url.startsWith("https://")) {
            return url;
        }
        if (url.startsWith("/")) {
            return BASE_URL + url;
        }
        int slash = base == null ? -1 : base.lastIndexOf('/');
        String folder = slash >= 0 ? base.substring(0, slash + 1) : BASE_URL + "/";
        return folder + url;
    }

    /** The first candidate in srcset, or the plain src when srcset is absent. */
    private static String posterUrl(String block) {
        String srcset = firstGroup(SRCSET, block);
        if (srcset != null) {
            String[] candidates = srcset.split(",", 2);
            String[] first = candidates[0].trim().split("\\s+", 2);
            if (!first[0].isEmpty()) {
                return first[0];
            }
        }
        return firstGroup(IMG_SRC, block);
    }

    static Item parseItem(String html) throws JSONException {
        Item item = new Item();
        String page = COMMENT.matcher(html).replaceAll("");

        // Split the page into player panels (dubleaudio, movie-rus, series-geo, ...) and take the
        // preferred one that has data. Georgian/dubbed panels come first.
        List<int[]> panels = new ArrayList<>();
        List<String> panelIds = new ArrayList<>();
        Matcher panel = PANEL.matcher(page);
        while (panel.find()) {
            panels.add(new int[]{panel.end(), page.length()});
            panelIds.add(panel.group(1));
            if (panels.size() > 1) {
                panels.get(panels.size() - 2)[1] = panel.start();
            }
        }
        List<Integer> order = new ArrayList<>();
        for (int i = 0; i < panels.size(); i++) {
            order.add(i);
        }
        Collections.sort(order, (a, b) -> Integer.compare(languageRank(panelIds.get(a)), languageRank(panelIds.get(b))));

        for (int index : order) {
            String panelId = panelIds.get(index).toLowerCase(Locale.US);
            int[] bounds = panels.get(index);
            String segment = page.substring(bounds[0], bounds[1]);
            if (panelId.contains("series")) {
                if (fillSeries(item, segment)) {
                    return item;
                }
            } else if (fillMovie(item, segment)) {
                return item;
            }
        }
        return item;
    }

    /** Georgian and the current dubleaudio panel first, then Russian, then English. */
    private static int languageRank(String panelId) {
        String id = panelId.toLowerCase(Locale.US);
        if (id.contains("geo") || id.contains("duble")) {
            return 0;
        }
        if (id.contains("rus")) {
            return 1;
        }
        if (id.contains("eng")) {
            return 2;
        }
        return 0;
    }

    private static boolean fillMovie(Item item, String segment) throws JSONException {
        Matcher movie = MOVIE_JSON.matcher(segment);
        if (movie.find()) {
            String url = firstSourceUrl(new JSONArray(extractBalanced(segment, movie.end() - 1)));
            if (url != null) {
                item.movieUrl = url;
                return true;
            }
        }
        // Current film pages present the dubbing options as a one-season playlist.
        JSONObject playlist = playlist(segment);
        if (playlist == null) {
            return false;
        }
        for (String key : sortedKeys(playlist)) {
            JSONArray entries = playlist.optJSONArray(key);
            if (entries == null) {
                continue;
            }
            for (int i = 0; i < entries.length(); i++) {
                JSONObject entry = entries.getJSONObject(i);
                String url = firstSourceUrl(entry.optJSONArray("languages"));
                if (url != null) {
                    item.movieUrl = url;
                    return true;
                }
            }
        }
        return false;
    }

    private static boolean fillSeries(Item item, String segment) throws JSONException {
        JSONObject playlist = playlist(segment);
        if (playlist == null) {
            return false;
        }
        for (String key : sortedKeys(playlist)) {
            JSONArray entries = playlist.optJSONArray(key);
            if (entries == null) {
                continue;
            }
            List<Episode> episodes = new ArrayList<>();
            for (int i = 0; i < entries.length(); i++) {
                JSONObject episode = entries.getJSONObject(i);
                String url = firstSourceUrl(episode.optJSONArray("languages"));
                if (url != null) {
                    episodes.add(new Episode(episode.optString("title", String.valueOf(i + 1)), url));
                }
            }
            if (!episodes.isEmpty()) {
                item.seasons.add(new Season(key, episodes));
            }
        }
        return !item.seasons.isEmpty();
    }

    private static JSONObject playlist(String segment) {
        Matcher series = SERIES_JSON.matcher(segment);
        if (!series.find()) {
            return null;
        }
        try {
            return new JSONObject(extractBalanced(segment, series.end() - 1));
        } catch (JSONException error) {
            return null;
        }
    }

    private static List<String> sortedKeys(JSONObject object) {
        List<String> keys = new ArrayList<>();
        for (Iterator<String> it = object.keys(); it.hasNext(); ) {
            keys.add(it.next());
        }
        Collections.sort(keys, (a, b) -> {
            try {
                return Integer.compare(Integer.parseInt(a), Integer.parseInt(b));
            } catch (NumberFormatException error) {
                return a.compareTo(b);
            }
        });
        return keys;
    }

    /** First stream URL, preferring the Georgian-labelled entry when the list has several languages. */
    private static String firstSourceUrl(JSONArray languages) throws JSONException {
        if (languages == null) {
            return null;
        }
        JSONObject chosen = null;
        for (int i = 0; i < languages.length(); i++) {
            JSONObject language = languages.getJSONObject(i);
            JSONArray sources = language.optJSONArray("sources");
            if (sources == null || sources.length() == 0) {
                continue;
            }
            if (chosen == null) {
                chosen = language;
            }
            if (language.optString("label").contains(GEORGIAN_LABEL)) {
                chosen = language;
                break;
            }
        }
        if (chosen == null) {
            return null;
        }
        String file = chosen.getJSONArray("sources").getJSONObject(0).optString("file", "");
        return file.isEmpty() ? null : file;
    }

    /** Returns the JSON array/object that starts at {@code start}, skipping brackets inside string literals. */
    private static String extractBalanced(String text, int start) {
        char open = text.charAt(start);
        char close = open == '[' ? ']' : '}';
        int depth = 0;
        boolean inString = false;
        boolean escaped = false;
        for (int i = start; i < text.length(); i++) {
            char c = text.charAt(i);
            if (inString) {
                if (escaped) {
                    escaped = false;
                } else if (c == '\\') {
                    escaped = true;
                } else if (c == '"') {
                    inString = false;
                }
            } else if (c == '"') {
                inString = true;
            } else if (c == open) {
                depth++;
            } else if (c == close && --depth == 0) {
                return text.substring(start, i + 1);
            }
        }
        return text.substring(start);
    }
}
