using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Shapes;
using System.Windows.Threading;
using ScheduleDesk.Desktop.Controls;
using ScheduleDesk.Desktop.Models;
using ScheduleDesk.Desktop.Services;
using ScheduleDesk.Desktop.Views;

namespace ScheduleDesk.Desktop;

/// <summary>
/// Shell window coordinating navigation, theme switching, connection polling, and backend lifecycle.
/// </summary>
public partial class MainWindow : Window
{
    private readonly BackendClient _backend = new();
    private readonly DesktopAppState _state = new();
    private readonly DispatcherTimer _statusTimer = new() { Interval = TimeSpan.FromSeconds(5) };

    private string _activePageKey = "overview";
    private bool _refreshBusy;
    private bool _directoryBusy;
    private bool _autoSyncedOnConnect;
    private bool _closing;
    private bool _backendStopped;
    private bool _googleConnected;
    private bool _googleHasCredentials;
    private bool _whatsappConnected;
    private bool _whatsappHasQr;

    public MainWindow()
    {
        InitializeComponent();
        _statusTimer.Tick += async (_, _) => await RefreshConnectionStatusAsync(includeGoogle: true);
        ThemeManager.ThemeChanged += OnThemeChanged;
        RefreshTerminology();
        UpdateThemeButton();
    }

    private async void Window_Loaded(object sender, RoutedEventArgs e)
    {
        try
        {
            SetFooterStatus("检查本机服务…");
            await _backend.EnsureStartedAsync();
            await LoadInitialStateAsync();
            await RefreshConnectionStatusAsync(includeGoogle: true);
            _statusTimer.Start();
            SetFooterStatus("本机服务已连接");
        }
        catch (Exception error)
        {
            SetFooterStatus("启动失败：" + error.Message);
            Dialogs.ShowNoticeDialog(this, AppTerms.AppName,
                "桌面程序未能连接后台服务。\n\n" + error.Message, isWarning: true);
        }
    }

    private async Task LoadInitialStateAsync()
    {
        var status = await _backend.GetJsonAsync("api/status");
        _state.Config = (JsonObject?)status["config"]?.DeepClone() ?? new JsonObject();
        var rawDataDir = DesktopAppState.ReadString(status, "data_dir");
        _state.DataDir = BackendClient.IsSafeLocalDirectoryPath(rawDataDir)
            ? System.IO.Path.GetFullPath(rawDataDir)
            : System.IO.Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "ScheduleDesk");
        AppTerms.Reload(_state.DataDir);
        RefreshTerminology();
        _state.LoadScheduleView();
        FooterDataPath.Text = _state.DataDir;
        Navigate("overview");
        await LoadCachedDirectoryAsync();
    }

    private async Task LoadCachedDirectoryAsync()
    {
        try { await SyncDirectoryCoreAsync(cachedOnly: true, silent: true); }
        catch { }
    }

    private void BuildNavigation()
    {
        NavPanel.Children.Clear();
        AddNavButton("IconOverview", "今日概览", "overview");
        AddNavButton("IconSchedule", AppTerms.Schedule, "schedule");
        AddNavButton("IconWhatsApp", "WhatsApp", "whatsapp");
        AddNavButton("IconHistory", "发送记录", "history");
        AddNavButton("IconSubmissions", AppTerms.Submissions, "submissions");
        AddNavButton("IconSettings", "设置与备份", "settings");
    }

    private void RefreshTerminology()
    {
        Title = AppNameLabel.Text = AppTerms.AppName;
        AppNameLabel.ToolTip = AppTerms.AppName;
        BuildNavigation();
        UpdateNavigationSelection();
    }

    private void AddNavButton(string iconKey, string label, string pageKey)
    {
        var indicator = new Border
        {
            Width = 3,
            Height = 16,
            CornerRadius = new CornerRadius(1.5),
            Margin = new Thickness(0, 0, 8, 0),
            VerticalAlignment = VerticalAlignment.Center
        };

        var icon = UiFactory.CreateVectorIcon(iconKey, 15, "TextSoft");
        icon.Margin = new Thickness(0, 0, 10, 0);

        var text = new TextBlock
        {
            Text = label,
            FontSize = 13.5,
            VerticalAlignment = VerticalAlignment.Center,
            TextTrimming = TextTrimming.CharacterEllipsis
        };

        var row = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        row.Children.Add(indicator);
        row.Children.Add(icon);
        row.Children.Add(text);

        var button = new Button
        {
            Content = row,
            Style = (Style)Application.Current.Resources["GhostButton"],
            HorizontalContentAlignment = HorizontalAlignment.Left,
            Padding = new Thickness(8, 8, 10, 8),
            Margin = new Thickness(0, 0, 0, 4),
            MinHeight = 38,
            Tag = pageKey
        };
        button.Click += (_, _) => Navigate(pageKey);
        NavPanel.Children.Add(button);
    }

    public void NavigateToScheduleSlot(string slot)
    {
        _state.ActiveSlot = slot;
        _state.SaveScheduleView();
        Navigate("schedule");
    }

    public void Navigate(string pageKey)
    {
        if (PageHost.Content is SchedulePage schedule)
        {
            if (pageKey == "schedule") return;
            schedule.KeepDraft();
        }
        _activePageKey = pageKey;
        UpdateNavigationSelection();

        switch (pageKey)
        {
            case "overview":
                PageTitle.Text = "今日概览";
                PageSubtitle.Text = "查看账号在线状态、今日排期与近期发送动态";
                PageHost.Content = new OverviewPage(
                    _backend, _state,
                    () => (_googleConnected, _whatsappConnected, _whatsappHasQr),
                    Navigate, NavigateToScheduleSlot);
                break;
            case "schedule":
                PageTitle.Text = AppTerms.Schedule;
                PageSubtitle.Text = "配置发送时间、Google 表格、发送渠道与真实气泡预览";
                PageHost.Content = new SchedulePage(_backend, _state, SetFooterStatus, SyncDirectoryAsync);
                break;
            case "whatsapp":
                PageTitle.Text = "WhatsApp 账号";
                PageSubtitle.Text = "扫码关联设备，同步群组和个人联系人";
                PageHost.Content = new WhatsAppPage(_backend, _state, SetFooterStatus, SyncDirectoryAsync,
                    () => RefreshConnectionStatusAsync(includeGoogle: true));
                break;
            case "history":
                PageTitle.Text = "发送记录";
                PageSubtitle.Text = "查看 WhatsApp 和 Telegram 消息的发送结果与详情";
                PageHost.Content = new HistoryPage(_backend, _state, SetFooterStatus);
                break;
            case "submissions":
                PageTitle.Text = AppTerms.Submissions;
                PageSubtitle.Text = $"管理群内收集的记录、Google 表格回填和{AppTerms.Attendance}同步";
                PageHost.Content = new SubmissionsPage(_backend, SetFooterStatus);
                break;
            case "settings":
                PageTitle.Text = "设置与备份";
                PageSubtitle.Text = "机器人规则、定时报告、词汇表与本机数据快照";
                var settings = new SettingsPage(_backend, _state, SetFooterStatus);
                settings.TerminologyChanged += (_, _) => RefreshTerminology();
                PageHost.Content = settings;
                break;
        }
    }

    private void UpdateNavigationSelection()
    {
        foreach (var button in NavPanel.Children.OfType<Button>())
        {
            var active = Equals(button.Tag, _activePageKey);
            if (active)
                button.SetResourceReference(Control.BackgroundProperty, "NavActiveBg");
            else
                button.Background = Brushes.Transparent;

            if (button.Content is not StackPanel row || row.Children.Count < 3) continue;
            if (row.Children[0] is Border indicator)
            {
                if (active) indicator.SetResourceReference(Border.BackgroundProperty, "NavActiveIndicator");
                else indicator.Background = Brushes.Transparent;
            }
            if (row.Children[1] is FrameworkElement icon)
                UiFactory.SetVectorIconBrush(icon, active ? "AccentText" : "TextSoft");
            if (row.Children[2] is TextBlock label)
            {
                label.SetResourceReference(TextBlock.ForegroundProperty, active ? "AccentText" : "TextMain");
                label.FontWeight = active ? FontWeights.SemiBold : FontWeights.Normal;
            }
        }
    }

    private void OnThemeChanged(object? sender, EventArgs e)
    {
        UpdateThemeButton();
        UpdateNavigationSelection();
    }

    private void UpdateThemeButton()
    {
        var isDark = ThemeManager.IsDarkTheme;
        var row = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        var icon = UiFactory.CreateVectorIcon(isDark ? "IconSun" : "IconMoon", 15, "TextSoft");
        icon.Margin = new Thickness(0, 0, 9, 0);
        row.Children.Add(icon);
        row.Children.Add(new TextBlock
        {
            Text = isDark ? "切换浅色模式" : "切换深色模式",
            FontSize = 13,
            VerticalAlignment = VerticalAlignment.Center
        });
        ThemeToggleButton.Content = row;
    }

    private void ThemeToggle_Click(object sender, RoutedEventArgs e) => ThemeManager.ToggleTheme();

    private void WhatsAppBadge_Click(object sender, MouseButtonEventArgs e) => Navigate("whatsapp");

    private async Task RefreshConnectionStatusAsync(bool includeGoogle)
    {
        if (_closing || _refreshBusy) return;
        _refreshBusy = true;
        try
        {
            if (includeGoogle)
            {
                var google = await _backend.GetJsonAsync("api/google/status");
                _googleConnected = DesktopAppState.ReadBool(google, "google_connected", false);
                _googleHasCredentials = DesktopAppState.ReadBool(google, "has_credentials", false);
                GoogleStatus.Text = _googleConnected ? "Google 已连接" : "Google 未连接";
                GoogleDot.SetResourceReference(Shape.FillProperty, _googleConnected ? "Success" : "TextDim");
                GoogleDisconnectButton.Visibility = _googleConnected ? Visibility.Visible : Visibility.Collapsed;
            }

            var whatsapp = await _backend.GetJsonAsync("api/whatsapp/status");
            _whatsappConnected = DesktopAppState.ReadBool(whatsapp, "connected", false);
            _whatsappHasQr = !string.IsNullOrWhiteSpace(DesktopAppState.ReadString(whatsapp, "qr_data_url"));

            WhatsAppStatus.Text = _whatsappConnected ? "WhatsApp 已连接" : (_whatsappHasQr ? "等待扫码" : "WhatsApp 未连接");
            WhatsAppDot.SetResourceReference(Shape.FillProperty,
                _whatsappConnected ? "Success" : (_whatsappHasQr ? "Warning" : "TextDim"));

            if (PageHost.Content is WhatsAppPage waPage)
                waPage.UpdateConnectionCard(whatsapp);
            else if (PageHost.Content is OverviewPage overviewPage)
                overviewPage.RefreshStatusSummary();

            if (_whatsappConnected && !_autoSyncedOnConnect)
            {
                _autoSyncedOnConnect = true;
                _ = AutoSyncAfterConnectAsync();
            }
            else if (!_whatsappConnected)
            {
                _autoSyncedOnConnect = false;
            }
        }
        catch (Exception error)
        {
            if (_activePageKey != "whatsapp")
                SetFooterStatus("本机服务暂不可用：" + error.Message);
        }
        finally
        {
            _refreshBusy = false;
        }
    }

    private async Task AutoSyncAfterConnectAsync()
    {
        try
        {
            await Task.Delay(2000);
            if (!_closing) await SyncDirectoryCoreAsync(cachedOnly: false, silent: true);
        }
        catch { }
    }

    private Task<bool> SyncDirectoryAsync() => SyncDirectoryCoreAsync(cachedOnly: false, silent: false);

    private async Task<bool> SyncDirectoryCoreAsync(bool cachedOnly, bool silent)
    {
        if (_directoryBusy) return false;
        _directoryBusy = true;
        try
        {
            if (!silent) SetFooterStatus("正在同步 WhatsApp 群组和联系人…");
            var path = cachedOnly ? "api/whatsapp/directory?cached=1" : "api/whatsapp/directory";
            var result = await _backend.GetJsonAsync(path);
            var groups = result["groups"] as JsonArray ?? new JsonArray();
            var contacts = result["contacts"] as JsonArray ?? new JsonArray();

            if (!cachedOnly || groups.Count > 0 || contacts.Count > 0)
            {
                _state.Groups = groups;
                _state.Contacts = contacts;
                _state.DirectoryLoaded = true;
            }

            if (PageHost.Content is SchedulePage schedulePage) schedulePage.RefreshDirectoryBindings();
            else if (PageHost.Content is WhatsAppPage waPage) waPage.RenderDirectoryList();
            else if (PageHost.Content is OverviewPage overviewPage) overviewPage.RefreshStatusSummary();

            if (!silent || _state.DirectoryLoaded)
            {
                SetFooterStatus(_state.Groups.Count == 0 && _state.Contacts.Count == 0
                    ? "同步完成，但 WhatsApp 返回 0 个群组、0 位联系人"
                    : $"已加载 {_state.Groups.Count} 个群组、{_state.Contacts.Count} 位联系人");
            }
            return true;
        }
        finally
        {
            _directoryBusy = false;
        }
    }

    private void SetFooterStatus(string text)
    {
        FooterStatus.Text = text;
        if (string.IsNullOrWhiteSpace(text) || text.StartsWith("正在", StringComparison.Ordinal) ||
            text.StartsWith("检查", StringComparison.Ordinal) || text == "本机服务已连接")
        {
            return;
        }

        var kind = text.Contains("失败", StringComparison.Ordinal) || text.Contains("无法", StringComparison.Ordinal)
            || text.Contains("不可用", StringComparison.Ordinal)
            ? ToastKind.Error
            : (text.Contains("待核对", StringComparison.Ordinal) || text.Contains("提示", StringComparison.Ordinal)
                ? ToastKind.Warning
                : (text.Contains("已", StringComparison.Ordinal) || text.Contains("完成", StringComparison.Ordinal)
                    ? ToastKind.Success
                    : ToastKind.Info));
        ToastBanner.Show(text, kind);
    }

    private async void GoogleConnect_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            if (!_googleHasCredentials)
            {
                var status = await _backend.GetJsonAsync("api/google/status");
                _googleHasCredentials = DesktopAppState.ReadBool(status, "has_credentials", false);
            }

            if (!_googleHasCredentials)
            {
                var imported = await GoogleCredentialImporter.PromptAndImportAsync(this, _backend);
                if (!imported) return;
                _googleHasCredentials = true;
                SetFooterStatus("Google 凭据已导入，正在打开浏览器授权…");
            }

            Process.Start(new ProcessStartInfo(_backend.ApiRoot + "oauth/login") { UseShellExecute = true });
            SetFooterStatus("已在系统浏览器打开 Google 授权");
        }
        catch (Exception error)
        {
            SetFooterStatus("无法打开 Google 授权：" + error.Message);
        }
    }

    private async void GoogleDisconnect_Click(object sender, RoutedEventArgs e)
    {
        if (!Dialogs.ShowConfirmDialog(this, "断开 Google",
                "确定断开 Google 表格连接？本机保存的授权令牌会被删除。", "确认断开", isDanger: true))
            return;

        try
        {
            await _backend.PostJsonAsync("api/disconnect");
            GoogleDisconnectButton.Visibility = Visibility.Collapsed;
            await RefreshConnectionStatusAsync(includeGoogle: true);
            SetFooterStatus("Google 已断开");
        }
        catch (Exception error)
        {
            SetFooterStatus("断开失败：" + error.Message);
        }
    }

    private void Window_SourceInitialized(object? sender, EventArgs e)
        => WindowThemeHelper.ApplyTitleBarTheme(this, ThemeManager.IsDarkTheme);

    private async void Window_Closing(object? sender, CancelEventArgs e)
    {
        ThemeManager.ThemeChanged -= OnThemeChanged;
        if (!_closing && PageHost.Content is SchedulePage schedule)
            schedule.KeepDraft();
        if (_backendStopped || !_backend.HasOwnedRunningBackend)
        {
            _statusTimer.Stop();
            _backend.Dispose();
            return;
        }

        e.Cancel = true;
        if (_closing) return;
        _closing = true;
        _statusTimer.Stop();
        SetFooterStatus("正在安全关闭本机服务…");

        try { await _backend.ShutdownOwnedBackendAsync(); }
        finally
        {
            _backendStopped = true;
            _ = Dispatcher.BeginInvoke(Close);
        }
    }
}
