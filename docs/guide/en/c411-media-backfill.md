# Backfill C411 film and series metadata

Set `TL_C411_MEDIA_BACKFILL: "1"` in the TorrentLinker server's Compose environment and recreate the service. The server uses its configured C411 read key. The backfill can run with the browser closed.

It reads film and series subcategories in flat pages of 100, beginning at the oldest end. When C411 caps a category, the worker divides it by year. It then checks the release hashes in the local film and series indexes for missing work metadata, including undated titles. Removed releases and detail responses without a matching movie or TV record are counted separately. C411 determines the available fields.

One worker sends background requests through the server's C411 indexer, using the primary key and allowing foreground requests to go first. After each backfill request the worker waits at least four seconds, allowing up to 900 requests per hour. It counts API traffic across configured keys and checks the remaining quota reported by C411. At 300 requests remaining on a 1,200-request budget, it pauses until quota returns. Searches can still use that reserve. A search arriving during an in-flight request may wait for that request and the normal API spacing. A rate-limit response delays the same page or hash until the server's retry deadline. Transient failures use increasing delays. Credential refusals wait at least an hour. The worker reads release metadata only.

Check progress on the server with:

```sh
docker exec torrentlinker python -m torrentlinker.media_backfill
```

The phase moves from `listing` to `film`, `series` and `complete`. The next listing slice contains the subcategory, year and page. A null year means all years. `listed` counts release observations and may include repeats between slices. `details` counts individual reconciliation requests that finished. `retry_at` is the earliest next attempt in Unix time. An empty `error` indicates ordinary pacing.

The position and retry deadline live in `media.sqlite` under `c411-media-backfill-v1`. The worker checkpoints after writing each page or detail result. If interrupted before the checkpoint, it replays that write. Restarting the server resumes the pass. To pause it, remove the environment flag and recreate the service. Re-enable the flag to continue. A completed pass stays complete; routine catalogue sync handles new releases.
