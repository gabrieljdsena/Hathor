using Microsoft.AspNetCore.Mvc;

namespace Hathor.Api;

// Audio served from the library must be opened with FILE_SHARE_DELETE.
// Windows otherwise blocks the identity-preserving Replace (File.Replace over
// the live filename) for as long as a browser/phone still holds the stream.
// The deleting swap succeeds while readers keep their old handle; they finish
// the old bytes and the next range/reload resolves the new file by name.
public static class AudioStreams
{
    public static FileStreamResult Open(string path)
    {
        var stream = new FileStream(
            path,
            FileMode.Open,
            FileAccess.Read,
            FileShare.ReadWrite | FileShare.Delete,
            bufferSize: 64 * 1024,
            FileOptions.Asynchronous | FileOptions.SequentialScan);
        return new FileStreamResult(stream, "audio/mpeg")
        {
            EnableRangeProcessing = true,
            LastModified = File.GetLastWriteTimeUtc(path),
        };
    }
}
