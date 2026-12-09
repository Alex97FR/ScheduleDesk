using System.Reflection;

namespace ScheduleDesk.Desktop.Services;

/// <summary>
/// Exposes the unified application version stamped from the root VERSION file.
/// </summary>
public static class AppVersion
{
    public static string Raw { get; } = ReadInformationalVersion();

    public static string Display => "v" + Raw;

    public static string FullLabel => "版本 " + Display;

    private static string ReadInformationalVersion()
    {
        var assembly = typeof(AppVersion).Assembly;
        var rawAttr = assembly
            .GetCustomAttribute<AssemblyInformationalVersionAttribute>()
            ?.InformationalVersion;
        if (!string.IsNullOrWhiteSpace(rawAttr))
        {
            var plusIndex = rawAttr.IndexOf('+');
            return (plusIndex >= 0 ? rawAttr[..plusIndex] : rawAttr).Trim();
        }

        var numericVersion = assembly.GetName().Version;
        if (numericVersion is null) return "1.0.3";
        return numericVersion.Build >= 0
            ? $"{numericVersion.Major}.{numericVersion.Minor}.{numericVersion.Build}"
            : $"{numericVersion.Major}.{numericVersion.Minor}.0";
    }
}
