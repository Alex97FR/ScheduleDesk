using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows.Controls;
using ScheduleDesk.Desktop.Models;

namespace ScheduleDesk.Desktop.Services;

/// <summary>
/// Validates and builds slot configuration JSON payloads for schedule updates.
/// </summary>
public static class ScheduleConfigMapper
{
    public static void ValidateSendTime(string rawTime)
    {
        if (!TimeSpan.TryParseExact(rawTime.Trim(), "hh\\:mm", null, out _))
        {
            throw new InvalidOperationException("发送时间请按 HH:MM 格式填写，例如 18:00。");
        }
    }

    public static JsonObject BuildSlotPayload(
        JsonObject baseConfig,
        string slot,
        string rawTime,
        string rawUrls,
        bool enabled,
        string sendChannel,
        string telegramChatIds,
        IReadOnlyDictionary<string, ComboBox> teamSelectors)
    {
        var urls = slot is "13h" or "18h" ? SheetLinks(rawUrls) : [];

        var slotNode = new JsonObject
        {
            ["urls"] = JsonSerializer.SerializeToNode(urls),
            ["urls_new"] = JsonSerializer.SerializeToNode(urls),
            ["send_time"] = rawTime.Trim(),
            ["enabled"] = enabled,
            ["send_channel"] = sendChannel,
            ["telegram_recipients"] = telegramChatIds.Trim()
        };
        if (slot == "21h30")
        {
            slotNode["equipes"] = BuildEquipesPayload(baseConfig, teamSelectors);
        }

        return new JsonObject
        {
            ["slots"] = new JsonObject { [slot] = slotNode }
        };
    }

    public static string[] SheetLinks(string value)
        => value.Split(['\r', '\n'], StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
            .Distinct().ToArray();

    public static IEnumerable<string> SavedSheetLinks(JsonNode? settings, string key) =>
        (settings?[key] as JsonArray ?? new JsonArray())
            .Select(node => node?.GetValue<string>() ?? "").Where(value => !string.IsNullOrWhiteSpace(value));

    public static string[] SharedSheetLinks(JsonNode? settings)
    {
        var active = SavedSheetLinks(settings, "urls_new").ToArray();
        return (active.Length > 0 ? active : SavedSheetLinks(settings, "urls"))
            .Concat(SavedSheetLinks(settings, "legacy_sheet_urls")).Distinct().ToArray();
    }

    private static JsonObject BuildEquipesPayload(
        JsonObject baseConfig,
        IReadOnlyDictionary<string, ComboBox> teamSelectors)
    {
        var oldTeams = (JsonObject?)baseConfig["slots"]?["21h30"]?["equipes"] ?? new JsonObject();
        var teams = new JsonObject();
        for (var teamNumber = 1; teamNumber <= 10; teamNumber++)
        {
            var key = teamNumber.ToString();
            var existing = oldTeams[key] as JsonObject;
            teams[key] = new JsonObject
            {
                ["chat_id"] = DesktopAppState.ReadString(existing, "chat_id"),
                ["whatsapp_group_jid"] = teamSelectors.TryGetValue(key, out var combo)
                    ? combo.SelectedValue as string ?? ""
                    : DesktopAppState.ReadString(existing, "whatsapp_group_jid")
            };
        }
        return teams;
    }
}
