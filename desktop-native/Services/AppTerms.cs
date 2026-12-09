using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace ScheduleDesk.Desktop.Services;

public static class AppTerms
{
    public const string FileName = "terminology.json";
    public const int MaxProfileBytes = 16 * 1024;
    public static string TemplatePath => Path.Combine(AppContext.BaseDirectory, "terminology.example.json");

    private static readonly JsonObject Defaults = ReadProfile(TemplatePath);
    private static JsonObject Custom = ReadProfile(Path.Combine(
        Environment.GetEnvironmentVariable("SCHEDULE_DESK_DATA_DIR") is { Length: > 0 } directory
            ? directory
            : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "ScheduleDesk"),
        FileName));
    private static AttendanceRuleSet _attendanceRules = BuildAttendanceRules();

    public static bool HasCustomTerms => Custom.Any(section => section.Value is JsonObject { Count: > 0 });
    public static AttendanceRuleSet AttendanceRules => _attendanceRules;

    public static void Reload(string directory)
    {
        Custom = ReadProfile(Path.Combine(directory, FileName));
        _attendanceRules = BuildAttendanceRules();
    }

    public static string AppName => Get("app_name", "日程台");
    public static string Schedule => Get("schedule", "发送计划");
    public static string Submissions => Get("submissions", "提交记录");
    public static string Activity => Get("activity", "活动");
    public static string NameLabel => Get("name_label", "{participant}姓名")
        .Replace("{participant}", Get("participant", "参与者"), StringComparison.Ordinal);
    public static string ReferenceDate => Get("reference_date", "参考日期");
    public static string Attendance => Get("attendance", "参与记录");
    public static string Group => Get("group", "分组");
    public static string SaveGroupBindings => $"保存{Group}绑定";
    public static string Session => Get("session", "场次");
    public static string SessionReport => Get("session_report", "场次报告");
    public static string DailyReport => Get("daily_report", "日报");
    public static string WeeklyReport => Get("weekly_report", "周报");
    public static bool ShowOriginalGroupNames =>
        Custom["presentation"] is JsonObject options
        && options["show_original_group_names"] is JsonValue value
        && value.TryGetValue<bool>(out var show) && show;

    public static string GroupCode(string team) => Get(team, team, "group_aliases");

    public static string GroupRecipientName(string id, string original)
    {
        if (ShowOriginalGroupNames) return original;
        var digest = SHA256.HashData(Encoding.UTF8.GetBytes(id));
        return "群组 #" + Convert.ToHexString(digest.AsSpan(0, 4));
    }

    private static string Get(string key, string fallback, string section = "zh")
    {
        if (Custom[section] is JsonObject customTerms && customTerms[key] is JsonValue custom
            && custom.TryGetValue<string>(out var customLabel) && !string.IsNullOrWhiteSpace(customLabel))
            return customLabel;
        if ((Defaults[section] as JsonObject)?[key] is JsonValue defaultValue
            && defaultValue.TryGetValue<string>(out var defaultLabel) && !string.IsNullOrWhiteSpace(defaultLabel))
            return defaultLabel;
        return fallback;
    }

    private static AttendanceRuleSet BuildAttendanceRules()
    {
        var defaultRules = Defaults["attendance_rules"] as JsonObject;
        var customRules = Custom["attendance_rules"] as JsonObject;
        var passMinutes = ReadPassMinutes(customRules) ?? ReadPassMinutes(defaultRules) ?? 40;
        return new AttendanceRuleSet(
            PassMinutes: passMinutes,
            OfflineKeywords: ReadRuleList(customRules, defaultRules, "offline_keywords"),
            OnlineKeywords: ReadRuleList(customRules, defaultRules, "online_keywords"),
            PassPrefixes: ReadRuleList(customRules, defaultRules, "pass_prefixes"),
            AbsentKeywords: ReadRuleList(customRules, defaultRules, "absent_keywords"));
    }

    private static int? ReadPassMinutes(JsonObject? source)
    {
        if (source?["pass_minutes"] is JsonValue val
            && val.GetValueKind() == JsonValueKind.Number
            && val.TryGetValue<int>(out var minutes)
            && minutes is >= 1 and <= 600)
        {
            return minutes;
        }
        return null;
    }

    private static IReadOnlyList<string> ReadRuleList(JsonObject? customRules, JsonObject? defaultRules, string key)
    {
        var array = customRules?[key] as JsonArray ?? defaultRules?[key] as JsonArray;
        if (array is null) return [];
        var list = new List<string>(array.Count);
        foreach (var node in array)
        {
            if (node is JsonValue val && val.TryGetValue<string>(out var item))
            {
                var trimmed = item.Trim();
                if (!string.IsNullOrEmpty(trimmed))
                    list.Add(trimmed);
            }
        }
        return list;
    }

    public static string ReadBoundedText(string filePath, int maxBytes = MaxProfileBytes)
    {
        using var stream = new FileStream(filePath, FileMode.Open, FileAccess.Read, FileShare.Read);
        var buffer = new byte[maxBytes + 1];
        var totalRead = 0;
        while (totalRead < buffer.Length)
        {
            var chunkRead = stream.Read(buffer, totalRead, buffer.Length - totalRead);
            if (chunkRead == 0) break;
            totalRead += chunkRead;
        }
        if (totalRead > maxBytes)
            throw new InvalidOperationException("词汇表文件大小需在 16 KB 以内。");
        return Encoding.UTF8.GetString(buffer, 0, totalRead);
    }

    private static JsonObject ReadProfile(string path)
    {
        try
        {
            if (File.Exists(path) && JsonNode.Parse(ReadBoundedText(path, MaxProfileBytes)) is JsonObject root)
                return root;
        }
        catch (Exception error) when (error is JsonException or IOException or UnauthorizedAccessException or InvalidOperationException) { }
        return new JsonObject();
    }
}
