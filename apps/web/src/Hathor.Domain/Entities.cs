namespace Hathor.Domain.Entities;

// Mirrors desktop database.sql tables + lowercase remote schema (sync.py).
// All user-scoped tables carry UserId (multi-user delta vs desktop SQLite).

public sealed class User
{
    public Guid Id { get; set; }
    public string Username { get; set; } = "";
    public string PasswordHash { get; set; } = "";
    public DateTime CreatedAtUtc { get; set; }
}

// Server-side login session (multi-login: one row per device). Rotation
// chains via ReplacedById so presenting an already-rotated token (theft
// replay) is detectable — the whole family is revoked on reuse.
public sealed class Session
{
    public Guid Id { get; set; }
    public Guid UserId { get; set; }
    public string RefreshTokenHash { get; set; } = "";
    public bool RememberMe { get; set; }
    public string? DeviceLabel { get; set; }
    public string? IpAddress { get; set; }
    public DateTime CreatedAtUtc { get; set; }
    public DateTime ExpiresAtUtc { get; set; }
    public DateTime LastUsedAtUtc { get; set; }
    public DateTime? RevokedAtUtc { get; set; }
    public Guid? ReplacedById { get; set; }
}

// Personal access token for headless clients (plan §4: hth_ prefix, scopes).
public sealed class ApiKey
{
    public Guid Id { get; set; }
    public Guid UserId { get; set; }
    public string Name { get; set; } = "";
    public string Prefix { get; set; } = ""; // first 8 chars for lookup display
    public string TokenHash { get; set; } = "";
    public string Scopes { get; set; } = ""; // space-separated: player:read player:control library:read
    public DateTime CreatedAtUtc { get; set; }
    public bool Revoked { get; set; }
}

// Change-feed marker for delta sync (GET /api/v1/sync/delta): the
// DbContext stamps this on every insert/update, so no write path needs
// to remember it. Server clock only — client clocks never matter.
public interface ITrackUpdatedAt
{
    DateTime UpdatedAtUtc { get; set; }
}

public sealed class Song : ITrackUpdatedAt
{
    public Guid UserId { get; set; }
    public string File { get; set; } = ""; // PK with UserId; filename in songs folder
    public string? DownloadedLink { get; set; }
    public string Title { get; set; } = "";
    public DateTime DateDownloadUtc { get; set; }
    public DateTime UpdatedAtUtc { get; set; }
    public string? Artist { get; set; }
    // Materialized file tags (indexed search/sort without opening MP3s).
    // File tags stay the source of truth; these mirror them (see Scan).
    public string? Album { get; set; }
    public string? Year { get; set; }
    public string? Genre { get; set; }
    public double DurationSecs { get; set; }
    // Measured integrated loudness in LUFS (ffmpeg loudnorm), null until
    // analyzed. Drives per-track normalization gain (Stage 2); the leveler
    // covers unmeasured tracks.
    public double? LoudnessDb { get; set; }
}

public sealed class Podcast : ITrackUpdatedAt
{
    public Guid UserId { get; set; }
    public string File { get; set; } = "";
    public string? DownloadedLink { get; set; }
    public string Title { get; set; } = "";
    public DateTime DateDownloadUtc { get; set; }
    public DateTime UpdatedAtUtc { get; set; }
    public string? Artist { get; set; }
}

public sealed class Playlist : ITrackUpdatedAt
{
    public long Id { get; set; }
    public Guid UserId { get; set; }
    public string Title { get; set; } = "";
    public string? Description { get; set; }
    public string? Thumbnail { get; set; } // TEXT base64 (sync.py normalizes BLOB→text)
    public DateTime UpdatedAtUtc { get; set; }
}

public sealed class SongPlaylist : ITrackUpdatedAt
{
    public long Id { get; set; }
    public Guid UserId { get; set; }
    public string SongFile { get; set; } = "";
    public long PlaylistId { get; set; }
    public DateTime DateAddedUtc { get; set; }
    public DateTime UpdatedAtUtc { get; set; }
}

public sealed class PodcastTag : ITrackUpdatedAt
{
    public long Id { get; set; }
    public Guid UserId { get; set; }
    public string Name { get; set; } = "";
    public DateTime UpdatedAtUtc { get; set; }
}

public sealed class PodcastTagLink : ITrackUpdatedAt
{
    public long Id { get; set; }
    public Guid UserId { get; set; }
    public string PodcastFile { get; set; } = "";
    public long TagId { get; set; }
    public DateTime UpdatedAtUtc { get; set; }
}

// Chapter marks inside a podcast episode (podcast "timestamps"):
// start offset in seconds, display name, optional end offset. Times are
// media offsets (not wall-clock); EndSecs null means "runs open-ended".
public sealed class PodcastTimestamp : ITrackUpdatedAt
{
    public long Id { get; set; }
    public Guid UserId { get; set; }
    public string PodcastFile { get; set; } = "";
    public string Name { get; set; } = "";
    public double StartSecs { get; set; }
    public double? EndSecs { get; set; }
    public DateTime UpdatedAtUtc { get; set; }
}

public sealed class DownloadJob
{
    public long Id { get; set; }
    public Guid UserId { get; set; }
    public string Qid { get; set; } = ""; // unique
    public string? Url { get; set; }
    public string? Title { get; set; }
    public string? Artist { get; set; }
    public string Status { get; set; } = "queued";
    public double Progress { get; set; }
    public string? Error { get; set; }
    public string? Filename { get; set; }
    public bool IsPodcast { get; set; }
    // Exact disk filename this job must produce (pull: the remote `file`
    // so the merged row resolves). Null = derive from the title as usual.
    public string? TargetFile { get; set; }
    // "download" (normal) or "replace" (same filename, old tags/identity
    // preserved, only DownloadedLink changes). Persisted so retries resume
    // the correct flow.
    public string Mode { get; set; } = "download";
    public DateTime CreatedAtUtc { get; set; }
    public DateTime UpdatedAtUtc { get; set; }
}

public sealed class Lyric : ITrackUpdatedAt
{
    public long Id { get; set; }
    public Guid UserId { get; set; }
    public string SongFile { get; set; } = "";
    public string? LyricsJson { get; set; } // {synced, plain}
    // Per-song highlight timing correction, milliseconds (-20000..20000).
    // Zero = none (no row needed, but harmless when present).
    public int OffsetMs { get; set; }
    public DateTime UpdatedAtUtc { get; set; }
}

// Deferred metadata edit: PATCH on the currently-playing file stores the
// payload here instead of rewriting tags mid-stream (playback stays
// gapless — the streamer holds the file open and tag-size changes would
// shift audio offsets under the playing element). Applied when the track
// changes (PendingMetadataApplier); last write wins per file.
public sealed class PendingMetadataEdit
{
    public long Id { get; set; }
    public Guid UserId { get; set; }
    public string File { get; set; } = "";
    public bool IsPodcast { get; set; }
    public string? Title { get; set; }
    public string? Artist { get; set; }
    public string? Album { get; set; }
    public string? Year { get; set; }
    public string? Genre { get; set; }
    // data: URL | http(s) URL | REMOVE sentinel | null (keep).
    public string? CoverArt { get; set; }
    public DateTime CreatedUtc { get; set; }
}

public sealed class MusicHistoryEntry
{
    public long Id { get; set; }
    public Guid UserId { get; set; }
    public string SongFile { get; set; } = "";
    public DateTime DatePlayedUtc { get; set; }
}

// One row per client playback segment (web/desktop/mobile telemetry).
// Music_History remains the synced "played" feed; recommendation read models
// merge both, preferring events, so a segment can contribute recency and
// completion/skip quality without double-counting the matching history row.
// SegmentId makes unload/retry reports idempotent.
public sealed class PlaybackEvent
{
    public long Id { get; set; }
    public Guid UserId { get; set; }
    public string SegmentId { get; set; } = "";
    public string SongFile { get; set; } = "";
    public double PositionSec { get; set; }
    public double DurationSec { get; set; }
    public bool Completed { get; set; }
    public bool Skipped { get; set; }
    public DateTime StartedAtUtc { get; set; }
    public DateTime CreatedAtUtc { get; set; }
}

public sealed class PlaylistHistoryEntry
{
    public long Id { get; set; }
    public Guid UserId { get; set; }
    public long PlaylistId { get; set; }
    public DateTime DatePlayedUtc { get; set; }
}

public sealed class SyncDeletion
{
    public long Id { get; set; }
    public Guid UserId { get; set; }
    public string TableName { get; set; } = "";
    public string RowKey { get; set; } = "";
    public DateTime DeletedAtUtc { get; set; }
}

public sealed class DailyMix : ITrackUpdatedAt
{
    public Guid UserId { get; set; }
    public string MixDate { get; set; } = ""; // YYYY-MM-DD, PK with UserId
    public string SongFilesJson { get; set; } = "[]";
    public DateTime CreatedAtUtc { get; set; }
    public DateTime UpdatedAtUtc { get; set; }
}

// Discover cache (packages/contracts/discover.md): one row per user per day,
// items as JSON (out-of-library candidates expire fast — no tombstones).
public sealed class DiscoverCache
{
    public Guid UserId { get; set; }
    public string Date { get; set; } = ""; // YYYY-MM-DD, PK with UserId
    // Ranking pipeline version. A mismatch forces a recompute so a deploy
    // cannot keep serving old-algorithm cards for the rest of the day.
    public string ModelVersion { get; set; } = "";
    public string ItemsJson { get; set; } = "[]";
    public DateTime CreatedAtUtc { get; set; }
}

// Daily ranking snapshot with the ranker's feature values, used by offline
// evaluation/re-ranking. User-scoped; one row per day/model version.
public sealed class DiscoverImpression
{
    public Guid UserId { get; set; }
    public string Date { get; set; } = ""; // YYYY-MM-DD
    public string ModelVersion { get; set; } = "";
    public string ItemsJson { get; set; } = "[]";
    public DateTime CreatedAtUtc { get; set; }
}

// CLAP audio embedding cache. OwnerType "song" keys are library filenames;
// "preview" keys are recording MBIDs (30s external preview). JSON stores a
// float array; cosine is computed in-process (no pgvector dependency).
public sealed class TrackEmbedding
{
    public Guid UserId { get; set; }
    public string OwnerType { get; set; } = "song";
    public string OwnerKey { get; set; } = "";
    public string Model { get; set; } = "clap-v1";
    public string VectorJson { get; set; } = "[]";
    public int Dimension { get; set; }
    public DateTime CreatedAtUtc { get; set; }
}

// Global ListenBrainz popularity cache keyed by recording MBID. Shared
// across users (it is public catalog data, not a profile).
public sealed class TrackPopularity
{
    public string Mbid { get; set; } = "";
    public long ListenCount { get; set; }
    public DateTime UpdatedAtUtc { get; set; }
}

// Per-user tuned ranker weights (offline evaluation). Absent = defaults.
public sealed class RankingModel
{
    public Guid UserId { get; set; }
    public string BaseVersion { get; set; } = "";
    public string PresetName { get; set; } = "";
    public string WeightsJson { get; set; } = "{}";
    public int Samples { get; set; }
    public int Snapshots { get; set; }
    public DateTime CreatedAtUtc { get; set; }
    public DateTime UpdatedAtUtc { get; set; }
}

// Public-data response cache (MusicBrainz / ListenBrainz). Global, not
// user-scoped: only catalog/similarity payloads live here, never profiles.
public sealed class RecommendationCacheEntry
{
    public string Key { get; set; } = "";
    public string PayloadJson { get; set; } = "";
    public DateTime ExpiresAtUtc { get; set; }
    public DateTime CreatedAtUtc { get; set; }
}

// Discover feedback (packages/contracts/discover.md): user-scoped implicit
// signals used by the local ranker. Dismissals expire after DismissDays;
// downloads/previews/clicks decay over FeedbackDays.
public sealed class DiscoverFeedback
{
    public long Id { get; set; }
    public Guid UserId { get; set; }
    public string ItemKey { get; set; } = ""; // normalized title+artist identity
    public string? Mbid { get; set; }
    public string Title { get; set; } = "";
    public string Artist { get; set; } = "";
    public string Source { get; set; } = "";
    public string Event { get; set; } = "";
    public string? SeedArtist { get; set; }
    public double? Score { get; set; }
    public DateTime CreatedAtUtc { get; set; }
}

// Cross-device resume spot: one row per (user, device), last write wins.
// Readers exclude their own device id, so a browser never echoes its own
// paused track back as a resume bento (the single-user echo bug).
// QueueFiles carries the writer's Up Next snapshot (file keys, current
// track first) so a tap can restore the foreign queue, not just the file.
public sealed class PlaybackSpot
{
    public Guid UserId { get; set; }
    public string DeviceId { get; set; } = ""; // PK with UserId; client UUID (hathor:device-id)
    public string File { get; set; } = "";
    public double PositionSec { get; set; }
    public bool IsPodcast { get; set; }
    public string? DeviceLabel { get; set; } // human label, e.g. UA substring
    public DateTime UpdatedUtc { get; set; }
    public List<string> QueueFiles { get; set; } = [];
    public string? QueueSourceJson { get; set; } // serialized QueueSource (type+id), null = unknown
}

// Persisted prefs (desktop Settings row id=1 → per-user).
public sealed class UserSettings
{
    public Guid UserId { get; set; }
    public double Volume { get; set; } = 0.7;
    public int LimitDownloads { get; set; } = 3; // clamp 1..20
    public string? BackgroundPath { get; set; }
    public bool CrossfadeEnabled { get; set; }
    public double CrossfadeSeconds { get; set; } = 5; // 1..12
    public string? LastRoute { get; set; } // ex-current_tab
    public string? Browser { get; set; } // yt-dlp --cookies-from-browser
    // Podcast chapter auto-skip: when on, timestamped episodes start at the
    // first chapter and jump to the next chapter at each end time.
    public bool ChapterSkip { get; set; }
    public string? AiDjSettingsJson { get; set; }
}

// Active/current AI DJ run. One row per user; the batch graph is JSON because
// it is read as one snapshot and never queried independently.
public sealed class AiDjSessionRecord
{
    public Guid UserId { get; set; }
    public Guid SessionId { get; set; }
    public string Status { get; set; } = "active";
    public string StateJson { get; set; } = "{}";
    public DateTime StartedAtUtc { get; set; }
    public DateTime UpdatedAtUtc { get; set; }
}

// One generated voice-over clip. Files live outside the library under the
// configured AI DJ clip directory; only their metadata is in the database.
public sealed class AiDjClipRecord
{
    public Guid Id { get; set; }
    public Guid UserId { get; set; }
    public string FilePath { get; set; } = "";
    public string Mime { get; set; } = "audio/mpeg";
    public double DurationSec { get; set; }
    public string Text { get; set; } = "";
    public DateTime CreatedAtUtc { get; set; }
}

public sealed class AiDjFeedbackRecord
{
    public long Id { get; set; }
    public Guid UserId { get; set; }
    public Guid SessionId { get; set; }
    public Guid? BatchId { get; set; }
    public string? TrackFile { get; set; }
    public string Event { get; set; } = "";
    public DateTime CreatedAtUtc { get; set; }
}
