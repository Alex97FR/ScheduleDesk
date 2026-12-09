using System.Diagnostics;
using System.IO;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using Microsoft.Win32;
using ScheduleDesk.Desktop.Controls;
using ScheduleDesk.Desktop.Models;
using ScheduleDesk.Desktop.Services;

namespace ScheduleDesk.Desktop.Views;

/// <summary>
/// Manages global bot settings, manual reports, terminology profiles, and local data backups.
/// </summary>
public partial class SettingsPage : UserControl
{
    private readonly BackendClient _backend;
    private readonly DesktopAppState _state;
    private readonly Action<string> _setStatus;

    public event EventHandler? TerminologyChanged;

    public SettingsPage(BackendClient backend, DesktopAppState state, Action<string> setStatus)
    {
        InitializeComponent();
        _backend = backend;
        _state = state;
        _setStatus = setStatus;

        PopulateFields();
        BuildActionGroups();
        _ = RefreshGoogleCredentialStatusAsync();
        _ = LoadBackupsAsync();
    }

    private void PopulateFields()
    {
        var cfg = _state.Config;
        MarkerBox.Text = DesktopAppState.ReadString(cfg, "marker", "WSP1");
        DaysBox.Text = DesktopAppState.ReadString(cfg, "days", "8");
        CallLinkCountBox.Text = DesktopAppState.ReadInt(cfg, "call_link_count", 3).ToString();

        LanguageBox.Items.Add(new ComboBoxItem { Content = "中文", Tag = "zh" });
        LanguageBox.Items.Add(new ComboBoxItem { Content = "Français", Tag = "fr" });
        LanguageBox.SelectedValuePath = "Tag";
        LanguageBox.SelectedValue = DesktopAppState.ReadString(cfg, "bot_language", "fr");

        TelegramAlertBox.Text = DesktopAppState.ReadString(cfg, "telegram_alert_chat_id");
        GeminiModelBox.ItemsSource = DesktopAppState.GeminiSuggestedModels;
        GeminiModelBox.Text = DesktopAppState.ReadString(cfg["gemini"], "model", "gemini-3.5-flash-lite");
        RefreshSecretIndicators();

        DailyReportBox.Text = DesktopAppState.ReadString(cfg, "daily_report_time", "00:00");
        WeeklyReportBox.Text = DesktopAppState.ReadString(cfg, "weekly_report_time", "00:40");
        Session13Box.Text = DesktopAppState.ReadString(cfg, "session_report_time_13h", "16:00");
        Session18Box.Text = DesktopAppState.ReadString(cfg, "session_report_time_18h", "21:00");
        Session21Box.Text = DesktopAppState.ReadString(cfg, "session_report_time_21h30", "00:30");
        StartupCheckBox.IsChecked = DesktopAppState.ReadBool(cfg, "start_with_windows", false);
        AutomaticReportsCheckBox.IsChecked = DesktopAppState.ReadBool(cfg, "automatic_reports_enabled", false);

        DataDirText.Text = "数据目录：" + _state.DataDir;
        UpdateTerminologyMode();
    }

    private void BuildActionGroups()
    {
        SaveSettingsButton.Click += async (_, _) =>
        {
            SaveSettingsButton.IsEnabled = false;
            try { await SaveSettingsAsync(); }
            catch (Exception error) { _setStatus("保存失败：" + error.Message); }
            finally { SaveSettingsButton.IsEnabled = true; }
        };

        BuildReportActions();

        BackupActionsPanel.Children.Add(UiFactory.CreateActionButton("立即备份", CreateBackupAsync, _setStatus, "PrimaryButton"));
        BackupActionsPanel.Children.Add(UiFactory.CreateActionButton("恢复所选日期", RestoreBackupAsync, _setStatus));
        var openDirBtn = UiFactory.CreateActionButton("打开数据目录", OpenDataDirAsync, _setStatus);
        openDirBtn.Margin = new Thickness(0);
        BackupActionsPanel.Children.Add(openDirBtn);

        TerminologyActions.Children.Add(UiFactory.CreateActionButton("导出词汇模板", ExportTerminologyAsync, _setStatus));
        TerminologyActions.Children.Add(UiFactory.CreateActionButton("导入词汇表", ImportTerminologyAsync, _setStatus));
        var resetBtn = UiFactory.CreateActionButton("恢复默认词汇", ResetTerminologyAsync, _setStatus, "DangerButton");
        resetBtn.Margin = new Thickness(0);
        TerminologyActions.Children.Add(resetBtn);

        ImportGoogleCredentialsButton.Click += async (_, _) =>
        {
            ImportGoogleCredentialsButton.IsEnabled = false;
            try { await ImportGoogleCredentialsAsync(); }
            catch (Exception error) { _setStatus("导入凭据失败：" + error.Message); }
            finally { ImportGoogleCredentialsButton.IsEnabled = true; }
        };
    }

    private async Task RefreshGoogleCredentialStatusAsync()
    {
        try
        {
            var googleStatus = await _backend.GetJsonAsync("api/google/status", TimeSpan.FromSeconds(3));
            var source = DesktopAppState.ReadString(googleStatus, "credentials_source", "none");
            GoogleCredentialsStatusText.Text = GoogleCredentialImporter.FormatSourceStatus(source);
        }
        catch
        {
            GoogleCredentialsStatusText.Text = GoogleCredentialImporter.FormatSourceStatus("none");
        }
    }

    private async Task ImportGoogleCredentialsAsync()
    {
        if (!await GoogleCredentialImporter.PromptAndImportAsync(Window.GetWindow(this), _backend))
            return;
        await RefreshGoogleCredentialStatusAsync();
        _setStatus("Google 授权凭据已导入");
    }

    private void BuildReportActions()
    {
        ManualReportButtons.Children.Clear();
        ManualReportButtons.Children.Add(UiFactory.CreateActionButton($"发送{AppTerms.DailyReport}", () => SendManualReportAsync("daily"), _setStatus));
        ManualReportButtons.Children.Add(UiFactory.CreateActionButton($"发送{AppTerms.WeeklyReport}", () => SendManualReportAsync("weekly"), _setStatus));
        var sessionBtn = UiFactory.CreateActionButton($"发送{AppTerms.SessionReport}", () => SendManualReportAsync("session"), _setStatus);
        sessionBtn.Margin = new Thickness(0);
        ManualReportButtons.Children.Add(sessionBtn);
    }

    private Task ExportTerminologyAsync()
    {
        var dialog = new SaveFileDialog { Filter = "JSON 文件 (*.json)|*.json", FileName = AppTerms.FileName };
        if (dialog.ShowDialog(Window.GetWindow(this)) != true) return Task.CompletedTask;
        File.Copy(AppTerms.TemplatePath, dialog.FileName, overwrite: true);
        _setStatus("词汇模板已导出");
        return Task.CompletedTask;
    }

    private async Task ImportTerminologyAsync()
    {
        var dialog = new OpenFileDialog { Filter = "JSON 文件 (*.json)|*.json" };
        if (dialog.ShowDialog(Window.GetWindow(this)) != true) return;
        var contents = await Task.Run(() => AppTerms.ReadBoundedText(dialog.FileName, AppTerms.MaxProfileBytes));
        var labels = JsonNode.Parse(contents) as JsonObject
            ?? throw new InvalidOperationException("词汇表必须是 JSON 对象。");
        await ApplyTerminologyAsync(labels);
    }

    private async Task ResetTerminologyAsync()
    {
        if (!Dialogs.ShowConfirmDialog(Window.GetWindow(this), "恢复默认词汇",
                "删除本机导入的自定义词汇表并恢复默认词汇？", "确认恢复", isDanger: true))
            return;
        await ApplyTerminologyAsync(new JsonObject());
    }

    private async Task ApplyTerminologyAsync(JsonObject labels)
    {
        await _backend.PostJsonAsync("api/terminology", labels);
        AppTerms.Reload(_state.DataDir);
        _state.SlotPreviews.Clear();
        BuildReportActions();
        UpdateTerminologyMode();
        TerminologyChanged?.Invoke(this, EventArgs.Empty);
        _setStatus(AppTerms.HasCustomTerms ? "自定义词汇表已导入" : "已恢复默认词汇");
    }

    private void RefreshSecretIndicators()
    {
        var cfg = _state.Config;
        var hasTelegramToken = DesktopAppState.ReadBool(cfg, "has_telegram_bot_token", false)
            || !string.IsNullOrWhiteSpace(DesktopAppState.ReadString(cfg, "telegram_bot_token"));
        var hasGeminiKey = DesktopAppState.ReadBool(cfg, "has_gemini_api_key", false)
            || !string.IsNullOrWhiteSpace(DesktopAppState.ReadString(cfg["gemini"], "api_key"));

        TelegramTokenBox.Password = "";
        ClearTelegramTokenCheckBox.IsChecked = false;
        ClearTelegramTokenCheckBox.Visibility = hasTelegramToken ? Visibility.Visible : Visibility.Collapsed;
        TelegramTokenHint.Text = hasTelegramToken ? "已配置（留空保持原值，输入新值可覆盖）" : "未配置";

        GeminiKeyBox.Password = "";
        ClearGeminiKeyCheckBox.IsChecked = false;
        ClearGeminiKeyCheckBox.Visibility = hasGeminiKey ? Visibility.Visible : Visibility.Collapsed;
        GeminiKeyHint.Text = hasGeminiKey ? "已配置（留空保持原值，输入新值可覆盖）" : "未配置";
    }

    private void UpdateTerminologyMode() =>
        TerminologyModeText.Text = AppTerms.HasCustomTerms ? "当前使用自定义词汇" : "当前使用默认词汇";

    private async Task SaveSettingsAsync()
    {
        if (!int.TryParse(DaysBox.Text, out var days) || days < 1 || days > 8)
            throw new InvalidOperationException("读取天数请输入 1 到 8 的整数。");
        if (!int.TryParse(CallLinkCountBox.Text, out var callLinkCount) || callLinkCount < 1)
            throw new InvalidOperationException("WhatsApp 通话链接数量请输入大于 0 的整数。");

        foreach (var box in new[] { DailyReportBox, WeeklyReportBox, Session13Box, Session18Box, Session21Box })
        {
            if (!TimeSpan.TryParseExact(box.Text.Trim(), "hh\\:mm", null, out _))
                throw new InvalidOperationException("报告时间请按 HH:MM 格式填写。");
        }

        var geminiPayload = new JsonObject
        {
            ["model"] = GeminiModelBox.Text.Trim()
        };
        if (ClearGeminiKeyCheckBox.IsChecked == true)
        {
            geminiPayload["clear_api_key"] = true;
        }
        else if (!string.IsNullOrWhiteSpace(GeminiKeyBox.Password))
        {
            geminiPayload["api_key"] = GeminiKeyBox.Password.Trim();
        }

        var payload = new JsonObject
        {
            ["marker"] = MarkerBox.Text.Trim(),
            ["days"] = days,
            ["call_link_count"] = callLinkCount,
            ["bot_language"] = (LanguageBox.SelectedItem as ComboBoxItem)?.Tag?.ToString() ?? "fr",
            ["telegram_alert_chat_id"] = TelegramAlertBox.Text.Trim(),
            ["gemini"] = geminiPayload,
            ["daily_report_time"] = DailyReportBox.Text.Trim(),
            ["weekly_report_time"] = WeeklyReportBox.Text.Trim(),
            ["session_report_time_13h"] = Session13Box.Text.Trim(),
            ["session_report_time_18h"] = Session18Box.Text.Trim(),
            ["session_report_time_21h30"] = Session21Box.Text.Trim(),
            ["automatic_reports_enabled"] = AutomaticReportsCheckBox.IsChecked == true,
            ["start_with_windows"] = StartupCheckBox.IsChecked == true
        };
        if (ClearTelegramTokenCheckBox.IsChecked == true)
        {
            payload["clear_telegram_bot_token"] = true;
        }
        else if (!string.IsNullOrWhiteSpace(TelegramTokenBox.Password))
        {
            payload["telegram_bot_token"] = TelegramTokenBox.Password.Trim();
        }

        var response = await _backend.PostJsonAsync("api/config", payload);
        _state.Config = (JsonObject?)response["config"]?.DeepClone() ?? _state.Config;
        RefreshSecretIndicators();
        var startupError = WindowsStartupService.ApplyStartupSetting(
            DesktopAppState.ReadBool(_state.Config, "start_with_windows", false),
            BackendClient.NativeExecutablePath);
        _setStatus(startupError is null ? "全局设置已保存" : $"全局设置已保存（开机自启设置提示：{startupError}）");
    }

    private async Task LoadBackupsAsync()
    {
        try
        {
            var response = await _backend.GetJsonAsync("api/telegram/backups");
            BackupListBox.Items.Clear();
            foreach (var backup in response["backups"]?.AsArray() ?? new JsonArray())
            {
                var date = DesktopAppState.ReadString(backup, "date");
                var id = DesktopAppState.ReadString(backup, "id", date);
                var time = DesktopAppState.ReadString(backup, "taken_at", date);
                var reason = DesktopAppState.ReadString(backup, "reason");
                var count = DesktopAppState.ReadString(backup, "submissions");
                BackupListBox.Items.Add(new BackupOption(id, $"{time}   ·   {reason}   ·   {count} 条提交"));
            }
        }
        catch (Exception error)
        {
            _setStatus("备份列表读取失败：" + error.Message);
        }
    }

    private async Task CreateBackupAsync()
    {
        var response = await _backend.PostJsonAsync("api/telegram/backups", new JsonObject { ["reason"] = "manual" });
        _setStatus("备份已创建：" + DesktopAppState.ReadString(response["backup"], "date"));
        await LoadBackupsAsync();
    }

    private async Task RestoreBackupAsync()
    {
        if (BackupListBox.SelectedItem is not BackupOption option)
            throw new InvalidOperationException("请先选择一个备份日期。");

        if (!Dialogs.ShowConfirmDialog(Window.GetWindow(this), "恢复备份",
                $"将恢复备份 {option.DisplayLabel}。当前提交会先单独备份。继续吗？", "确认恢复"))
            return;

        var response = await _backend.PostJsonAsync("api/telegram/backups/restore", new JsonObject { ["date"] = option.Id });
        _setStatus($"已恢复 {response["restored"]} 条提交记录");
    }

    private Task OpenDataDirAsync()
    {
        if (BackendClient.IsSafeLocalDirectoryPath(_state.DataDir) && Directory.Exists(_state.DataDir))
        {
            var explorerStart = new ProcessStartInfo("explorer.exe")
            {
                UseShellExecute = false
            };
            explorerStart.ArgumentList.Add(Path.GetFullPath(_state.DataDir));
            Process.Start(explorerStart);
        }
        return Task.CompletedTask;
    }

    private async Task SendManualReportAsync(string kind)
    {
        var request = Dialogs.ShowReportDialog(Window.GetWindow(this), kind);
        if (request is null) return;

        var label = kind switch
        {
            "daily" => AppTerms.DailyReport,
            "weekly" => AppTerms.WeeklyReport,
            _ => $"{request.Slot} {AppTerms.SessionReport}"
        };
        var payload = new JsonObject
        {
            ["kind"] = kind,
            ["slot"] = request.Slot,
            ["report_date"] = request.Date,
            ["preview"] = true
        };
        var preview = await _backend.PostJsonAsync("api/report", payload);
        var checkedParts = 0;
        if (preview["uncertain"] is JsonArray pending)
        {
            foreach (var part in pending)
            {
                var heading = $"{label} · 第 {part?["part"]}/{part?["parts"]} 段";
                var partText = $"{DesktopAppState.ReadString(part, "destination")}\n\n{DesktopAppState.ReadString(part, "text")}";
                var received = Dialogs.ConfirmReportDelivery(Window.GetWindow(this), heading, partText);
                if (received is null) continue;
                await _backend.PostJsonAsync("api/report/resolve-delivery", new JsonObject
                {
                    ["id"] = DesktopAppState.ReadString(part, "id"),
                    ["received"] = received.Value
                });
                checkedParts++;
            }
        }
        if (checkedParts > 0) preview = await _backend.PostJsonAsync("api/report", payload);
        var previouslySent = preview["already_sent_count"]?.GetValue<int>() ?? 0;
        var awaitingCheck = (preview["uncertain"] as JsonArray)?.Count ?? 0;
        if (preview["previews"] is not JsonArray { Count: > 0 } reports)
        {
            _setStatus(awaitingCheck > 0 ? $"仍有 {awaitingCheck} 段报告待核对。" : previouslySent > 0
                ? "所选报告已发送。"
                : "所选日期和发送范围内暂无可发的报告。");
            return;
        }
        var text = string.Join("\n\n──────────\n\n", reports.Select(report =>
            $"{DesktopAppState.ReadString(report, "destination")}\n\n{DesktopAppState.ReadString(report, "text")}"));
        if (!Dialogs.ConfirmReportPreview(Window.GetWindow(this), label, text)) return;

        payload.Remove("preview");
        var response = await _backend.PostJsonAsync("api/report", payload);
        var failures = response["failures"] as JsonArray;
        var sent = response["group_count"]?.GetValue<int>() ?? 0;
        var skipped = response["already_sent_count"]?.GetValue<int>() ?? 0;
        var uncertain = response["uncertain_count"]?.GetValue<int>() ?? 0;
        _setStatus($"{label}已发送 {sent} 份" +
            (skipped > 0 ? $"，{skipped} 份此前已发送" : "") +
            (uncertain > 0 ? $"，{uncertain} 段待核对" : "") +
            (failures is { Count: > 0 } ? $"，{failures.Count} 份发送失败" : ""));
        if (failures is { Count: > 0 })
        {
            Dialogs.ShowNoticeDialog(Window.GetWindow(this), "部分报告未发送",
                string.Join("\n", failures.Select(x => x?.GetValue<string>())), isWarning: true);
        }
    }
}
