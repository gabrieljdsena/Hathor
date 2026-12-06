using System.Net;
using System.Net.Http.Json;
using FluentAssertions;
using Hathor.Application.AiDj;
using Hathor.Application.Ports;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.DependencyInjection.Extensions;

namespace Hathor.Api.Tests;

// AI DJ library tool + explicit requested-track guarantee:
// - the assistant-token search endpoint resolves the session owner and
//   searches the full library (including recently played files);
// - a planner must_play file outside candidate_tracks is accepted and
//   forced to the front of the first batch.
public sealed class AiDjSearchTests : IAsyncLifetime
{
    private const string Requested = "recent.mp3";
    private readonly FakePlanner _planner = new();
    private readonly TempLibraryFixture _lib;

    public AiDjSearchTests()
    {
        _lib = new TempLibraryFixture(
            new Dictionary<string, string?>
            {
                ["AiDj:Enabled"] = "true",
                ["AiDj:Token"] = "test-dj-token",
                ["AiDj:AssistantBaseUrl"] = "http://127.0.0.1:5000",
            },
            services =>
            {
                services.RemoveAll<IAiDjPlanner>();
                services.AddSingleton<IAiDjPlanner>(_planner);
            });
    }

    public Task InitializeAsync() => _lib.InitializeAsync();

    public Task DisposeAsync() => _lib.DisposeAsync();

    private static void DropSong(string dir, string file, string title, string artist, int seed)
    {
        var frame = new byte[417];
        frame[0] = 0xFF; frame[1] = 0xFB; frame[2] = 0x90; frame[3] = 0x00;
        new Random(seed).NextBytes(frame.AsSpan(4));
        var path = Path.Combine(dir, file);
        File.WriteAllBytes(path, frame);
        using var tag = TagLib.File.Create(path);
        tag.Tag.Title = title;
        tag.Tag.Performers = [artist];
        tag.Save();
    }

    private async Task<DjState> SeedLibraryAndSessionAsync()
    {
        for (var i = 0; i < 5; i++)
            DropSong(_lib.SongsDir, i == 0 ? Requested : $"song{i}.mp3",
                i == 0 ? "Requested Song" : $"Song {i}", $"Artist {i}", i + 1);

        var token = await _lib.RegisterAsync($"dj-{Guid.NewGuid():N}");
        using (var scan = new HttpRequestMessage(HttpMethod.Post, "/api/v1/songs/scan"))
        {
            scan.Headers.Authorization = TempLibraryFixture.Bearer(token);
            (await _lib.Client.SendAsync(scan)).EnsureSuccessStatusCode();
        }

        // Mark the requested file recently played: candidate building excludes
        // the last 20 history files, so only an explicit must_play can bring
        // it back.
        using (var history = new HttpRequestMessage(HttpMethod.Post, "/api/v1/sync/import"))
        {
            history.Headers.Authorization = TempLibraryFixture.Bearer(token);
            history.Content = JsonContent.Create(new
            {
                musicHistory = new[]
                {
                    new { id = 900001L, songFile = Requested, datePlayedUtc = DateTime.UtcNow },
                },
            });
            (await _lib.Client.SendAsync(history)).EnsureSuccessStatusCode();
        }

        using var start = new HttpRequestMessage(HttpMethod.Post, "/api/v1/ai-dj/start");
        start.Headers.Authorization = TempLibraryFixture.Bearer(token);
        start.Content = JsonContent.Create(new { brief = "play Requested Song" });
        var res = await _lib.Client.SendAsync(start);
        res.StatusCode.Should().Be(HttpStatusCode.OK);
        var state = await res.Content.ReadFromJsonAsync<DjState>();
        return state!;
    }

    [Fact]
    public async Task Start_ForcesMustPlayTrackFirst_EvenWhenRecentlyPlayed()
    {
        var state = await SeedLibraryAndSessionAsync();
        state.CurrentBatch!.Tracks.Should().NotBeEmpty();
        state.CurrentBatch.Tracks[0].File.Should().Be(Requested);
        // The fake planner put no candidate in track_files; the must-play file
        // still has to be first, followed by fallback candidates.
        _planner.LastPlan!.MustPlayFiles.Should().Contain(Requested);
    }

    [Fact]
    public async Task LibrarySearch_ResolvesSessionOwner_AndFindsRecentFile()
    {
        var state = await SeedLibraryAndSessionAsync();
        var sessionId = state.SessionId!.Value.ToString();
        using var req = new HttpRequestMessage(
            HttpMethod.Post, "/api/v1/ai-dj/library-search");
        req.Headers.Authorization = new System.Net.Http.Headers.AuthenticationHeaderValue(
            "Bearer", "test-dj-token");
        req.Content = JsonContent.Create(new
        {
            sessionId = Guid.Parse(sessionId),
            query = "Requested Song",
        });

        var res = await _lib.Client.SendAsync(req);
        res.StatusCode.Should().Be(HttpStatusCode.OK);
        var body = await res.Content.ReadFromJsonAsync<SearchResponse>();
        body!.Tracks.Should().Contain(t => t.File == Requested);
    }

    [Fact]
    public async Task LibrarySearch_RequiresAssistantToken_AndActiveSession()
    {
        var state = await SeedLibraryAndSessionAsync();
        var sessionId = state.SessionId!.Value.ToString();

        using var noToken = new HttpRequestMessage(
            HttpMethod.Post, "/api/v1/ai-dj/library-search");
        noToken.Content = JsonContent.Create(new
        {
            sessionId = Guid.Parse(sessionId),
            query = "Requested",
        });
        (await _lib.Client.SendAsync(noToken)).StatusCode
            .Should().Be(HttpStatusCode.Unauthorized);

        using var unknownSession = new HttpRequestMessage(
            HttpMethod.Post, "/api/v1/ai-dj/library-search");
        unknownSession.Headers.Authorization =
            new System.Net.Http.Headers.AuthenticationHeaderValue("Bearer", "test-dj-token");
        unknownSession.Content = JsonContent.Create(new
        {
            sessionId = Guid.NewGuid(),
            query = "Requested",
        });
        (await _lib.Client.SendAsync(unknownSession)).StatusCode
            .Should().Be(HttpStatusCode.NotFound);
    }

    private sealed class FakePlanner : IAiDjPlanner
    {
        public AiDjPlanResponse? LastPlan { get; private set; }

        public bool IsConfigured => true;

        public Task<AiDjPlanResponse?> PlanAsync(
            AiDjPlanRequest request, CancellationToken ct = default)
        {
            LastPlan = new AiDjPlanResponse
            {
                // Deliberately omit the requested file: Hathor must add it.
                TrackFiles = [],
                MustPlayFiles = [Requested],
            };
            return Task.FromResult<AiDjPlanResponse?>(LastPlan);
        }

        public Task<IReadOnlyList<AiDjPlanClip>> SynthesizeAsync(
            string text, string language, CancellationToken ct = default) =>
            Task.FromResult<IReadOnlyList<AiDjPlanClip>>([]);

        public Task<string?> TranscribeAsync(
            string audioBase64, string language, CancellationToken ct = default) =>
            Task.FromResult<string?>(null);
    }

    private sealed record DjState(
        Guid? SessionId, string Status, DjBatch? CurrentBatch, DjBatch? NextBatch);

    private sealed record DjBatch(Guid Id, int Number, List<DjTrack> Tracks);

    private sealed record DjTrack(string File, string Title, string Artist);

    private sealed record SearchResponse(List<SearchTrack> Tracks);

    private sealed record SearchTrack(string File, string Title, string Artist);
}

