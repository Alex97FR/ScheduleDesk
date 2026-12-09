using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using ScheduleDesk.Desktop.Controls;
using ScheduleDesk.Desktop.Models;
using ScheduleDesk.Desktop.Services;

namespace ScheduleDesk.Desktop.Views;

/// <summary>
/// Displays searchable WhatsApp and Telegram delivery logs.
/// </summary>
public partial class HistoryPage : UserControl
{
    private readonly BackendClient _backend;
    private readonly DesktopAppState _state;
    private readonly Action<string> _setStatus;
    private readonly TextBlock _totalLabel;
    private readonly TextBlock _sentLabel;
    private readonly TextBlock _failedLabel;
    private List<HistoryItemView> _allItems = [];

    public HistoryPage(BackendClient backend, DesktopAppState state, Action<string> setStatus)
    {
        InitializeComponent();
        _backend = backend;
        _state = state;
        _setStatus = setStatus;

        StatsRow.Children.Add(UiFactory.CreateStatChip("最近发送", out _totalLabel, "Accent"));
        StatsRow.Children.Add(UiFactory.CreateStatChip("发送成功", out _sentLabel, "Success"));
        StatsRow.Children.Add(UiFactory.CreateStatChip("发送失败", out _failedLabel, "Danger"));

        StatusFilterBox.ItemsSource = new[] { "全部结果", "仅成功", "仅失败" };
        StatusFilterBox.SelectedIndex = 0;

        WireEvents();
        _ = LoadHistoryAsync();
    }

    private void WireEvents()
    {
        StatusFilterBox.SelectionChanged += (_, _) => ApplyFilter();
        SearchBox.TextChanged += (_, _) =>
        {
            SearchHint.Visibility = string.IsNullOrEmpty(SearchBox.Text) ? Visibility.Visible : Visibility.Collapsed;
            ApplyFilter();
        };
        RefreshButton.Click += async (_, _) => await RefreshClickedAsync();
        HistoryGrid.SelectionChanged += (_, _) =>
        {
            if (HistoryGrid.SelectedItem is HistoryItemView row)
            {
                DetailPreviewBox.Text = $"[{row.Timestamp}] {row.Channel} · {row.Recipient} ({row.StatusText})\n\n{row.Detail}";
            }
        };
    }

    private void CopyDetail_Click(object sender, RoutedEventArgs e)
    {
        if (string.IsNullOrWhiteSpace(DetailPreviewBox.Text)) return;
        Clipboard.SetText(DetailPreviewBox.Text);
        _setStatus("消息详情已复制到剪贴板");
    }

    private async Task RefreshClickedAsync()
    {
        RefreshButton.IsEnabled = false;
        try { await LoadHistoryAsync(); }
        catch (Exception error) { _setStatus("加载记录失败：" + error.Message); }
        finally { RefreshButton.IsEnabled = true; }
    }

    private async Task LoadHistoryAsync()
    {
        var response = await _backend.GetJsonAsync("api/history");
        var list = new List<HistoryItemView>();
        foreach (var entry in response["history"]?.AsArray() ?? new JsonArray())
        {
            var jid = DesktopAppState.ReadString(entry, "jid");
            var isTelegram = DesktopAppState.ReadString(entry, "channel") == "telegram";
            var isGroup = DesktopAppState.ReadString(entry, "type") == "group";
            var status = DesktopAppState.ReadString(entry, "status");
            var isSent = status == "sent";
            list.Add(new HistoryItemView
            {
                Timestamp = DesktopAppState.ReadString(entry, "timestamp"),
                Slot = DesktopAppState.ReadString(entry, "slot"),
                Channel = isTelegram ? "Telegram" : "WhatsApp",
                TypeLabel = isGroup ? "群组" : "个人",
                Recipient = isTelegram && !isGroup ? jid : _state.ResolveRecipientName(jid, isGroup),
                StatusText = status switch { "sent" => "已发送", "uncertain" => "待核对", _ => "失败" },
                IsSent = isSent,
                Detail = isSent ? DesktopAppState.ReadString(entry, "text") : DesktopAppState.ReadString(entry, "error")
            });
        }

        _allItems = list;
        _totalLabel.Text = list.Count.ToString();
        _sentLabel.Text = list.Count(item => item.IsSent).ToString();
        _failedLabel.Text = list.Count(item => !item.IsSent).ToString();
        ApplyFilter();
        _setStatus($"已加载 {list.Count} 条发送记录");
    }

    private void ApplyFilter()
    {
        var query = SearchBox.Text.Trim();
        var mode = StatusFilterBox.SelectedIndex;
        var filtered = _allItems.Where(item =>
        {
            if (mode == 1 && !item.IsSent) return false;
            if (mode == 2 && item.IsSent) return false;
            if (string.IsNullOrWhiteSpace(query)) return true;
            return item.Recipient.Contains(query, StringComparison.CurrentCultureIgnoreCase)
                || item.Detail.Contains(query, StringComparison.CurrentCultureIgnoreCase)
                || item.Channel.Contains(query, StringComparison.CurrentCultureIgnoreCase)
                || item.Slot.Contains(query, StringComparison.CurrentCultureIgnoreCase);
        }).ToList();

        HistoryGrid.ItemsSource = filtered;
    }
}
