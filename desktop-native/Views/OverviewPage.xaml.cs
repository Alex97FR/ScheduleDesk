using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using ScheduleDesk.Desktop.Models;
using ScheduleDesk.Desktop.Services;

namespace ScheduleDesk.Desktop.Views;

/// <summary>
/// Displays operational KPIs, daily slot status cards, and recent delivery activity.
/// </summary>
public partial class OverviewPage : UserControl
{
    private readonly BackendClient _backend;
    private readonly DesktopAppState _state;
    private readonly Func<(bool Google, bool WhatsApp, bool HasQr)> _statusProvider;
    private readonly Action<string> _navigate;
    private readonly Action<string> _navigateSlot;

    public OverviewPage(
        BackendClient backend,
        DesktopAppState state,
        Func<(bool Google, bool WhatsApp, bool HasQr)> statusProvider,
        Action<string> navigate,
        Action<string> navigateSlot)
    {
        InitializeComponent();
        _backend = backend;
        _state = state;
        _statusProvider = statusProvider;
        _navigate = navigate;
        _navigateSlot = navigateSlot;

        RefreshStatusSummary();
        RenderSlotCards();
        _ = LoadActivityAsync();
    }

    public void RefreshStatusSummary()
    {
        var (google, whatsapp, hasQr) = _statusProvider();
        GoogleValueText.Text = google ? "已授权" : "未连接";
        GoogleValueText.SetResourceReference(TextBlock.ForegroundProperty, google ? "Success" : "TextDim");
        GoogleSubText.Text = google ? "可以正常读取表格与回填数据" : "请在右上角点击「连接 Google」";

        WaValueText.Text = whatsapp ? "在线" : (hasQr ? "待扫码" : "未连接");
        WaValueText.SetResourceReference(TextBlock.ForegroundProperty, whatsapp ? "Success" : (hasQr ? "Warning" : "TextDim"));
        WaSubText.Text = $"群组 {_state.Groups.Count} 个 · 个人 {_state.Contacts.Count} 位";

        var enabledCount = DesktopAppState.Slots.Count(_state.IsSlotEnabled);
        SlotsValueText.Text = $"{enabledCount} / {DesktopAppState.Slots.Length}";
        SlotsValueText.SetResourceReference(TextBlock.ForegroundProperty, enabledCount > 0 ? "AccentText" : "TextMain");
        SlotsSubText.Text = enabledCount > 0 ? "每日定时任务已就绪" : "当前仅支持手动读取与发送";
    }

    private void RenderSlotCards()
    {
        SlotCardsGrid.Children.Clear();
        for (var index = 0; index < DesktopAppState.Slots.Length; index++)
        {
            var slot = DesktopAppState.Slots[index];
            var slotCfg = _state.Config["slots"]?[slot];
            var enabled = DesktopAppState.ReadBool(slotCfg, "enabled", false);
            var sendTime = DesktopAppState.ReadString(slotCfg, "send_time", DesktopAppState.DefaultSendTime(slot));
            var channel = DesktopAppState.ReadString(slotCfg, "send_channel", "whatsapp") switch
            {
                "telegram" => "仅 Telegram",
                "both" => "WhatsApp + Telegram",
                _ => "仅 WhatsApp"
            };

            var card = new Border
            {
                Style = (Style)Application.Current.Resources["SubCardBorder"],
                Margin = new Thickness(0, 0, index < DesktopAppState.Slots.Length - 1 ? 12 : 0, 0)
            };

            var stack = new StackPanel();
            var header = new DockPanel { Margin = new Thickness(0, 0, 0, 8) };
            var badge = new Border
            {
                CornerRadius = new CornerRadius(10),
                Padding = new Thickness(8, 3, 8, 3),
                VerticalAlignment = VerticalAlignment.Center
            };
            badge.SetResourceReference(Border.BackgroundProperty, enabled ? "SuccessBg" : "PanelHover");
            var badgeLabel = new TextBlock
            {
                Text = enabled ? "每日定时开启" : "未启用定时",
                FontSize = 11,
                FontWeight = FontWeights.SemiBold
            };
            badgeLabel.SetResourceReference(TextBlock.ForegroundProperty, enabled ? "Success" : "TextDim");
            badge.Child = badgeLabel;
            DockPanel.SetDock(badge, Dock.Right);
            header.Children.Add(badge);

            header.Children.Add(new TextBlock
            {
                Text = slot,
                FontSize = 18,
                FontWeight = FontWeights.Bold,
                VerticalAlignment = VerticalAlignment.Center
            });
            stack.Children.Add(header);

            var meta = new TextBlock
            {
                Text = $"发送时间：{sendTime}  ·  {channel}",
                FontSize = 12.5,
                Margin = new Thickness(0, 0, 0, 12)
            };
            meta.SetResourceReference(TextBlock.ForegroundProperty, "TextSoft");
            stack.Children.Add(meta);

            var manageBtn = new Button
            {
                Content = $"配置 {slot}",
                Style = (Style)Application.Current.Resources["CompactButton"],
                HorizontalAlignment = HorizontalAlignment.Left,
                Margin = new Thickness(0)
            };
            manageBtn.Click += (_, _) => _navigateSlot(slot);
            stack.Children.Add(manageBtn);

            card.Child = stack;
            SlotCardsGrid.Children.Add(card);
        }
    }

    private async Task LoadActivityAsync()
    {
        try
        {
            var submissionsTask = _backend.GetJsonAsync("api/telegram/submissions");
            var historyTask = _backend.GetJsonAsync("api/history");
            await Task.WhenAll(submissionsTask, historyTask);

            var submissions = submissionsTask.Result["submissions"]?.AsArray() ?? new JsonArray();
            var pending = 0;
            var errors = 0;
            foreach (var item in submissions)
            {
                var backfilled = DesktopAppState.ReadBool(item, "backfilled", false);
                if (backfilled) continue;
                var status = DesktopAppState.ReadString(item, "backfill_status");
                var err = DesktopAppState.ReadString(item, "backfill_error");
                if (status == "error" || !string.IsNullOrWhiteSpace(err)) errors++;
                else pending++;
            }

            SubmissionsValueText.Text = $"{submissions.Count} 条";
            SubmissionsSubText.Text = $"待处理 {pending} · 异常 {errors}";
            SubmissionsValueText.SetResourceReference(TextBlock.ForegroundProperty, errors > 0 ? "Danger" : "TextMain");

            RenderRecentHistory(historyTask.Result["history"]?.AsArray() ?? new JsonArray());
        }
        catch
        {
            SubmissionsValueText.Text = "暂无";
            SubmissionsSubText.Text = "等待后台服务就绪";
        }
    }

    private void RenderRecentHistory(JsonArray entries)
    {
        RecentHistoryPanel.Children.Clear();
        if (entries.Count == 0)
        {
            var empty = new TextBlock { Text = "暂无发送记录。", FontSize = 13, Margin = new Thickness(0, 4, 0, 4) };
            empty.SetResourceReference(TextBlock.ForegroundProperty, "TextDim");
            RecentHistoryPanel.Children.Add(empty);
            return;
        }

        foreach (var entry in entries.Take(6))
        {
            var status = DesktopAppState.ReadString(entry, "status");
            var sent = status == "sent";
            var channel = DesktopAppState.ReadString(entry, "channel") == "telegram" ? "Telegram" : "WhatsApp";
            var isGroup = DesktopAppState.ReadString(entry, "type") == "group";
            var jid = DesktopAppState.ReadString(entry, "jid");
            var recipient = channel == "Telegram" && !isGroup ? jid : _state.ResolveRecipientName(jid, isGroup);

            var row = new Border
            {
                Style = (Style)Application.Current.Resources["SubCardBorder"],
                Margin = new Thickness(0, 0, 0, 8),
                Padding = new Thickness(12, 8, 12, 8)
            };

            var dock = new DockPanel();
            var pill = new Border
            {
                CornerRadius = new CornerRadius(10),
                Padding = new Thickness(8, 2, 8, 2),
                VerticalAlignment = VerticalAlignment.Center
            };
            pill.SetResourceReference(Border.BackgroundProperty, sent ? "SuccessBg" : "DangerBg");
            var pillText = new TextBlock
            {
                Text = sent ? "已发送" : (status == "uncertain" ? "待核对" : "失败"),
                FontSize = 11,
                FontWeight = FontWeights.SemiBold
            };
            pillText.SetResourceReference(TextBlock.ForegroundProperty, sent ? "Success" : "Danger");
            pill.Child = pillText;
            DockPanel.SetDock(pill, Dock.Right);
            dock.Children.Add(pill);

            var info = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
            var ts = new TextBlock
            {
                Text = DesktopAppState.ReadString(entry, "timestamp"),
                FontSize = 12,
                Margin = new Thickness(0, 0, 12, 0)
            };
            ts.SetResourceReference(TextBlock.ForegroundProperty, "TextDim");
            info.Children.Add(ts);
            info.Children.Add(new TextBlock
            {
                Text = $"{DesktopAppState.ReadString(entry, "slot")} · {channel} · {recipient}",
                FontSize = 13,
                FontWeight = FontWeights.Medium,
                TextTrimming = TextTrimming.CharacterEllipsis
            });
            dock.Children.Add(info);

            row.Child = dock;
            RecentHistoryPanel.Children.Add(row);
        }
    }

    private void OpenSchedule_Click(object sender, RoutedEventArgs e) => _navigate("schedule");
    private void OpenHistory_Click(object sender, RoutedEventArgs e) => _navigate("history");
}
