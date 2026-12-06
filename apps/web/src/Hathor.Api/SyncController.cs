using System.Security.Claims;
using Hathor.Api.Auth;
using Hathor.Application.Ports;
using Hathor.Application.Sync;
using MediatR;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;

namespace Hathor.Api.Controllers;

// Snapshot exchange with desktop/mobile clients: export everything
// (history incremental via sinceId), import and merge anything present.
// There is no separate /sync/push — pushes from snapshot clients are
// POST /sync/import.
//
// Device sync (replaces the remote DB): GET /sync/delta?cursor= for
// incremental pulls, GET/PUT /sync/files/{file} for raw MP3 bytes, and
// POST /sync/import (whose result names server-missing files to upload).
[ApiController]
[Route("api/v1/[controller]")]
public sealed class SyncController(IMediator mediator, ILibraryStorage storage) : ControllerBase
{
    [HttpGet("export")]
    [Authorize(Policy = ScopeAuthorization.LibraryRead)]
    public async Task<ActionResult<SyncSnapshot>> Export(
        [FromQuery] long sinceId = 0, CancellationToken ct = default) =>
        Ok(await mediator.Send(new ExportSnapshotQuery(CurrentUserId(), sinceId), ct));

    [HttpPost("import")]
    [Authorize(Policy = ScopeAuthorization.LibraryWrite)]
    public async Task<ActionResult<ImportResult>> Import(
        [FromBody] SyncSnapshot snapshot, CancellationToken ct)
    {
        if (snapshot is null)
            return BadRequest(new { message = "A snapshot body is required." });
        return Ok(await mediator.Send(new ImportSnapshotCommand(CurrentUserId(), snapshot), ct));
    }

    // Incremental pull: changed rows since the opaque cursor (first call:
    // omit it for everything), history by id, tombstones by time.
    [HttpGet("delta")]
    [Authorize(Policy = ScopeAuthorization.LibraryRead)]
    public async Task<ActionResult<SyncDelta>> Delta(
        [FromQuery] string cursor = "", CancellationToken ct = default) =>
        Ok(await mediator.Send(new GetDeltaQuery(CurrentUserId(), cursor), ct));

    // Raw MP3 bytes for pull (byte-range streaming, like {file}/stream).
    // ?library=songs (default) or podcasts — the client's delta section
    // tells it which side each file belongs to.
    [HttpGet("files/{file}")]
    [Authorize(Policy = ScopeAuthorization.LibraryRead)]
    public ActionResult GetFile(string file, [FromQuery] string library = "songs")
    {
        var isPodcast = library.Equals("podcasts", StringComparison.OrdinalIgnoreCase);
        var exists = isPodcast
            ? storage.PodcastExists(CurrentUserId(), file)
            : storage.SongExists(CurrentUserId(), file);
        if (!exists) return NotFound();
        var path = isPodcast
            ? storage.PodcastPath(CurrentUserId(), file)
            : storage.SongPath(CurrentUserId(), file);
        // Same delete-sharing stream as /stream so a web Replace is not
        // blocked by an in-flight desktop/mobile pull.
        return AudioStreams.Open(path);
    }

    // Raw MP3 bytes for push: stores the file in the shared library folder
    // and upserts the catalog row. Bare "*.mp3" filenames only.
    [HttpPut("files/{file}")]
    [Authorize(Policy = ScopeAuthorization.LibraryWrite)]
    [RequestSizeLimit(100_000_000)]
    public async Task<ActionResult> PutFile(
        string file, [FromQuery] string library = "songs", CancellationToken ct = default)
    {
        if (string.IsNullOrWhiteSpace(file) || Path.GetFileName(file) != file
            || !file.EndsWith(".mp3", StringComparison.OrdinalIgnoreCase))
            return BadRequest(new { message = "Only bare *.mp3 filenames are accepted." });
        if (Request.ContentLength == 0)
            return BadRequest(new { message = "Empty file body." });
        // Streamed upload (no MemoryStream buffering).
        var isPodcast = library.Equals("podcasts", StringComparison.OrdinalIgnoreCase);
        try
        {
            await mediator.Send(new SaveSyncFileCommand(CurrentUserId(), file, isPodcast, Request.Body), ct);
        }
        catch (InvalidOperationException ex)
        {
            return BadRequest(new { message = ex.Message });
        }
        return Ok(new { file });
    }

    // Resume spots (one row per user+device, last wins): push upserts the
    // caller's row; latest surfaces the newest spot from a different device
    // (excludeDevice) so browsers never echo their own pause back as a
    // resume bento. Nothing auto-plays — the bento is an explicit tap.
    // QueueFiles/QueueSource carry the writer's Up Next snapshot so the tap
    // restores the foreign queue; older clients omit them and resume single-song.
    [HttpPost("playback")]
    [Authorize(Policy = ScopeAuthorization.LibraryWrite)]
    public async Task<ActionResult<bool>> PushPlayback(
        [FromBody] PushPlaybackRequest body, CancellationToken ct)
    {
        if (body is null || string.IsNullOrWhiteSpace(body.DeviceId))
            return BadRequest(new { message = "deviceId is required." });
        return Ok(await mediator.Send(new PushPlaybackStateCommand(
            CurrentUserId(), body.DeviceId.Trim(),
            string.IsNullOrWhiteSpace(body.DeviceLabel) ? null : body.DeviceLabel.Trim(),
            body.File, body.PositionSec, body.IsPodcast,
            body.QueueFiles,
            body.QueueSource is null ? null : new Hathor.Application.Dtos.QueueSourceDto(
                body.QueueSource.Type, body.QueueSource.Id)), ct));
    }

    [HttpGet("playback")]
    [Authorize(Policy = ScopeAuthorization.LibraryRead)]
    public async Task<ActionResult<PlaybackSpotDto?>> LatestPlayback(
        [FromQuery] string? excludeDevice, CancellationToken ct) =>
        Ok(await mediator.Send(new GetLatestPlaybackQuery(CurrentUserId(), excludeDevice), ct));

    private Guid CurrentUserId() =>
        Guid.Parse(User.FindFirstValue(ClaimTypes.NameIdentifier)!);
}

public sealed record PushPlaybackRequest(
    string? DeviceId, string? DeviceLabel, string? File, double PositionSec, bool IsPodcast,
    List<string>? QueueFiles = null, QueueSourceRequest? QueueSource = null);
