namespace Hathor.Api;

// Resolves the log directory independently of the process working directory.
// Windows services start in System32; logs must stay next to the data root.
public static class LogPaths
{
    public const string DirectoryConfigKey = "Hathor:LogDirectory";

    public static string Resolve(
        string? configured,
        string? storageRoot,
        string? currentDirectory = null)
    {
        var baseDir = string.IsNullOrWhiteSpace(currentDirectory)
            ? Directory.GetCurrentDirectory()
            : currentDirectory;
        if (!string.IsNullOrWhiteSpace(configured))
            return Path.GetFullPath(configured.Trim(), baseDir);

        var root = string.IsNullOrWhiteSpace(storageRoot) ? "data" : storageRoot.Trim();
        var fullRoot = Path.GetFullPath(root, baseDir);
        var parent = Path.GetDirectoryName(fullRoot);
        return Path.Combine(string.IsNullOrWhiteSpace(parent) ? fullRoot : parent, "logs");
    }
}
