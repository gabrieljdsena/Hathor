using Hathor.Application.Ports;
using Hathor.Domain.Repositories;
using Hathor.Infrastructure.Library;
using Microsoft.Extensions.Logging;

namespace Hathor.Infrastructure.Ingest;

// Identity-preserving source swap used by replace-mode download jobs.
// The new MP3 is staged next to the library (same volume), the old full
// TagLib tag/cover is copied onto it, and the file is swapped under the
// existing filename with a backup. Only DownloadedLink/duration/loudness
// change in the catalog; title/artist/date and every playlist/lyrics/
// history reference keyed by File stay valid.
public sealed class SongSourceReplacer(
    ILibraryStorage storage,
    ISongRecordRepository records,
    SongMetadataReader metadata,
    SongMetadataCache cache,
    ILogger<SongSourceReplacer> log) : ISongSourceReplacer
{
    // A browser stream may still hold the old file briefly after the client
    // pauses; give Kestrel time to release it before failing the job.
    private const int MoveAttempts = 10;

    public async Task ReplaceAsync(Guid userId, string file, string newFilePath,
        string? newLink, CancellationToken ct = default)
    {
        if (string.IsNullOrWhiteSpace(file) || Path.GetFileName(file) != file)
            throw new InvalidOperationException("Invalid song filename.");
        if (!storage.SongExists(userId, file))
            throw new FileNotFoundException("The original file is missing.", file);
        if (!File.Exists(newFilePath) || new FileInfo(newFilePath).Length == 0)
            throw new InvalidOperationException("The replacement download is empty.");

        var oldPath = storage.SongPath(userId, file);
        var workDir = Path.Combine(storage.SongsDir(userId), ".replace-tmp");
        Directory.CreateDirectory(workDir);
        CleanupStaleWorkFiles(workDir);
        var staged = Path.Combine(workDir, Guid.NewGuid().ToString("N") + ".mp3");
        var backup = Path.Combine(workDir, Guid.NewGuid().ToString("N") + ".bak");
        var swapped = false;
        try
        {
            // Old metadata is captured before the swap: the materialized row
            // wins over a sparse tag, then the tag reader fills gaps.
            var dbRow = await records.GetAsync(userId, file, ct);
            var oldMeta = metadata.Read(userId, file, includeCover: false);
            await CopyFileWithRetryAsync(newFilePath, staged, ct);
            CopyOldTags(oldPath, staged, oldMeta, dbRow);

            await SwapWithRetryAsync(staged, oldPath, backup, ct);
            swapped = true;

            // The materialized cache must not serve the old row after the
            // bytes changed (mtime/size validation is not enough for tags).
            cache.Remove(oldPath);
            var updated = metadata.Read(userId, file, includeCover: false);

            try
            {
                await records.ReplaceSourceAsync(
                    userId, file, newLink, updated.Duration, ct);
                await records.SaveChangesAsync(ct);
            }
            catch
            {
                Restore(oldPath, backup);
                swapped = false;
                cache.Remove(oldPath);
                throw;
            }

            TryDelete(backup);
            log.LogInformation(
                "Replaced source for {File} (link={Link}, duration={Duration:0.0}s)",
                file, newLink, updated.Duration);
        }
        catch
        {
            if (swapped) TryRestore(oldPath, backup);
            throw;
        }
        finally
        {
            TryDelete(staged);
            TryDelete(backup);
        }
    }

    private static void CopyOldTags(string oldPath, string stagedPath,
        Application.Dtos.SongDto oldMeta, Hathor.Domain.Entities.Song? dbRow)
    {
        using var oldFile = TagLib.File.Create(oldPath);
        using var newFile = TagLib.File.Create(stagedPath);
        oldFile.Tag.CopyTo(newFile.Tag, overwrite: true);

        // Sparse/legacy files have no useful tag: write back the catalog
        // identity (DB first) so a later scan cannot rename the song from
        // filename or the new source's uploader/title.
        var title = FirstNonBlank(dbRow?.Title, oldMeta.Title);
        var artist = FirstNonBlank(dbRow?.Artist, oldMeta.Artist);
        var album = FirstNonBlank(dbRow?.Album, oldMeta.Album);
        var yearText = FirstNonBlank(dbRow?.Year, oldMeta.Year);
        var genre = FirstNonBlank(dbRow?.Genre, oldMeta.Genre);
        if (string.IsNullOrWhiteSpace(newFile.Tag.Title)) newFile.Tag.Title = title;
        if (newFile.Tag.Performers.Length == 0) newFile.Tag.Performers = [artist];
        if (string.IsNullOrWhiteSpace(newFile.Tag.Album)) newFile.Tag.Album = album;
        if (newFile.Tag.Year == 0 && int.TryParse(
                new string(yearText.Take(4).ToArray()), out var year))
            newFile.Tag.Year = (uint)year;
        if (newFile.Tag.Genres.Length == 0) newFile.Tag.Genres = [genre];
        newFile.Save();
    }

    private static string FirstNonBlank(string? preferred, string fallback) =>
        string.IsNullOrWhiteSpace(preferred) ? fallback : preferred;

    private static async Task SwapWithRetryAsync(
        string source, string destination, string backup, CancellationToken ct)
    {
        for (var attempt = 1; ; attempt++)
        {
            ct.ThrowIfCancellationRequested();
            try
            {
                File.Replace(source, destination, backup, ignoreMetadataErrors: true);
                return;
            }
            catch (IOException) when (attempt < MoveAttempts)
            {
                await Task.Delay(TimeSpan.FromMilliseconds(300 * attempt), ct);
            }
            catch (PlatformNotSupportedException) when (attempt == 1)
            {
                // Fallback for filesystems without atomic replace.
                File.Move(destination, backup, overwrite: true);
                File.Move(source, destination, overwrite: true);
                return;
            }
        }
    }

    private static async Task CopyFileWithRetryAsync(
        string source, string destination, CancellationToken ct)
    {
        for (var attempt = 1; ; attempt++)
        {
            ct.ThrowIfCancellationRequested();
            try
            {
                File.Copy(source, destination, overwrite: true);
                return;
            }
            catch (IOException) when (attempt < MoveAttempts)
            {
                await Task.Delay(TimeSpan.FromMilliseconds(300 * attempt), ct);
            }
        }
    }

    private static void Restore(string oldPath, string backup)
    {
        if (!File.Exists(backup)) return;
        File.Replace(backup, oldPath, destinationBackupFileName: null,
            ignoreMetadataErrors: true);
    }

    private static void TryRestore(string oldPath, string backup)
    {
        try
        {
            Restore(oldPath, backup);
        }
        catch
        {
            // The backup remains in .replace-tmp; a later manual restore can
            // still recover it. Never let restore mask the original error.
        }
    }

    // A backup can stay locked while a client finishes streaming the old
    // file, so successful swaps may not delete it immediately. Sweep old
    // orphans on the next replacement (best effort; Newer files may belong
    // to a concurrent job).
    private static void CleanupStaleWorkFiles(string workDir)
    {
        try
        {
            var stagedCutoff = DateTime.UtcNow.AddHours(-1);
            // Keep backups longer: one can be the only copy of the old bytes
            // if a restore itself failed.
            var backupCutoff = DateTime.UtcNow.AddDays(-7);
            foreach (var path in Directory.EnumerateFiles(workDir))
            {
                try
                {
                    var cutoff = path.EndsWith(".bak", StringComparison.OrdinalIgnoreCase)
                        ? backupCutoff
                        : stagedCutoff;
                    if (File.GetLastWriteTimeUtc(path) < cutoff) File.Delete(path);
                }
                catch
                {
                    // Still held open: leave it for a later sweep.
                }
            }
        }
        catch
        {
            // Hidden staging folder only; never fail a replacement on sweep.
        }
    }

    private static void TryDelete(string path)
    {
        try
        {
            if (File.Exists(path)) File.Delete(path);
        }
        catch
        {
            // Staging leftovers are harmless (hidden folder, not scanned).
        }
    }
}


