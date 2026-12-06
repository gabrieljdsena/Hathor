# AI DJ (Vohithe) — web contract

The AI DJ picks 3-4 local-library tracks per batch and always plays two
Vohithe segments over the transition: an outro recap of the finished batch,
then an intro for the next batch.

## Scope

- Web only for the full voice-over experience.
- Tracks come from `Songs`; Discover’s out-of-library items are not playable.
- The server remains the source of truth for the playback queue.
- Commentary clips are not songs: they never enter `Music_History`,
  `Playback_Events`, the queue, or the library.

## Endpoints

| Route | Policy | Purpose |
| --- | --- | --- |
| `POST /api/v1/ai-dj/start` | `player:control` | create a session, plan the first batch, return state |
| `GET /api/v1/ai-dj/state` | `player:read` | current/next batch, settings, clip ids, status |
| `POST /api/v1/ai-dj/stop` | `player:control` | end the session; leave the current queue |
| `POST /api/v1/ai-dj/feedback` | `player:control` | like/dislike/new-set signals |
| `GET /api/v1/ai-dj/settings` | `player:read` | DJ preferences |
| `PUT /api/v1/ai-dj/settings` | `player:control` | update DJ preferences |
| `GET /api/v1/ai-dj/clips/{id}/audio` | media token | range-stream a commentary clip |
| `POST /api/v1/ai-dj/library-search` | shared `AiDj:Token` | assistant tool: search the session owner's full library |

The client starts playback after `start` with:
`PUT /player/queue` + `POST /player/play`, source `{ type: "ai_dj", id: sessionId }`.

## Batch flow

1. Start plans batch 1 synchronously and generates its intro.
2. A background prefetch plans batch 2 while batch 1 plays, then appends its
   files to `Playback_State.NextFiles`.
3. The same prefetch generates batch 1’s outro recap and batch 2’s intro, plus
   both TTS clip sets. This happens while the current batch is still playing so
   there is no delay at the boundary.
4. Near the end of the last track of batch N, the web player starts batch N’s
   outro followed by batch N+1’s intro through a separate voice bus. Music stays
   ducked; the normal crossfade still advances the server queue.
5. Commentary is always on while the DJ is active. Auto/Off are not exposed.
6. If TTS is not ready at the boundary, the player holds the transition and
   retries voice synthesis. It starts the outro â†’ intro sequence and advances
   only after both clip sets exist.
7. Each batch randomly selects 3 or 4 tracks. Discovery level and vibe brief are
   randomized unless supplied; language follows the assistant output-language
   setting, with `auto` resolved by the assistant.
8. The first session of the local day asks Vohithe to greet the player once in
   the first intro. The name is optional and chosen naturally by the model.
9. Upcoming tracks are hidden in the web interface while the DJ is active; the
   queue is closed and the DJ page shows only the current track and set counts.
10. A new source or a queue edit outside DJ mode ends the session.

## Data sources

Hathor builds the candidate pool and taste snapshot from:

- `Playback_Events` (recency/frequency + completion/skip quality),
- `Music_History` (legacy/offline plays; merged with events, no double count),
- `Song_Playlist` + `Playlists` (curation),
- `Rec_Feedback` (discover signals),
- `Daily_Mix` and library metadata,
- current playback context.

Vohithe may also use her own `user_prefs` and `user_profile`, but she may choose
only files supplied in `candidate_tracks`.

## Explicit track requests

If the player names a specific song/artist in the brief, Vohithe must play it
on the first try:

- The assistant calls `search_library` (the tool described below) and/or
  pre-searches the brief through Hathor's session-scoped endpoint.
- The plan response carries `must_play_files` with the exact searched file.
- Hathor validates those files against the live library (not the candidate
  pool), prepends them, and bypasses the recent-play and artist-cap filters
  for them. The request applies to batch 1 only; the brief persists across
  batches and must not replay the same file every set.
- If the request cannot be resolved, Vohithe says so instead of silently
  substituting a different track.

`POST /api/v1/ai-dj/library-search` request:
`{ "sessionId": "<uuid>", "query": "song or artist", "limit": 8 }`
(authenticated with the shared `AiDj:Token`). Response:
`{ "tracks": [{ "file", "title", "artist", "album", "genre", "year", "duration" }] }`.
It searches the session owner's whole `Songs` library with the existing fuzzy
matcher; no candidate caps or recent exclusion.

## Assistant contract

`POST /api/dj/plan` on `ai-waifu-assistant`, Bearer `DJ_API_TOKEN`.

Request: `session_id`, `language`, `batch_size`, `brief`, `first_today`,
`listener_name`, `previous_batch`, `recent_tracks`, `candidate_tracks`, `taste`.

Response: `track_files`, `must_play_files`, `language`, `mood`, `reason`,
`voice_ready`, plus `outro` and `intro` objects. Each segment has `text` and
`clips` (`audio` base64, `mime`, `duration`, `text`, `gain`). The outro is
null/empty for the first batch; every batch has an intro.

The assistant exposes a `search_library` function alongside `pick_dj_batch`
(Gemini function calling, also forwarded to the local OpenAI-compatible
model). Its request is `{query, limit?}`; it calls Hathor's
`/api/v1/ai-dj/library-search` and feeds the returned tracks back as a
function response. Assistant env: `HATHOR_URL` (default
`http://127.0.0.1:5051`), `HATHOR_TOKEN` (falls back to `DJ_API_TOKEN`),
optional `HATHOR_CA`, `HATHOR_TIMEOUT`.

`POST /api/dj/tts` accepts `{text, language}` and returns clips for one segment.
Hathor uses it to retry failed voice synthesis without replanning tracks.

`POST /api/dj/transcribe` accepts `{audio, language}` with a short base64 WAV
and returns `{text}`. The web DJ page uses it for spoken vibe input.

## Configuration

```json
{
  "AiDj": {
    "Enabled": true,
    "AssistantBaseUrl": "https://127.0.0.1:5000",
    "Token": "<DJ_API_TOKEN>",
    "TimeoutSeconds": 30,
    "BatchSize": 3,
    "ClipDirectory": "data/ai-dj",
    "VoiceLeadSeconds": 10,
    "DuckLevel": 0.18,
    "AllowInsecureTls": false
  }
}
```

`Token` belongs in `appsettings.Secrets.json` or `AiDj__Token`.
`AllowInsecureTls` is for local self-signed certificates only.

## Fallbacks

- Planner unavailable: local deterministic selection, template outro/intro text.
- Invalid assistant picks: validate against the candidate pool, searched
  library files, and `must_play_files`; repair the rest from the fallback list.
- Library search unavailable: keep the candidate-only plan; an explicit
  request is reported as unresolved instead of being silently replaced.
- TTS unavailable: keep the selected tracks, store the segment text, retry
  `/api/dj/tts`, and hold the boundary until both clip sets are ready.
- Next batch tracks not ready: rebuild/prefetch before the boundary; if still
  unavailable, hold and show the waiting state.
- Manual skip/stop cancels the pending transition and clears the hold.
