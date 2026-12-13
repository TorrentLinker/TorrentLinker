# c411 release requests

Checked 13 December 2026 for TorrentLinker #187. It replaces the 11 December note, which could not reach the requests section signed out.

**c411 has a working Requests API, but only a signed-in website session can use it.** The API key and the OIDC scopes don't cover it. Listing, reading and matching need only GET calls. A request is filled by proposing the infohash of a torrent already published on c411, and the request's author then has three days to accept it.

## How this was checked

The Owner allowed read-only use of their signed-in browser session. A GET-only client refused any other method. It made about 30 GET calls under the Owner's account and changed nothing on c411. The routes and request bodies of write calls come from c411's own page scripts, which anyone can download. None of them was sent. Field names, types, counts and status codes were kept; usernames, descriptions and account values were not.

The member role grants `torrent_request:read`, `torrent_request:comment` and `torrent_request:fill` ([role list](https://c411.org/_nuxt/SAtTY_aC.js)), so the reads and the fill below are member operations.

## Access

| Route family | Signed out | API key / OIDC |
| --- | --- | --- |
| `/api/requests…` | 401 | No scope exists |

The scopes an API key or OIDC client can request are `drafts:rw`, `templates:read`, `upload:write`, `torznab:read`, `profile:read` and `free-dl:spend`, plus `tracker:passkey` ([integration settings](https://c411.org/_nuxt/C6ggvxQf.js), [OIDC discovery](https://c411.org/.well-known/openid-configuration)). None covers requests. The session's rate-limit headers were `x-ratelimit-limit: 1200` for request routes and `60` for the work search, with `x-ratelimit-remaining` and an epoch `x-ratelimit-reset`.

TorrentLinker already reaches session-only c411 routes through the browser companion (`companion_extension/collect.js`, `community.js`). Requests fit that path: fixed routes, the c411 account checked before each command, and owner approval before any write. A server process holding no session can't list requests.

## Reading requests

`GET /api/requests` takes `status`, `sort`, `category`, `search`, `mine`, `following`, `page` and `limit` ([list page](https://c411.org/_nuxt/BXAWJn50.js)).

- `status`: `open`, `pending`, `filled`, `closed`, `rejected` or `contested`. `all` returns 400; omitting it returns every status.
- `sort`: `newest`, `votes` or `oldest`.
- `category`: the numeric ID from `GET /api/categories`.
- `limit`: at most 100, otherwise 400 "Number must be less than or equal to 100".

The response is `{requests: [...], pagination: {page, limit, total, totalPages}}`. On 13 December there were 8,575 requests: 3,176 open, 59 pending, 5,113 filled, 220 closed, 6 rejected and 1 contested. Reading every open request takes 32 calls.

Each row has `id`, `title`, `description`, `status`, `categoryId`/`categorySlug`/`categoryName` (all null on about 30% of rows), `subcategoryId`, `upvotes`, `commentsCount`, `followerCount`, `totalStaked`, `createdAt`, `authorId`/`authorUsername`, `filledByTorrentId`, `tmdbId`, `releaseYear`, `posterUrl`, `workProvider`, `workLabel`, `workUrl`, `criteria`, `hasVoted` and `isFollowing`.

`GET /api/requests/{id}` returns `{request, proposal}`. It adds `tmdbType`, `filledByTorrentHash`, `filledAt`, `closedAt`, `closeReason`, `closedBy`, `updatedAt`, `canVote`, `canModerate`, `canArbitrate`, `isAuthor` and `myStake`. `proposal` is null or `{id, status, torrentHash, validationDeadline, rejectReason, rejectedByModeration, contestDeadline, contestReason, arbitrationDeadline, decisionNote, createdAt, isProposer, isRefuser}`.

`GET /api/requests/{id}/comments?page=` returns `{data, meta: {total, page, perPage, totalPages}, requestAuthorId}`.

### What a request identifies

In a sample of 300 open requests sorted by votes:

| Field | Coverage | Values |
| --- | --- | --- |
| `workProvider` | 124 of 300 | `tmdb` 118, `rawg` 4, `discogs` 2. Open Library is also offered when creating a request. |
| `tmdbId` | 118 | Set when the provider is TMDb; `tmdbType` on the detail tells movie from series. |
| `releaseYear` | 124 | |
| `workUrl` | with the provider | e.g. `https://www.themoviedb.org/movie/<id>`, `https://www.discogs.com/master/<id>` |

More than half of open requests carry only a title and free text. Matching them against the Library means comparing titles and must stay a suggestion.

`criteria` depends on the category. Films & Vidéos uses `resolution` (`SD`, `720p`, `1080p`, `2160p`), `language` (`VFF`, `MULTI`, `VF`, `VOSTFR`, `VF2`, `VFI`, `VO`, `VFQ`, …), `source` (`WEB-DL`, `WEBRip`, `Remux`, `HDLight`, `BDMV`, `4KLight`, `BluRay`, `HDTV`, …) and `season` (a number). Audio uses `format` and `source`, ebooks `format` and `language`, games and applications `platform`. Every value is a list, and a request may carry no criteria.

`totalStaked` is the bounty in Zen. Members stake up to 250 Zen per request in total. In the sample the median was 0 and the maximum 250.

`GET /api/requests/works/search?category=<slug>&q=<text>` returns `{provider, results: [{provider, ref, title, subtitle, year, posterUrl, url}], unavailable}`. Its limit is 60 calls per window ([work search](https://c411.org/_nuxt/BgPbZs31.js)).

## How a request is filled

From the [request page](https://c411.org/_nuxt/DdNo02HS.js); none of these calls was sent:

1. A member proposes a torrent: `POST /api/requests/{id}/fill` `{torrentHash}`, with a 40-character hex infohash. The page then says the author has three days to accept it and that the bounty is paid on acceptance.
2. The request becomes `pending`. Its `proposal.status` is `pending` with `validationDeadline` three days after `createdAt` (observed on a live pending request).
3. The author accepts (`POST …/proposal/accept {proposalId}`) or rejects with a reason of 10–1,000 characters (`POST …/proposal/reject {proposalId, reason}`). A proposer may withdraw (`DELETE …/proposal`). `DELETE …/fill` withdraws a fill and reopens the request; which roles may send it was not established.
4. A rejected proposer may contest (`POST …/proposal/contest {reason}`), and a member with `canArbitrate` who has not staked decides (`POST …/proposal/arbitrate {proposalId, decision, note}`).
5. When accepted, the request becomes `filled`. `filledByTorrentHash` equals the proposal's `torrentHash`, and `filledByTorrentId` is the c411 torrent ID. `GET /api/torrents/{hash}` returned that torrent with matching `id` and `infoHash`. Every filled row in two pages of 100 had a torrent ID.

The other writes, which TorrentLinker doesn't need, are `POST /api/requests` (create, with `confirmCatalogueMatches`), `PATCH /api/requests/{id}`, `POST …/close {reason}`, `POST|DELETE …/follow`, `POST …/vote`, `POST …/stake {amount, idempotencyKey}`, and comment create, edit, delete and like. All writes send the page's `csrf-token` header.

The torrent must already exist on c411 before a fill. TorrentLinker's Upload saves a c411 draft, which the Owner publishes ([ADR 0011](../adr/0011-uploads-start-as-c411-drafts.md)). The fill can therefore only follow publication, using the infohash TorrentLinker computed for the Upload. Whether c411 accepts a torrent still awaiting moderation was not tested.

## What this means for #187

| Acceptance criterion | Status |
| --- | --- |
| API documented | Done here. Session-only, no published contract. c411 can change these routes without notice. |
| List open requests with bounty and status | Possible through the companion: `status=open`, 100 per page, `totalStaked` as the bounty. |
| Listing and matching change nothing | Only GET routes are needed. |
| Filled or closed requests not proposed | `status` is authoritative. Also exclude `pending`, which already has a proposal. |
| Answer through Upload with owner approval | Upload, the Owner publishes on c411, then the Owner approves one `fill` with the published infohash. Nothing is claimed automatically. |
| Shared c411/tr4ker model | Moot: tr4ker is no longer a tracker ([ADR 0031](../adr/0031-tr4ker-is-no-longer-a-tracker.md)). |

Open questions to settle by testing on a disposable request rather than the Owner's live account: whether a torrent under moderation can be proposed, what errors a fill returns (already filled, own request, unknown hash), and whether `search` also searches descriptions.
