using System.IO;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows.Media;
using ScheduleDesk.Desktop.Services;

namespace ScheduleDesk.Desktop.Models;

/// <summary>
/// Represents a selectable WhatsApp group or personal contact item.
/// </summary>
public sealed record RecipientOption(string Id, string Name, string Subtitle = "", bool IsGroup = false)
{
    public override string ToString() => Name;
}

/// <summary>
/// Represents a rich WhatsApp directory row with optional avatar image.
/// </summary>
public sealed class DirectoryItemView
{
    public required string Jid { get; init; }
    public required string DisplayName { get; init; }
    public required string Subtitle { get; init; }
    public required bool IsGroup { get; init; }
    public required string AvatarUrl { get; init; }
}

/// <summary>
/// Represents a local daily backup snapshot entry.
/// </summary>
public sealed record BackupOption(string Id, string DisplayLabel)
{
    public override string ToString() => DisplayLabel;
}

/// <summary>
/// Display row for message delivery history.
/// </summary>
public sealed class HistoryItemView
{
    public required string Timestamp { get; init; }
    public required string Slot { get; init; }
    public required string Channel { get; init; }
    public required string TypeLabel { get; init; }
    public required string Recipient { get; init; }
    public required string StatusText { get; init; }
    public required bool IsSent { get; init; }
    public required string Detail { get; init; }

    public string DetailSingleLine => string.IsNullOrWhiteSpace(Detail)
        ? ""
        : string.Join(" ", Detail.Split(['\r', '\n'], StringSplitOptions.RemoveEmptyEntries)).Trim();
}

/// <summary>
/// Strongly-typed display row for scheduled delivery submissions.
/// </summary>
public sealed class SubmissionItemView
{
    public required string Id { get; init; }
    public required string SubmittedAt { get; init; }
    public required string Equipe { get; init; }
    public string GroupCode => AppTerms.GroupCode(Equipe);
    public required string Slot { get; init; }
    public required string Seance { get; init; }
    public required string ParticipantName { get; init; }
    public required string Phone { get; init; }
    public required string FillerName { get; init; }
    public required string Attendance { get; init; }
    public string AttendanceTone => AttendanceStatusClassifier.Classify(Attendance);
    public string AttendanceDisplayText => AttendanceStatusClassifier.FormatDisplayText(Attendance);
    public string AttendanceToolTip => AttendanceStatusClassifier.BuildToolTip(Attendance, AttendanceTransferred);
    public required string WaveDate { get; init; }
    public required bool AttendanceTransferred { get; init; }
    public required string Channel { get; init; }
    public required string BackfillText { get; init; }
    public required string BackfillState { get; init; }
    public required string BackfillError { get; init; }
}

public sealed record SubmissionEditPayload(
    string ParticipantName,
    string Phone,
    string FillerName,
    string Attendance);

public sealed record ManualReportRequest(string Date, string? Slot);

public sealed record SchedulePreviewDestination(string Team, string ChatId, string Channel, string Text, int Count);

public sealed record SchedulePreview(
    string Text, int Count, string Id, JsonObject Routing, IReadOnlyList<SchedulePreviewDestination> Destinations);

/// <summary>
/// Shared runtime state synchronized between desktop views and backend APIs.
/// </summary>
public sealed class DesktopAppState
{
    public static readonly string[] Slots = ["13h", "18h", "21h30"];
    public static readonly string[] GeminiSuggestedModels =
    [
        "gemini-3.5-flash-lite",
        "gemini-3.5-live-translate",
        "gemini-3.1-flash-lite",
        "gemini-2.5-flash",
        "gemini-2.5-pro",
        "gemini-2.0-flash"
    ];

    public JsonObject Config { get; set; } = new();
    public JsonArray Groups { get; set; } = new();
    public JsonArray Contacts { get; set; } = new();
    public Dictionary<string, ImageSource?> AvatarCache { get; } = new(StringComparer.Ordinal);
    public HashSet<string> AvatarFetched { get; } = new(StringComparer.Ordinal);
    public bool DirectoryLoaded { get; set; }
    public string DataDir { get; set; } = "";
    public string ActiveSlot { get; set; } = "13h";
    public Dictionary<string, SchedulePreview> SlotPreviews { get; } = new();
    public Dictionary<string, JsonObject> SlotDrafts { get; } = new();
    public bool? ShowRecipientGroups { get; set; }
    public string[]? WhatsAppRecipientDraft { get; set; }
    public JsonObject? WhatsAppContactTeamsDraft { get; set; }
    public Dictionary<string, string> PendingWhatsAppGroupTeams { get; } = new();

    public IEnumerable<string> WhatsAppRecipientsForSlot(string slot)
    {
        if (Config["whatsapp_recipients"] is JsonArray)
            return ScheduleConfigMapper.SavedSheetLinks(Config, "whatsapp_recipients");
        var savedSlot = Config["slots"]?[slot];
        var recipients = ScheduleConfigMapper.SavedSheetLinks(savedSlot, "recipients");
        if (slot != "21h30") return recipients;
        var groups = (savedSlot?["equipes"] as JsonObject ?? new JsonObject())
            .Select(entry => ReadString(entry.Value, "whatsapp_group_jid"))
            .Where(id => id.EndsWith("@g.us", StringComparison.Ordinal));
        return groups.Concat(recipients.Where(id => id.EndsWith("@s.whatsapp.net", StringComparison.Ordinal))).Distinct();
    }

    private string ScheduleViewPath => Path.Combine(DataDir, "runtime", "schedule-view.json");

    public void LoadScheduleView()
    {
        if (string.IsNullOrEmpty(DataDir)) return;
        try
        {
            if (JsonNode.Parse(File.ReadAllText(ScheduleViewPath)) is not JsonObject view) return;
            var slot = ReadString(view, "active_slot");
            if (Slots.Contains(slot)) ActiveSlot = slot;
            if (view["shared_group_tab"] is JsonValue sharedTab && sharedTab.TryGetValue<bool>(out var showSharedGroups))
                ShowRecipientGroups = showSharedGroups;
            if (view["shared_recipient_draft"] is JsonArray)
                WhatsAppRecipientDraft = ScheduleConfigMapper.SavedSheetLinks(view, "shared_recipient_draft").ToArray();
            WhatsAppContactTeamsDraft = view["contact_team_draft"] as JsonObject;
            var legacySelections = new List<string>();
            var hasLegacySelection = false;
            foreach (var key in Slots)
            {
                var entry = view["drafts"]?[key] as JsonObject;
                var draft = entry?["draft"] as JsonObject;
                var selection = view["recipient_selections"]?[key] as JsonArray;
                if (selection is null && draft?["recipients"] is JsonArray previous &&
                    !JsonNode.DeepEquals(previous, entry?["saved"]?["recipients"]))
                    selection = previous;
                if (selection is not null)
                {
                    hasLegacySelection = true;
                    legacySelections.AddRange(selection.OfType<JsonValue>()
                        .Select(id => id.TryGetValue<string>(out var value) ? value : null)
                        .OfType<string>().Where(id => !string.IsNullOrWhiteSpace(id)));
                    if (key == "21h30")
                        legacySelections.AddRange(WhatsAppRecipientsForSlot(key).Where(id => id.EndsWith("@g.us", StringComparison.Ordinal)));
                }
                else legacySelections.AddRange(WhatsAppRecipientsForSlot(key));
                var previousSaved = entry?["saved"] as JsonObject;
                previousSaved?.Remove("group_teams");
                draft?.Remove("group_teams");
                if ((key is "13h" or "18h") && previousSaved?["legacy_sheet_urls"] is JsonArray { Count: > 0 } legacyUrls)
                {
                    if (draft is not null)
                    {
                        draft["legacy_sheet_urls"] = legacyUrls.DeepClone();
                        var draftLinks = ScheduleConfigMapper.SharedSheetLinks(draft);
                        draft["urls"] = JsonSerializer.SerializeToNode(draftLinks);
                        draft["urls_new"] = JsonSerializer.SerializeToNode(draftLinks);
                        draft.Remove("legacy_sheet_urls");
                    }
                    var savedLinks = ScheduleConfigMapper.SharedSheetLinks(previousSaved);
                    previousSaved["urls"] = JsonSerializer.SerializeToNode(savedLinks);
                    previousSaved["urls_new"] = JsonSerializer.SerializeToNode(savedLinks);
                    previousSaved["legacy_sheet_urls"] = new JsonArray();
                }
                if (draft is not null && JsonNode.DeepEquals(previousSaved, Config["slots"]?[key]))
                    SlotDrafts[key] = draft;
            }
            if (WhatsAppRecipientDraft is null && Config["whatsapp_recipients"] is null && hasLegacySelection)
                WhatsAppRecipientDraft = legacySelections.Distinct().ToArray();
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException)
        {
            // The desktop can still open with the saved schedule if view state is unavailable.
        }
    }

    public void SaveScheduleView()
    {
        if (string.IsNullOrEmpty(DataDir)) return;
        var drafts = new JsonObject();
        foreach (var (slot, draft) in SlotDrafts)
            drafts[slot] = new JsonObject { ["draft"] = draft.DeepClone(), ["saved"] = Config["slots"]?[slot]?.DeepClone() };
        var view = new JsonObject
        {
            ["active_slot"] = ActiveSlot,
            ["shared_group_tab"] = ShowRecipientGroups,
            ["shared_recipient_draft"] = JsonSerializer.SerializeToNode(WhatsAppRecipientDraft),
            ["contact_team_draft"] = WhatsAppContactTeamsDraft?.DeepClone(),
            ["drafts"] = drafts
        };
        var tempPath = ScheduleViewPath + $".{Environment.ProcessId}.tmp";
        try
        {
            File.WriteAllText(tempPath, view.ToJsonString());
            File.Move(tempPath, ScheduleViewPath, overwrite: true);
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException)
        {
            // Keep the current view in memory if the local state directory is unavailable.
        }
    }

    public static string ReadString(JsonNode? node, string key, string fallback = "")
    {
        try
        {
            var value = node?[key];
            return value is null ? fallback : value.GetValue<string>();
        }
        catch
        {
            try { return node?[key]?.ToJsonString() ?? fallback; }
            catch { return fallback; }
        }
    }

    public static int ReadInt(JsonNode? node, string key, int fallback = 0)
    {
        try { return node?[key]?.GetValue<int>() ?? fallback; }
        catch { return fallback; }
    }

    public static bool ReadBool(JsonNode? node, string key, bool fallback = false)
    {
        try { return node?[key]?.GetValue<bool>() ?? fallback; }
        catch { return fallback; }
    }

    public static string DefaultSendTime(string slot) => slot switch
    {
        "18h" => "14:00",
        "21h30" => "18:00",
        _ => "09:00"
    };

    public bool IsSlotEnabled(string slot) => ReadBool(Config["slots"]?[slot], "enabled", false);

    public string ResolveRecipientName(string jid, bool isGroup)
    {
        var list = isGroup ? Groups : Contacts;
        var item = list.FirstOrDefault(entry => ReadString(entry, "id", ReadString(entry, "jid")) == jid);
        var name = item is null ? jid : ReadString(item, isGroup ? "subject" : "name", jid);
        return isGroup ? AppTerms.GroupRecipientName(jid, name) : name;
    }

    public static string FormatWhatsAppAccount(string jid)
    {
        var trimmed = jid.Trim();
        var atIndex = trimmed.IndexOf('@');
        var domain = atIndex >= 0 ? trimmed[(atIndex + 1)..] : "";
        var localPart = atIndex >= 0 ? trimmed[..atIndex] : trimmed;
        var deviceIndex = localPart.IndexOf(':');
        if (deviceIndex >= 0) localPart = localPart[..deviceIndex];
        if (domain.Equals("s.whatsapp.net", StringComparison.OrdinalIgnoreCase))
        {
            var digits = new string(localPart.Where(char.IsDigit).ToArray());
            if (digits.Length >= 7) return "+" + digits;
        }
        return trimmed;
    }

    public static DirectoryItemView ToDirectoryItem(JsonNode node, bool isGroup)
    {
        var jid = ReadString(node, "id", ReadString(node, "jid"));
        var avatar = ReadString(node, "avatar_data_url");
        if (isGroup)
        {
            var subject = ReadString(node, "subject", jid);
            var members = ReadInt(node, "participant_count");
            var subtitle = members > 0 ? $"{members} 位成员" : "WhatsApp 群组";
            return new DirectoryItemView
            {
                Jid = jid, DisplayName = AppTerms.GroupRecipientName(jid, subject), Subtitle = subtitle,
                IsGroup = true, AvatarUrl = AppTerms.ShowOriginalGroupNames ? avatar : ""
            };
        }

        var rawName = ReadString(node, "name", jid);
        var formattedPhone = FormatWhatsAppAccount(jid);
        var isNumericOnly = rawName.All(char.IsDigit);
        var displayName = isNumericOnly ? formattedPhone : rawName;
        var contactSub = isNumericOnly ? "WhatsApp 联系人" : formattedPhone;
        return new DirectoryItemView { Jid = jid, DisplayName = displayName, Subtitle = contactSub, IsGroup = false, AvatarUrl = avatar };
    }
}
