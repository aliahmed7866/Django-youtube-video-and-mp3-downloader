# Anime pages: compatibility and evidence

Checked 30 November 2026. Research window: 30 May–30 November 2026.
Community posts are reports, not verification that an episode downloads today.
The implementation supports public player patterns and user-supplied sources;
it does not ship a list of permanently supported mirrors.

## What the recent reports show

| Source | Reported behavior | Media Hub response |
| --- | --- | --- |
| [AnimePahe / Animetsu discussion, 4 June 2026](https://www.reddit.com/r/animeapp/comments/1twr53e/whats_happening_now_with_animepahe_and_animetsu/) | Users report verification loops, provider changes and inconsistent availability in extensions. | Fresh anonymous browser discovery, explicit access/verification errors, editable sources and independent backup episode links. |
| [Miruro discussion, 28 June 2026](https://www.reddit.com/r/animepiracy/comments/1uhp2fb/miruro_is_now_testing_beta_and_it_highly/) | A user switches between Animetsu, Miruro, Anikage and AllManga based on title, player and quality; another reports click redirects. | Source bookmarks, popup/redirect guards, browser-first series downloads and ordered fallback links. |
| [Recent Miruro server discussion](https://www.reddit.com/r/miruro/comments/1wbtanw/what_is_going_on_with_the_site_miruro/) | Reports cover unavailable servers and alternative sources, including AniKoto, with subtitle differences. | Review season/language before queuing; change an episode source without losing its series position. No automatic episode equivalence or subtitle guarantee. |

The [Miruro domain directory](https://www.miruro.com/) currently lists
`www.miruro.cx` / `miruro.cx` and an Anivault partner link. Older posts and the
submitted diagnostics use other domains. Use the directory to check current
links rather than assuming a familiar brand name makes a mirror official.
Domain names and Reddit recommendations are not compatibility tests.

## Player handling

The `f1ab60e` report reaches a 1,475-second player and selects an HLS manifest,
then receives HTTP 403 when a separate Python downloader requests that manifest.
Copying a user agent and cookies does not reproduce a browser's full request
context. Browser-discovered HLS/DASH now downloads its playlist, selected
rendition, audio/video tracks and segments before the temporary browser closes.
The downloader keeps its existing format selection and fragment handling; its
HTTP transport uses ordinary Fetch in the original player frame. The browser
supplies its own Origin, Referer, user agent and same-origin cookies.

Bodies are streamed back in chunks of up to 256 KiB. Media transfer has a 2 GB byte limit,
a 1,800-second deadline and progress heartbeats; discovery retains its 64 MB
network budget until a manifest has been selected. The overall browser subprocess
limit is 2,210 seconds including discovery and cleanup. Authentication/payment
refusals, unreadable CORS responses and DRM remain failures; no impersonation
dependency, CAPTCHA handling or browser-security override is added.

Fixtures verify a server that rejects the separate downloader but accepts the
original browser's requests, 360/720 selection, cross-origin HLS, separate DASH
tracks, and clean failures for denied/private/unreadable responses. This is a
reproduction of the handoff failure, not a live verification of the redacted
episode URL or a guarantee about every Cloudflare configuration.

The report on revision `d9855fb` confirms Blogger's poster and alternative
servers are recognised, but an overlay on the **parent page** intercepts clicks
inside the iframe. Cleanup now projects the selected control's click point
through each enclosing frame, checking overlays there as well as inside the
player. It handles cross-origin and nested frames through WebDriver. Unknown
dialogs and access UI remain intact, including dialogs covering only the click
point rather than the iframe centre.

Player-frame resource history now supplements ChromeDriver's network log for
HLS/DASH manifests requested by that frame. It reads the browser's Resource
Timing entries without replacing fetch/XHR or disabling origin checks. Old
requests from an ad or previous server and known rejected requests are excluded.
Tests deliberately remove network-log events and verify a 600-second MSE
player's manifest can still be downloaded. This reproduces a possible cause of
the report's zero media candidates; it does not establish the exact cause for
the redacted MegaPlay episode.

Frame diagnostics now include HTTP/blob/stream source kind, media readiness,
duration and manifest count. A loaded browser-only stream without a reusable
source explains the existing 300-second / 32 MB recording limit. Failure
summaries retain the final downloader error instead of repeating Chrome warnings.

The later `animepahe.ch` report on revision `287ab71` shows a fully loaded
Blogger frame with no detected video, Play control or alternative server.
Inspection of public episode HTML and its theme script found custom
`.gov-multipart .gov-the-embed[data-index]` HD labels and a `select.mirror`
variant. Blogger's public `video.g` HTML now starts with a clickable poster
(`main[jsaction]` containing `.fWUOAc` and `.ppVepb`) without a button role or
Play label. These structures are now recognised; the poster selector is
restricted to Blogger's video page. Normal page handlers perform playback and
server changes. Media Hub does not decode embedded source markup itself.

The installed yt-dlp Blogger extractor still expects the older `VIDEO_CONFIG`
layout. Auto mode now permits one browser fallback for that extractor's
missing-layout error, keeping HTTP rejection handling separate. This upstream
layout change is also documented in [yt-dlp issue 16461](https://github.com/yt-dlp/yt-dlp/issues/16461).
Browser fixtures verify both Auto and Browser mode, two unsuccessful server
choices followed by working playback, and no repeat of the initial server.
The exact submitted episode URL remains redacted, so this is not an
end-to-end verification of that live episode.

The submitted log from revision `4f628c8` shows the blank click-catcher was
cleared, then an empty-alt player logo intercepted clicks at the centre of a
custom `media-play-button`. The update samples exposed points inside that same
control and uses a normal WebDriver pointer click when the hit test confirms
the control receives it. Artwork remains intact. This is generic handling for
the reported layout, not a selector tied to a temporary ad ID.

[Vidstack's Play-button documentation](https://vidstack.io/docs/player/components/buttons/play-button/)
describes the custom control's normal press behavior. Media Hub continues to
use player controls, nested frame inspection and media network discovery.
It does not disable CORS, frame restrictions, browser security or access gates.

## Verification matrix

| Capability | Evidence in this change | Limit |
| --- | --- | --- |
| Logo over Play in a nested iframe | Chromium fixture reproduces a custom Play control, decorative logo and reinserted transparent click-catchers; download completes without visiting the ad landing page. | The exact live Miruro episode URL was omitted from the report, so its end-to-end download is not verified. |
| Dialog protection | Browser tests keep unknown/access dialogs blocking the control, even if a corner is exposed. | A fully covered control can still fail rather than removing unknown UI. |
| Public series link discovery | Browser fixture extracts 1, 2, 2.5 and 10 in numeric order, deduplicates and ignores offsite/form links without visiting episode pages. | Same-host anchors on the current page only; no automatic pagination or season selection. |
| Large ordered queues | API/database tests import 120 episodes, check ordered claims, atomic capacity checks and concurrent duplicate submissions. | 500 per import; 1,000 active/queued overall; two simultaneous downloads by default, adjustable from one to three. |
| Source fallback | Worker test fails source one with a partial file, succeeds source two in a fresh attempt folder, retains logs and records the active source. | Backups must be supplied and matched by the user; remote availability is independent. |
| Restart, cancellation and retries | Tests cover paused groups, interrupted jobs, retries preserving group position and avoiding already active duplicates. | Scheduled retries survive a restart. Items interrupted mid-transfer need manual retry. A retry may start from the beginning. |
| ZIP export | Tests inspect archive names, order, CRC, completed-only contents and producer shutdown after client disconnect. | Only episodes already complete when export starts are included. |
| Mobile controls | Browser workflow at 360 px and 1,280 px covers preview/range selection, queue, pause, source replacement, ZIP, bookmarks and discovery review. | UI tests use local fixtures; discovery's separate integration test uses a real browser. |

AnimePahe, Animetsu, AniKoto, AllManga, Anikage and current Miruro mirrors have
not each passed live end-to-end episode downloads in this change. The added
patterns and source controls improve compatibility without claiming universal
site support. Verification, accounts, payment, permission restrictions and DRM
stop that source. Download public material you have permission to save.

## Diagnosing a remaining failure

Use the episode's **Diagnostics** action after trying browser playback. It now
records exposed-control clicks, cleared overlays, source attempts and the final
active hostname alongside the existing frame/player/network stages. For link
discovery failures, open **Check setup / get log** and look for **LAST SERIES
LINK SEARCH**. Reports omit URL paths and queries, so supply the public episode
page separately if reproducing its specific player is needed.
