# Anime search

Media Hub searches the enabled public sites. Use the source selector to search a single site.

If a page is still loading, Media Hub waits for the document before reading results.
If the page changes during a read, the app can read it again up to twice within the original
timeout. This does not submit another search.

If the source still fails temporarily, Media Hub retries it in a fresh session after
2, 4 and 8 seconds, within the overall search limit. Successful sources keep their results.
**Cancel** cancels pending retries. If no titles could be shown after a failure, use
**Retry search** to start a fresh search. Login prompts, verification and rate limits
stop automatic retries.
An empty search means the site responded and reported no matches.

## Connection to Media Hub

When the phone loses contact with the local service, the search screen reconnects
after 2, 4 and 8 seconds. This also applies to progress checks. A lost submission
can be retried only when the local server advertises support for search IDs. Requests
with the same ID reuse the original job while it remains in the twelve-job history.
Restarting the server invalidates pending IDs. A new search then requires a tap.
This recovery never replays downloads or changes to settings. If the service stays
offline, the saved search links remain available on the failed submission.

## Source evidence

| Source | Inspected public behavior | Handling |
| --- | --- | --- |
| Chia Anime | The browse page uses `?keyword=...`, a results grid, title links under `/detail/`, poster links under `/watch/` and separate Sub/Dub count badges. | The saved browse address selects this layout automatically. Episode links under `/watch/<show>/ep-<number>` are shared and require audio review. |
| AnimePahe.ch | Its GET search uses `?s=...`. Captured current “one piece” search HTML contains `.postbody .listupd` cards, `/series/` links, titles and Sub badges. The parser returned seven matching series cards from that HTML and excluded sidebar recommendations. | WordPress-card profile; per-card language labels. A distinct domain/layout using the same brand needs its own configuration. |
| AllManga | Its public search page and published frontend scripts use `/search-anime?query=...`, separate `tr=sub` / `tr=dub` catalogs, titled links to `/bangumi/...`, and episode URLs ending `/p-N-sub` or `/p-N-dub`. | Both catalogs are searched; known track context is retained. A failed catalog does not discard the other catalog's results. |
| Miruro | Search is publicly listed at `www.miruro.cx/search`; direct inspection returned HTTP 403 in this environment. | Editable generic entry. Search can use a visible search field and explicit same-origin GET form. Verification/HTTP failures are reported, not treated as “no anime found.” Live search compatibility here is unverified. |

Public reference pages include [Chia Anime search](https://chia-anime.su/browse?keyword=Bleach),
[AnimePahe search](https://animepahe.ch/?s=one+piece),
[AllManga search](https://allmanga.to/search-anime?query=one+piece),
[Miruro search](https://www.miruro.cx/search).

The execution environment cannot resolve external hosts through the application's direct
SOCKS transport. Therefore the browser search/queue workflow was tested using controlled
HTTPS source fixtures, while the current HTML/scripts above were read separately. This is
not a live playback or download test of the sites.

## Behavior and bounds

- Queries are encoded into the enabled source's search URL. The host cannot be a query placeholder.
  Search targets and result URLs are checked as public HTTP(S) addresses. The browser retains
  its public-IP-only proxy, isolated anonymous profile, popup guard and network budget.
- For the public Chia HTTPS browse page, the isolated search process first reads up
  to 2 MiB of HTML over a certificate-verified connection to a resolved public IP.
  Redirects are limited to the same site's HTTPS browse page. Only labelled result
  cards are read. An unfamiliar layout falls back to Chromium. HTTP refusals,
  certificate errors and verification challenges stop that attempt. Other sources
  keep the rendered search path.
- At most two source browsers run simultaneously. Each attempt has a 70-second outer timeout,
  each results page an 18-second discovery window, and the search a 210-second overall limit.
  Cancellation terminates source process groups and leaves found results available.
- The first page contributes up to 40 matches per catalog. AllManga can contribute 80 across
  its two catalogs. Search does not crawl pagination, invent private API routes or solve verification.
- Generic results use same-site series, anime, info, detail or bangumi links and must match
  the query words. Chia’s search grid can also contain alternate titles. Its episode-list link
  must match the detail slug and origin. Navigation, sidebars and offsite links are excluded.
  Equivalent titles are grouped and exact matches appear first.
- For Chia, the language control filters show availability. The episode review clearly identifies
  shared links. It does not set an audio track on the player. A copied browse URL is converted
  to a template by replacing just the keyword. The source selector reuses the saved source ID.
- Sub/Dub comes from a result's own labels or the selected AllManga language catalog.
  Unlabelled results remain unknown. The episode step separately checks explicit track evidence
  in labels, track containers or known episode paths. Strict filters never silently include unknown tracks.
- Language labels describe the source's advertised version. Check **Library** for the saved
  subtitle result. Browser playback checks the selected player's manual captions, including
  styled tracks in a Chia Anime embed. The saved MP4 keeps supported text as selectable tracks.
  There is no automatic matching across episode sources or translation of audio.
- Successful complete searches cache for ten minutes; errors, partial results and cancellations
  are not cached. Source configuration changes invalidate the cache key. Twenty cache entries
  and twelve recent jobs are kept in memory. Restart clears search results but keeps source settings.

## Verification

Tests cover URL validation/encoding, persistent edits and removal, CSRF, partial results,
failure isolation, caching and refresh, cancellation, title grouping, source-language filtering,
offsite/sidebar exclusion, and real Chromium search-page parsing. Browser fixtures cover
Chia Anime cards, its empty-results message, shared episode order, WordPress cards, both
AllManga catalogs, partial HTTP refusal, and normal GET search forms.
The slow Chia fixture sends the HTML head before the body so the browser sees an incomplete
document. It verifies the result title, language counts and episode-list URL from one navigation.
A 360-pixel UI test searches, filters to Dub, discovers episodes and queues only those Dub links.
Desktop and mobile screenshots were also inspected. Existing download/playback guards remain in place.
