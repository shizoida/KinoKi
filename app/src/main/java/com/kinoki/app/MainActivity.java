package com.kinoki.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.graphics.drawable.Drawable;
import android.os.Bundle;
import android.text.InputType;
import android.text.Spannable;
import android.text.SpannableString;
import android.text.TextUtils;
import android.text.style.ForegroundColorSpan;
import android.text.style.ImageSpan;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.InputMethodManager;
import android.widget.AbsListView;
import android.widget.BaseAdapter;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.TextView;
import android.widget.Toast;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadLocalRandom;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Plain-text browser: a category tab row and a list of titles. OK on a movie plays it; OK on a series expands it into
 * seasons and episodes in place.
 */
public class MainActivity extends Activity {

    /** Name, listing path, and whether the category has a genre filter ("true"/"false"). */
    private static final String[][] CATEGORIES = {
            {"ფავორიტები", "", "false"},
            {"ბოლოს ნანახი", "", "false"},
            {"ფილმები", "/filmebiqartulad/", "true"},
            {"სერიალები", "/serialebi_qartulad/", "true"},
            {"თურქული სერიალები", "/turquli-serialebi-qartulad/", "false"},
            {"ანიმე", "/anime/", "true"},
    };
    /** Inactive tabs show only their icon; the active tab replaces it with its label. */
    private static final int[] TAB_ICONS = {
            R.drawable.ic_tab_favorite, R.drawable.ic_tab_recent,
            R.drawable.ic_tab_movie, R.drawable.ic_tab_series,
            R.drawable.ic_tab_turkish, R.drawable.ic_tab_anime
    };
    /** The active chip gets extra width so even the longest label fits beside five icons. */
    private static final float ACTIVE_TAB_WEIGHT = 4.2f;
    /** The favorites and recently-watched tabs list locally saved titles instead of a category on the site. */
    private static final int FAVORITES_TAB = 0;
    private static final int RECENT_TAB = 1;
    private static final int MOVIES_TAB = 2;
    private static final int MIN_SEARCH_LENGTH = 3;
    private static final int PREFETCH_ROWS = 6;
    /** A narrow filter may need many pages before enough matches turn up; don't scan forever. */
    private static final int MAX_FILTER_PAGES = 40;
    private static final Pattern YEAR_NUMBER = Pattern.compile("\\d{4}");
    private static final Pattern RATING_NUMBER = Pattern.compile("\\d+(?:[.,]\\d+)?");
    private static final int INDENT_DP = 32;
    private static final int BASE_PADDING_DP = 24;
    private static final String FAVORITE_MARK = "★ ";
    private static final int FAVORITE_COLOR = 0xFFFFC107;
    private static final String WATCHED_MARK = "✓ ";
    private static final int WATCHED_COLOR = 0xFF4CAF50;

    private enum Kind {TITLE, SEASON, EPISODE}

    private static final class Row {
        final Kind kind;
        final int depth;
        final String label;
        final String url;
        /** The listing entry (with poster, year, rating) for title rows; null for seasons and episodes. */
        final Site.Title title;
        /** For seasons and episodes, the title they belong to; null on title rows. */
        Row owner;
        boolean loading;
        boolean expanded;
        /** Seasons or episodes under this row; null until a series has been opened. */
        List<Row> children;

        Row(Kind kind, int depth, String label, String url) {
            this.kind = kind;
            this.depth = depth;
            this.label = label;
            this.url = url;
            this.title = null;
        }

        Row(Site.Title title) {
            this.kind = Kind.TITLE;
            this.depth = 0;
            this.label = title.name;
            this.url = title.url;
            this.title = title;
        }
    }

    private final List<Row> rows = new ArrayList<>();
    private final Set<String> seenUrls = new HashSet<>();
    private final List<TextView> tabViews = new ArrayList<>();
    /** Genres per category tab, filled in from each category's first page; null until loaded. */
    private final List<List<Site.Genre>> genresByTab = new ArrayList<>();
    private final ExecutorService executor = Executors.newFixedThreadPool(3);

    private RowAdapter adapter;
    private ListView list;
    private TextView status;
    private EditText search;
    private TextView genreButton;
    private TextView yearButton;
    private TextView ratingButton;
    /** -1 means "no limit"; year and rating come from the listing cards. */
    private int yearFrom = -1;
    private int yearTo = -1;
    private double minRating = -1;

    /** Index into CATEGORIES of the tab being shown, or -1 while showing search results. */
    private int currentTab = -1;
    private Site.Genre activeGenre;
    /** Listing URL being paged through (category or genre), or null while showing search results. */
    private String categoryUrl;
    private String searchQuery;
    private int nextPage;
    private boolean hasMore;
    private boolean loading;
    /** Bumped on every list reset so late responses from an earlier category are dropped. */
    private int generation;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        status = findViewById(R.id.status);
        list = findViewById(R.id.list);
        search = findViewById(R.id.search);
        LinearLayout tabs = findViewById(R.id.tabs);
        LinearLayout filters = findViewById(R.id.filters);

        for (int i = 0; i < CATEGORIES.length; i++) {
            int index = i;
            TextView tab = (TextView) getLayoutInflater().inflate(R.layout.item_tab, tabs, false);
            tab.setContentDescription(CATEGORIES[i][0]);
            tab.setGravity(Gravity.CENTER);
            tab.setIncludeFontPadding(false);
            tab.setPadding(Math.round(6 * getResources().getDisplayMetrics().density),
                    Math.round(12 * getResources().getDisplayMetrics().density),
                    Math.round(6 * getResources().getDisplayMetrics().density),
                    Math.round(12 * getResources().getDisplayMetrics().density));
            LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
            params.setMargins(0, 0, Math.round(2 * getResources().getDisplayMetrics().density), 0);
            tab.setOnClickListener(v -> showCategory(index));
            tabs.addView(tab, params);
            tabViews.add(tab);
            genresByTab.add(null);
        }

        genreButton = filterButton(filters, R.string.genre, v -> showGenreDialog());
        yearButton = filterButton(filters, R.string.filter_year, v -> showYearDialog());
        ratingButton = filterButton(filters, R.string.filter_rating, v -> showRatingDialog());
        TextView randomButton = filterButton(filters, R.string.random, v -> playRandom());
        randomButton.setContentDescription(getString(R.string.random));
        filters.addView(genreButton, 0);
        filters.addView(yearButton, 1);
        filters.addView(ratingButton, 2);
        filters.addView(randomButton, 3);

        search.setOnEditorActionListener((v, actionId, event) -> {
            String query = v.getText().toString().trim();
            if (query.length() < MIN_SEARCH_LENGTH) {
                Toast.makeText(this, R.string.search_too_short, Toast.LENGTH_SHORT).show();
                return true;
            }
            InputMethodManager imm = (InputMethodManager) getSystemService(INPUT_METHOD_SERVICE);
            imm.hideSoftInputFromWindow(v.getWindowToken(), 0);
            showSearch(query);
            return true;
        });

        adapter = new RowAdapter();
        list.setAdapter(adapter);
        list.setOnItemClickListener((parent, view, position, id) -> onRowClicked(position));
        list.setOnItemLongClickListener((parent, view, position, id) -> onRowLongClicked(position));
        list.setOnScrollListener(new AbsListView.OnScrollListener() {
            @Override
            public void onScrollStateChanged(AbsListView view, int scrollState) {
            }

            @Override
            public void onScroll(AbsListView view, int first, int visible, int total) {
                if (first + visible >= total - PREFETCH_ROWS) {
                    loadMore();
                }
            }
        });

        // Start on the favorites if there are any, otherwise on the movies.
        TitleStore.FAVORITES.load(this);
        TitleStore.RECENT.load(this);
        showCategory(TitleStore.FAVORITES.all().isEmpty() ? MOVIES_TAB : FAVORITES_TAB);

        // On a TV, stay reachable from the phone even after the user goes back to the launcher.
        if (CastHost.isTv(this)) {
            CastService.start(this);
        }
    }

    /** Consistent compact button for the genre, year and rating filters above the list. */
    private TextView filterButton(ViewGroup parent, int label, View.OnClickListener click) {
        TextView button = (TextView) getLayoutInflater().inflate(R.layout.item_tab, parent, false);
        button.setId(View.generateViewId());
        button.setText(label);
        button.setMaxWidth(Math.round(180 * getResources().getDisplayMetrics().density));
        button.setEllipsize(TextUtils.TruncateAt.END);
        button.setOnClickListener(click);
        return button;
    }

    @Override
    protected void onResume() {
        super.onResume();
        // Coming back from the player: what was just played moves to the top of the recently watched list.
        if (currentTab == RECENT_TAB) {
            showCategory(RECENT_TAB);
        } else {
            // Episodes and movies finished in the player turn green.
            adapter.notifyDataSetChanged();
        }
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        executor.shutdownNow();
    }

    // ---- list loading -------------------------------------------------------------------------------------------

    /**
     * The pressed tab drops its icon and shows the page name instead; all other tabs stay compact icons.
     * Widths are redistributed so the label replaces the icon in place instead of pushing the row around.
     */
    private void selectTab(int index) {
        for (int i = 0; i < tabViews.size(); i++) {
            TextView tab = tabViews.get(i);
            boolean active = i == index;
            tab.setSelected(active);
            tab.setText(active ? CATEGORIES[i][0] : tabIcon(TAB_ICONS[i]));
            tab.setContentDescription(CATEGORIES[i][0]);
            tab.setEllipsize(TextUtils.TruncateAt.END);
            LinearLayout.LayoutParams params = (LinearLayout.LayoutParams) tab.getLayoutParams();
            params.width = 0;
            params.weight = active ? ACTIVE_TAB_WEIGHT : 1f;
            tab.setLayoutParams(params);
        }
    }

    /** A white 24dp icon used as inline text, so gravity centers it perfectly inside the chip. */
    private CharSequence tabIcon(int res) {
        int size = Math.round(24 * getResources().getDisplayMetrics().density);
        Drawable icon = getResources().getDrawable(res, getTheme());
        icon.setBounds(0, 0, size, size);
        SpannableString span = new SpannableString(" ");
        span.setSpan(new ImageSpan(icon, ImageSpan.ALIGN_CENTER), 0, 1,
                Spannable.SPAN_EXCLUSIVE_EXCLUSIVE);
        return span;
    }

    private void showCategory(int index) {
        resetList();
        currentTab = index;
        activeGenre = null;
        selectTab(index);
        updateGenreButton();
        if (index == FAVORITES_TAB) {
            showStored(TitleStore.FAVORITES, R.string.no_favorites);
            return;
        }
        if (index == RECENT_TAB) {
            showStored(TitleStore.RECENT, R.string.no_recent);
            return;
        }
        categoryUrl = Site.BASE_URL + CATEGORIES[index][1];
        loadMore();
    }

    /** Lists a locally saved set of titles (favorites, recently watched); nothing is fetched from the site. */
    private void showStored(TitleStore store, int emptyMessage) {
        hasMore = false;
        for (Site.Title title : store.all()) {
            if (matchesFilters(title)) {
                rows.add(new Row(title));
            }
        }
        adapter.notifyDataSetChanged();
        setStatus(rows.isEmpty() ? getString(filtersActive() ? R.string.filter_no_results : emptyMessage) : null);
        if (!rows.isEmpty()) {
            focusListUnlessTyping();
        }
    }

    /**
     * Moves focus to the list when new content arrives, so the remote works right away. Focus is left alone while the
     * user is typing a search, and wherever it already is inside the list.
     */
    private void focusListUnlessTyping() {
        if (!search.hasFocus() && !list.hasFocus()) {
            list.requestFocus();
        }
    }

    private void showGenre(Site.Genre genre) {
        resetList();
        activeGenre = genre;
        updateGenreButton();
        categoryUrl = genre.url;
        loadMore();
    }

    private void showSearch(String query) {
        resetList();
        currentTab = -1;
        activeGenre = null;
        searchQuery = query;
        selectTab(-1);
        updateGenreButton();
        loadMore();
    }

    private void showGenreDialog() {
        List<Site.Genre> genres = currentTab < 0 ? null : genresByTab.get(currentTab);
        if (genres == null || genres.isEmpty()) {
            Toast.makeText(this, R.string.genres_unavailable, Toast.LENGTH_SHORT).show();
            return;
        }
        int tab = currentTab;
        String[] names = new String[genres.size() + 1];
        names[0] = getString(R.string.all_genres);
        for (int i = 0; i < genres.size(); i++) {
            names[i + 1] = genres.get(i).name;
        }
        new AlertDialog.Builder(this)
                .setTitle(R.string.genre)
                .setItems(names, (dialog, which) -> {
                    if (which == 0) {
                        showCategory(tab);
                    } else {
                        showGenre(genres.get(which - 1));
                    }
                })
                .show();
    }

    /** Rebuilds the current list after a filter changed, keeping the tab, genre and search query. */
    private void applyFilters() {
        int tab = currentTab;
        Site.Genre genre = activeGenre;
        String category = categoryUrl;
        String query = searchQuery;
        updateFilterButtons();
        resetList();
        currentTab = tab;
        activeGenre = genre;
        selectTab(tab);
        if (tab == FAVORITES_TAB) {
            showStored(TitleStore.FAVORITES, R.string.no_favorites);
            return;
        }
        if (tab == RECENT_TAB) {
            showStored(TitleStore.RECENT, R.string.no_recent);
            return;
        }
        categoryUrl = category;
        searchQuery = query;
        loadMore();
    }

    private void showYearDialog() {
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        int padding = Math.round(20 * getResources().getDisplayMetrics().density);
        layout.setPadding(padding, padding / 2, padding, 0);
        EditText from = numberField(R.string.filter_year_from, InputType.TYPE_CLASS_NUMBER,
                yearFrom >= 0 ? String.valueOf(yearFrom) : "");
        EditText to = numberField(R.string.filter_year_to, InputType.TYPE_CLASS_NUMBER,
                yearTo >= 0 ? String.valueOf(yearTo) : "");
        layout.addView(from);
        layout.addView(to);
        new AlertDialog.Builder(this)
                .setTitle(R.string.filter_year)
                .setView(layout)
                .setPositiveButton(R.string.filter_apply, (dialog, which) -> {
                    Integer low = yearInput(from);
                    Integer high = yearInput(to);
                    if ((from.getText().length() > 0 && low == null)
                            || (to.getText().length() > 0 && high == null)
                            || (low != null && high != null && low > high)) {
                        Toast.makeText(this, R.string.filter_invalid, Toast.LENGTH_SHORT).show();
                        return;
                    }
                    yearFrom = low == null ? -1 : low;
                    yearTo = high == null ? -1 : high;
                    applyFilters();
                })
                .setNeutralButton(R.string.filter_clear, (dialog, which) -> {
                    yearFrom = -1;
                    yearTo = -1;
                    applyFilters();
                })
                .setNegativeButton(android.R.string.cancel, null)
                .show();
    }

    private void showRatingDialog() {
        EditText input = numberField(R.string.filter_rating_min,
                InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_FLAG_DECIMAL,
                minRating >= 0 ? ratingLabel(minRating) : "");
        new AlertDialog.Builder(this)
                .setTitle(R.string.filter_rating)
                .setView(input)
                .setPositiveButton(R.string.filter_apply, (dialog, which) -> {
                    Double value = ratingInput(input);
                    if (value == null) {
                        Toast.makeText(this, R.string.filter_invalid, Toast.LENGTH_SHORT).show();
                        return;
                    }
                    minRating = value;
                    applyFilters();
                })
                .setNeutralButton(R.string.filter_clear, (dialog, which) -> {
                    minRating = -1;
                    applyFilters();
                })
                .setNegativeButton(android.R.string.cancel, null)
                .show();
    }

    private EditText numberField(int hint, int inputType, String value) {
        EditText field = new EditText(this);
        field.setHint(hint);
        field.setInputType(inputType);
        field.setText(value);
        field.setMaxLines(1);
        return field;
    }

    private static Integer yearInput(EditText field) {
        try {
            int value = Integer.parseInt(field.getText().toString().trim());
            return value >= 1900 && value <= 2100 ? value : null;
        } catch (NumberFormatException e) {
            return null;
        }
    }

    private static Double ratingInput(EditText field) {
        try {
            double value = Double.parseDouble(field.getText().toString().trim().replace(',', '.'));
            return value >= 0 && value <= 10 ? value : null;
        } catch (NumberFormatException e) {
            return null;
        }
    }

    private boolean filtersActive() {
        return yearFrom >= 0 || yearTo >= 0 || minRating >= 0;
    }

    /** Filters only apply when the card carries the value; unknown year or rating cannot match a limit. */
    private boolean matchesFilters(Site.Title title) {
        int year = yearOf(title);
        if (yearFrom >= 0 && (year < 0 || year < yearFrom)) {
            return false;
        }
        if (yearTo >= 0 && (year < 0 || year > yearTo)) {
            return false;
        }
        double rating = ratingOf(title);
        return minRating < 0 || (rating >= 0 && rating >= minRating);
    }

    private static int yearOf(Site.Title title) {
        if (title.year == null) {
            return -1;
        }
        Matcher matcher = YEAR_NUMBER.matcher(title.year);
        return matcher.find() ? Integer.parseInt(matcher.group()) : -1;
    }

    private static double ratingOf(Site.Title title) {
        if (title.rating == null) {
            return -1;
        }
        Matcher matcher = RATING_NUMBER.matcher(title.rating);
        if (!matcher.find()) {
            return -1;
        }
        try {
            return Double.parseDouble(matcher.group().replace(',', '.'));
        } catch (NumberFormatException e) {
            return -1;
        }
    }

    private void updateFilterButtons() {
        boolean yearActive = yearFrom >= 0 || yearTo >= 0;
        String years = yearFrom >= 0 && yearTo >= 0 ? yearFrom + "–" + yearTo
                : yearFrom >= 0 ? yearFrom + "+" : "…–" + yearTo;
        yearButton.setText(yearActive ? getString(R.string.filter_year_selected, years)
                : getString(R.string.filter_year));
        yearButton.setSelected(yearActive);
        boolean ratingActive = minRating >= 0;
        ratingButton.setText(ratingActive ? getString(R.string.filter_rating_selected, ratingLabel(minRating))
                : getString(R.string.filter_rating));
        ratingButton.setSelected(ratingActive);
    }

    private static String ratingLabel(double rating) {
        return String.format(Locale.US, Math.abs(rating - Math.rint(rating)) < 0.001 ? "%.0f" : "%.1f", rating);
    }

    /** The genre button only exists for tabs that have genres; it shows the active genre and stays highlighted. */
    private void updateGenreButton() {
        boolean available = currentTab >= 0 && Boolean.parseBoolean(CATEGORIES[currentTab][2]);
        genreButton.setVisibility(available ? View.VISIBLE : View.GONE);
        // Geometry-based focus search skips this row when moving up from the list, so point it there explicitly.
        list.setNextFocusUpId(available ? genreButton.getId() : yearButton.getId());
        genreButton.setText(activeGenre == null ? getString(R.string.genre)
                : getString(R.string.genre_selected, activeGenre.name));
        genreButton.setSelected(activeGenre != null);
    }

    private void resetList() {
        generation++;
        rows.clear();
        seenUrls.clear();
        adapter.notifyDataSetChanged();
        categoryUrl = null;
        searchQuery = null;
        nextPage = 1;
        hasMore = true;
        loading = false;
    }

    private void loadMore() {
        if (loading || !hasMore) {
            return;
        }
        loading = true;
        int gen = generation;
        int page = nextPage;
        String category = categoryUrl;
        String query = searchQuery;
        // The first unfiltered page of a category also carries that category's genre list.
        int tab = currentTab;
        boolean wantGenres = category != null && page == 1 && activeGenre == null && tab >= 0
                && Boolean.parseBoolean(CATEGORIES[tab][2]);
        setStatus(getString(R.string.loading));
        executor.execute(() -> {
            try {
                String url = category == null ? Site.searchUrl(query)
                        : page == 1 ? category : category + "page/" + page + "/";
                String html = Site.fetch(url);
                List<Site.Title> titles = Site.parseTitles(html);
                List<Site.Genre> genres = wantGenres ? Site.parseGenres(html) : null;
                runOnUiThread(() -> onPageLoaded(gen, titles, tab, genres));
            } catch (Exception e) {
                runOnUiThread(() -> onPageFailed(gen));
            }
        });
    }

    private void onPageLoaded(int gen, List<Site.Title> titles, int tab, List<Site.Genre> genres) {
        if (gen != generation) {
            return;
        }
        if (genres != null) {
            genresByTab.set(tab, genres);
        }
        boolean firstPage = rows.isEmpty();
        int fetched = 0;
        for (Site.Title title : titles) {
            if (!seenUrls.add(title.url)) {
                continue;
            }
            fetched++;
            if (matchesFilters(title)) {
                rows.add(new Row(title));
            }
        }
        loading = false;
        nextPage++;
        // Progress through raw cards, not matches: a page with no hits still means later pages may have some.
        hasMore = categoryUrl != null && fetched > 0
                && (!filtersActive() || nextPage <= MAX_FILTER_PAGES);
        adapter.notifyDataSetChanged();
        setStatus(rows.isEmpty() ? getString(filtersActive() ? R.string.filter_no_results : R.string.nothing_found)
                : null);
        if (firstPage && !rows.isEmpty()) {
            focusListUnlessTyping();
        }
        // Filters can be narrow; keep pulling pages until enough hits fill the screen or the list runs out.
        if (filtersActive() && hasMore && rows.size() < PREFETCH_ROWS) {
            loadMore();
        }
    }

    private void onPageFailed(int gen) {
        if (gen != generation) {
            return;
        }
        loading = false;
        hasMore = false;
        setStatus(rows.isEmpty() ? getString(R.string.load_failed) : null);
    }

    private void setStatus(String text) {
        status.setText(text);
        status.setVisibility(text == null ? View.GONE : View.VISIBLE);
    }

    // ---- row actions --------------------------------------------------------------------------------------------

    private void onRowClicked(int position) {
        Row row = rows.get(position);
        switch (row.kind) {
            case TITLE:
                onTitleClicked(row);
                break;
            case SEASON:
                toggle(row);
                break;
            case EPISODE:
                play(row.owner, row.url, row.label, row.url, row);
                break;
        }
    }

    private void onTitleClicked(Row row) {
        if (row.children != null) {
            toggle(row);
            return;
        }
        if (row.loading) {
            return;
        }
        row.loading = true;
        setStatus(getString(R.string.loading));
        executor.execute(() -> {
            try {
                Site.Item item = Site.parseItem(Site.fetch(row.url));
                runOnUiThread(() -> onItemLoaded(row, item));
            } catch (Exception e) {
                runOnUiThread(() -> {
                    row.loading = false;
                    setStatus(null);
                    Toast.makeText(this, R.string.load_failed, Toast.LENGTH_LONG).show();
                });
            }
        });
    }

    private void onItemLoaded(Row title, Site.Item item) {
        title.loading = false;
        setStatus(rows.isEmpty() ? getString(R.string.nothing_found) : null);
        if (item.movieUrl != null) {
            play(title, item.movieUrl, title.label, title.url, null);
            return;
        }
        if (buildEpisodeRows(title, item) == null) {
            Toast.makeText(this, R.string.nothing_playable, Toast.LENGTH_LONG).show();
            return;
        }
        if (rows.contains(title)) {
            toggle(title);
        }
    }

    /** Plays a random title from the current list: a movie, or the first episode of a series. */
    private void playRandom() {
        List<Row> candidates = new ArrayList<>();
        for (Row row : rows) {
            if (row.kind == Kind.TITLE && row.title != null) {
                candidates.add(row);
            }
        }
        if (candidates.isEmpty()) {
            Toast.makeText(this, R.string.loading, Toast.LENGTH_SHORT).show();
            return;
        }
        Row picked = candidates.get(ThreadLocalRandom.current().nextInt(candidates.size()));
        setStatus(getString(R.string.loading));
        executor.execute(() -> {
            try {
                Site.Item item = Site.parseItem(Site.fetch(picked.url));
                runOnUiThread(() -> onRandomLoaded(picked, item));
            } catch (Exception e) {
                runOnUiThread(() -> {
                    setStatus(null);
                    Toast.makeText(this, R.string.load_failed, Toast.LENGTH_LONG).show();
                });
            }
        });
    }

    private void onRandomLoaded(Row source, Site.Item item) {
        setStatus(null);
        // A copy keeps the visible list untouched when the picked series is already expanded.
        Row title = new Row(source.title);
        if (item.movieUrl != null) {
            play(title, item.movieUrl, title.label, title.url, null);
            return;
        }
        Row first = buildEpisodeRows(title, item);
        if (first == null) {
            Toast.makeText(this, R.string.nothing_playable, Toast.LENGTH_LONG).show();
            return;
        }
        play(title, first.url, first.label, first.url, first);
    }

    /** Fills a title with season/episode rows and returns the first episode, or null when there is none. */
    private Row buildEpisodeRows(Row title, Site.Item item) {
        if (item.seasons.isEmpty()) {
            return null;
        }
        title.children = new ArrayList<>();
        boolean single = item.seasons.size() == 1;
        Row first = null;
        for (Site.Season season : item.seasons) {
            Row parent = title;
            if (!single) {
                Row seasonRow = new Row(Kind.SEASON, title.depth + 1, getString(R.string.season, season.name), null);
                seasonRow.owner = title;
                seasonRow.children = new ArrayList<>();
                title.children.add(seasonRow);
                parent = seasonRow;
            }
            for (Site.Episode episode : season.episodes) {
                Row episodeRow = new Row(Kind.EPISODE, parent.depth + 1, episode.title, episode.url);
                episodeRow.owner = title;
                parent.children.add(episodeRow);
                if (first == null) {
                    first = episodeRow;
                }
            }
        }
        return first;
    }

    /** Expands a row to show its children, or collapses it (removing all descendants from the visible list). */
    private void toggle(Row row) {
        int position = rows.indexOf(row);
        if (position < 0) {
            return;
        }
        if (row.expanded) {
            int end = position + 1;
            while (end < rows.size() && rows.get(end).depth > row.depth) {
                end++;
            }
            rows.subList(position + 1, end).clear();
            row.expanded = false;
        } else {
            List<Row> visible = new ArrayList<>();
            collectVisible(row, visible);
            rows.addAll(position + 1, visible);
            row.expanded = true;
        }
        adapter.notifyDataSetChanged();
    }

    private static void collectVisible(Row row, List<Row> out) {
        for (Row child : row.children) {
            out.add(child);
            if (child.expanded && child.children != null) {
                collectVisible(child, out);
            }
        }
    }

    /** Long press (held OK on a remote) on a title adds it to the favorites, or removes it if it is already there. */
    private boolean onRowLongClicked(int position) {
        Row row = rows.get(position);
        if (row.kind != Kind.TITLE) {
            return false;
        }
        boolean added = TitleStore.FAVORITES.toggle(this, row.title);
        Toast.makeText(this, added ? R.string.favorite_added : R.string.favorite_removed, Toast.LENGTH_SHORT).show();
        if (!added && currentTab == FAVORITES_TAB) {
            if (row.expanded) {
                toggle(row);
            }
            rows.remove(row);
            setStatus(rows.isEmpty() ? getString(R.string.no_favorites) : null);
        }
        adapter.notifyDataSetChanged();
        return true;
    }

    /** Plays a stream and remembers its title (the movie, or the series an episode belongs to) as recently watched. */
    private void play(Row title, String url, String label, String watchKey, Row episode) {
        TitleStore.RECENT.addFirst(this, title.title);
        Intent intent = new Intent(this, PlayerActivity.class)
                .putExtra(PlayerActivity.EXTRA_URL, url)
                .putExtra(PlayerActivity.EXTRA_TITLE, label)
                .putExtra(PlayerActivity.EXTRA_WATCH_KEY, watchKey);
        if (episode != null && title.children != null) {
            // Give the player the whole season list so it can start the next episode when this one ends.
            List<Row> episodes = new ArrayList<>();
            collectEpisodes(title, episodes);
            ArrayList<String> urls = new ArrayList<>();
            ArrayList<String> labels = new ArrayList<>();
            int index = -1;
            for (int i = 0; i < episodes.size(); i++) {
                Row item = episodes.get(i);
                urls.add(item.url);
                labels.add(item.label);
                if (item == episode) {
                    index = i;
                }
            }
            if (index >= 0) {
                intent.putStringArrayListExtra(PlayerActivity.EXTRA_EPISODE_URLS, urls)
                        .putStringArrayListExtra(PlayerActivity.EXTRA_EPISODE_TITLES, labels)
                        .putExtra(PlayerActivity.EXTRA_EPISODE_INDEX, index);
            }
        }
        startActivity(intent);
    }

    /** All episodes of a series, in the order they appear when every season is expanded. */
    private static void collectEpisodes(Row row, List<Row> out) {
        if (row.children == null) {
            return;
        }
        for (Row child : row.children) {
            if (child.kind == Kind.EPISODE) {
                out.add(child);
            } else {
                collectEpisodes(child, out);
            }
        }
    }

    // ---- adapter ------------------------------------------------------------------------------------------------

    private final class RowAdapter extends BaseAdapter {

        private static final int TYPE_TITLE = 0;
        private static final int TYPE_TEXT = 1;

        @Override
        public int getCount() {
            return rows.size();
        }

        @Override
        public Object getItem(int position) {
            return rows.get(position);
        }

        @Override
        public long getItemId(int position) {
            return position;
        }

        @Override
        public int getViewTypeCount() {
            return 2;
        }

        @Override
        public int getItemViewType(int position) {
            return rows.get(position).kind == Kind.TITLE ? TYPE_TITLE : TYPE_TEXT;
        }

        @Override
        public View getView(int position, View convertView, ViewGroup parent) {
            Row row = rows.get(position);
            return row.kind == Kind.TITLE ? bindTitle(row, convertView, parent) : bindText(row, convertView, parent);
        }

        /** A title: poster, name (starred if a favorite, green if watched), year, rating and genres, and the synopsis. */
        private View bindTitle(Row row, View convertView, ViewGroup parent) {
            View view = convertView != null ? convertView
                    : getLayoutInflater().inflate(R.layout.item_title, parent, false);
            Site.Title title = row.title;
            Site.Details details = Descriptions.get(row.url);

            TextView name = view.findViewById(R.id.name);
            if (TitleStore.FAVORITES.contains(row.url)) {
                SpannableString starred = new SpannableString(FAVORITE_MARK + row.label);
                starred.setSpan(new ForegroundColorSpan(FAVORITE_COLOR), 0, FAVORITE_MARK.length(),
                        Spannable.SPAN_EXCLUSIVE_EXCLUSIVE);
                name.setText(starred);
            } else {
                name.setText(row.label);
            }
            name.setTextColor(Progress.isWatched(MainActivity.this, row.url) ? WATCHED_COLOR : 0xFFFFFFFF);

            StringBuilder meta = new StringBuilder();
            if (title.year != null) {
                meta.append(title.year);
            }
            if (title.rating != null) {
                meta.append(meta.length() > 0 ? "  ·  " : "").append(getString(R.string.imdb_rating, title.rating));
            }
            if (details != null && !details.genres.isEmpty()) {
                meta.append(meta.length() > 0 ? "  ·  " : "").append(details.genres);
            }
            TextView metaView = view.findViewById(R.id.meta);
            metaView.setText(meta);
            metaView.setVisibility(meta.length() > 0 ? View.VISIBLE : View.GONE);

            if (details == null) {
                Descriptions.request(row.url, this::notifyDataSetChanged);
            }
            // Titles saved before posters were kept have none of their own; borrow the one from the title's page.
            Images.load(view.findViewById(R.id.poster),
                    title.poster != null ? title.poster : details != null ? details.poster : null);
            String description = details == null ? "" : details.description;
            TextView descriptionView = view.findViewById(R.id.description);
            descriptionView.setText(description);
            descriptionView.setVisibility(description.isEmpty() ? View.GONE : View.VISIBLE);
            return view;
        }

        /** A season or episode: plain text, with watched episodes in green. */
        private View bindText(Row row, View convertView, ViewGroup parent) {
            TextView view = (TextView) convertView;
            if (view == null) {
                view = (TextView) getLayoutInflater().inflate(R.layout.item_row, parent, false);
            }
            float density = getResources().getDisplayMetrics().density;
            view.setPadding(Math.round((BASE_PADDING_DP + row.depth * INDENT_DP) * density),
                    view.getPaddingTop(), view.getPaddingRight(), view.getPaddingBottom());
            boolean watched = row.kind == Kind.EPISODE && Progress.isWatched(MainActivity.this, row.url);
            view.setText(watched ? WATCHED_MARK + row.label : row.label);
            view.setTextSize(19);
            view.setTextColor(watched ? WATCHED_COLOR : row.kind == Kind.SEASON ? 0xFFE0C068 : 0xFFC8C8D8);
            return view;
        }
    }
}
