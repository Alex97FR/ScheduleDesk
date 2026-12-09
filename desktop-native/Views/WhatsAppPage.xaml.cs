using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Shapes;
using ScheduleDesk.Desktop.Controls;
using ScheduleDesk.Desktop.Models;
using ScheduleDesk.Desktop.Services;

namespace ScheduleDesk.Desktop.Views;

/// <summary>
/// Displays compact WhatsApp account status and avatar-enabled group/contact tabs.
/// </summary>
public partial class WhatsAppPage : UserControl
{
    private readonly BackendClient _backend;
    private readonly DesktopAppState _state;
    private readonly Action<string> _setStatus;
    private readonly Func<Task<bool>> _syncDirectoryAction;
    private readonly Func<Task> _refreshStatusAction;
    private readonly RecipientOption[] _groupTeamOptions =
    [
        new("", $"所属{AppTerms.Group} · 未设置"),
        .. Enumerable.Range(1, 10).Select(number => number.ToString()).Concat(["13h", "18h"])
            .Select(code => new RecipientOption(code, $"{AppTerms.Group} {AppTerms.GroupCode(code)}")),
    ];
    private const string UnresolvedTeam = "?";
    private bool _showGroupsTab = true;
    private string _lastQrDataUrl = "";
    private CancellationTokenSource? _avatarCts;

    public WhatsAppPage(
        BackendClient backend,
        DesktopAppState state,
        Action<string> setStatus,
        Func<Task<bool>> syncDirectoryAction,
        Func<Task> refreshStatusAction)
    {
        InitializeComponent();
        _backend = backend;
        _state = state;
        _setStatus = setStatus;
        _syncDirectoryAction = syncDirectoryAction;
        _refreshStatusAction = refreshStatusAction;

        WireEvents();
        UpdateTabAppearance();
        RenderDirectoryList();
        _ = LoadInitialStatusAsync();
    }

    public void UpdateConnectionCard(JsonObject status)
    {
        var connected = DesktopAppState.ReadBool(status, "connected", false);
        var account = DesktopAppState.FormatWhatsAppAccount(DesktopAppState.ReadString(status, "account_jid"));
        var avatarDataUrl = DesktopAppState.ReadString(status, "account_avatar_data_url");
        var qrData = DesktopAppState.ReadString(status, "qr_data_url");
        var hasQr = !string.IsNullOrWhiteSpace(qrData);

        var avatarImage = string.IsNullOrWhiteSpace(avatarDataUrl) ? null : UiFactory.DecodeDataImage(avatarDataUrl);
        AccountAvatarHost.Content = AvatarHelper.CreateCircleAvatar(
            avatarImage,
            string.IsNullOrWhiteSpace(account) ? "wa-self" : account,
            connected ? "✓" : "W",
            54);

        if (connected)
        {
            _lastQrDataUrl = "";
            QrFrame.Visibility = Visibility.Collapsed;
            QrImage.Source = null;
            AccountCard.Visibility = Visibility.Visible;
            AccountTitleText.Text = string.IsNullOrWhiteSpace(account) ? "WhatsApp 已绑定" : account;
            AccountStatusDot.SetResourceReference(Shape.FillProperty, "Success");
            StateBadge.SetResourceReference(Border.BackgroundProperty, "SuccessBg");
            StateBadgeText.Text = "● 在线 · 自动重连";
            StateBadgeText.SetResourceReference(TextBlock.ForegroundProperty, "Success");
            StatusDetailText.Text = "登录会话已保存在本地，启动程序后会自动增量加载新群组和联系人。";
        }
        else if (hasQr)
        {
            QrFrame.Visibility = Visibility.Visible;
            if (!string.Equals(_lastQrDataUrl, qrData, StringComparison.Ordinal))
            {
                _lastQrDataUrl = qrData;
                QrImage.Source = UiFactory.DecodeDataImage(qrData);
            }
            AccountCard.Visibility = Visibility.Collapsed;
            StatusDetailText.Text = "请打开手机 WhatsApp → 已关联设备 → 关联设备，扫描上方二维码。";
        }
        else
        {
            _lastQrDataUrl = "";
            QrFrame.Visibility = Visibility.Collapsed;
            QrImage.Source = null;
            AccountCard.Visibility = Visibility.Visible;
            AccountTitleText.Text = "未连接 WhatsApp";
            var state = DesktopAppState.ReadString(status, "state");
            var failed = state is "error" or "unavailable";
            var colorKey = failed ? "Danger" : "Warning";
            AccountStatusDot.SetResourceReference(Shape.FillProperty, colorKey);
            StateBadge.SetResourceReference(Border.BackgroundProperty, failed ? "DangerBg" : "WarningBg");
            StateBadgeText.Text = failed ? "● 连接失败" : state == "disconnected" ? "● 正在重连" : "● 正在连接";
            StateBadgeText.SetResourceReference(TextBlock.ForegroundProperty, colorKey);
            var detail = DesktopAppState.ReadString(status, "error");
            StatusDetailText.Text = string.IsNullOrWhiteSpace(detail) ? "正在尝试连接 WhatsApp…" : detail;
        }
    }

    public void RenderDirectoryList()
    {
        GroupsTabButton.Content = $"群组 ({_state.Groups.Count})";
        ContactsTabButton.Content = $"个人联系人 ({_state.Contacts.Count})";
        CacheSummaryText.Text = $"群组 {_state.Groups.Count} 个 · 个人 {_state.Contacts.Count} 位 · 头像已缓存 {_state.AvatarCache.Count} 张";
        DirectoryListBox.Items.Clear();

        var filter = DirectoryFilterBox.Text.Trim();
        var source = _showGroupsTab ? _state.Groups : _state.Contacts;
        var items = source
            .Select(node => DesktopAppState.ToDirectoryItem(node!, _showGroupsTab))
            .Where(item => !string.IsNullOrWhiteSpace(item.Jid) &&
                (string.IsNullOrWhiteSpace(filter) ||
                 item.DisplayName.Contains(filter, StringComparison.CurrentCultureIgnoreCase) ||
                 item.Subtitle.Contains(filter, StringComparison.CurrentCultureIgnoreCase)))
            .Take(400)
            .ToList();

        if (items.Count == 0)
        {
            var empty = new TextBlock
            {
                Text = _state.DirectoryLoaded ? "当前分类没有匹配结果。" : "尚未同步，正在等待连接后自动加载或可点击左侧同步按钮。",
                Margin = new Thickness(12, 18, 12, 18)
            };
            empty.SetResourceReference(TextBlock.ForegroundProperty, "TextDim");
            DirectoryListBox.Items.Add(empty);
            return;
        }

        foreach (var item in items) DirectoryListBox.Items.Add(BuildDirectoryRow(item));
        StartAvatarHydration(items.Select(x => x.Jid));
    }

    private FrameworkElement BuildDirectoryRow(DirectoryItemView item)
    {
        var row = new Grid { Margin = new Thickness(4, 3, 4, 3) };
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(12) });
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

        var avatar = AvatarHelper.CreateAvatarBadge(item, _state, 40);
        Grid.SetColumn(avatar, 0);
        row.Children.Add(avatar);

        var textStack = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
        var titleText = new TextBlock
        {
            Text = item.DisplayName,
            FontSize = 13.5,
            FontWeight = FontWeights.SemiBold
        };
        titleText.SetResourceReference(TextBlock.ForegroundProperty, "TextMain");
        textStack.Children.Add(titleText);

        var subText = new TextBlock
        {
            Text = item.Subtitle,
            FontSize = 11.5,
            Margin = new Thickness(0, 2, 0, 0)
        };
        subText.SetResourceReference(TextBlock.ForegroundProperty, "TextDim");
        textStack.Children.Add(subText);
        Grid.SetColumn(textStack, 2);
        row.Children.Add(textStack);

        if (item.IsGroup)
        {
            var team = BuildGroupTeamSelector(item);
            Grid.SetColumn(team, 3);
            row.Children.Add(team);
            return row;
        }

        var tag = new Border
        {
            CornerRadius = new CornerRadius(10),
            Padding = new Thickness(10, 3, 10, 3),
            VerticalAlignment = VerticalAlignment.Center
        };
        tag.SetResourceReference(Border.BackgroundProperty, "SuccessBg");
        var tagText = new TextBlock
        {
            Text = "个人",
            FontSize = 11,
            FontWeight = FontWeights.SemiBold
        };
        tagText.SetResourceReference(TextBlock.ForegroundProperty, "Success");
        tag.Child = tagText;
        Grid.SetColumn(tag, 3);
        row.Children.Add(tag);
        return row;
    }

    private ComboBox BuildGroupTeamSelector(DirectoryItemView item)
    {
        var bindings = _state.Config["whatsapp_group_teams"];
        var previous = bindings?[item.Jid] as JsonArray;
        var savedTeam = previous is null ? DesktopAppState.ReadString(bindings, item.Jid) : UnresolvedTeam;
        RecipientOption[] options = previous is null
            ? _groupTeamOptions
            : [new RecipientOption(UnresolvedTeam, $"旧{AppTerms.Group}设置冲突 · 请选择"), .. _groupTeamOptions];
        var selector = new ComboBox
        {
            ItemsSource = options,
            DisplayMemberPath = nameof(RecipientOption.Name),
            SelectedValuePath = nameof(RecipientOption.Id),
            SelectedValue = _state.PendingWhatsAppGroupTeams.GetValueOrDefault(item.Jid, savedTeam),
            MinWidth = 154,
            Margin = new Thickness(10, 0, 0, 0),
            VerticalAlignment = VerticalAlignment.Center,
            ToolTip = previous is null ? $"所属{AppTerms.Group}适用于 13h 和 18h"
                : $"旧{AppTerms.Group}设置：{string.Join("、", previous.Select(team => AppTerms.GroupCode(team?.GetValue<string>() ?? "")))}",
        };
        System.Windows.Automation.AutomationProperties.SetName(selector, item.DisplayName + $" 所属{AppTerms.Group}");
        selector.SelectionChanged += (_, _) =>
        {
            if (selector.SelectedValue is not string team) return;
            var edits = _state.PendingWhatsAppGroupTeams;
            if (team == savedTeam) edits.Remove(item.Jid);
            else edits[item.Jid] = team;
            SaveGroupTeamsButton.IsEnabled = edits.Count > 0;
        };
        return selector;
    }

    private async Task SaveGroupTeamsAsync()
    {
        var edits = _state.PendingWhatsAppGroupTeams;
        if (edits.Count == 0) return;
        var changes = edits.ToArray();
        SaveGroupTeamsButton.IsEnabled = false;
        DirectoryListBox.IsEnabled = false;
        try
        {
            var teams = new JsonObject();
            foreach (var (group, team) in changes) teams[group] = team;
            var response = await _backend.PostJsonAsync("api/config", new JsonObject { ["whatsapp_group_teams"] = teams });
            _state.Config = response["config"]?.AsObject() ?? _state.Config;
            foreach (var (group, team) in changes)
                if (edits.GetValueOrDefault(group) == team) edits.Remove(group);
            RenderDirectoryList();
            _setStatus($"群组的{AppTerms.Group}已保存，13h 和 18h 共用。");
        }
        catch (Exception error) { _setStatus($"保存{AppTerms.Group}失败：" + error.Message); }
        finally
        {
            DirectoryListBox.IsEnabled = true;
            SaveGroupTeamsButton.IsEnabled = edits.Count > 0;
        }
    }

    private void StartAvatarHydration(IEnumerable<string> jids)
    {
        _avatarCts?.Cancel();
        var cts = new CancellationTokenSource();
        _avatarCts = cts;
        _ = AvatarHelper.HydrateAllMissingAsync(_backend, _state, jids, RenderDirectoryList, cts.Token);
    }

    private void UpdateTabAppearance()
    {
        ApplyTabStyle(GroupsTabButton, _showGroupsTab);
        ApplyTabStyle(ContactsTabButton, !_showGroupsTab);
        AddContactBar.Visibility = _showGroupsTab ? Visibility.Collapsed : Visibility.Visible;
        SaveGroupTeamsButton.Visibility = _showGroupsTab ? Visibility.Visible : Visibility.Collapsed;
        SaveGroupTeamsButton.IsEnabled = _state.PendingWhatsAppGroupTeams.Count > 0;
        DirectoryHintText.Text = !_showGroupsTab ? "搜索或添加个人联系人。"
            : $"设置群组所属{AppTerms.Group}。群内成员填写 13h 或 18h 时会跳过选{AppTerms.Group}，参与结果转回对应表格。";
    }

    private static void ApplyTabStyle(Button button, bool active)
    {
        if (active)
        {
            button.SetResourceReference(Control.BackgroundProperty, "Accent");
            button.SetResourceReference(Control.ForegroundProperty, "OnAccent");
            button.FontWeight = FontWeights.SemiBold;
        }
        else
        {
            button.Background = Brushes.Transparent;
            button.SetResourceReference(Control.ForegroundProperty, "TextSoft");
            button.FontWeight = FontWeights.Normal;
        }
    }

    private void WireEvents()
    {
        Unloaded += (_, _) => _avatarCts?.Cancel();
        GroupsTabButton.Click += (_, _) => { _showGroupsTab = true; UpdateTabAppearance(); RenderDirectoryList(); };
        ContactsTabButton.Click += (_, _) => { _showGroupsTab = false; UpdateTabAppearance(); RenderDirectoryList(); };
        SaveGroupTeamsButton.Click += async (_, _) => await SaveGroupTeamsAsync();

        PhoneInputBox.TextChanged += (_, _) =>
        {
            PhoneHint.Visibility = string.IsNullOrEmpty(PhoneInputBox.Text) ? Visibility.Visible : Visibility.Collapsed;
        };
        DirectoryFilterBox.TextChanged += (_, _) =>
        {
            FilterHint.Visibility = string.IsNullOrEmpty(DirectoryFilterBox.Text) ? Visibility.Visible : Visibility.Collapsed;
            RenderDirectoryList();
        };
        SyncButton.Click += async (_, _) =>
        {
            SyncButton.IsEnabled = false;
            try { await _syncDirectoryAction(); RenderDirectoryList(); }
            catch (Exception error) { _setStatus("同步失败：" + error.Message); }
            finally { SyncButton.IsEnabled = true; }
        };
        RefreshStatusButton.Click += async (_, _) =>
        {
            RefreshStatusButton.IsEnabled = false;
            try
            {
                var response = await _backend.PostJsonAsync("api/whatsapp/reconnect");
                UpdateConnectionCard(response);
                await _refreshStatusAction();
            }
            catch (Exception error) { _setStatus("连接检查失败：" + error.Message); }
            finally { RefreshStatusButton.IsEnabled = true; }
        };
        ReloginButton.Click += async (_, _) => await ReloginAsync();
        ResolveButton.Click += async (_, _) => await ResolveContactAsync();
    }

    private async Task ReloginAsync()
    {
        ReloginButton.IsEnabled = false;
        try
        {
            _lastQrDataUrl = "";
            _setStatus("正在重置旧会话并生成新二维码…");
            var response = await _backend.PostJsonAsync("api/whatsapp/relogin");
            UpdateConnectionCard(response);
            for (var attempt = 0; attempt < 12; attempt++)
            {
                await Task.Delay(700);
                var status = await _backend.GetJsonAsync("api/whatsapp/status");
                UpdateConnectionCard(status);
                if (!string.IsNullOrWhiteSpace(DesktopAppState.ReadString(status, "qr_data_url"))
                    || DesktopAppState.ReadBool(status, "connected", false))
                {
                    break;
                }
            }
        }
        catch (Exception error) { _setStatus("重新生成二维码失败：" + error.Message); }
        finally { ReloginButton.IsEnabled = true; }
    }

    private async Task LoadInitialStatusAsync()
    {
        try
        {
            var status = await _backend.GetJsonAsync("api/whatsapp/status");
            UpdateConnectionCard(status);
        }
        catch (Exception error) { StatusDetailText.Text = error.Message; }
    }

    private async Task ResolveContactAsync()
    {
        var phone = PhoneInputBox.Text.Trim();
        if (string.IsNullOrWhiteSpace(phone)) { _setStatus("请输入带国际区号的 WhatsApp 电话号码。"); return; }

        ResolveButton.IsEnabled = false;
        try
        {
            var response = await _backend.PostJsonAsync("api/whatsapp/contacts/resolve", new JsonObject { ["phone"] = phone });
            var newContact = response["contact"]?.DeepClone();
            if (newContact is not null) _state.Contacts.Add(newContact);
            _state.DirectoryLoaded = true;
            PhoneInputBox.Clear();
            RenderDirectoryList();
            _setStatus("联系人已添加");
        }
        catch (Exception error) { _setStatus("添加失败：" + error.Message); }
        finally { ResolveButton.IsEnabled = true; }
    }
}
