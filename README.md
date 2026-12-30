# Media Hub

A personal public video page and MP3 downloader rebuilt for Termux and the AYCF admin hub. Mobile-first, local-only Flask + Waitress interface on **127.0.0.1:8083**, powered by yt-dlp and FFmpeg.

## Install on your phone

In Termux:

```bash
cd ~
git clone https://github.com/aliahmed7866/Django-youtube-video-and-mp3-downloader.git
cd Django-youtube-video-and-mp3-downloader
bash termux/install-service.sh
```

For an existing checkout, switch to `master`, pull with `git pull --ff-only`, then run the installer. The installer expects the existing AYCF admin hub at `~/aycf-trip-planner`. Override `AYCF_APP_DIR`, `AYCF_CONFIG_DIR`, or `AYCF_ADMIN_REGISTRY` for a custom installation.

Open **http://127.0.0.1:8083**, or refresh your admin hub on port 8079. Start, stop and restart work through its existing controls. No extra password is needed. The service only binds to loopback and checks browser mutation requests with CSRF tokens.

The installer preserves existing registry entries and backs up the registry before adding Media Hub. An older AYCF installer that overwrites `apps.json` can remove the card: rerun `python termux/register.py` to restore it. The companion AYCF registry update prevents this with the default port.

## Everyday use

Media Hub opens on **Download** the first time and remembers your last section.

- **Download** accepts a link or shared text. Pick Video or Audio, choose the quality and tap **Add download**. For pages that need their player, open **Download options** and enable browser playback.
- **Multiple links** can go straight into the same field, one URL per line. Review the list, name the collection and check the number beside **Queue**. Downloads start only after you confirm.
- **Library** shows collections and individual downloads. Search by title, collection, episode or link. Tap **Ready**, **Queue** or **Failed** to narrow the list. **Filters** includes media type and platform.
- **Anime** groups versions of a show together. Pick the source and language, then tap **Find episodes**. **Anime results** returns to the same search. Queuing episodes opens their collection in Library.
- **Editor** accepts local media. For a saved download, open **Library → Details → Open in editor** and choose **Add to timeline**. This creates a local copy and leaves the download in place.

Use the gear beside **Admin hub** for download speed, saved links, browser setup and logs.
Ready files offer VLC playback. Failed downloads show **Retry** and **Diagnostics**.
Look under **Details** for file actions and **Manage collection** for batch actions.

### Automatic collections

On startup Media Hub checks older completed singles across the entire Library. It checks new
singles as they finish. Two distinct episode or part numbers with the same show, source site,
season, media type and Sub/Dub label create a collection marked **Auto**. For example,
`Seaside S01E10`, `Seaside Season 1 Episode 2` and `Seaside S01E01` appear in order 1, 2, 10.
Titles, filenames and episode page addresses can supply the numbers. Existing named collections,
unrecognised items and duplicate copies stay where they are. Automatic collections hold up to
500 items. This only changes the Media Hub index. Saved file paths and watch marks are preserved.

To split one, open **Manage collection → Ungroup and keep files**. Those downloads remain
separate after a restart. This clears any temporary continuous video for that collection.

### Watch and clear a collection

Open **Library → Open collection** to see the items in queue order. Existing batches appear
automatically. **Mark watched** saves your place on this device. **Details → Mark watched
through here** marks saved items up to that point. **Undo watched** corrects an individual
item. Audio uses **Mark played**. VLC playback does not update these marks.

Under **Manage collection**, **Delete watched** removes the marked items. **Delete collection**
removes everything in the collection, including failed items and logs. The confirmation covers
the entire selection, including items hidden by filters. Cancel remaining downloads and let
them stop before deleting the whole collection. Deleting the last item removes the card.
Copies you saved separately and other collections stay in place.

### Cast consecutive videos with VLC

1. In a collection with at least two consecutive saved videos, choose **Continuous video**.
2. Pick the first and last items. For subtitles on the TV, choose a track under
   **Subtitles for casting**. Check temporary space and tap **Prepare video**.
3. When drawing subtitles, tap **Play now in VLC** as soon as the first few seconds are
   ready. For a finished copy, tap **Open in VLC**. In VLC on the same phone, tap Cast and
   choose your Chromecast. Keep Termux, Media Hub and VLC running.
4. When finished, tap **Clear temporary copy**. The original downloads stay available.

Early playback starts at the beginning of the selection. The phone keeps drawing subtitles
into the same MP4 as you watch. Playback may pause if it catches up. Leave it running to
continue as more video becomes available. To seek, reopen the same link after preparation
finishes. Cancelling preparation or stopping Media Hub also stops the stream.

VLC receives one MP4 with a chapter per item. There is no new VLC launch or Cast request
at each chapter. The phone runs the Cast session. Media Hub stays on loopback.
Only selected, finished items are included. Preparing another selection requires clearing
the previous copy. Removing any included item also clears its temporary copy.

By default FFmpeg copies matching H.264 MP4 video, AAC audio if present, and embedded MP4
text subtitles. Different dimensions, stream layouts, time bases or languages can prevent
a join. Drawing a track re-encodes the temporary video. Use the playlist below if formats differ or
space is limited. Preparation checks for the selected files' size plus 5% and 256 MiB free.
The copy expires after the running time plus 12 hours, or when Media Hub stops. An interrupted
shutdown leaves cleanup for the next service start.

### Watch in VLC

Install VLC for Android, then tap **Open in VLC** on a ready download or in its preview.
**Play ready in VLC** opens an XSPF playlist of all ready items in queue order.
**Continue in VLC** starts at the first unwatched saved item. **Play from here in VLC** starts
at the item you choose. Both stop at the next unfinished or missing file. To play one file,
choose **Details → Only this item in VLC**. For playlist playback, disable shuffle and repeat-one.
Only complete downloads whose files still exist are included. Reopen the playlist after more
items finish; VLC does not automatically add later downloads to an already opened playlist.

The browser hands VLC a local HTTP link with seeking support. Keep Termux and Media Hub
running while watching. No copy into Android shared storage is needed. **VLC playlist / help**
offers a copyable playback link and a downloadable playlist. If Android does not open VLC,
paste the link into VLC's **New stream / Open network stream** on the same device. On desktop,
the VLC button opens these instructions. A saved playlist still refers to this running instance.
For playback after stopping the service, use **Save file** and open that saved file in VLC.

This handoff plays finished downloads, including the Sub/Dub version you selected. Browser-bound
source streams continue through the existing downloader; source page links and temporary browser
cookies are not exported to VLC.

### Subtitles on saved videos

Check the episode in **Library**. When you see **Subtitles included**, tap **Play** to see
the first track. Use the player's **CC** menu or VLC's subtitle menu to change languages.
The browser reads the track locally from the saved MP4. **Save file** keeps the tracks inside it.

#### Casting one video with subtitles

VLC can disable subtitle selection while casting. Open **Details → Subtitles in VLC**.
This page checks the actual MP4 for text tracks, including older downloads. Choose a language
and tap **Prepare with subtitles**. At the top of Library, choose **Play now in VLC** during
preparation or **Open in VLC** when ready. Cast that copy to see the words on the TV.
Use **Clear temporary copy** after watching. The original and its switchable tracks stay intact.

This runs on your phone and can take several minutes and extra battery. You need space
for a second video, which may be larger. Only one temporary copy can be active. You can
cancel preparation from Library. The same expiry and cleanup apply as for continuous video.

#### Recovering missing tracks

If the episode has no separate tracks, is missing English, or shows a partial, unavailable
or unchecked result, use **Details → Download again**. This queues a fresh download at the
same quality and leaves the original file available. When Auto found the video on a public
page but missed its subtitles, **Download again with browser playback** checks the player
itself if Chromium is installed. Direct file links and supported social sites retain their
original mode. **Details → Diagnostics** shows what the player advertised and how many
tracks reached the MP4. Text already drawn into the picture cannot be switched off.

Browser playback allows up to five seconds for delayed caption lists on subtitled players,
within the normal discovery timeout. For Chia Anime's MegaPlay player, Media Hub matches
styled caption placeholders to the current player's ASS files. It saves up to eight
manual VTT, SRT, ASS, SSA or embedded text tracks, preferring English and default tracks.
MP4 keeps dialogue and timing but loses complex ASS layouts, fonts and effects. Segmented,
automatic-only and bitmap captions are unsupported. MP3 downloads have no subtitles.

Android handoff follows [Chrome's intent URI documentation](https://developer.chrome.com/docs/android/intents)
and VLC's [published Android intent filters](https://github.com/videolan/vlc-android/blob/master/application/vlc-android/AndroidManifest.xml).
The app uses a real tapped link, with a local fallback page if VLC cannot launch. Native Android
app launch requires verification on the phone; automated tests cover intent construction, fallback
UI, playlist ordering and HTTP seeking without browser cookies.

### Save media

Open **Download** and paste the public page where the video plays, a direct video URL, or a caption with one link. Choose MP4 (360/480/720/1080p) or MP3 (128/192/320 kbps), then tap **Add download**. You can also use **Share → Termux** from a browser. Other websites appear under their hostnames in Library.

**Download speed.** Open **Tools and help → Download speed** to choose how many items to download
at once. Termux starts with one download unless you saved another limit. Other systems
start with two. On Termux, browser-mode downloads queue one at a time and Media Hub
shares one Chromium slot across searches, discovery, diagnostics and downloads. Direct
downloads can still run in parallel. Lowering the limit leaves active work
alone. In Library, the queue shows the combined transfer rate in MB/s and Mbps. Individual
items show MB/s or KB/s when the downloader reports a speed. Estimates expire after 10 seconds
without an update. Supported native HLS and DASH transfers fetch up to four segments per item
at once. A live player keeps one browser command channel and batches small reads.
Source speed, Wi-Fi, storage and conversion time can still limit throughput.

**Automatic retries.** After a temporary download error, Media Hub tries again up to three
times, waiting 5, 15 and 45 seconds. Waiting items keep their place and release their slot
for other work. Cancel stops the retry. Manual retry starts a new allowance. The queue uses
the original two-hour deadline across retries and checks any supplied backups before waiting.
Only sources with temporary failures are retried. Account checks, access refusals, rate limits
and insufficient storage require attention. The downloader also has its own short request
and segment retries.

For sites beyond YouTube, TikTok, Instagram and X, Media Hub tries yt-dlp’s site-specific and generic extractors. These can find HTML video players, supported embeds, direct media files and unprotected on-demand HLS/DASH streams. If the extractor finds no video, Media Hub also checks one iframe labelled as a player. On a page with multiple entries Media Hub takes the first. If you want a particular video, share its own player page. A site must expose media the extractor can read anonymously. Login, paywalls, DRM, live broadcasts and some custom players prevent downloading.

If ordinary extraction cannot identify a video, Media Hub can open the page in a fresh headless Chromium profile and activate a visible Play control. It blocks new-window ads and scripted page departures, clears explicitly labelled ad overlays covering Play, and retries player controls. It searches visible nested frames and shadow DOM players, favours loaded video, and waits through labelled pre-roll ads. If a player stays empty, it can try up to three other labelled server buttons on the page.

Newly discovered media gets its settling time before another server is selected. Browser
manifest downloads check the actual response for an HLS or DASH playlist and reuse those exact
bytes in the downloader. A misleading playlist URL returning JSON, HTML or other non-playlist
data is skipped; discovery can try another candidate or a labelled server in the same session,
up to six rejected candidates. Attempts share one 30-minute/2 GB browser-transfer budget and
clean up failed partial files. The log records response type and size without its content.
Recognised server changes can replace an active child player while page-redirect and popup
guards remain enabled. Access restrictions, verification challenges and DRM still stop the attempt.

Player clicks also recognise empty transparent layers with a high stacking order that cover most of a frame, even when their names do not identify them as ads. Media Hub checks the control after scrolling, clears up to four eligible layers, and retries once immediately if a new layer intercepts the click. Forms, consent dialogs, access prompts and the player container are left intact. Diagnostics counts cleared overlays and reports when Play remains obstructed. Popup protection permits player libraries to wrap `window.open` during startup and is refreshed before playback controls are activated.

Auto mode also makes one anonymous browser attempt when extraction succeeds but the media transfer returns HTTP 403. Diagnostics records why it switched, and the browser download uses separate temporary files so it cannot resume a different stream's partial download. A 403 alone is reported as a refused request, rather than proof of a login or payment requirement. Rejected pages, explicit access restrictions and DRM still stop the attempt. If the browser's media request also fails, the job stops without another browser retry.

Server discovery also recognises named server containers and links used by embedded-player pages. When the page labels sub/dub groups, retries stay within the selected group. The browser proxy supports 64 simultaneous connections, queues short bursts for up to eight seconds and releases connections idle for 15 seconds. Connection-capacity failures are reported instead of being silently dropped. Diagnostic network errors now identify the destination host and frame, while page paths and queries remain omitted.

Blogger's current `video.g` player starts from an unlabelled clickable poster. Media Hub recognises that specific poster on Blogger, then inspects the video it opens. Auto mode also falls back to the browser when yt-dlp's Blogger extractor cannot parse the newer page layout; an HTTP access rejection does not trigger that retry. HD-server labels used by `animepahe.ch` (`gov-multipart` / `gov-the-embed`) and the same theme's native mirror dropdowns are now recognised. Alternative selection skips the initially selected server and previously attempted choices, while preserving marked sub/dub groups. Diagnostics reports the player kind, control count and each server attempt, and distinguishes a missing control from a control that never loads video. This fixes detection gaps; it cannot make an unavailable upstream video available.

Under **Download → Download options**, select **Use browser playback** before adding a download when normal extraction picks up an advert. The choice is saved with the job and retained on retry. Downloads preserve the player's referrer and browser identity and share only the cookies created in that fresh anonymous session, scoped by their domains. These temporary cookies and the browser profile are removed after the attempt. To enable this once on Termux, run `pkg install x11-repo && pkg install chromium` (the Chromium package includes ChromeDriver). Retry the job after installation. On desktop, use matching Chromium/Chrome and ChromeDriver on PATH. The existing direct downloader works without this optional package.

Browser playback looks for complete video files and HLS/DASH manifests loaded by a player, including in visible iframes. It can also save a complete, clear browser Blob or inline media file up to 32 MB. When only the playing video element is available, Media Hub can record a complete, seekable clip in real time (up to five minutes and 32 MB). It records just the player through its normal browser permissions, including audio when available. Recording is re-encoded and can reduce quality. Discovery allows up to 35 seconds for player loading and retries, a 64 MB network budget and public network addresses. Downloads use anonymous access. A public video that only plays on your phone can be recorded with Android’s Quick Settings screen recorder and imported through **Video editor → Add videos**, where supported.

For these public pages, Media Hub prefers an available rendition within the quality limit and checks the downloaded media locally. If needed it converts to H.264/AAC MP4 and scales the shorter edge down to the selected ceiling. MP3 needs a source audio track.

If a download fails or appears stuck, tap **Diagnostics** on its card. **Save log** downloads a text report to your phone; **Copy log** lets you paste it into a message. The report includes the last stage, timestamped events, tool versions, browser startup errors, player/frame counts, blocked popup/redirect counts, network failures, exit codes and timeouts. Reports are also available for older jobs and active downloads. Refresh the report to see new output. Link paths, queries, media titles and credential headers are removed from exported logs; review the report before sharing and send the failing page link separately.

Use **Check browser setup** in that dialog, or under **Tools and help → Diagnostics and browser setup**, to test Chromium startup and page scripting without visiting a website. The check has a 50-second limit and retains its result. Finding an executable on PATH alone does not establish that the browser can start. The test does not establish compatibility with a particular video site.

Downloads that produce no output for three minutes are stopped with a message naming the stage. Transfers and browser recordings emit activity updates; conversion allows up to 30 minutes without output. The existing two-hour total limit still applies. Logs are kept with the job and removed when you remove it. Shared download reports show the latest attempt rather than repeating every retry, using up to 96 KB of retained log text. The report states when older content was omitted; the full local job log is unchanged. If the web interface is unavailable, export the latest failed job from Termux:

```bash
cd ~/Django-youtube-video-and-mp3-downloader
.venv/bin/python -m mediahub.diagnostics --latest > ~/mediahub-diagnostics.txt
```

The CLI uses `MEDIAHUB_DATA_DIR` when set, otherwise the default data folder. Add `--check-browser` to include a fresh browser startup check. Exporting does not send the report anywhere.

Progress covers individual media streams and can restart when audio begins. “Finishing your file” means FFmpeg is merging or converting. Save completed files through your browser into Android's Downloads. Retry failed/cancelled jobs, filter/search recent history, or remove files you no longer need. Each job saves at most one video.

Library lists all collections and initially shows up to 60 individual downloads, with active jobs first.
Search and filters cover the full history, including grouped files. **Show more history** reveals
another 60 matches at a time, up to 5,000. Inside a collection, **Show more items** displays the next
rows in order. **Filters → Hide watched** skips finished episodes. **Up next** jumps to the first
unwatched item that is ready to play.

The queue starts the oldest eligible items first. Collections retain their original order. At most 1,000 active/queued jobs are accepted, with up to 500 items per group import. Each source stream is limited to 2 GB, and an item times out after two hours across its source attempts; the combined output may be larger. Downloads are refused if free space is below 256 MB. These are guardrails, not a storage quota. Failed single-source partial files remain until their job is removed; failed backup-source attempt folders are removed before trying another source.

**Pause all** stops upcoming downloads while allowing active downloads to finish. The pause setting persists across service restarts. **Resume all** restarts processing. Adding the same video, format and quality twice while it is active is rejected; a different quality is allowed. The browser remembers your last successfully selected format and quality when local storage is available. Titles appear as soon as the downloader retrieves them, and common failures include recovery advice instead of raw extractor output.

## Anime search

Open **Anime**, enter a title and choose a **Source** or leave **All enabled sources** selected.
Filter by **Sub** or **Dub**. Results appear as each source finishes. Matching written titles
are grouped with separate source/language choices; different seasons and alternate names are
not guessed to be the same show. Unlabelled results stay **Unlabelled**.
Sub/Dub labels describe the source version, not a guarantee that a separate subtitle track is
saved. Check the completed download’s subtitle status in Library before queuing a large batch.

Existing Chia Anime browse sources are detected on startup. To add one, open **Search sources →
Set up Chia Anime → Save search source**. You can also paste a browse address like
`https://chia-anime.su/browse?keyword=Beach`. The saved template uses `keyword={query}`.
Search a show by its title. Exact matches appear first. For example, try `Bleach` for that series.
The result shows the site's Sub and Dub counts. **Find episodes** opens a shared episode list
when both languages use the same page. Check the audio on one episode before queuing a season.

Choose a version on a result and tap **Find episodes**. For separate episode links, a strict Sub or Dub
selection includes only episodes explicitly labelled with that version. Choose individual rows or use
**Range**, check the selected count, then tap **Queue**. Anime selects MP4 and browser playback and keeps
your saved video quality. **Open source**
and **Open search** are available if a site needs manual inspection.

**Search sources** starts with editable AnimePahe.ch, AllManga and Miruro entries. Enable, disable,
edit or remove them, or add a compatible source using a search address containing `{query}`.
These are configured search targets, not a promise that every site is available or every player
can download. Failed and verification-blocked sources are shown separately from empty results.
AllManga searches its public Sub and Dub catalogs separately and keeps partial results.

If the browser loses its connection to Media Hub, it retries the search request or
progress check up to three times. A search ID lets it recover a lost response without
running the same search twice. If Termux restarted, tap **Search** again. When the
local service is unreachable, you can still open the configured search page directly.
Chia Anime searches read the public results grid first and only start Chromium if
the page needs rendering.

Termux checks one source at a time. Other systems check two. Each attempt has a 70-second limit and each search a 210-second overall limit.
A temporary failure triggers up to three automatic retries of that source after 2, 4 and 8
seconds. Results from other sources stay visible. Cancel stops searches and pending retries.
Successful complete searches are cached for ten minutes. The circular **Search again** button refreshes them. Settings persist across restarts; the recent search and language
filter are remembered in this browser. Up to twelve sources can be configured. Search reads
the first results page (up to 40 matches per catalog); refine the query for more results.
The latest three source logs are included in **Check setup / get log**. See
[search compatibility and verification](docs/ANIME_SEARCH.md) for current evidence and limits.

## Multiple links, series queues and changing sources

Update the existing Termux installation:

```bash
cd ~/Django-youtube-video-and-mp3-downloader && bash termux/update.sh
```

For a simple list, paste one URL per line into **Media link**. For more options, open **Download → Multiple links or a series**.

1. Paste one public page per line and choose **Review links**, or enter a series page and choose **Find episodes**. Discovery reads the current page in a fresh Chromium session. You control when to queue downloads.
2. Name the collection. For a series, include the season and language. Select individual entries or tap **Range** to choose rows by number. Numbered episodes appear in numerical order. Pasted links keep their original order.
3. Expand any row to check its source and add up to two backup pages for the same item and language. You can also paste lines as `Episode 1 | primary URL | backup URL | second backup URL`.
4. Tap the format summary to change MP4 or MP3, quality or browser playback. Check how many items are selected, then tap **Queue**.
5. In **Library**, choose **Open collection** to see the items in order, or **Play ready in VLC** to open completed items. **Manage collection** contains pause, resume, retry, cancel and ZIP download controls. Each ZIP filename starts with the order number and item label. The archive streams without creating a second copy on the server.

A failed item does not stop later ones. The worker tries explicitly supplied backup links in order, with separate temporary files and a shared two-hour limit. Diagnostics records each source attempt and the active hostname. **Details → Change source** on a waiting, failed or cancelled item replaces its page and requeues it in the same group position. Pause holds upcoming items and scheduled retries. Active downloads finish. Restart preserves queued entries and paused groups; interrupted downloads need Retry. Duplicate batch submissions are idempotent, and already queued/saved primary URLs at the same format, quality and mode are skipped. Different mirror URLs are not assumed to be the same video.

Use **Tools and help → Saved source links** to keep up to 30 editable site or series bookmarks with preferred browser mode. **Use preferences** fills the series-page field and applies that mode; paste the matching episode URL to change an episode source. These bookmarks are separate from the searchable providers in **Search sources**. Search groups matching written titles, but it does not assume episodes on different sites are equivalent or automatically assign them as backups.

**Find episodes** is limited to links on the loaded page with episode labels or recognizable episode-list markup, including open shadow roots. It does not guess hidden API URLs, follow pagination, choose a season, or import buttons without links. Import further pages separately or paste their links. The search has a 75-second outer limit, and its log is included in **Check setup / get log**. This release queues existing episodes; it does not schedule checks for future releases.

The covered-Play recovery now hit-tests exposed areas of the same Play control when decorative artwork covers its centre. It keeps the existing transparent-overlay and popup guards. This was tested with a nested custom player matching the reported `media-play-button` plus logo obstruction. Unknown dialogs, verification, login, payment and DRM remain stopping conditions. Full-length episodes require an accessible stream or file: the existing five-minute/32 MB recording fallback is not an entire-series recording solution. Supported text subtitle tracks are saved in new MP4 downloads when discovery and transfer succeed; they are not burned into the picture. Check the saved subtitle status before a large batch.

See [the anime compatibility notes](docs/ANIME_COMPATIBILITY.md) for the recent Reddit research, supported player patterns, verified tests and remaining live-site checks. Site names are not a guarantee that every episode or mirror works.

## Storage and service management

- Data and downloads: `~/.local/share/mediahub` (outside the checkout).
- Private configuration: `~/.config/mediahub/env`.
- Service log: `~/.local/state/mediahub/current`.
- Deployment result: `~/.local/state/mediahub/deploy-status.txt`.
- Deployment logs: `~/.local/state/mediahub/deploy/current`.
- Health check at `/health` on your saved port. Use the address printed at startup, which may differ from the default port 8083.

If Media Hub keeps going offline, check it in Termux before restarting anything.

```bash
cd ~/Django-youtube-video-and-mp3-downloader && python termux/recover.py --diagnose
```

This reads only local status. It reports the saved port, the Off marker, the running
and checked-out revisions, and up to six recent starts. The process count includes
other visible processes under the same Android user ID. It cannot tell you which
processes Android may terminate. An interrupted start means the prior process left
no clean stop record. A force stop, device restart or unexpected kill can all do this.
History starts with the first launch of this release. The report omits titles, URLs,
credentials and raw log lines. No additional monitoring service runs.

If the app shows **Reconnecting**, open Termux and check the local listener. Use `--wait` for a read-only check during startup. The command without a flag can bring up a missing, enabled Media Hub service.

```bash
cd ~/Django-youtube-video-and-mp3-downloader
python termux/recover.py --wait
python termux/recover.py
```

A process ID can appear before the web page is ready. For an immediate read-only check use `python termux/recover.py --check`. With `--wait`, the check allows about 25 seconds for a cold start. A response must identify Media Hub and confirm that both workers are running. If Termux itself exits with signal 9, the browser cannot bring it back. Reopen Termux and keep it visible during the check.

At startup Media Hub reserves its own library and loopback port before opening the database. A port conflict leaves the queue alone. Existing download and export queues get 10 and 15 seconds respectively before processing resumes, giving you time to open the app and pause downloads. An empty queue has no startup delay. Your saved concurrency, pauses and retry limits stay in place.

Recovery reads the saved port and checks the service name and readiness. It leaves running processes, an occupied port and the Off setting alone. It does not update packages, restart the shared supervisor or change other apps. If the command says ready but the browser still shows the offline page, open the printed address in Chrome while Termux is visible in split screen.

After the new browser worker loads once, interrupted page opens retry while visible and return to the same link when Media Hub responds. The worker never caches the library or resubmits a download. Browser recovery needs Termux running. It cannot restart Android processes. If Admin Hub is also offline, its independent recovery command on the AYCF Termux branch is `cd ~/aycf-trip-planner && bash termux/aycf hub`.

```bash
sv status mediahub mediahub-deploy
sv restart mediahub
sv down mediahub
cat ~/.local/state/mediahub/deploy-status.txt
```

The `mediahub-deploy` service waits one minute after it starts before running Git, then checks `master` every five minutes. On the standard public HTTPS checkout, Termux
can check the public GitHub branch reference without launching Git helpers on each
idle poll. A poll that finds Admin Hub changing another app defers until the next interval.
The watcher and Hub share `~/.local/state/termux-apps/change.lock`. The GitHub request sends no credentials or library data. All changes still go
through Git. Other remotes, failed checks and pending installations use the normal Git path. It fast-forwards clean checkouts, normally checks dependencies and restarts the app if enabled. When the watcher verifies that only the offline client and recovery tools changed, it checks readiness without restarting a running app. Dirty checkouts, other branches and divergent history are left alone. Failed deployments are reported and retried. Stop the watcher with `sv down mediahub-deploy` if you want to keep the app stopped during updates. To update manually, run `bash termux/update.sh`.

A release that is compatible with the running backend may opt into delayed activation with a `MediaHub-Activation: next-start` Git trailer on the final merge commit. This keeps playback and downloads running. The server and watcher use the new startup code on their next normal starts. The watcher still requires a known successful installation and checks the prior backend, dependency file, registration and supervisor code before accepting this mode. Consecutive releases can wait together only when each explicitly opts in and passes the compatibility checks.
`termux/update.sh` leaves a healthy instance alone when its live revision matches the checkout.
A changed backend may need a restart. Run the manual update when downloads, exports and playback
are idle. The updater itself picks up changes at its next normal launch.

Updates reuse installed tools and check Python requirements locally first. A normal code update needs Git access but skips the Termux package mirrors and Python package index when everything is installed. The watcher reports missing system tools so you can install them with `bash termux/install-service.sh`.

If Git finished updating but Termux reports **File has unexpected size**, the package mirror may be out of sync. Run `termux-change-repo`, choose a different mirror for Main and any enabled X11 repository, then run `pkg update`. Once that succeeds, run `bash termux/install-service.sh` from the checkout to finish the update. See [Termux package management](https://github.com/termux/termux-packages/wiki/Package-Management) for mirror settings.

Edit `MEDIAHUB_PORT` in the private env file and rerun the installer to change ports. For first installation, `MEDIAHUB_PORT=8083 bash termux/install-service.sh` sets it. `MEDIAHUB_DATA_DIR` and `MEDIAHUB_ADMIN_URL` are also configurable there. Termux services resume when its service supervisor starts. Android reboot startup requires your existing Termux:Boot setup to start that supervisor; Android battery restrictions can still suspend Termux.

When restarted, queued jobs remain queued and interrupted jobs become failed with a retry action. Download subprocesses are terminated on normal service shutdown. The process lock prevents duplicate workers using the same data directory.

YouTube can change extraction behaviour or require account verification. Update the extractor when needed:

```bash
.venv/bin/python -m pip install --upgrade 'yt-dlp[default]'
sv restart mediahub
```

The installer includes Node.js and FFmpeg; yt-dlp's bundled EJS dependency handles current YouTube JavaScript extraction. See the [yt-dlp documentation](https://github.com/yt-dlp/yt-dlp) for upstream limitations. Download content you own or have permission to save.

## Development

Python 3.10+; FFmpeg and Node.js for real downloads.

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest -q
.venv/bin/python run.py
```

Tests use simulated downloader subprocesses and temporary data; they do not download from YouTube. The previous Django/pytube/moviepy implementation is retained in Git history. Its committed database is no longer tracked or used; existing local files are not migrated into the new queue.

## TikTok support

Individual public video URLs (`www.tiktok.com/@creator/video/…`) and official short links (`vm.tiktok.com`, `vt.tiktok.com`, `www.tiktok.com/t/…`) use the same queue, MP4 and MP3 options. Tracking parameters are discarded. Profiles, photo slideshows and live streams are excluded. For TikTok portrait video, the quality ceiling uses the shorter edge (for example, 720 × 1280 fits 720p). If TikTok offers no format within the limit, choose a higher quality.

Short links are resolved by yt-dlp in the background. Different short links pointing to the same video are not deduplicated before resolution. Links to the four social platforms retain their dedicated individual-post extractors. Watermark-free output is not guaranteed. Availability depends on TikTok's regional, login and extraction restrictions; no account or cookie handling is added. See [yt-dlp's TikTok extractor](https://github.com/yt-dlp/yt-dlp/blob/master/yt_dlp/extractor/tiktok.py). Live TikTok downloads need verification on the phone.

## Instagram, playback and phone sharing

Paste public Instagram Reel/video-post links (`instagram.com/reel/…`, `/reels/…`, `/p/…`, or legacy `/tv/…`). Links with a creator name before the post type are also accepted. Tracking parameters are removed and shortcode aliases normalize to one URL. Captions containing one supported link can be pasted directly. Multiple different links are rejected so one job always represents one requested video.

Instagram carousels save the first video entry only. Photo-only posts cannot produce a video. Profiles, Stories, live streams and Instagram `/share/…` short links are not supported in this release; use the original Reel/post URL. Instagram may require login, restrict anonymous access or rate-limit requests. No credentials or cookie import is included. MP4 and MP3 use the same queue and retries; quality for TikTok and Instagram is limited by the shorter edge for portrait clips.

Open a saved file in VLC or use **Play** or **Listen** for an in-browser preview. **Details** includes **Save file** and **Original page**. Playback supports byte-range requests and continues while the queue refreshes. Audio and video quality preferences are remembered separately.

### Share from Android through Termux

Run this once after updating:

```bash
cd "$HOME/Django-youtube-video-and-mp3-downloader"
.venv/bin/python termux/install-share.py
```

Choose **Share → Termux** in the source app. Media Hub opens with the link filled in; choose the format and tap Add download. The bridge reads the current port from `~/.config/mediahub/env`, including a custom port such as 8084. It never executes that configuration file as code. Both Termux and the Media Hub service need to be running.

The setup preserves an existing `~/bin/termux-url-opener` and explains how to use the fallback if that hook belongs to another app. It does not take over an existing share workflow. For custom configuration locations, export `MEDIAHUB_CONFIG_DIR` in your share-launch environment.

### Add Media Hub to the home screen

Use **Add to phone** when offered, or your browser's Install/Add to Home screen menu. The manifest includes a GET share target that only fills the form; no download is queued until you submit it. Direct appearance in Android's share sheet depends on the browser and installation mode, particularly for localhost apps. Use the Termux bridge when direct sharing is unavailable.

The service worker never caches session pages, APIs or media. It displays an offline explanation if the service is stopped, keeping the shared URL available for a retry. Local-only hosting still applies.

### Installation reliability

The installer now waits for runit's supervision FIFO before enabling either the app or updater, avoiding the initial `unable to open supervise/ok` race. It also checks that FFmpeg actually executes and reports `pkg upgrade` guidance for broken native libraries. The existing saved port and admin registration are preserved.

### Instagram video works differently from audio

Instagram may publish MP4 video and M4A audio as separate streams. Media Hub now merges these with FFmpeg and also accepts combined video/audio files. Known dimensions within the selected short-edge limit are preferred; if the platform supplies no dimensions, an MP4 stream can still be selected, but its resolution cannot be guaranteed in advance. If only a known higher-resolution format is available, choose a higher video quality rather than repeatedly retrying the same limit.

## X / Twitter

Paste a public video-post URL from `x.com` or `twitter.com`, including mobile links and shared captions. Tracking parameters are removed and both domains normalize to the same post URL for duplicate detection. A post downloads its first video; a link ending in `/video/2` (or another positive index) preserves that media selection.

MP4 and MP3 use the existing queue, playback, retries and phone sharing. X/Twitter has its own collection filter. MP4 quality uses the shorter-edge ceiling, supports split or combined streams, and accepts silent MP4 clips; silent clips cannot produce MP3 audio. Profiles, search, Spaces, photo links and `t.co` redirects are excluded; copy the original post link. X retries use public endpoints only. Saved X account cookies are not used. Live X extraction still needs verification on the phone.

## Local video editor

Open **Editor** or `http://127.0.0.1:8083/editor` on your configured port. Choose **Add videos**
or **Add audio** for files on your device. For completed downloads, choose **Details → Open in editor**
in Library, then confirm **Add to timeline**. Each import creates a separate copy of up to 2 GB on
the device running Termux. The timeline is saved in this browser. Deleting an editor copy leaves
the original file untouched.

After adding video, use **Preview**, **Timeline**, **Clip** and **Export** to move between sections.
Select a clip to trim, change speed or adjust volume. You can reuse clips, add voiceovers,
preview the timeline and save the finished export.

### Layered timeline

The video sequence is gapless: drag a video block to reorder it, or drag its left or
right handle to trim or restore footage within the original source. Following
videos and their linked audio move together. The linked audio lane shows the sound
belonging to each video; choose **Detach audio** to mute that video and place its
sound on an independent audio track for separate trims and movement.

Add music or voiceovers to **A1, A2 or A3**. Drag a block horizontally to set when it
starts, or vertically to change tracks. Audio on all three tracks mixes together,
including overlaps on the same track. Edge handles trim source audio; extending a
handle restores available source. To repeat a section, enable **Loop** in its
controls: source in/out chooses the repeating section, and the edge handles then
change the loop's occupied timeline length. Audio beyond the final video is omitted.
Moving/reordering video does not move detached audio or other independent audio.

Tap the ruler or move the Playhead slider to seek. Select a clip and use **Split at
playhead**, **Duplicate**, or exact source in/out, speed, volume and position fields.
Looped audio must have looping turned off before splitting. **Zoom**, **Fit**,
optional edge/playhead snapping and **Undo/Redo** help with precise edits. Arrow
keys on trim handles adjust 0.05 output seconds (Shift: 0.5); arrow keys on clip
bodies move audio or reorder video. Ctrl/Cmd+Z undoes timeline edits outside inputs.
Edits auto-save; undo history lasts until this page closes. Deleting an imported
copy also removes its clips and clears undo history. This is a single video
sequence with layered audio; visual overlays and compositing are not included.

### Reverse clips

Select a video or audio clip and enable **Reverse** in its controls. The selected
source in/out section plays backward; speed and volume still apply. A video's
linked audio reverses with it. Use **Detach audio** to control its direction
separately, or set the clip volume to zero for silent reverse footage. Independent
audio can also be reversed, including a trimmed section repeated with Loop.

Timeline edge handles and Split follow playback direction: trimming the left edge
of a reversed clip removes material from its source out point. Source in/out
fields always describe the original file. Reverse survives duplicates, undo/redo,
draft saves and export.

Reverse video is prepared in short lossless chunks on disk (targeting 64 MiB of
frame planes per chunk, plus decoder overhead); decoded audio sample
frames are reversed in bounded disk reads. This avoids buffering an entire long
clip in RAM, but needs extra temporary storage and processing time. The lossless
export copies prepared reverse frames rather than encoding them again. Reverse
preview limits backward seeking to eight requests per second to reduce phone load.
Lossless export retains the selected decoded video frames in reverse order without changing their
pixels. Sparse variable-frame-rate footage retains its frames; preview timing is
approximate. Browser preview uses silent backward frame seeking. Reversed audio
is omitted from quick preview and is heard in the exported file. Exported Instagram
MP4s can be previewed with sound in the page; lossless masters need a compatible player.

### Quality choices

**Lossless master is the default.** It uses FFV1 video with uncompressed 64-bit
floating-point PCM audio in MKV. There is no resizing, chroma reduction, bit-depth
reduction or forced frame-rate conversion. All retained source frames are encoded;
speed changes modify their timestamps. Exact decoded pixel hashes are tested for
8-bit, 10-bit and 4:4:4 sources, including 60 fps footage and speed changes. Unchanged
PCM audio is compared sample-for-sample. Trimming removes content; speed, volume
and music edits intentionally alter the output. Lossless encoding does not mean
an edited file is byte-identical to its original compressed source.

To avoid silent conversions, a lossless timeline requires matching source dimensions,
orientation, pixel format, sample aspect ratio and color settings. Audio sources
(including music) need matching sample rates, channel counts and layouts. Export
incompatible clips separately, or explicitly choose the Instagram copy. Unsupported
native pixel formats fail instead of falling back to a lower-quality format. HDR
(including PQ, HLG and detected Dolby Vision/mastering metadata) is rejected in both
profiles until color-managed output is supported. Keep the original HDR footage.
Lossless MKV files need a compatible player, such as VLC; direct Instagram upload
and browser preview are not offered for this archival format.

**Instagram MP4 is a separate, explicitly lossy choice.** A confirmation checkbox is
required before the server will queue it. The canvas choices are Reels/Stories
1080×1920, Feed 1080×1350, square 1080×1080, or landscape 1920×1080. Sources fit
without cropping, using Lanczos scaling and padding. Output is H.264 High profile,
CRF 16, medium preset, with a 20 Mbps maximum rate / 40 Mbps buffer and AAC stereo
256 kbps / 48 kHz. It uses 30 fps, or 60 fps when source frame rates exceed 30 fps.
This preset prioritizes quality but is **not lossless**: resizing, conversion to
8-bit 4:2:0, frame-rate normalization and H.264/AAC encoding can change the result.
Upscaling cannot create source detail. Instagram can recompress uploaded videos;
no export preset can guarantee that Instagram preserves the original quality.

Each segment's audio remains uncompressed until the final export, including when
mixing music, avoiding a second AAC generation. Encoded video segments are joined
without another video encode. Keep a lossless master and make a separate Instagram
copy for sharing. The source-backed design references are the
[FFV1 specification](https://github.com/FFmpeg/FFV1),
[FFmpeg filter documentation](https://ffmpeg.org/ffmpeg-filters.html), and
[Meta's description of Instagram video encodes](https://engineering.fb.com/2022/11/04/video-engineering/instagram-video-processing-encoding-reduction/).

### Storage, preview and updates

Imports and completed exports live in `MEDIAHUB_DATA_DIR/editor` (normally
`~/.local/share/mediahub/editor`) until deleted through the page. The timeline saves
in this browser's local storage; clearing site storage removes that draft. Export
recipes and status persist on disk. Quick preview uses original browser-playable
clips, trim points, speed and the audio layers. Browser timing is approximate;
final framing, audio limiting and volume boosts are applied on export. Finished Instagram MP4s can be previewed in the page.

Limits: 2 GB per imported file, 50 video clips, 20 independent audio regions across
three audio tracks, two hours per output, three
active/queued exports, and one running export. Lossless masters can be very large:
a conservative disk-space check allows for native decoded video, audio,
intermediate segments and the final file. The worker also checks remaining free
space while processing. Source copies and temporary upload buffering need extra
storage. Keep Termux running and allow time for high-quality encoding on a phone.
Interrupted exports are marked failed after a restart; export the saved draft again.
Queued jobs from the older compressed-only editor are marked failed on upgrade so
that a quality profile must be selected explicitly. Existing completed MP4 downloads
remain available. Intermediate files are cleaned after completion/failure/cancellation.

After merging an editor update, run from your Media Hub checkout:

```sh
cd ~/Django-youtube-video-and-mp3-downloader
bash termux/update.sh
```

The existing deployment watcher can also apply merged updates. FFmpeg is installed
by the Termux setup (`pkg install ffmpeg` repairs a missing installation). `/health`
reports the downloader and editor worker status. Run `python -m pytest -q` with
FFmpeg/ffprobe installed for real media integration tests; CI installs them.
Run `node --test tests/timeline_model.test.cjs` for timeline geometry tests.
