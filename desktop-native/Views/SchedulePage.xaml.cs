using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;
using System.Windows.Shapes;
using ScheduleDesk.Desktop.Controls;
using ScheduleDesk.Desktop.Models;
using ScheduleDesk.Desktop.Services;

namespace ScheduleDesk.Desktop.Views;

/// <summary>
/// Manages schedule rules, the shared WhatsApp list, and live chat-bubble previews.
/// </summary>
public partial class SchedulePage : UserControl
{
    private readonly BackendClient _backend;
    private readonly DesktopAppState _state;
    private readonly Action<string> _setStatus;
    private readonly Func<Task<bool>> _syncDirectoryAction;
    private readonly HashSet<string> _selectedRecipients = new(StringComparer.Ordinal);
    private readonly Dictionary<string, ComboBox> _teamSelectors = new();
    private readonly Dictionary<string, (Border Card, Button Migration, TextBox Sheet, TextBlock Hint)> _teamRows = new();
    private readonly Dictionary<string, string> _groupSheets = new();
    private readonly Dictionary<string, string> _teamSheets = new();
    private string[] _legacySheetLinks = [];
    private bool _restoringSlot;
    private bool _refreshingTeamCombos;
    private bool _showAvailableTeams;
    private bool _updatingPreviewPicker;
    private bool _showGroupRecipients = true;
    private bool _editingRecipients;
    private bool _showBubblePreview = true;
    private JsonObject? _renderedSlotPayload;
    private CancellationTokenSource? _avatarCts;

    public SchedulePage(
        BackendClient backend,
        DesktopAppState state,
        Action<string> setStatus,
        Func<Task<bool>> syncDirectoryAction)
    {
        InitializeComponent();
        _backend = backend;
        _state = state;
        _setStatus = setStatus;
        _syncDirectoryAction = syncDirectoryAction;

        BuildTopActions();
        WireEvents();
        UpdatePreviewModeTabs();
        RenderSlotState();
    }

    public void RefreshDirectoryBindings()
    {
        if (_editingRecipients) PopulateRecipientList();
        _refreshingTeamCombos = true;
        try { ScheduleWidgets.RefreshTeamCombos(_teamSelectors.Values, _state.Groups); }
        finally { _refreshingTeamCombos = false; }
        RenderGroupSheets();
    }

    private void WireEvents()
    {
        Unloaded += (_, _) => _avatarCts?.Cancel();
        SharedRecipientsButton.Click += (_, _) =>
        {
            if (!_editingRecipients) KeepDraft();
            ShowSharedRecipients(true);
        };
        RecipientSearchBox.TextChanged += (_, _) =>
        {
            SearchPlaceholder.Visibility = string.IsNullOrEmpty(RecipientSearchBox.Text) ? Visibility.Visible : Visibility.Collapsed;
            if (_editingRecipients) PopulateRecipientList();
        };
        SyncDirectoryButton.Click += async (_, _) => await HandleSyncDirectoryAsync();
        SendChannelBox.SelectionChanged += (_, _) => { UpdateChannelVisibility(); RenderGroupSheets(); };
        TelegramChatIdsBox.TextChanged += (_, _) => RenderGroupSheets();
        SheetUrlsBox.TextChanged += (_, _) => { if (!_restoringSlot) RenderPreview(); };
        TeamPreviewPicker.SelectionChanged += (_, _) => { if (!_updatingPreviewPicker) RenderPreview(); };
        ShowAvailableTeamsButton.Click += (_, _) =>
        {
            _showAvailableTeams = !_showAvailableTeams;
            UpdateTeamRows();
            if (_showAvailableTeams)
                _teamSelectors.Values.FirstOrDefault(picker => picker.SelectedValue is not string { Length: > 0 })?.Focus();
        };
        RecipientGroupTab.Click += (_, _) => SelectRecipientTab(true);
        RecipientContactTab.Click += (_, _) => SelectRecipientTab(false);
        PreviewBubbleTab.Click += (_, _) => { _showBubblePreview = true; UpdatePreviewModeTabs(); };
        PreviewRawTab.Click += (_, _) => { _showBubblePreview = false; UpdatePreviewModeTabs(); };
    }

    private void UpdatePreviewModeTabs()
    {
        ApplySegmentedTabStyle(PreviewBubbleTab, _showBubblePreview);
        ApplySegmentedTabStyle(PreviewRawTab, !_showBubblePreview);
        PreviewBubbleHost.Visibility = _showBubblePreview ? Visibility.Visible : Visibility.Collapsed;
        PreviewBox.Visibility = _showBubblePreview ? Visibility.Collapsed : Visibility.Visible;
    }

    private static void ApplySegmentedTabStyle(Button button, bool active)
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

    private void BuildTopActions()
    {
        ActionBarPanel.Children.Add(UiFactory.CreateActionButton("保存", SaveSlotAsync, _setStatus));
        ActionBarPanel.Children.Add(UiFactory.CreateActionButton("读取并预览", ReadPreviewAsync, _setStatus, "PrimaryButton"));
        ActionBarPanel.Children.Add(UiFactory.CreateActionButton("发送到全部", SendCurrentSlotAsync, _setStatus));
        var retry = UiFactory.CreateActionButton("补发失败项", RetrySendAsync, _setStatus);
        retry.Margin = new Thickness(0);
        ActionBarPanel.Children.Add(retry);

        var saveRecipients = UiFactory.CreateActionButton("保存统一名单", SaveSharedRecipientsAsync, _setStatus, "PrimaryButton");
        saveRecipients.Margin = new Thickness(0);
        SharedRecipientActions.Children.Add(saveRecipients);
    }

    private void RenderSlotState()
    {
        BuildSlotTabs();
        var slot = _state.ActiveSlot;
        var slotConfig = _state.SlotDrafts.GetValueOrDefault(slot)
            ?? (JsonObject?)_state.Config["slots"]?[slot] ?? new JsonObject();
        _restoringSlot = true;
        _showAvailableTeams = false;

        EnabledCheckBox.IsChecked = DesktopAppState.ReadBool(slotConfig, "enabled", false);
        SendTimeBox.Text = DesktopAppState.ReadString(slotConfig, "send_time", DesktopAppState.DefaultSendTime(slot));
        SendChannelBox.SelectedValue = DesktopAppState.ReadString(slotConfig, "send_channel", "whatsapp");
        TelegramChatIdsBox.Text = slotConfig["telegram_recipients"] is JsonArray chatIds
            ? string.Join(Environment.NewLine, chatIds.Select(id => id?.GetValue<string>()))
            : DesktopAppState.ReadString(slotConfig, "telegram_recipients");

        var savedSlot = _state.Config["slots"]?[slot];
        var shared = slot is "13h" or "18h";
        SharedSheetPanel.Visibility = shared ? Visibility.Visible : Visibility.Collapsed;
        SharedSheetTitle.Text = $"{slot} 场次表格";
        SheetUrlsBox.Text = shared ? string.Join(Environment.NewLine, ScheduleConfigMapper.SharedSheetLinks(slotConfig)) : "";
        _legacySheetLinks = shared ? [] : ScheduleConfigMapper.SavedSheetLinks(savedSlot, "legacy_sheet_urls")
            .Concat(ScheduleConfigMapper.SavedSheetLinks(slotConfig, "urls")).Distinct().ToArray();
        GroupSheetsTitle.Text = $"{AppTerms.Group}与表格";
        _groupSheets.Clear();
        if (!shared && slotConfig["group_sheets"] is JsonObject sheets)
            foreach (var sheet in sheets)
                _groupSheets[sheet.Key] = sheet.Value?.GetValue<string>() ?? "";
        _teamSheets.Clear();

        var is2130 = slot == "21h30";
        TeamPreviewPicker.Visibility = is2130 ? Visibility.Visible : Visibility.Collapsed;
        _teamSelectors.Clear();
        _teamRows.Clear();
        TeamGrid.Children.Clear();
        if (is2130) BuildTeamRows(slotConfig);
        UpdateChannelVisibility();
        _restoringSlot = false;
        RenderGroupSheets();
        _renderedSlotPayload = CaptureSlotPayload()["slots"]![slot]!.AsObject();
    }

    private void RenderGroupSheets()
    {
        if (_restoringSlot) return;
        GroupSheetsPanel.Children.Clear();
        if (_state.ActiveSlot != "21h30") return;
        var groups = new List<(string Id, string Name)>();
        var telegramIds = SelectedTelegramIds();
        telegramIds.ExceptWith(_teamRows.Keys.Select(TeamTelegramId));
        groups.AddRange(telegramIds.Order().Select(id => (id, $"Telegram · {AppTerms.GroupRecipientName(id, id)}")));
        if (groups.Count > 0)
            GroupSheetsPanel.Children.Add(new TextBlock
            {
                Text = "其他收件人的表格", Style = (Style)FindResource("FieldLabel"), Margin = new Thickness(0, 8, 0, 4)
            });

        foreach (var (id, name) in groups)
        {
            var row = SheetRowLayout();
            var label = new TextBlock { Text = name, TextTrimming = TextTrimming.CharacterEllipsis,
                TextWrapping = TextWrapping.NoWrap, ToolTip = name, VerticalAlignment = VerticalAlignment.Center };
            Grid.SetColumnSpan(label, 2);
            row.Children.Add(label);
            var (input, sheet, hint) = BuildSheetField(name, _groupSheets.GetValueOrDefault(id, ""));
            Grid.SetColumn(input, 2);
            row.Children.Add(input);
            UpdateSheetHint(sheet, hint, true);
            sheet.TextChanged += (_, _) =>
            {
                _groupSheets[id] = sheet.Text;
                UpdateSheetHint(sheet, hint, true);
                RenderPreview();
            };
            GroupSheetsPanel.Children.Add(row);
        }
        UpdateTeamRows();
        UpdatePreviewPicker(groups.Count > 0);
        RenderPreview();
    }

    private void BuildTeamRows(JsonObject slotConfig)
    {
        for (var number = 1; number <= 10; number++)
        {
            var team = number.ToString();
            var name = TeamName(team);

            var row = new Grid();
            row.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            row.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(82) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

            var heading = new Button
            {
                Content = new TextBlock { Text = name, TextTrimming = TextTrimming.CharacterEllipsis, TextWrapping = TextWrapping.NoWrap, FontWeight = FontWeights.SemiBold },
                Style = (Style)Application.Current.Resources["CompactButton"],
                Height = 32, MinHeight = 32, HorizontalContentAlignment = HorizontalAlignment.Center,
                Padding = new Thickness(8, 2, 8, 2), Margin = new Thickness(0, 0, 8, 0),
                ToolTip = $"查看{name}的发送预览"
            };
            heading.SetResourceReference(Control.BackgroundProperty, "AccentSoft");
            heading.SetResourceReference(Control.ForegroundProperty, "AccentText");
            heading.BorderThickness = new Thickness(0);
            System.Windows.Automation.AutomationProperties.SetName(heading, $"查看{name}的发送预览");
            heading.Click += (_, _) =>
            {
                if (TeamPreviewPicker.Items.OfType<RecipientOption>().Any(item => item.Id == team))
                    TeamPreviewPicker.SelectedValue = team;
            };
            row.Children.Add(heading);

            var picker = new ComboBox { ItemTemplate = (DataTemplate)FindResource("ScheduleGroupName"),
                SelectedValuePath = "Id", Height = 32, MinHeight = 32 };
            System.Windows.Automation.AutomationProperties.SetName(picker, $"{name} WhatsApp 群组");
            ScheduleWidgets.PopulateTeamCombo(picker, _state.Groups,
                DesktopAppState.ReadString(slotConfig["equipes"]?[team], "whatsapp_group_jid"), "选择群组");
            Grid.SetColumn(picker, 1);
            row.Children.Add(picker);

            var current = SavedTeamSheetLinks(slotConfig["team_sheets"], team);
            var previous = SavedTeamSheetLinks(slotConfig["team_previous_sheets"], team);
            _teamSheets[team] = string.Join(Environment.NewLine, current.Concat(previous).Distinct());
            var (input, sheet, hint) = BuildSheetField(name, _teamSheets[team]);
            sheet.Style = (Style)FindResource("TeamSheetInput");
            sheet.MinHeight = 32;
            hint.VerticalAlignment = VerticalAlignment.Top;
            hint.Margin = new Thickness(10, 7, 4, 0);
            System.Windows.Automation.AutomationProperties.SetName(sheet, $"{name} Google 表格链接，每行一个");
            var nextLine = new Button
            {
                Content = "＋ 下一行", MinHeight = 32, Height = 32, VerticalAlignment = VerticalAlignment.Top,
                Padding = new Thickness(8, 2, 8, 2), Margin = new Thickness(6, 0, 0, 0),
                ToolTip = "在同一个输入框添加下一行"
            };
            System.Windows.Automation.AutomationProperties.SetName(nextLine, $"为{name}添加下一行表格链接");
            nextLine.Click += (_, _) =>
            {
                sheet.Focus();
                sheet.Select(sheet.Text.Length, 0);
                sheet.SelectedText = Environment.NewLine;
                sheet.CaretIndex = sheet.Text.Length;
            };
            input.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            input.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            Grid.SetColumn(nextLine, 1);
            input.Children.Add(nextLine);
            input.Margin = new Thickness(0, 7, 0, 0);
            Grid.SetRow(input, 1);
            Grid.SetColumnSpan(input, 3);
            row.Children.Add(input);

            var migration = new Button
            {
                Content = "选旧链接", Height = 32, MinHeight = 32, Padding = new Thickness(8, 2, 8, 2), Margin = new Thickness(6, 0, 0, 0),
                ToolTip = $"为{name}添加一条未分配的旧链接"
            };
            migration.Click += (_, _) => ShowLegacyLinks(migration, sheet);
            Grid.SetColumn(migration, 2);
            row.Children.Add(migration);

            var card = new Border
            {
                Style = (Style)Application.Current.Resources["SubCardBorder"],
                Margin = new Thickness(0, 0, 0, 8),
                Padding = new Thickness(10, 9, 10, 9),
                Child = row
            };

            _teamSelectors[team] = picker;
            _teamRows[team] = (card, migration, sheet, hint);
            TeamGrid.Children.Add(card);
            picker.SelectionChanged += (_, _) => { if (!_refreshingTeamCombos) RenderGroupSheets(); };
            UpdateNextLineButton(sheet, nextLine);
            sheet.TextChanged += (_, _) =>
            {
                _teamSheets[team] = sheet.Text;
                UpdateNextLineButton(sheet, nextLine);
                UpdateTeamRows();
                RenderPreview();
            };
        }
    }

    private static void UpdateNextLineButton(TextBox sheet, Button nextLine)
    {
        nextLine.Visibility = !string.IsNullOrWhiteSpace(sheet.Text) && sheet.Text.IndexOfAny(['\r', '\n']) < 0
            ? Visibility.Visible : Visibility.Collapsed;
    }

    private static string[] SavedTeamSheetLinks(JsonNode? settings, string team) =>
        settings?[team] is JsonArray
            ? ScheduleConfigMapper.SavedSheetLinks(settings, team).ToArray()
            : ScheduleConfigMapper.SheetLinks(DesktopAppState.ReadString(settings, team));

    private string[] UnassignedLegacyLinks()
    {
        var assigned = _teamSheets.Values.SelectMany(ScheduleConfigMapper.SheetLinks).ToHashSet(StringComparer.Ordinal);
        return _legacySheetLinks.Where(link => !assigned.Contains(link)).ToArray();
    }

    private void ShowLegacyLinks(Button button, TextBox sheet)
    {
        var menu = new ContextMenu { PlacementTarget = button, Placement = PlacementMode.Bottom, MaxWidth = 570 };
        foreach (var link in UnassignedLegacyLinks())
        {
            var item = new MenuItem
            {
                Header = new TextBlock { Text = link, TextTrimming = TextTrimming.CharacterEllipsis,
                    TextWrapping = TextWrapping.NoWrap, MaxWidth = 520 },
                ToolTip = link
            };
            item.Click += (_, _) =>
            {
                sheet.Text = string.Join(Environment.NewLine, ScheduleConfigMapper.SheetLinks(sheet.Text).Append(link).Distinct());
                sheet.Focus();
                sheet.CaretIndex = sheet.Text.Length;
            };
            menu.Items.Add(item);
        }
        if (menu.HasItems) menu.IsOpen = true;
    }

    private static Grid SheetRowLayout()
    {
        var row = new Grid { Margin = new Thickness(0, 0, 0, 6) };
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(70) });
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(0.75, GridUnitType.Star) });
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1.25, GridUnitType.Star) });
        return row;
    }

    private static (Grid Input, TextBox Sheet, TextBlock Hint) BuildSheetField(string name, string url)
    {
        var input = new Grid();
        var sheet = new TextBox { Text = url, TextWrapping = TextWrapping.NoWrap,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Hidden };
        System.Windows.Automation.AutomationProperties.SetName(sheet, $"{name} Google 表格链接");
        var hint = new TextBlock { Margin = new Thickness(10, 0, 4, 0), FontSize = 12,
            VerticalAlignment = VerticalAlignment.Center, IsHitTestVisible = false };
        input.Children.Add(sheet);
        input.Children.Add(hint);
        return (input, sheet, hint);
    }

    private static void UpdateSheetHint(TextBox sheet, TextBlock hint, bool required)
    {
        var missing = string.IsNullOrWhiteSpace(sheet.Text);
        hint.Visibility = missing ? Visibility.Visible : Visibility.Collapsed;
        hint.Text = required ? "缺少表格链接" : "粘贴 Google 表格链接";
        hint.SetResourceReference(TextBlock.ForegroundProperty, required ? "Warning" : "TextDim");
        sheet.SetResourceReference(Control.BorderBrushProperty, required && missing ? "Warning" : "Line");
        sheet.ToolTip = missing ? hint.Text : sheet.Text;
    }

    private static string TeamName(string team) => $"{AppTerms.Group} {AppTerms.GroupCode(team)}";

    private bool HasTeamSheet(string team) => !string.IsNullOrWhiteSpace(_teamSheets.GetValueOrDefault(team));

    private string TeamTelegramId(string team) =>
        DesktopAppState.ReadString(_state.Config["slots"]?["21h30"]?["equipes"]?[team], "chat_id");

    private HashSet<string> SelectedTelegramIds() => SendChannelBox.SelectedValue as string == "whatsapp" ? [] :
        Regex.Split(TelegramChatIdsBox.Text, @"[\s,，;；]+")
            .Where(id => Regex.IsMatch(id, @"^-?[1-9][0-9]{0,15}$")).ToHashSet();

    private HashSet<string> ActiveTeamIds()
    {
        var telegramIds = SelectedTelegramIds();
        var whatsapp = SendChannelBox.SelectedValue as string != "telegram";
        var active = _teamRows.Keys.Where(team => telegramIds.Contains(TeamTelegramId(team))).ToHashSet();
        if (!whatsapp) return active;
        var shared = _state.Config["whatsapp_recipients"] is JsonArray;
        var selected = _state.WhatsAppRecipientsForSlot("21h30").ToHashSet();
        var assignedGroups = new HashSet<string>();
        foreach (var (team, picker) in _teamSelectors)
            if (picker.SelectedValue is string id && IsGroupRecipient(id) && (!shared || selected.Contains(id)))
            {
                active.Add(team);
                assignedGroups.Add(id);
            }
        if (shared)
            foreach (var id in selected.Except(assignedGroups))
            {
                var bindings = IsGroupRecipient(id) ? "whatsapp_group_teams" : "whatsapp_contact_teams";
                var team = DesktopAppState.ReadString(_state.Config[bindings], id);
                if (_teamRows.ContainsKey(team)) active.Add(team);
            }
        return active;
    }

    private void UpdateTeamRows()
    {
        if (_state.ActiveSlot != "21h30") return;
        var active = ActiveTeamIds();
        var canMigrate = UnassignedLegacyLinks().Length > 0;
        var hiddenCount = 0;
        foreach (var (team, row) in _teamRows)
        {
            var assigned = _teamSelectors[team].SelectedValue is string id && IsGroupRecipient(id);
            var hasSheet = HasTeamSheet(team);
            if (!assigned && !active.Contains(team) && !hasSheet)
                hiddenCount++;
            row.Card.Visibility = assigned || active.Contains(team) || _showAvailableTeams
                || hasSheet || row.Sheet.IsKeyboardFocusWithin
                ? Visibility.Visible : Visibility.Collapsed;
            row.Migration.Visibility = canMigrate ? Visibility.Visible : Visibility.Collapsed;
            UpdateSheetHint(row.Sheet, row.Hint, active.Contains(team));
        }
        ShowAvailableTeamsButton.Visibility = hiddenCount == 0 ? Visibility.Collapsed : Visibility.Visible;
        ShowAvailableTeamsButton.Content = _showAvailableTeams ? "收起未绑定" : $"＋ 添加{AppTerms.Group}（{hiddenCount}）";
        NoTeamsText.Text = $"尚未绑定。点击「添加{AppTerms.Group}」开始。";
        NoTeamsText.Visibility = hiddenCount == _teamRows.Count && !_showAvailableTeams ? Visibility.Visible : Visibility.Collapsed;
    }

    private void UpdatePreviewPicker(bool hasOtherRecipients)
    {
        if (_state.ActiveSlot != "21h30") return;
        var previous = TeamPreviewPicker.SelectedValue as string ?? "*";
        var items = new List<RecipientOption> { new("*", "全部收件人") };
        items.AddRange(ActiveTeamIds().OrderBy(int.Parse).Select(team => new RecipientOption(team, TeamName(team))));
        if (hasOtherRecipients) items.Add(new RecipientOption("", "其他收件人"));
        _updatingPreviewPicker = true;
        TeamPreviewPicker.ItemsSource = items;
        TeamPreviewPicker.SelectedValue = items.Any(item => item.Id == previous) ? previous : "*";
        _updatingPreviewPicker = false;
    }

    private void UpdateChannelVisibility()
    {
        var channel = SendChannelBox.SelectedValue as string ?? "whatsapp";
        TelegramRecipientsCard.Visibility = channel == "whatsapp" ? Visibility.Collapsed : Visibility.Visible;
        var is2130 = _state.ActiveSlot == "21h30";
        TeamMappingCard.Visibility = ShowAvailableTeamsButton.Visibility = is2130 ? Visibility.Visible : Visibility.Collapsed;
        GroupSheetsSection.Visibility = is2130 ? Visibility.Visible : Visibility.Collapsed;
    }

    private void UpdateRecipientTabStyles()
    {
        ApplySegmentedTabStyle(RecipientGroupTab, _showGroupRecipients);
        ApplySegmentedTabStyle(RecipientContactTab, !_showGroupRecipients);
    }

    private void SelectRecipientTab(bool showGroups)
    {
        _showGroupRecipients = showGroups;
        _state.ShowRecipientGroups = showGroups;
        _state.SaveScheduleView();
        UpdateRecipientTabStyles();
        PopulateRecipientList();
    }

    private void BuildSlotTabs()
    {
        SlotTabsPanel.Children.Clear();
        foreach (var slot in DesktopAppState.Slots)
        {
            var isSelected = !_editingRecipients && slot == _state.ActiveSlot;
            var content = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
            var dot = new Ellipse { Width = 7, Height = 7, Margin = new Thickness(0, 0, 6, 0) };
            if (_state.IsSlotEnabled(slot))
                dot.SetResourceReference(Shape.FillProperty, "Success");
            else if (isSelected)
                dot.Fill = new SolidColorBrush(Color.FromArgb(0xB3, 0xFF, 0xFF, 0xFF));
            else
                dot.SetResourceReference(Shape.FillProperty, "TextDim");
            content.Children.Add(dot);

            var label = new TextBlock
            {
                Text = slot,
                FontSize = 13.5,
                FontWeight = isSelected ? FontWeights.SemiBold : FontWeights.Medium
            };
            label.SetResourceReference(TextBlock.ForegroundProperty, isSelected ? "OnAccent" : "TextMain");
            content.Children.Add(label);

            var button = new Button
            {
                Content = content,
                Style = (Style)Application.Current.Resources["CompactButton"],
                MinWidth = 74,
                MinHeight = 28,
                Margin = new Thickness(0, 0, 3, 0),
                BorderThickness = new Thickness(0)
            };
            if (isSelected) button.SetResourceReference(Control.BackgroundProperty, "Accent");
            else button.Background = Brushes.Transparent;

            button.Click += (_, _) =>
            {
                if (_state.ActiveSlot == slot && !_editingRecipients) return;
                if (!_editingRecipients) KeepDraft();
                if (_editingRecipients) ShowSharedRecipients(false);
                _state.ActiveSlot = slot;
                _state.SaveScheduleView();
                ConfigurationScroll.ScrollToTop();
                RenderSlotState();
            };
            SlotTabsPanel.Children.Add(button);
        }
    }

    private void ShowSharedRecipients(bool show)
    {
        _editingRecipients = show;
        SharedRecipientsScroll.Visibility = show ? Visibility.Visible : Visibility.Collapsed;
        ScheduleWorkspace.Visibility = ActionBarPanel.Visibility = show ? Visibility.Collapsed : Visibility.Visible;
        if (show)
            SharedRecipientsButton.SetResourceReference(Control.BackgroundProperty, "NavActiveBg");
        else
            SharedRecipientsButton.ClearValue(Control.BackgroundProperty);
        BuildSlotTabs();
        if (!show)
        {
            _avatarCts?.Cancel();
            return;
        }
        _selectedRecipients.Clear();
        _selectedRecipients.UnionWith(_state.WhatsAppRecipientDraft as IEnumerable<string>
            ?? DesktopAppState.Slots.SelectMany(_state.WhatsAppRecipientsForSlot));
        _showGroupRecipients = _state.ShowRecipientGroups ??
            (_selectedRecipients.Count == 0 || _selectedRecipients.Any(IsGroupRecipient));
        UpdateRecipientTabStyles();
        PopulateRecipientList();
    }

    private async Task SaveSharedRecipientsAsync()
    {
        var payload = new JsonObject
        {
            ["whatsapp_recipients"] = new JsonArray(_selectedRecipients.Order().Select(id => (JsonNode?)JsonValue.Create(id)).ToArray()),
            ["whatsapp_contact_teams"] = (_state.WhatsAppContactTeamsDraft ?? _state.Config["whatsapp_contact_teams"])?.DeepClone()
                ?? new JsonObject(),
        };
        SharedRecipientsScroll.IsEnabled = false;
        try
        {
            var response = await _backend.PostJsonAsync("api/config", payload);
            _state.Config = response["config"]?.AsObject() ?? _state.Config;
            _state.WhatsAppRecipientDraft = null;
            _state.WhatsAppContactTeamsDraft = null;
            _state.SlotPreviews.Clear();
            _state.SaveScheduleView();
            RenderGroupSheets();
            RenderPreview();
            _setStatus("统一收件人已保存，适用于 13h、18h 和 21h30。");
        }
        finally { SharedRecipientsScroll.IsEnabled = true; }
    }

    private void PopulateRecipientList()
    {
        RecipientListPanel.Children.Clear();
        RecipientGroupTab.Content = $"群组 ({_state.Groups.Count})";
        RecipientContactTab.Content = $"个人 ({_state.Contacts.Count})";
        UpdateSelectedRecipientCount();

        var showGroups = _showGroupRecipients;
        var source = showGroups ? _state.Groups : _state.Contacts;
        var query = RecipientSearchBox.Text.Trim();
        var directory = source.Select(node => DesktopAppState.ToDirectoryItem(node!, showGroups)).ToList();
        var known = directory.Select(item => item.Jid).ToHashSet();
        directory.AddRange(_selectedRecipients.Where(id => IsGroupRecipient(id) == showGroups && !known.Contains(id))
            .Select(id => new DirectoryItemView { Jid = id, DisplayName = _state.ResolveRecipientName(id, showGroups),
                IsGroup = showGroups, AvatarUrl = "", Subtitle = "已选 · 通讯录暂无记录" }));
        var items = directory
            .Where(item => !string.IsNullOrWhiteSpace(item.Jid) &&
                (string.IsNullOrWhiteSpace(query) ||
                 item.DisplayName.Contains(query, StringComparison.CurrentCultureIgnoreCase) ||
                 item.Subtitle.Contains(query, StringComparison.CurrentCultureIgnoreCase)))
            .OrderByDescending(item => _selectedRecipients.Contains(item.Jid))
            .Take(350).ToList();

        if (items.Count == 0)
        {
            var empty = new TextBlock
            {
                Text = _state.DirectoryLoaded ? "当前分类没有匹配结果。" : "点击左侧「同步通讯录」以加载 WhatsApp 群组和联系人。",
                Margin = new Thickness(8, 12, 8, 12)
            };
            empty.SetResourceReference(TextBlock.ForegroundProperty, "TextDim");
            RecipientListPanel.Children.Add(empty);
            return;
        }

        foreach (var item in items)
        {
            ComboBox? teamPicker = null;
            var row = ScheduleWidgets.BuildRecipientCheckRow(
                item, _state, _selectedRecipients,
                () =>
                {
                    _state.WhatsAppRecipientDraft = _selectedRecipients.ToArray();
                    if (teamPicker is not null) teamPicker.Visibility = _selectedRecipients.Contains(item.Jid)
                        ? Visibility.Visible : Visibility.Collapsed;
                    _state.SaveScheduleView();
                    UpdateSelectedRecipientCount();
                });
            if (!showGroups)
            {
                var teams = _state.WhatsAppContactTeamsDraft ?? _state.Config["whatsapp_contact_teams"];
                teamPicker = new ComboBox
                {
                    Width = 136, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(8, 0, 0, 0),
                    DisplayMemberPath = "Name", SelectedValuePath = "Id",
                    Visibility = _selectedRecipients.Contains(item.Jid) ? Visibility.Visible : Visibility.Collapsed,
                    ItemsSource = new[] { new RecipientOption("", $"21h30 {AppTerms.Group}") }.Concat(Enumerable.Range(1, 10)
                        .Select(number => new RecipientOption(number.ToString(), TeamName(number.ToString())))).ToArray(),
                    SelectedValue = DesktopAppState.ReadString(teams, item.Jid),
                };
                teamPicker.SelectionChanged += (_, _) =>
                {
                    _state.WhatsAppContactTeamsDraft ??= (JsonObject?)_state.Config["whatsapp_contact_teams"]?.DeepClone() ?? new JsonObject();
                    var draft = _state.WhatsAppContactTeamsDraft;
                    if (teamPicker.SelectedValue is string { Length: > 0 } team) draft[item.Jid] = team;
                    else draft.Remove(item.Jid);
                    _state.SaveScheduleView();
                };
                row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
                Grid.SetColumn(teamPicker, row.ColumnDefinitions.Count - 1);
                row.Children.Add(teamPicker);
            }
            RecipientListPanel.Children.Add(row);
        }
        _avatarCts?.Cancel();
        var cts = new CancellationTokenSource();
        _avatarCts = cts;
        _ = AvatarHelper.HydrateAllMissingAsync(_backend, _state, items.Select(x => x.Jid), PopulateRecipientList, cts.Token);
    }

    private static bool IsGroupRecipient(string id) => id.EndsWith("@g.us", StringComparison.Ordinal);

    private void UpdateSelectedRecipientCount()
    {
        var groups = _selectedRecipients.Count(IsGroupRecipient);
        var people = _selectedRecipients.Count - groups;
        SelectedCountBadge.Text = $"已选 {groups} 群 · {people} 人";
    }

    private async Task HandleSyncDirectoryAsync()
    {
        SyncDirectoryButton.IsEnabled = false;
        try { await _syncDirectoryAction(); }
        catch (Exception error) { _setStatus("同步失败：" + error.Message); }
        finally { SyncDirectoryButton.IsEnabled = true; }
    }

    private JsonObject CaptureSlotPayload()
    {
        var slot = _state.ActiveSlot;
        var payload = ScheduleConfigMapper.BuildSlotPayload(
            _state.Config, slot, SendTimeBox.Text, SheetUrlsBox.Text, EnabledCheckBox.IsChecked == true,
            SendChannelBox.SelectedValue as string ?? "whatsapp", TelegramChatIdsBox.Text, _teamSelectors);
        if (slot == "21h30")
        {
            payload["slots"]![slot]!["group_sheets"] = NonemptySheets(_groupSheets);
            var teamSheets = new JsonObject();
            foreach (var (team, value) in _teamSheets)
            {
                var links = ScheduleConfigMapper.SheetLinks(value);
                if (links.Length == 1) teamSheets[team] = links[0];
                else if (links.Length > 1)
                    teamSheets[team] = new JsonArray(links.Select(link => (JsonNode?)JsonValue.Create(link)).ToArray());
            }
            payload["slots"]![slot]!["team_sheets"] = teamSheets;
            payload["slots"]![slot]!["team_previous_sheets"] = new JsonObject();
        }
        return payload;
    }

    private static JsonObject NonemptySheets(Dictionary<string, string> links)
    {
        var sheets = new JsonObject();
        foreach (var (key, link) in links)
            if (!string.IsNullOrWhiteSpace(link)) sheets[key] = link.Trim();
        return sheets;
    }

    public void KeepDraft()
    {
        var slot = _state.ActiveSlot;
        var current = CaptureSlotPayload()["slots"]![slot]!.AsObject();
        if (JsonNode.DeepEquals(_state.SlotDrafts.GetValueOrDefault(slot) ?? _renderedSlotPayload, current)) return;
        _state.SlotDrafts[slot] = current;
        _state.SaveScheduleView();
    }

    private async Task SaveSlotAsync()
    {
        var slot = _state.ActiveSlot;
        var channel = SendChannelBox.SelectedValue as string ?? "whatsapp";
        var enabled = EnabledCheckBox.IsChecked == true;
        ScheduleConfigMapper.ValidateSendTime(SendTimeBox.Text);
        if (enabled && channel != "whatsapp" && string.IsNullOrWhiteSpace(TelegramChatIdsBox.Text))
            throw new InvalidOperationException("开启 Telegram 定时发送前，请填写该时段的 Telegram Chat ID。");
        KeepDraft();
        var payload = CaptureSlotPayload();
        var submittedSlot = payload["slots"]![slot]!.AsObject();
        var response = await _backend.PostJsonAsync("api/config", payload);
        _state.Config = response["config"]?.AsObject() ?? _state.Config;
        if (JsonNode.DeepEquals(_state.SlotDrafts.GetValueOrDefault(slot), submittedSlot))
            _state.SlotDrafts.Remove(slot);
        if (_state.ActiveSlot == slot) _renderedSlotPayload = submittedSlot;
        _state.SaveScheduleView();
        BuildSlotTabs();
        _setStatus($"{slot} 配置已保存");
    }

    private async Task ReadPreviewAsync()
    {
        var slot = _state.ActiveSlot;
        var payload = CaptureSlotPayload();
        var routing = PreviewRouting(payload["slots"]![slot]!.AsObject());
        ScheduleConfigMapper.ValidateSendTime(SendTimeBox.Text);
        KeepDraft();
        _setStatus("正在读取 Google 表格…");
        var response = await _backend.PostJsonAsync("api/scan?slot=" + Uri.EscapeDataString(slot), payload);
        var preview = response["previews"]?[slot]?.GetValue<string>() ?? "读取完成，没有预览内容。";
        var count = (response["messages"]?[slot] as JsonArray)?.Count ?? 0;
        var destinations = (response["team_previews"] as JsonArray ?? new JsonArray()).Select(entry =>
            new SchedulePreviewDestination(DesktopAppState.ReadString(entry, "team"), DesktopAppState.ReadString(entry, "chat_id"),
                DesktopAppState.ReadString(entry, "channel"), DesktopAppState.ReadString(entry, "text"),
                DesktopAppState.ReadInt(entry, "count", 0))).ToArray();
        _state.SlotPreviews[slot] = new SchedulePreview(preview, count, DesktopAppState.ReadString(response["preview_ids"], slot),
            routing, destinations);
        if (_state.ActiveSlot == slot) RenderPreview();
        _setStatus($"{slot} 读取完成，共 {count} 条内容");
    }

    private void RenderPreview()
    {
        var preview = CurrentPreview();
        var activeChannel = SendChannelBox.SelectedValue as string ?? "whatsapp";
        if (_state.ActiveSlot == "21h30")
        {
            var selection = TeamPreviewPicker.SelectedValue as string ?? "*";
            if (preview is not null)
            {
                var matching = preview.Destinations.Where(row => selection == "*" || row.Team == selection).ToArray();
                PreviewCountText.Text = $"{matching.Sum(row => row.Count)} 条";
                PreviewBox.Text = matching.Length == 0 ? (selection == "*" ? preview.Text : "此分组暂无收件人。") : string.Join("\n\n", matching.Select(row =>
                    PreviewRecipientTitle(row, selection) + "\n" + row.Text));
                var bubbleItems = matching.Select(row => (PreviewRecipientTitle(row, selection), row.Channel, row.Text)).ToList();
                SchedulePreviewRenderer.RenderBubbles(PreviewBubbleStack, bubbleItems,
                    selection == "*" ? preview.Text : "此分组暂无收件人。");
                return;
            }
            var missing = ActiveTeamIds().Where(team => (selection == "*" || team == selection)
                && !HasTeamSheet(team)).OrderBy(int.Parse).Select(TeamName).ToArray();
            if (missing.Length > 0)
            {
                var missingMsg = $"缺少表格链接\n\n{string.Join("、", missing)}\n\n可以先预览已填链接的{AppTerms.Group}。";
                PreviewBox.Text = missingMsg;
                PreviewCountText.Text = "待补链接";
                SchedulePreviewRenderer.RenderBubbles(PreviewBubbleStack, [], missingMsg);
                return;
            }
        }
        PreviewBox.Text = preview?.Text ?? "点击「读取并预览」查看将要发送的内容。";
        PreviewCountText.Text = preview is null ? "未读取" : $"{preview.Count} 条";
        if (preview is null)
        {
            SchedulePreviewRenderer.RenderBubbles(PreviewBubbleStack, [], "点击「读取并预览」查看将要发送的消息气泡。");
        }
        else
        {
            var items = new List<(string, string, string)> { ($"{_state.ActiveSlot} · 群发消息预览", activeChannel == "telegram" ? "telegram" : "whatsapp", preview.Text) };
            SchedulePreviewRenderer.RenderBubbles(PreviewBubbleStack, items, preview.Text);
        }
    }

    private string PreviewRecipientTitle(SchedulePreviewDestination row, string selection)
    {
        var team = selection == "*" && row.Team.Length > 0 ? $"{TeamName(row.Team)} · " : "";
        var channel = row.Channel == "telegram" ? "Telegram" : "WhatsApp";
        var name = row.Channel == "telegram" ? (row.ChatId.StartsWith('-') ? AppTerms.GroupRecipientName(row.ChatId, row.ChatId) : row.ChatId)
            : _state.ResolveRecipientName(row.ChatId, IsGroupRecipient(row.ChatId));
        return $"{team}{channel} · {name}";
    }

    private static JsonObject PreviewRouting(JsonObject input)
    {
        var routing = (JsonObject)input.DeepClone();
        routing.Remove("enabled");
        routing.Remove("send_time");
        return routing;
    }

    private SchedulePreview? CurrentPreview()
    {
        var slot = _state.ActiveSlot;
        if (!_state.SlotPreviews.TryGetValue(slot, out var preview)) return null;
        var routing = PreviewRouting(CaptureSlotPayload()["slots"]![slot]!.AsObject());
        return JsonNode.DeepEquals(preview.Routing, routing) ? preview : null;
    }

    private async Task SendCurrentSlotAsync()
    {
        var slot = _state.ActiveSlot;
        if (SendChannelBox.SelectedValue as string != "telegram" &&
            (_state.Config["whatsapp_recipients"] is not JsonArray || _state.WhatsAppRecipientDraft is not null ||
             _state.WhatsAppContactTeamsDraft is not null))
        {
            KeepDraft();
            ShowSharedRecipients(true);
            throw new InvalidOperationException("请先保存统一 WhatsApp 收件人名单。");
        }
        var preview = CurrentPreview();
        if (preview is null || preview.Count == 0)
            throw new InvalidOperationException("请先读取当前时段的表格预览。");

        await SaveSlotAsync();
        if (!IsLoaded || _state.ActiveSlot != slot) return;
        var slotConfig = _state.Config["slots"]?[slot];
        var channel = DesktopAppState.ReadString(slotConfig, "send_channel", "whatsapp");
        var targets = new List<string>();
        if (channel != "telegram")
        {
            var count = _state.WhatsAppRecipientsForSlot(slot).Distinct().Count();
            if (count == 0) throw new InvalidOperationException("请至少选择一个 WhatsApp 群组或联系人。");
            targets.Add($"WhatsApp {count} 个收件人");
        }
        if (channel != "whatsapp")
        {
            var count = (slotConfig?["telegram_recipients"] as JsonArray)?.Count ?? 0;
            if (count == 0) throw new InvalidOperationException("请填写该时段的 Telegram 收件人 Chat ID。");
            var hasBotToken = DesktopAppState.ReadBool(_state.Config, "has_telegram_bot_token", false)
                || !string.IsNullOrWhiteSpace(DesktopAppState.ReadString(_state.Config, "telegram_bot_token"));
            if (!hasBotToken)
                throw new InvalidOperationException("请在「设置与备份」填写并保存 Telegram Bot Token。");
            targets.Add($"Telegram {count} 个收件人");
        }

        if (!Dialogs.ShowConfirmDialog(Window.GetWindow(this), "确认发送",
                $"将 {slot} 的消息发送到以下所有收件人？\n\n{string.Join("\n", targets)}", "确认发送"))
            return;
        await DeliverAsync(slot, new JsonObject { ["preview_id"] = preview.Id });
    }

    private async Task RetrySendAsync()
    {
        var slot = _state.ActiveSlot;
        if (!Dialogs.ShowConfirmDialog(Window.GetWindow(this), "确认补发",
                $"补发 {slot} 上一批未发的消息？", "确认补发"))
            return;
        await DeliverAsync(slot, new JsonObject { ["retry"] = true });
    }

    private async Task DeliverAsync(string slot, JsonObject payload)
    {
        _setStatus($"正在发送 {slot} {AppTerms.Activity}消息…");
        var response = await _backend.PostJsonAsync(
            "api/send?slot=" + Uri.EscapeDataString(slot),
            payload,
            timeout: TimeSpan.FromMinutes(10));
        var results = new List<string>();
        var errors = new List<string>();
        foreach (var delivery in response["deliveries"]?.AsArray() ?? new JsonArray())
        {
            var name = DesktopAppState.ReadString(delivery, "channel") == "telegram" ? "Telegram" : "WhatsApp";
            var sent = DesktopAppState.ReadInt(delivery, "sent");
            var alreadySent = DesktopAppState.ReadInt(delivery, "already_sent");
            var unsent = DesktopAppState.ReadInt(delivery, "unsent");
            results.Add($"{name} 成功 {sent - alreadySent} 条" +
                (alreadySent > 0 ? $"，跳过已发送 {alreadySent} 条" : "") +
                (unsent > 0 ? $"，未发送 {unsent} 条" : ""));
            if (unsent > 0)
                errors.Add($"{name} · {DesktopAppState.ReadString(delivery, "error")}");
        }
        _setStatus(string.Join(" · ", results));
        if (errors.Count > 0 && IsLoaded)
        {
            Dialogs.ShowNoticeDialog(Window.GetWindow(this), "部分消息未发送",
                string.Join("\n", results) + "\n\n" + string.Join("\n", errors), isWarning: true);
        }
    }
}
