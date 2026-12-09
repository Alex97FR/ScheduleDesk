using System.Globalization;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using ScheduleDesk.Desktop.Controls;
using ScheduleDesk.Desktop.Models;
using ScheduleDesk.Desktop.Services;

namespace ScheduleDesk.Desktop.Views;

/// <summary>
/// Manages local scheduled delivery submissions, Google Sheets backfill, and attendance actions.
/// </summary>
public partial class SubmissionsPage : UserControl
{
    private readonly BackendClient _backend;
    private readonly Action<string> _setStatus;
    private readonly TextBlock _totalLabel;
    private readonly TextBlock _doneLabel;
    private readonly TextBlock _pendingLabel;
    private readonly TextBlock _errorLabel;
    private readonly ContextMenu _moreActionsMenu = new();
    private Button? _moreActionsButton;
    private List<SubmissionItemView> _allItems = [];

    public SubmissionsPage(BackendClient backend, Action<string> setStatus)
    {
        InitializeComponent();
        _backend = backend;
        _setStatus = setStatus;

        StatsRow.Children.Add(UiFactory.CreateStatChip("总提交", out _totalLabel, "Accent"));
        StatsRow.Children.Add(UiFactory.CreateStatChip("已回填", out _doneLabel, "Success"));
        StatsRow.Children.Add(UiFactory.CreateStatChip("待处理", out _pendingLabel, "Warning"));
        StatsRow.Children.Add(UiFactory.CreateStatChip("回填失败", out _errorLabel, "Danger"));

        StateFilterBox.ItemsSource = new[] { "全部状态", "已回填", "待处理", "失败" };
        StateFilterBox.SelectedIndex = 0;

        BuildToolbar();
        WireEvents();
        _ = LoadSubmissionsAsync();
    }

    private void BuildToolbar()
    {
        SubmissionActions.Children.Add(UiFactory.CreateActionButton("刷新", LoadSubmissionsAsync, _setStatus, "PrimaryButton"));
        SubmissionActions.Children.Add(UiFactory.CreateActionButton("批量回填", BackfillSelectedAsync, _setStatus));
        SubmissionActions.Children.Add(UiFactory.CreateActionButton($"刷新{AppTerms.Attendance}", RefreshAttendanceAsync, _setStatus));

        BuildMoreActionsMenu();
        _moreActionsButton = new Button
        {
            Name = "MoreActionsButton",
            Content = "更多操作 ▾",
            Style = (Style)Application.Current.Resources["SecondaryButton"],
            Margin = new Thickness(0)
        };
        _moreActionsButton.Click += (_, _) =>
        {
            _moreActionsMenu.PlacementTarget = _moreActionsButton;
            _moreActionsMenu.Placement = PlacementMode.Bottom;
            _moreActionsMenu.IsOpen = true;
        };
        SubmissionActions.Children.Add(_moreActionsButton);
    }

    private void BuildMoreActionsMenu()
    {
        _moreActionsMenu.Items.Clear();
        AddMenuAction("全选当前列表", SelectAllAsync);
        AddMenuAction("编辑所选记录", EditSelectedAsync);
        AddMenuAction("修改所属时段", ChangeSlotAsync);
        AddMenuAction("强制重新回填", ForceBackfillSelectedAsync);
        _moreActionsMenu.Items.Add(new Separator());
        AddMenuAction($"转移单条{AppTerms.Attendance}", TransferAttendanceAsync);
        AddMenuAction($"一键转移当前{AppTerms.Attendance}", TransferVisibleAttendanceAsync);
        _moreActionsMenu.Items.Add(new Separator());
        AddMenuAction("删除本机记录", DeleteSelectedLocalAsync, isDanger: true);
        AddMenuAction("从 Google 表格永久删除", DeleteSelectedFromSheetAsync, isDanger: true);
    }

    private void AddMenuAction(string title, Func<Task> action, bool isDanger = false)
    {
        var item = new MenuItem { Header = title };
        if (isDanger) item.SetResourceReference(Control.ForegroundProperty, "DangerText");
        item.Click += async (_, _) =>
        {
            SubmissionActions.IsEnabled = false;
            try { await action(); }
            catch (Exception error) { _setStatus("操作失败：" + error.Message); }
            finally { SubmissionActions.IsEnabled = true; }
        };
        _moreActionsMenu.Items.Add(item);
    }

    private void WireEvents()
    {
        StateFilterBox.SelectionChanged += (_, _) => ApplyFilter();
        SearchBox.TextChanged += (_, _) =>
        {
            SearchHint.Visibility = string.IsNullOrEmpty(SearchBox.Text) ? Visibility.Visible : Visibility.Collapsed;
            ApplyFilter();
        };
        SubmissionsGrid.SelectionChanged += (_, _) => UpdateSelectionDetail();
    }

    private void UpdateSelectionDetail()
    {
        var count = SubmissionsGrid.SelectedItems.Count;
        SelectedBadgeText.Text = $"已选 {count} 条";
        if (SubmissionsGrid.SelectedItem is not SubmissionItemView row)
        {
            SelectionDetailText.Text = "选中任意提交记录，可在此查看完整回填状态或错误信息。";
            return;
        }
        var err = string.IsNullOrWhiteSpace(row.BackfillError) ? "无异常" : row.BackfillError;
        SelectionDetailText.Text = $"[{row.SubmittedAt}] {row.ParticipantName} ({row.Phone}) · 填写人：{row.FillerName} · {AppTerms.Attendance}：{(string.IsNullOrWhiteSpace(row.Attendance) ? "暂无" : row.Attendance)} · 状态：{row.BackfillText} · 详情：{err}";
    }

    private async Task LoadSubmissionsAsync()
    {
        var response = await _backend.GetJsonAsync("api/telegram/submissions");
        var list = new List<SubmissionItemView>();
        foreach (var entry in response["submissions"]?.AsArray() ?? new JsonArray())
        {
            var rawStatus = DesktopAppState.ReadString(entry, "backfill_status");
            var backfilled = DesktopAppState.ReadBool(entry, "backfilled", false);
            var error = DesktopAppState.ReadString(entry, "backfill_error");
            var state = backfilled ? "done" : (rawStatus == "error" || !string.IsNullOrWhiteSpace(error) ? "error" : "pending");
            var label = !string.IsNullOrWhiteSpace(rawStatus) ? rawStatus : (backfilled ? "已回填" : "待回填");
            if (state == "done") label = "已回填";
            else if (state == "error" && label == "error") label = "失败";

            list.Add(new SubmissionItemView
            {
                Id = DesktopAppState.ReadString(entry, "id"),
                SubmittedAt = DesktopAppState.ReadString(entry, "submitted_at"),
                Equipe = DesktopAppState.ReadString(entry, "equipe"),
                Slot = DesktopAppState.ReadString(entry, "slot"),
                Seance = DesktopAppState.ReadString(entry, "seance"),
                ParticipantName = DesktopAppState.ReadString(entry, "participant_name"),
                Phone = DesktopAppState.ReadString(entry, "phone"),
                FillerName = DesktopAppState.ReadString(entry, "name", DesktopAppState.ReadString(entry, "username")),
                Attendance = DesktopAppState.ReadString(entry, "attendance"),
                WaveDate = DesktopAppState.ReadString(entry, "wave_date"),
                AttendanceTransferred = DesktopAppState.ReadBool(entry, "attendance_transferred", false)
                    || DesktopAppState.ReadString(entry, "attendance_transfer_status") == "done",
                Channel = DesktopAppState.ReadString(entry, "channel"),
                BackfillText = label,
                BackfillState = state,
                BackfillError = error
            });
        }

        _allItems = list;
        _totalLabel.Text = list.Count.ToString();
        _doneLabel.Text = list.Count(item => item.BackfillState == "done").ToString();
        _pendingLabel.Text = list.Count(item => item.BackfillState == "pending").ToString();
        _errorLabel.Text = list.Count(item => item.BackfillState == "error").ToString();
        ApplyFilter();
        _setStatus($"已加载 {list.Count} 条{AppTerms.Submissions}");
    }

    private void ApplyFilter()
    {
        var query = SearchBox.Text.Trim();
        var mode = StateFilterBox.SelectedIndex;
        var filtered = _allItems.Where(item =>
        {
            if (mode == 1 && item.BackfillState != "done") return false;
            if (mode == 2 && item.BackfillState != "pending") return false;
            if (mode == 3 && item.BackfillState != "error") return false;
            if (string.IsNullOrWhiteSpace(query)) return true;
            return item.ParticipantName.Contains(query, StringComparison.CurrentCultureIgnoreCase)
                || item.Phone.Contains(query, StringComparison.OrdinalIgnoreCase)
                || item.FillerName.Contains(query, StringComparison.CurrentCultureIgnoreCase)
                || item.GroupCode.Contains(query, StringComparison.CurrentCultureIgnoreCase);
        }).ToList();

        SubmissionsGrid.ItemsSource = filtered;
        UpdateSelectionDetail();
    }

    private List<SubmissionItemView> SelectedItems()
        => SubmissionsGrid.SelectedItems.OfType<SubmissionItemView>().ToList();

    private Task SelectAllAsync()
    {
        SubmissionsGrid.SelectAll();
        _setStatus($"已选择 {SubmissionsGrid.SelectedItems.Count} 条提交");
        return Task.CompletedTask;
    }

    private async Task BackfillSelectedAsync()
    {
        var ids = SelectedItems().Select(item => item.Id).Distinct().ToList();
        if (ids.Count == 0) throw new InvalidOperationException("请先选择提交记录。");
        _setStatus("正在回填 Google 表格…");
        if (ids.Count == 1)
            await BackfillRecordAsync(ids[0], force: false);
        else
            await _backend.PostJsonAsync("api/telegram/submissions/backfill-all", new JsonObject { ["ids"] = JsonSerializer.SerializeToNode(ids) });
        await LoadSubmissionsAsync();
    }

    private async Task ForceBackfillSelectedAsync()
    {
        var selected = SelectedItems();
        if (selected.Count != 1) throw new InvalidOperationException("请只选择一条要重新回填的记录。");
        var row = selected[0];
        if (!Dialogs.ShowConfirmDialog(Window.GetWindow(this), "重新回填",
                $"确定重新回填「{row.ParticipantName}」？已回填的记录会重新写入 Google 表格的原记录行。", "重新回填"))
            return;

        _setStatus("正在重新回填 Google 表格…");
        await BackfillRecordAsync(row.Id, force: true);
        await LoadSubmissionsAsync();
        _setStatus("已完成重新回填");
    }

    private Task<JsonObject> BackfillRecordAsync(string id, bool force)
        => _backend.PostJsonAsync("api/telegram/submissions/backfill", new JsonObject { ["id"] = id, ["force"] = force });

    private async Task EditSelectedAsync()
    {
        if (SubmissionsGrid.SelectedItem is not SubmissionItemView row)
            throw new InvalidOperationException("请选择一条提交记录。");

        var edited = Dialogs.ShowEditSubmissionDialog(Window.GetWindow(this), row);
        if (edited is null) return;

        var payload = new JsonObject
        {
            ["id"] = row.Id,
            ["participant_name"] = edited.ParticipantName,
            ["phone"] = edited.Phone,
            ["attendance"] = edited.Attendance,
            ["force"] = false
        };
        if (!string.IsNullOrWhiteSpace(edited.FillerName))
            payload["name"] = edited.FillerName;

        await _backend.PostJsonAsync("api/telegram/submissions/update", payload);
        await LoadSubmissionsAsync();
        _setStatus("提交记录已更新");
    }

    private async Task ChangeSlotAsync()
    {
        if (SubmissionsGrid.SelectedItem is not SubmissionItemView row)
            throw new InvalidOperationException("请选择一条提交记录。");
        var slot = Dialogs.ShowChoiceDialog(Window.GetWindow(this), "修改时段", "请选择新的时段", DesktopAppState.Slots);
        if (slot is null) return;
        await _backend.PostJsonAsync("api/telegram/submissions/slot", new JsonObject { ["id"] = row.Id, ["slot"] = slot });
        await LoadSubmissionsAsync();
    }

    private async Task RefreshAttendanceAsync()
    {
        var ids = SelectedItems().Select(item => item.Id).Distinct().ToList();
        if (ids.Count == 0) throw new InvalidOperationException("请先选择提交记录。");
        _setStatus($"正在刷新{AppTerms.Attendance}…");
        await _backend.PostJsonAsync("api/telegram/submissions/attendance/refresh", new JsonObject
        {
            ["ids"] = JsonSerializer.SerializeToNode(ids),
            ["stream"] = false,
            ["all_time"] = false
        });
        await LoadSubmissionsAsync();
    }

    private async Task TransferAttendanceAsync()
    {
        if (SubmissionsGrid.SelectedItem is not SubmissionItemView row)
            throw new InvalidOperationException("请选择一条提交记录。");
        var target = Dialogs.ShowTextDialog(Window.GetWindow(this), $"转移{AppTerms.Attendance}", "目标日期（YYYY-MM-DD）", DateTime.Now.ToString("yyyy-MM-dd"));
        if (target is null) return;
        if (!DateTime.TryParseExact(target, "yyyy-MM-dd", null, DateTimeStyles.None, out _))
            throw new InvalidOperationException("日期请按 YYYY-MM-DD 格式填写。");

        var result = await TransferAttendanceRecordAsync(row.Id, target);
        await LoadSubmissionsAsync();
        if (DesktopAppState.ReadBool(result, "attendance_transfer_skipped", false))
            _setStatus(DesktopAppState.ReadString(result, "attendance_transfer_skip_reason", $"已保留目标{AppTerms.Attendance}"));
        else
            _setStatus($"已转移{AppTerms.Attendance}");
    }

    private async Task TransferVisibleAttendanceAsync()
    {
        var visible = SubmissionsGrid.Items.OfType<SubmissionItemView>().ToList();
        var eligible = visible.Where(row => row.BackfillState == "done" && !row.AttendanceTransferred
            && !string.IsNullOrWhiteSpace(row.WaveDate) && !string.IsNullOrWhiteSpace(row.Attendance)).ToList();
        if (eligible.Count == 0)
        {
            _setStatus($"当前筛选没有可转移的{AppTerms.Attendance}。需要已回填、有{AppTerms.Attendance}和{AppTerms.ReferenceDate}、且尚未转移的记录。");
            return;
        }

        if (!Dialogs.ShowConfirmDialog(Window.GetWindow(this), $"一键转移当前{AppTerms.Attendance}",
                $"按各自的{AppTerms.ReferenceDate}转移当前筛选中的 {eligible.Count} 条{AppTerms.Attendance}？将跳过 {visible.Count - eligible.Count} 条。",
                "开始转移"))
            return;

        SubmissionActions.IsEnabled = false;
        try
        {
            var transferred = 0;
            var skipped = visible.Count - eligible.Count;
            var failures = new List<string>();
            for (var index = 0; index < eligible.Count; index++)
            {
                var row = eligible[index];
                _setStatus($"正在转移{AppTerms.Attendance} {index + 1}/{eligible.Count}…");
                try
                {
                    var result = await TransferAttendanceRecordAsync(row.Id, row.WaveDate);
                    if (DesktopAppState.ReadBool(result, "attendance_transfer_skipped", false)) skipped++;
                    else transferred++;
                }
                catch (Exception error)
                {
                    failures.Add($"{row.ParticipantName}：{error.Message}");
                }
            }

            var summary = $"{AppTerms.Attendance}转移完成：成功 {transferred} 条，跳过 {skipped} 条，失败 {failures.Count} 条";
            await LoadSubmissionsAsync();
            _setStatus(summary);
            if (failures.Count > 0)
            {
                var details = string.Join("\n", failures.Take(5));
                if (failures.Count > 5) details += $"\n另有 {failures.Count - 5} 条失败";
                Dialogs.ShowNoticeDialog(Window.GetWindow(this), $"{AppTerms.Attendance}转移结果",
                    $"{summary}\n\n{details}", isWarning: true);
            }
        }
        finally
        {
            SubmissionActions.IsEnabled = true;
        }
    }

    private async Task<JsonNode?> TransferAttendanceRecordAsync(string id, string target)
    {
        var response = await _backend.PostJsonAsync("api/telegram/submissions/attendance/transfer", new JsonObject
        {
            ["id"] = id,
            ["target_date"] = target,
            ["force"] = false
        });
        return response["submission"];
    }

    private async Task DeleteSelectedLocalAsync()
    {
        var ids = SelectedItems().Select(item => item.Id).Distinct().ToList();
        if (ids.Count == 0) throw new InvalidOperationException("请先选择提交记录。");
        if (!Dialogs.ShowConfirmDialog(Window.GetWindow(this), "删除本机记录",
                $"确定删除选中的 {ids.Count} 条本机记录？此操作不会删除 Google 表格内容。", "确认删除", isDanger: true))
            return;

        foreach (var id in ids)
            await _backend.PostJsonAsync("api/telegram/submissions/delete", new JsonObject { ["id"] = id });
        await LoadSubmissionsAsync();
    }

    private async Task DeleteSelectedFromSheetAsync()
    {
        var ids = SelectedItems().Select(item => item.Id).Distinct().ToList();
        if (ids.Count == 0) throw new InvalidOperationException("请先选择提交记录。");
        if (!Dialogs.ShowConfirmDialog(Window.GetWindow(this), "删除表格记录",
                $"确定从 Google 表格永久删除选中的 {ids.Count} 条记录？此操作不可撤销。", "永久删除", isDanger: true))
            return;

        foreach (var id in ids)
            await _backend.PostJsonAsync("api/telegram/submissions/sheet/delete", new JsonObject { ["id"] = id });
        await LoadSubmissionsAsync();
    }
}
