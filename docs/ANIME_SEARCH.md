# Anime search

Implemented 30 November 2026. This searches configured public sites, not every site on the Internet.

## Source evidence

| Source | Inspected public behavior | Handling |
| --- | --- | --- |
| AnimePahe.ch | Its GET search uses `?s=...`. Captured current “one piece” search HTML contains `.postbody .listupd` cards, `/series/` links, titles and Sub badges. The parser returned seven matching series cards from that HTML and excluded sidebar recommendations. | WordPress-card profile; per-card language labels. A distinct domain/layout using the same brand needs its own configuration. |
| AllManga | Its public search page and published frontend scripts use `/search-anime?query=...`, separate `tr=sub` / `tr=dub` catalogs, titled links to `/bangumi/...`, and episode URLs ending `/p-N-sub` or `/p-N-dub`. | Both catalogs are searched; known track context is retained. A failed catalog does not discard the other catalog's results. |
| Miruro | Search is publicly listed at `www.miruro.cx/search`; direct inspection returned HTTP 403 in this environment. | Editable generic entry. Search can use a visible search field and explicit same-origin GET form. Verification/HTTP failures are reported, not treated as “no anime found.” Live search compatibility here is unverified. |

Public reference pages: [AnimePahe search](https://animepahe.ch/?s=one+piece),
[AllManga search](https://allmanga.to/search-anime?query=one+piece),
[Miruro search](https://www.miruro.cx/search).

The execution environment cannot resolve external hosts through the application's direct
SOCKS transport. Therefore the browser search/queue workflow was tested using controlled
HTTPS source fixtures, while the current HTML/scripts above were read separately. This is
not a live end-to-end playback or download certification for the three sites.

## Behavior and bounds

- Queries are encoded into the enabled source's search URL. The host cannot be a query placeholder.
  Search targets and result URLs are checked as public HTTP(S) addresses. The browser retains
  its public-IP-only proxy, isolated anonymous profile, popup guard and network budget.
- At most two source browsers run simultaneously. Each child has a 70-second outer timeout,
  each results page an 18-second discovery window, and the search a 210-second overall limit.
  Cancellation terminates source process groups and leaves found results available.
- The first page contributes up to 40 matches per catalog. AllManga can contribute 80 across
  its two catalogs. Search does not crawl pagination, invent private API routes or solve verification.
- Results must link to the same site, have a series/anime/info/bangumi path and match the
  query's title words. Navigation, sidebars, unrelated titles and offsite links are excluded.
  Exact normalized titles are grouped; alternate titles, sequels and seasons are not fuzzy-matched.
- Sub/Dub comes from a result's own labels or the selected AllManga language catalog.
  Unlabelled results remain unknown. The episode step separately checks explicit track evidence
  in labels, track containers or known episode paths. Strict filters never silently include unknown tracks.
- Language labels describe the source's advertised version. Subtitle file downloads, burning in
  subtitles, audio-track conversion, and automatic equivalent-episode matching are not added.
- Successful complete searches cache for ten minutes; errors, partial results and cancellations
  are not cached. Source configuration changes invalidate the cache key. Twenty cache entries
  and twelve recent jobs are kept in memory. Restart clears search results but keeps source settings.

## Verification

Tests cover URL validation/encoding, persistent edits and removal, CSRF, partial results,
failure isolation, caching and refresh, cancellation, title grouping, source-language filtering,
offsite/sidebar exclusion, and real Chromium search-page parsing. Browser fixtures cover
WordPress cards, both AllManga catalogs, partial HTTP refusal, and normal GET search forms.
A 360-pixel UI test searches, filters to Dub, discovers episodes and queues only those Dub links.
Desktop and mobile screenshots were also inspected. Existing download/playback guards remain in place.
