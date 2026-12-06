using FluentAssertions;

namespace Hathor.Api.Tests;

public sealed class LogPathsTests
{
    private static string TempBase() =>
        Path.Combine(Path.GetTempPath(), "hathor-logs-" + Guid.NewGuid().ToString("N"));

    [Fact]
    public void ExplicitDirectory_Wins()
    {
        var baseDir = TempBase();
        var configured = Path.Combine(baseDir, "custom-logs");

        LogPaths.Resolve(configured, "data", baseDir)
            .Should().Be(Path.GetFullPath(configured, baseDir));
    }

    [Fact]
    public void RelativeConfiguredDirectory_IsResolvedAgainstBase()
    {
        var baseDir = TempBase();

        LogPaths.Resolve("custom-logs", "data", baseDir)
            .Should().Be(Path.Combine(baseDir, "custom-logs"));
    }

    [Fact]
    public void Default_UsesSiblingOfRelativeStorageRoot()
    {
        var baseDir = TempBase();

        LogPaths.Resolve(null, "data", baseDir)
            .Should().Be(Path.Combine(baseDir, "logs"));
    }

    [Fact]
    public void Default_UsesSiblingOfAbsoluteStorageRoot()
    {
        var baseDir = TempBase();
        var storageRoot = Path.Combine(baseDir, "library");

        LogPaths.Resolve(null, storageRoot, baseDir)
            .Should().Be(Path.Combine(baseDir, "logs"));
    }

    [Fact]
    public void MissingStorageRoot_FallsBackToData()
    {
        var baseDir = TempBase();

        LogPaths.Resolve(null, null, baseDir)
            .Should().Be(Path.Combine(baseDir, "logs"));
    }
}
