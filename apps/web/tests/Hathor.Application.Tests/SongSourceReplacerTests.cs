using FluentAssertions;
using Hathor.Application.Ports;
using Hathor.Domain.Entities;
using Hathor.Infrastructure.Ef;
using Hathor.Infrastructure.Ingest;
using Hathor.Infrastructure.Library;
using Hathor.Infrastructure.Repositories;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Logging.Abstractions;
using NSubstitute;

namespace Hathor.Application.Tests;

// Replace semantics shared with desktop/mobile: bytes swap under the same
// filename, the complete old tag/cover is copied, and only the source link,
// duration and loudness change in the catalog.
public sealed class SongSourceReplacerTests : IDisposable
{
    private const string FileName = "Keep Me.mp3";
    private static readonly Guid UserId = Guid.NewGuid();
    private readonly string _root = Path.Combine(
        Path.GetTempPath(), "hathor-replace-" + Guid.NewGuid().ToString("N"));

    public SongSourceReplacerTests() => Directory.CreateDirectory(_root);

    private string SongPath => Path.Combine(_root, FileName);
    private string WorkDir => Path.Combine(_root, ".replace-tmp");

    public void Dispose()
    {
        try { Directory.Delete(_root, recursive: true); } catch { }
    }

    private ILibraryStorage Storage()
    {
        var storage = Substitute.For<ILibraryStorage>();
        storage.SongsDir(UserId).Returns(_root);
        storage.SongPath(UserId, FileName).Returns(SongPath);
        storage.SongExists(UserId, FileName).Returns(true);
        return storage;
    }

    private static void WriteFrame(string path, int seed)
    {
        var frame = new byte[417];
        frame[0] = 0xFF; frame[1] = 0xFB; frame[2] = 0x90; frame[3] = 0x00;
        new Random(seed).NextBytes(frame.AsSpan(4));
        File.WriteAllBytes(path, frame);
    }

    private static void WriteOldTags(string path)
    {
        using var file = TagLib.File.Create(path);
        file.Tag.Title = "Keep Me";
        file.Tag.Performers = ["Old Artist"];
        file.Tag.Album = "Old Album";
        file.Tag.Year = 1999;
        file.Tag.Genres = ["Rock"];
        file.Tag.Pictures =
        [
            new TagLib.Picture(new TagLib.ByteVector([1, 2, 3, 4]))
            {
                MimeType = "image/png",
                Type = TagLib.PictureType.FrontCover,
            },
        ];
        file.Save();
    }

    private static HathorDbContext Db() =>
        new(new DbContextOptionsBuilder<HathorDbContext>()
            .UseInMemoryDatabase(Guid.NewGuid().ToString()).Options);

    [Fact]
    public async Task Replace_SwapsBytes_PreservesIdentity_AndCopiesFullTag()
    {
        WriteFrame(SongPath, 1);
        WriteOldTags(SongPath);
        var oldBytes = await File.ReadAllBytesAsync(SongPath);
        var oldDate = new DateTime(2024, 5, 1, 12, 0, 0, DateTimeKind.Utc);

        await using var db = Db();
        var seed = new Song
        {
            UserId = UserId,
            File = FileName,
            Title = "Keep Me",
            Artist = "Old Artist",
            Album = "Old Album",
            Year = "1999",
            Genre = "Rock",
            DownloadedLink = "https://old",
            DateDownloadUtc = oldDate,
            LoudnessDb = -9.5,
            DurationSecs = 1,
        };
        db.Songs.Add(seed);
        await db.SaveChangesAsync();

        var storage = Storage();
        var cache = new SongMetadataCache();
        var reader = new SongMetadataReader(storage, cache);
        var records = new EfSongRecordRepository(db);
        var newPath = Path.Combine(_root, "candidate.mp3");
        WriteFrame(newPath, 99);

        var replacer = new SongSourceReplacer(
            storage, records, reader, cache, NullLogger<SongSourceReplacer>.Instance);
        await replacer.ReplaceAsync(UserId, FileName, newPath, "https://new", CancellationToken.None);

        (await File.ReadAllBytesAsync(SongPath)).Should().NotEqual(oldBytes);
        cache.Remove(SongPath);
        var tags = reader.Read(UserId, FileName, includeCover: false);
        tags.Title.Should().Be("Keep Me");
        tags.Artist.Should().Be("Old Artist");
        tags.Album.Should().Be("Old Album");
        tags.Year.Should().Be("1999");
        tags.Genre.Should().Be("Rock");
        SongMetadataReader.ReadCoverBytes(SongPath).Should().NotBeNull();

        var row = await records.GetAsync(UserId, FileName);
        row!.DownloadedLink.Should().Be("https://new");
        row.Title.Should().Be("Keep Me");
        row.Artist.Should().Be("Old Artist");
        row.DateDownloadUtc.Should().Be(oldDate);
        row.LoudnessDb.Should().BeNull();
        row.DurationSecs.Should().Be(tags.Duration);
        Directory.Exists(WorkDir).Should().BeTrue();
        Directory.GetFiles(WorkDir).Should().BeEmpty();
    }

    [Fact]
    public async Task Replace_DbFailure_RestoresOldBytesAndTags()
    {
        WriteFrame(SongPath, 2);
        WriteOldTags(SongPath);
        var oldBytes = await File.ReadAllBytesAsync(SongPath);

        var records = Substitute.For<Hathor.Domain.Repositories.ISongRecordRepository>();
        records.ReplaceSourceAsync(
                Arg.Any<Guid>(), Arg.Any<string>(), Arg.Any<string?>(),
                Arg.Any<double>(), Arg.Any<CancellationToken>())
            .Returns(Task.FromException(new InvalidOperationException("db down")));

        var storage = Storage();
        var cache = new SongMetadataCache();
        var reader = new SongMetadataReader(storage, cache);
        var newPath = Path.Combine(_root, "candidate.mp3");
        WriteFrame(newPath, 98);
        var replacer = new SongSourceReplacer(
            storage, records, reader, cache, NullLogger<SongSourceReplacer>.Instance);

        var act = () => replacer.ReplaceAsync(
            UserId, FileName, newPath, "https://new", CancellationToken.None);

        await act.Should().ThrowAsync<InvalidOperationException>().WithMessage("db down");
        (await File.ReadAllBytesAsync(SongPath)).Should().Equal(oldBytes);
        reader.Read(UserId, FileName, includeCover: false).Title.Should().Be("Keep Me");
        Directory.GetFiles(WorkDir).Should().BeEmpty();
    }
}





