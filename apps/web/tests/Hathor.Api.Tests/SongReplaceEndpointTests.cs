using System.Net;
using System.Net.Http.Json;
using System.Text.Json;
using FluentAssertions;
using Hathor.Application.Dtos;
using Hathor.Application.Ports;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.DependencyInjection.Extensions;

namespace Hathor.Api.Tests;

// End-to-end web Replace: the queue downloads the candidate, swaps bytes
// under the existing filename, preserves the old tag identity/date and only
// changes the source link. Desktop/mobile pull sees the new link in delta.
public sealed class SongReplaceEndpointTests : IAsyncLifetime
{
    private const string FileName = "keep.mp3";
    private readonly FakeReplaceEngine _engine = new();
    private readonly TempLibraryFixture _lib;

    public SongReplaceEndpointTests()
    {
        _lib = new TempLibraryFixture(configureServices: services =>
        {
            services.RemoveAll<IDownloadEngine>();
            services.AddSingleton<IDownloadEngine>(_engine);
            services.RemoveAll<IITunesClient>();
            services.AddSingleton<IITunesClient>(new ThrowingItunes());
        });
    }

    public Task InitializeAsync() => _lib.InitializeAsync();

    public Task DisposeAsync() => _lib.DisposeAsync();

    private string SongPath => Path.Combine(_lib.SongsDir, FileName);

    private static void WriteFrame(string path, int seed)
    {
        var frame = new byte[417];
        frame[0] = 0xFF; frame[1] = 0xFB; frame[2] = 0x90; frame[3] = 0x00;
        new Random(seed).NextBytes(frame.AsSpan(4));
        File.WriteAllBytes(path, frame);
    }

    private void WriteOldSong()
    {
        WriteFrame(SongPath, 1);
        using var tag = TagLib.File.Create(SongPath);
        tag.Tag.Title = "Keep Me";
        tag.Tag.Performers = ["Old Artist"];
        tag.Tag.Album = "Old Album";
        tag.Tag.Year = 1999;
        tag.Tag.Genres = ["Rock"];
        tag.Save();
    }

    // Big enough that an unread range response keeps the stream (and its
    // file handle) open while the replacement job runs.
    private void WriteLongOldSong()
    {
        var frame = new byte[417];
        frame[0] = 0xFF; frame[1] = 0xFB; frame[2] = 0x90; frame[3] = 0x00;
        new Random(7).NextBytes(frame.AsSpan(4));
        var bytes = new byte[frame.Length * 4000];
        for (var i = 0; i < 4000; i++)
            Buffer.BlockCopy(frame, 0, bytes, i * frame.Length, frame.Length);
        File.WriteAllBytes(SongPath, bytes);
        using var tag = TagLib.File.Create(SongPath);
        tag.Tag.Title = "Keep Me";
        tag.Tag.Performers = ["Old Artist"];
        tag.Save();
    }

    private async Task<Token> RegisterAsync() =>
        new(await _lib.RegisterAsync($"repl-{Guid.NewGuid():N}"));

    private async Task<HttpResponseMessage> SendAsync(
        HttpMethod method, string url, Token token, object? body = null)
    {
        using var req = new HttpRequestMessage(method, url);
        req.Headers.Authorization = TempLibraryFixture.Bearer(token.Access);
        if (body is not null) req.Content = JsonContent.Create(body);
        return await _lib.Client.SendAsync(req);
    }

    private async Task<Job> WaitJobAsync(string qid, Token token)
    {
        for (var i = 0; i < 150; i++)
        {
            var res = await SendAsync(HttpMethod.Get, $"/api/v1/downloads/{qid}", token);
            res.EnsureSuccessStatusCode();
            var job = (await res.Content.ReadFromJsonAsync<Job>())!;
            if (job.Status is "done" or "failed" or "cancelled") return job;
            await Task.Delay(100);
        }
        throw new TimeoutException("Replace job did not finish.");
    }

    [Fact]
    public async Task Replace_SwapsBytes_AndSyncDeltaCarriesNewLink()
    {
        WriteOldSong();
        var oldBytes = await File.ReadAllBytesAsync(SongPath);
        var token = await RegisterAsync();

        (await SendAsync(HttpMethod.Post, "/api/v1/songs/scan", token))
            .EnsureSuccessStatusCode();
        var before = (await (await SendAsync(HttpMethod.Get,
            $"/api/v1/songs/{FileName}", token)).Content.ReadFromJsonAsync<Song>())!;

        var submitted = await SendAsync(HttpMethod.Post,
            $"/api/v1/songs/{FileName}/replace", token,
            new { url = "https://www.youtube.com/watch?v=newid" });
        submitted.StatusCode.Should().Be(HttpStatusCode.Accepted);
        var qid = (await submitted.Content.ReadFromJsonAsync<JobId>())!.Qid;

        var job = await WaitJobAsync(qid, token);
        job.Status.Should().Be("done", job.Error);
        job.Mode.Should().Be("replace");

        (await File.ReadAllBytesAsync(SongPath)).Should().NotEqual(oldBytes);
        using (var tag = TagLib.File.Create(SongPath))
        {
            tag.Tag.Title.Should().Be("Keep Me");
            tag.Tag.FirstPerformer.Should().Be("Old Artist");
            tag.Tag.Album.Should().Be("Old Album");
            tag.Tag.Year.Should().Be(1999);
            tag.Tag.FirstGenre.Should().Be("Rock");
        }

        var after = (await (await SendAsync(HttpMethod.Get,
            $"/api/v1/songs/{FileName}", token)).Content.ReadFromJsonAsync<Song>())!;
        after.Title.Should().Be("Keep Me");
        after.Artist.Should().Be("Old Artist");
        after.DateDownload.Should().Be(before.DateDownload);

        // The changed YouTube link is the replacement signal every client
        // already understands (remote link differs from local).
        var deltaRes = await SendAsync(HttpMethod.Get, "/api/v1/sync/delta", token);
        deltaRes.EnsureSuccessStatusCode();
        using var doc = JsonDocument.Parse(await deltaRes.Content.ReadAsStringAsync());
        var row = doc.RootElement.GetProperty("snapshot").GetProperty("songs")
            .EnumerateArray().Single(s =>
                s.GetProperty("file").GetString() == FileName);
        row.GetProperty("downloadedLink").GetString()
            .Should().Be("https://www.youtube.com/watch?v=newid");
        row.GetProperty("title").GetString().Should().Be("Keep Me");
        row.GetProperty("artist").GetString().Should().Be("Old Artist");
    }

    [Fact]
    public async Task Replace_WhileSongIsStreaming_Succeeds()
    {
        // Browser/preview holds the old file open while the queue finishes:
        // the stream must not block the swap (FILE_SHARE_DELETE regression).
        WriteLongOldSong();
        var token = await RegisterAsync();
        (await SendAsync(HttpMethod.Post, "/api/v1/songs/scan", token))
            .EnsureSuccessStatusCode();

        using var streamReq = new HttpRequestMessage(
            HttpMethod.Get, $"/api/v1/songs/{FileName}/stream");
        streamReq.Headers.Authorization = TempLibraryFixture.Bearer(token.Access);
        streamReq.Headers.Range = new System.Net.Http.Headers.RangeHeaderValue(0, 1_000_000);
        using var streamRes = await _lib.Client.SendAsync(
            streamReq, HttpCompletionOption.ResponseHeadersRead);
        streamRes.StatusCode.Should().Be(HttpStatusCode.PartialContent);

        var submitted = await SendAsync(HttpMethod.Post,
            $"/api/v1/songs/{FileName}/replace", token,
            new { url = "https://www.youtube.com/watch?v=newid" });
        submitted.StatusCode.Should().Be(HttpStatusCode.Accepted);
        var qid = (await submitted.Content.ReadFromJsonAsync<JobId>())!.Qid;

        var job = await WaitJobAsync(qid, token);
        job.Status.Should().Be("done", job.Error);
    }

    [Fact]
    public async Task Replace_SecondRequestForSameFile_Returns409()
    {
        WriteOldSong();
        var token = await RegisterAsync();
        (await SendAsync(HttpMethod.Post, "/api/v1/songs/scan", token))
            .EnsureSuccessStatusCode();
        _engine.Gate = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);

        var first = await SendAsync(HttpMethod.Post,
            $"/api/v1/songs/{FileName}/replace", token,
            new { url = "https://www.youtube.com/watch?v=newid" });
        first.StatusCode.Should().Be(HttpStatusCode.Accepted);

        var second = await SendAsync(HttpMethod.Post,
            $"/api/v1/songs/{FileName}/replace", token,
            new { url = "https://www.youtube.com/watch?v=other" });
        second.StatusCode.Should().Be(HttpStatusCode.Conflict);
        _engine.Gate.TrySetResult();
        await WaitJobAsync((await first.Content.ReadFromJsonAsync<JobId>())!.Qid, token);
    }

    [Fact]
    public async Task Replace_Guards()
    {
        var token = await RegisterAsync();
        (await SendAsync(HttpMethod.Post, "/api/v1/songs/missing.mp3/replace", token,
            new { url = "https://www.youtube.com/watch?v=x" }))
            .StatusCode.Should().Be(HttpStatusCode.NotFound);

        WriteOldSong();
        (await SendAsync(HttpMethod.Post, "/api/v1/songs/scan", token))
            .EnsureSuccessStatusCode();
        (await SendAsync(HttpMethod.Post, $"/api/v1/songs/{FileName}/replace", token,
            new { url = "" }))
            .StatusCode.Should().Be(HttpStatusCode.BadRequest);
        (await SendAsync(HttpMethod.Post, $"/api/v1/songs/{FileName}/replace", token,
            new { url = "not-a-url" }))
            .StatusCode.Should().Be(HttpStatusCode.BadRequest);

        using var anon = new HttpRequestMessage(HttpMethod.Post,
            $"/api/v1/songs/{FileName}/replace");
        anon.Content = JsonContent.Create(new { url = "https://youtu.be/x" });
        (await _lib.Client.SendAsync(anon)).StatusCode
            .Should().Be(HttpStatusCode.Unauthorized);
    }

    private sealed record Token(string Access);
    private sealed record JobId(string Qid);
    private sealed record Job(string Status, string Mode, string? Error);
    private sealed record Song(
        string File, string Artist, string Title, string Album, string Year,
        double Duration, string? CoverArt, string? DateDownload, bool IsPodcast,
        string Genre);

    private sealed class FakeReplaceEngine : IDownloadEngine
    {
        public TaskCompletionSource? Gate { get; set; }

        public Task<IReadOnlyList<VideoHitDto>> SearchAsync(
            string query, int limit, CancellationToken ct = default) =>
            Task.FromResult<IReadOnlyList<VideoHitDto>>([]);

        public Task<VideoInfoDto> GetInfoAsync(string url, CancellationToken ct = default) =>
            Task.FromResult(new VideoInfoDto(
                "newid", "New Upload", "New Uploader",
                "https://www.youtube.com/watch?v=newid"));

        public async Task DownloadAudioAsync(string url, string destMp3Path,
            Action<double> progress, Action<string>? onPhase = null,
            CancellationToken ct = default)
        {
            if (Gate is not null) await Gate.Task.WaitAsync(ct);
            Directory.CreateDirectory(Path.GetDirectoryName(destMp3Path)!);
            WriteFrame(destMp3Path, 99);
            progress(1);
        }

        public Task<string?> GetPreviewUrlAsync(string url, CancellationToken ct = default) =>
            Task.FromResult<string?>(null);
    }

    private sealed class ThrowingItunes : IITunesClient
    {
        private static Exception Oops() =>
            new InvalidOperationException("iTunes must not run during Replace.");

        public Task<ITunesHitDto?> SearchSingleAsync(
            string title, string? artist, CancellationToken ct = default) =>
            throw Oops();

        public Task<IReadOnlyList<ITunesHitDto>> SearchMultiAsync(
            string title, string? artist, int limit, CancellationToken ct = default) =>
            throw Oops();

        public Task<IReadOnlyList<ITunesHitDto>> SearchTermAsync(
            string term, int limit, CancellationToken ct = default) =>
            throw Oops();

        public Task<byte[]?> FetchArtworkAsync(
            string artworkUrl, CancellationToken ct = default) =>
            throw Oops();

        public Task<IReadOnlyList<string>> GetTrendingAsync(
            int limit, CancellationToken ct = default) =>
            throw Oops();
    }
}



