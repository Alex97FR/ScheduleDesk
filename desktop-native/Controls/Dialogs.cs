using System.Globalization;
using System.Windows;
using System.Windows.Controls;
using ScheduleDesk.Desktop.Models;
using ScheduleDesk.Desktop.Services;

namespace ScheduleDesk.Desktop.Controls;

/// <summary>
/// Provides clean, themed modal dialogs for editing records, confirming actions, and viewing reports.
/// </summary>
public static class Dialogs
{
    public static bool ShowConfirmDialog(
        Window owner,
        string title,
        string message,
        string confirmText = "确定",
        bool isDanger = false)
    {
        var dialog = CreateDialogWindow(owner, title, 440, 220);
        dialog.SizeToContent = SizeToContent.Height;
        var layout = new StackPanel { Margin = new Thickness(22) };

        var body = new TextBlock
        {
            Text = message,
            FontSize = 13.5,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(0, 0, 0, 6)
        };
        body.SetResourceReference(TextBlock.ForegroundProperty, "TextMain");
        layout.Children.Add(body);

        AddDialogButtons(dialog, layout, confirmText, () => true, isDanger);
        dialog.Content = layout;
        return dialog.ShowDialog() == true;
    }

    public static void ShowNoticeDialog(Window owner, string title, string message, bool isWarning = false)
    {
        var dialog = CreateDialogWindow(owner, title, 460, 230);
        dialog.SizeToContent = SizeToContent.Height;
        var layout = new StackPanel { Margin = new Thickness(22) };

        var header = new StackPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 0, 0, 10) };
        if (isWarning)
        {
            var icon = UiFactory.CreateVectorIcon("IconAlert", 18, "Warning");
            icon.Margin = new Thickness(0, 0, 8, 0);
            header.Children.Add(icon);
        }
        var titleBlock = new TextBlock { Text = title, FontSize = 15, FontWeight = FontWeights.SemiBold };
        titleBlock.SetResourceReference(TextBlock.ForegroundProperty, "TextMain");
        header.Children.Add(titleBlock);
        layout.Children.Add(header);

        var bodyBox = UiFactory.CreateTextBox(message, multiline: true, minHeight: 80);
        bodyBox.IsReadOnly = true;
        bodyBox.MaxHeight = 260;
        bodyBox.BorderThickness = new Thickness(1);
        layout.Children.Add(bodyBox);

        var row = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            HorizontalAlignment = HorizontalAlignment.Right,
            Margin = new Thickness(0, 14, 0, 0)
        };
        var ok = new Button
        {
            Content = "知道了",
            IsDefault = true,
            IsCancel = true,
            Margin = new Thickness(0),
            Style = (Style)Application.Current.Resources["PrimaryButton"]
        };
        row.Children.Add(ok);
        layout.Children.Add(row);
        dialog.Content = layout;
        dialog.ShowDialog();
    }

    public static SubmissionEditPayload? ShowEditSubmissionDialog(Window owner, SubmissionItemView record)
    {
        var dialog = CreateDialogWindow(owner, $"编辑{AppTerms.Submissions}", 480, 480);
        dialog.SizeToContent = SizeToContent.Height;
        var layout = new StackPanel { Margin = new Thickness(22) };
        var meta = new TextBlock
        {
            Text = $"{record.Slot} · {record.Seance} · {AppTerms.Group} {(string.IsNullOrWhiteSpace(record.Equipe) ? "-" : record.GroupCode)}",
            FontSize = 12,
            Margin = new Thickness(0, 0, 0, 14)
        };
        meta.SetResourceReference(TextBlock.ForegroundProperty, "TextDim");
        layout.Children.Add(meta);

        var participantNameBox = UiFactory.CreateTextBox(record.ParticipantName);
        var phoneBox = UiFactory.CreateTextBox(record.Phone);
        var fillerBox = UiFactory.CreateTextBox(record.FillerName);
        var attendanceBox = UiFactory.CreateTextBox(record.Attendance);

        layout.Children.Add(UiFactory.CreateLabeledField($"{AppTerms.NameLabel} *", participantNameBox));
        layout.Children.Add(UiFactory.CreateLabeledField("电话号码 *", phoneBox));
        layout.Children.Add(UiFactory.CreateLabeledField("填写人姓名（留空则保留原填写人）", fillerBox));
        layout.Children.Add(UiFactory.CreateLabeledField($"{AppTerms.Attendance}（可留空）", attendanceBox));

        SubmissionEditPayload? result = null;
        AddDialogButtons(dialog, layout, "保存修改", () =>
        {
            var participant = participantNameBox.Text.Trim();
            var phone = phoneBox.Text.Trim();
            if (string.IsNullOrWhiteSpace(participant) || string.IsNullOrWhiteSpace(phone))
            {
                ShowNoticeDialog(dialog, "信息不完整", $"{AppTerms.NameLabel}和电话号码不能为空。", isWarning: true);
                return false;
            }
            result = new SubmissionEditPayload(participant, phone, fillerBox.Text.Trim(), attendanceBox.Text.Trim());
            return true;
        });

        dialog.Content = layout;
        dialog.Loaded += (_, _) => { participantNameBox.Focus(); participantNameBox.SelectAll(); };
        dialog.ShowDialog();
        return result;
    }

    public static ManualReportRequest? ShowReportDialog(Window owner, string kind)
    {
        var title = kind switch
        {
            "daily" => AppTerms.DailyReport,
            "weekly" => AppTerms.WeeklyReport,
            _ => AppTerms.SessionReport
        };
        var dialog = CreateDialogWindow(owner, title, 430, kind == "session" ? 290 : 220);
        dialog.SizeToContent = SizeToContent.Height;
        var layout = new StackPanel { Margin = new Thickness(22) };

        var dateBox = UiFactory.CreateTextBox(DateTime.Now.ToString("yyyy-MM-dd"));
        layout.Children.Add(UiFactory.CreateLabeledField("报告日期（YYYY-MM-DD）", dateBox));

        ComboBox? slotCombo = null;
        if (kind == "session")
        {
            slotCombo = new ComboBox { ItemsSource = DesktopAppState.Slots, SelectedIndex = 0, Height = 36 };
            layout.Children.Add(UiFactory.CreateLabeledField("时段", slotCombo));
        }

        ManualReportRequest? result = null;
        AddDialogButtons(dialog, layout, "下一步", () =>
        {
            var rawDate = dateBox.Text.Trim();
            if (!DateTime.TryParseExact(rawDate, "yyyy-MM-dd", null, DateTimeStyles.None, out _))
            {
                ShowNoticeDialog(dialog, "格式错误", "日期请按 YYYY-MM-DD 格式填写。", isWarning: true);
                return false;
            }
            result = new ManualReportRequest(rawDate, slotCombo?.SelectedItem?.ToString());
            return true;
        });

        dialog.Content = layout;
        dialog.Loaded += (_, _) => { dateBox.Focus(); dateBox.SelectAll(); };
        dialog.ShowDialog();
        return result;
    }

    public static bool ConfirmReportPreview(Window owner, string title, string report)
    {
        var (dialog, footer) = CreateReportTextWindow(owner, $"预览 · {title}", report,
            $"发送时会重新刷新{AppTerms.Attendance}，统计可能更新。");
        AddDialogButtons(dialog, footer, "确认发送", () => true);
        return dialog.ShowDialog() == true;
    }

    public static bool? ConfirmReportDelivery(Window owner, string title, string report)
    {
        var (dialog, footer) = CreateReportTextWindow(owner, $"待核对 · {title}", report,
            "请在 Telegram 群内核对这一段。选择「未收到」后，程序可以继续补发该段。");
        bool? received = null;
        var buttons = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            HorizontalAlignment = HorizontalAlignment.Right,
            Margin = new Thickness(0, 12, 0, 0)
        };
        buttons.Children.Add(new Button
        {
            Content = "稍后核对", IsCancel = true,
            Style = (Style)Application.Current.Resources["SecondaryButton"]
        });
        foreach (var (label, value) in new[] { ("未收到", false), ("已收到", true) })
        {
            var button = new Button
            {
                Content = label,
                Style = (Style)Application.Current.Resources[value ? "PrimaryButton" : "SecondaryButton"]
            };
            if (value) button.Margin = new Thickness(0);
            button.Click += (_, _) =>
            {
                received = value;
                dialog.DialogResult = true;
            };
            buttons.Children.Add(button);
        }
        footer.Children.Add(buttons);
        dialog.ShowDialog();
        return received;
    }

    private static (Window Dialog, StackPanel Footer) CreateReportTextWindow(
        Window owner, string title, string report, string hint)
    {
        var dialog = CreateDialogWindow(owner, title, 660, 540);
        dialog.ResizeMode = ResizeMode.CanResize;
        dialog.MinWidth = 460;
        dialog.MinHeight = 340;
        var layout = new DockPanel { Margin = new Thickness(22) };
        var footer = new StackPanel();
        DockPanel.SetDock(footer, Dock.Bottom);
        var hintBlock = new TextBlock
        {
            Text = hint,
            FontSize = 12,
            Margin = new Thickness(0, 10, 0, 0)
        };
        hintBlock.SetResourceReference(TextBlock.ForegroundProperty, "TextDim");
        footer.Children.Add(hintBlock);
        layout.Children.Add(footer);

        var text = UiFactory.CreateTextBox(report, multiline: true);
        text.IsReadOnly = true;
        text.VerticalContentAlignment = VerticalAlignment.Top;
        layout.Children.Add(text);
        dialog.Content = layout;
        return (dialog, footer);
    }

    public static string? ShowTextDialog(Window owner, string title, string label, string initial)
    {
        var dialog = CreateDialogWindow(owner, title, 430, 220);
        dialog.SizeToContent = SizeToContent.Height;
        var layout = new StackPanel { Margin = new Thickness(22) };
        var input = UiFactory.CreateTextBox(initial);
        layout.Children.Add(UiFactory.CreateLabeledField(label, input));

        string? result = null;
        AddDialogButtons(dialog, layout, "确定", () =>
        {
            result = input.Text.Trim();
            return true;
        });

        dialog.Content = layout;
        dialog.Loaded += (_, _) => { input.Focus(); input.SelectAll(); };
        dialog.ShowDialog();
        return result;
    }

    public static string? ShowChoiceDialog(Window owner, string title, string label, IReadOnlyList<string> choices)
    {
        var dialog = CreateDialogWindow(owner, title, 410, 220);
        dialog.SizeToContent = SizeToContent.Height;
        var layout = new StackPanel { Margin = new Thickness(22) };
        var select = new ComboBox { ItemsSource = choices, SelectedIndex = 0, Height = 36 };
        layout.Children.Add(UiFactory.CreateLabeledField(label, select));

        string? result = null;
        AddDialogButtons(dialog, layout, "确定", () =>
        {
            result = select.SelectedItem?.ToString();
            return true;
        });

        dialog.Content = layout;
        dialog.ShowDialog();
        return result;
    }

    private static Window CreateDialogWindow(Window owner, string title, double width, double height)
    {
        var dialog = new Window
        {
            Owner = owner,
            Icon = owner?.Icon,
            Title = title,
            Width = width,
            Height = height,
            ResizeMode = ResizeMode.NoResize,
            WindowStartupLocation = WindowStartupLocation.CenterOwner
        };
        dialog.SetResourceReference(Control.BackgroundProperty, "CardBg");
        dialog.SetResourceReference(Control.ForegroundProperty, "TextMain");
        dialog.SourceInitialized += (_, _) => WindowThemeHelper.ApplyTitleBarTheme(dialog, ThemeManager.IsDarkTheme);
        return dialog;
    }

    private static void AddDialogButtons(
        Window dialog,
        StackPanel layout,
        string confirmText,
        Func<bool> onConfirm,
        bool isDanger = false)
    {
        var row = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            HorizontalAlignment = HorizontalAlignment.Right,
            Margin = new Thickness(0, 14, 0, 0)
        };
        var cancel = new Button
        {
            Content = "取消",
            IsCancel = true,
            Style = (Style)Application.Current.Resources["SecondaryButton"]
        };
        var ok = new Button
        {
            Content = confirmText,
            IsDefault = true,
            Margin = new Thickness(0),
            Style = (Style)Application.Current.Resources[isDanger ? "DangerButton" : "PrimaryButton"]
        };
        ok.Click += (_, _) =>
        {
            if (onConfirm()) dialog.DialogResult = true;
        };
        row.Children.Add(cancel);
        row.Children.Add(ok);
        layout.Children.Add(row);
    }
}
