using System.Text.RegularExpressions;

namespace ScheduleDesk.Desktop.Services;

/// <summary>
/// Configurable attendance parsing rules loaded from terminology profiles.
/// </summary>
public sealed record AttendanceRuleSet(
    int PassMinutes,
    IReadOnlyList<string> OfflineKeywords,
    IReadOnlyList<string> OnlineKeywords,
    IReadOnlyList<string> PassPrefixes,
    IReadOnlyList<string> AbsentKeywords);

/// <summary>
/// Classifies attendance strings into semantic UI tones using active terminology rules.
/// </summary>
public static partial class AttendanceStatusClassifier
{
    public const string ToneSuccess = "success";
    public const string ToneWarning = "warning";
    public const string ToneDanger = "danger";
    public const string ToneEmpty = "empty";
    public const string ToneNeutral = "neutral";

    [GeneratedRegex(@"(\d+)\s*(?:mins?|分钟)", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant)]
    private static partial Regex MinutesPattern();

    [GeneratedRegex(@"^(\d+):(\d+)(?::\d+)?$", RegexOptions.CultureInvariant)]
    private static partial Regex ClockDurationPattern();

    /// <summary>
    /// Maps a raw attendance note into a theme-neutral status tone key.
    /// </summary>
    public static string Classify(string? rawAttendance, AttendanceRuleSet? rules = null)
    {
        var text = (rawAttendance ?? string.Empty).Trim();
        if (string.IsNullOrEmpty(text) || text == "/")
            return ToneEmpty;

        var activeRules = rules ?? AppTerms.AttendanceRules;

        // Offline drop keywords take precedence over online markers and minutes.
        if (ContainsAnyKeyword(text, activeRules.OfflineKeywords))
            return ToneDanger;

        if (ContainsAnyKeyword(text, activeRules.OnlineKeywords))
            return ToneSuccess;

        if (ContainsAnyKeyword(text, activeRules.AbsentKeywords))
            return ToneDanger;

        if (StartsWithAnyPrefix(text, activeRules.PassPrefixes))
            return ToneSuccess;

        var minutes = ExtractMinutes(text);
        if (minutes.HasValue)
        {
            if (minutes.Value == 0) return ToneDanger;
            return minutes.Value > activeRules.PassMinutes ? ToneSuccess : ToneWarning;
        }

        return ToneNeutral;
    }

    public static string FormatDisplayText(string? rawAttendance)
        => string.IsNullOrWhiteSpace(rawAttendance) ? "—" : rawAttendance.Trim();

    public static string BuildToolTip(string? rawAttendance, bool isTransferred, AttendanceRuleSet? rules = null)
    {
        var activeRules = rules ?? AppTerms.AttendanceRules;
        var tone = Classify(rawAttendance, activeRules);
        var label = tone switch
        {
            ToneSuccess => "达标 / 在线",
            ToneWarning => $"未满 {activeRules.PassMinutes} 分钟",
            ToneDanger => "掉线 / 缺席 / 0 分钟",
            ToneEmpty => $"暂无{AppTerms.Attendance}",
            _ => $"{AppTerms.Attendance}备注"
        };
        var display = FormatDisplayText(rawAttendance);
        var transferNote = isTransferred ? " · 已转移至 Google 表格" : string.Empty;
        return tone == ToneEmpty
            ? $"{label}{transferNote}"
            : $"{display}\n状态：{label}{transferNote}";
    }

    private static bool ContainsAnyKeyword(string text, IReadOnlyList<string> keywords)
    {
        foreach (var keyword in keywords)
        {
            if (!string.IsNullOrWhiteSpace(keyword) && text.Contains(keyword, StringComparison.OrdinalIgnoreCase))
                return true;
        }
        return false;
    }

    private static bool StartsWithAnyPrefix(string text, IReadOnlyList<string> prefixes)
    {
        foreach (var prefix in prefixes)
        {
            if (!string.IsNullOrWhiteSpace(prefix) && text.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                return true;
        }
        return false;
    }

    private static int? ExtractMinutes(string text)
    {
        var match = MinutesPattern().Match(text);
        if (match.Success && int.TryParse(match.Groups[1].Value, out var mins))
            return mins;

        var clock = ClockDurationPattern().Match(text);
        if (clock.Success
            && int.TryParse(clock.Groups[1].Value, out var hours)
            && int.TryParse(clock.Groups[2].Value, out var remMinutes))
        {
            return hours * 60 + remMinutes;
        }

        return null;
    }
}
