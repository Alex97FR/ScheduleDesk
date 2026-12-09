using System.IO;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Threading;
using ScheduleDesk.Desktop.Services;
#if DEBUG || ENABLE_SMOKE_TEST
using System.Text.Json.Nodes;
using System.Windows.Controls;
using System.Windows.Documents;
using System.Windows.Media;
using ScheduleDesk.Desktop.Controls;
using ScheduleDesk.Desktop.Models;
using ScheduleDesk.Desktop.Views;
#endif

namespace ScheduleDesk.Desktop;

/// <summary>
/// Application entry point with global crash reporting and optional UI smoke verification.
/// </summary>
public partial class App : Application
{
    [DllImport("shell32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern int SetCurrentProcessExplicitAppUserModelID(string appId);

    protected override void OnStartup(StartupEventArgs e)
    {
        SetCurrentProcessExplicitAppUserModelID("ScheduleDesk.Desktop");
        DispatcherUnhandledException += OnDispatcherUnhandledException;
        AppDomain.CurrentDomain.UnhandledException += OnDomainUnhandledException;
        ThemeManager.Initialize();

#if DEBUG || ENABLE_SMOKE_TEST
        if (e.Args.Contains("--smoke-test", StringComparer.OrdinalIgnoreCase))
        {
            try
            {
                RunSmokeTest();
                Shutdown(0);
            }
            catch (Exception error)
            {
                Console.Error.WriteLine(error);
                Shutdown(1);
            }
            return;
        }
#endif

        base.OnStartup(e);
    }

#if DEBUG || ENABLE_SMOKE_TEST
    private static void RunSmokeTest()
    {
        var backend = new BackendClient();
        var state = new DesktopAppState();
        Action<string> noop = _ => { };
        var shellWindow = new MainWindow();
        var shellSize = new Size(1360, 880);
        shellWindow.Measure(shellSize);
        shellWindow.Arrange(new Rect(shellSize));
        shellWindow.UpdateLayout();
        ((ToastHost)shellWindow.FindName("ToastBanner")).Show("测试提示", ToastKind.Success);
        var sidebarVersion = ((TextBlock)shellWindow.FindName("SidebarVersionText")).Text;
        if (string.IsNullOrWhiteSpace(sidebarVersion) || !sidebarVersion.StartsWith("v", StringComparison.Ordinal)
            || sidebarVersion != AppVersion.Display)
            throw new InvalidOperationException("Main window sidebar must display the unified application version.");
        CheckScheduleView(backend, noop);
        CheckRecipientScroll(backend, noop);
        CheckGroupSheetBinding(backend, noop);
        CheckWhatsAppGroupTeams(backend, noop);
        var history = new HistoryPage(backend, state, noop);
        CheckStatusBadge((DataGrid)history.FindName("HistoryGrid"), new { StatusText = "已发送", IsSent = true });
        CheckSubmissionsLayout(backend, noop);
        var settings = new SettingsPage(backend, state, noop);
        var settingsVersion = ((TextBlock)settings.FindName("SettingsVersionBadge")).Text;
        if (settingsVersion != AppVersion.FullLabel)
            throw new InvalidOperationException("Settings toolbar must display the unified application version badge.");
        if (((TextBox)settings.FindName("CallLinkCountBox")).Text != "3")
            throw new InvalidOperationException("The default WhatsApp call link limit must be three.");
        state.Config["call_link_count"] = 5;
        var savedSettings = new SettingsPage(backend, state, noop);
        if (((TextBox)savedSettings.FindName("CallLinkCountBox")).Text != "5")
            throw new InvalidOperationException("Settings must display the saved WhatsApp call link limit.");
        var termActions = (Panel)savedSettings.FindName("TerminologyActions");
        var reset = termActions.Children.OfType<Button>().Single(button => Equals(button.Content, "恢复默认词汇"));
        reset.Measure(new Size(160, 60));
        if (reset.DesiredSize.Height < 28 || reset.DesiredSize.Height > 42 || reset.Padding.Left < 8)
            throw new InvalidOperationException("Toolbar buttons must follow the Fluent sizing spec.");
        CheckTerminologyReload(backend, noop);
        CheckThemeSwitching(backend, state, shellWindow);
        Console.WriteLine("WPF_SMOKE_TEST_OK");
    }

    private static void CheckTerminologyReload(BackendClient backend, Action<string> setStatus)
    {
        var root = Directory.CreateTempSubdirectory("scheduledesk-terms-");
        try
        {
            var profile = Path.Combine(root.FullName, AppTerms.FileName);
            File.WriteAllText(profile, """{"zh":{"app_name":"自定义窗口","group":"自定义分组"},"group_aliases":{"1":"示例"}}""");
            AppTerms.Reload(root.FullName);
            if (!AppTerms.HasCustomTerms || AppTerms.AppName != "自定义窗口")
                throw new InvalidOperationException("The desktop must use the imported terminology.");
            const string group = "10000000000@g.us";
            var state = new DesktopAppState
            {
                Groups = new JsonArray(new JsonObject { ["id"] = group, ["subject"] = "Example" }),
                AvatarFetched = { group },
            };
            string GroupOption()
            {
                var page = new WhatsAppPage(backend, state, setStatus, () => Task.FromResult(false), () => Task.CompletedTask);
                var list = (ListBox)page.FindName("DirectoryListBox");
                var combo = ((Grid)list.Items[0]).Children.OfType<ComboBox>().Single();
                return combo.Items.OfType<RecipientOption>().Single(item => item.Id == "1").Name;
            }
            if (GroupOption() != "自定义分组 示例")
                throw new InvalidOperationException("The group selector must use the imported terminology.");
            File.WriteAllText(profile, """
                {
                  "attendance_rules": {
                    "pass_minutes": 30,
                    "offline_keywords": ["DROP_OFF"],
                    "online_keywords": ["ONLINE_OK"],
                    "pass_prefixes": ["PASS_"],
                    "absent_keywords": ["NO_SHOW"]
                  }
                }
                """);
            AppTerms.Reload(root.FullName);
            if (!AppTerms.HasCustomTerms || AppTerms.AttendanceRules.PassMinutes != 30
                || AttendanceStatusClassifier.Classify("ONLINE_OK") != AttendanceStatusClassifier.ToneSuccess
                || AttendanceStatusClassifier.Classify("DROP_OFF") != AttendanceStatusClassifier.ToneDanger
                || AttendanceStatusClassifier.Classify("ONLINE_OK 15mins DROP_OFF") != AttendanceStatusClassifier.ToneDanger
                || AttendanceStatusClassifier.Classify("PASS_TAG") != AttendanceStatusClassifier.ToneSuccess
                || AttendanceStatusClassifier.Classify("NO_SHOW") != AttendanceStatusClassifier.ToneDanger
                || AttendanceStatusClassifier.Classify("35mins") != AttendanceStatusClassifier.ToneSuccess)
            {
                throw new InvalidOperationException("Attendance rules must update immediately after terminology reload.");
            }
            File.Delete(profile);
            AppTerms.Reload(root.FullName);
            var window = new MainWindow();
            if (AppTerms.HasCustomTerms || window.Title != "日程台" || window.Icon is null || GroupOption() != "分组 A"
                || AppTerms.AttendanceRules.PassMinutes != 40
                || AttendanceStatusClassifier.Classify("35mins") != AttendanceStatusClassifier.ToneWarning
                || AttendanceStatusClassifier.Classify("ONLINE_OK") != AttendanceStatusClassifier.ToneNeutral)
                throw new InvalidOperationException("The desktop must switch back to default terminology after reset.");
        }
        finally
        {
            root.Delete(recursive: true);
        }
    }

    private static void CheckSubmissionsLayout(BackendClient backend, Action<string> setStatus)
    {
        var page = new SubmissionsPage(backend, setStatus);
        var actions = (StackPanel)page.FindName("SubmissionActions");
        var actionButtons = actions.Children.OfType<Button>().ToArray();
        if (actionButtons.Length != 4)
            throw new InvalidOperationException("Submission actions must be consolidated into primary buttons plus overflow menu.");
        var moreButton = actionButtons.Single(button => button.Name == "MoreActionsButton");
        moreButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        var menu = page.GetType().GetField("_moreActionsMenu", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic)
            ?.GetValue(page) as ContextMenu;
        if (menu is null || menu.Items.OfType<MenuItem>().Count() < 8)
            throw new InvalidOperationException("Submission overflow menu must expose batch and danger actions.");
        menu.IsOpen = false;

        var grid = (DataGrid)page.FindName("SubmissionsGrid");
        double[] ContentWidthsAt(double width)
        {
            var size = new Size(width, 420);
            grid.Measure(size);
            grid.Arrange(new Rect(size));
            grid.UpdateLayout();
            grid.Dispatcher.Invoke(() => { }, DispatcherPriority.ApplicationIdle);
            return grid.Columns.Where(column => column.Width.IsStar).Select(column => column.ActualWidth).ToArray();
        }

        var compact = ContentWidthsAt(1000);
        var expanded = ContentWidthsAt(1500);
        if (compact.Length < 4 || expanded.Zip(compact).Any(pair => pair.First <= pair.Second))
            throw new InvalidOperationException(
                $"Submission content columns must expand when the window grows. Compact: {string.Join(", ", compact)}. Expanded: {string.Join(", ", expanded)}.");

        CheckStatusBadge(grid, new { BackfillText = "已回填", BackfillState = "done" });
        CheckAttendancePresentation(grid);
    }

    private static void CheckStatusBadge(DataGrid grid, object item)
    {
        var column = grid.Columns.OfType<DataGridTemplateColumn>().Last();
        var badge = (Border)column.CellTemplate.LoadContent();
        badge.DataContext = item;
        badge.Measure(new Size(column.Width.Value, grid.RowHeight));
        if (badge.VerticalAlignment != VerticalAlignment.Center || badge.DesiredSize.Height >= grid.RowHeight)
            throw new InvalidOperationException("The status badge must stay compact and centered in the row.");
    }

    private static void CheckAttendancePresentation(DataGrid grid)
    {
        var sampleRules = new AttendanceRuleSet(
            PassMinutes: 40,
            OfflineKeywords: ["DROP_OFF"],
            OnlineKeywords: ["ONLINE_OK"],
            PassPrefixes: ["PASS_"],
            AbsentKeywords: ["没有参加", "未参加", "缺席", "NO_SHOW", "absent"]);
        (string Input, string Expected)[] cases =
        [
            ("", AttendanceStatusClassifier.ToneEmpty),
            ("/", AttendanceStatusClassifier.ToneEmpty),
            ("ONLINE_OK", AttendanceStatusClassifier.ToneSuccess),
            ("01/10 ONLINE_OK", AttendanceStatusClassifier.ToneSuccess),
            ("PASS_TAG", AttendanceStatusClassifier.ToneSuccess),
            ("01/10 🕒64mins ✍0mins", AttendanceStatusClassifier.ToneSuccess),
            ("01/10 🕒61mins WP ✍35mins", AttendanceStatusClassifier.ToneSuccess),
            ("DROP_OFF", AttendanceStatusClassifier.ToneDanger),
            ("01/10 DROP_OFF", AttendanceStatusClassifier.ToneDanger),
            ("ONLINE_OK 15mins DROP_OFF", AttendanceStatusClassifier.ToneDanger),
            ("没有参加", AttendanceStatusClassifier.ToneDanger),
            ("0mins", AttendanceStatusClassifier.ToneDanger),
            ("01/10 🕒0mins", AttendanceStatusClassifier.ToneDanger),
            ("01/10 🕒25mins", AttendanceStatusClassifier.ToneWarning),
            ("40mins", AttendanceStatusClassifier.ToneWarning),
            ("备注", AttendanceStatusClassifier.ToneNeutral)
        ];
        foreach (var (input, expected) in cases)
        {
            var actual = AttendanceStatusClassifier.Classify(input, sampleRules);
            if (actual != expected)
                throw new InvalidOperationException($"Attendance classification mismatch for '{input}': expected {expected}, got {actual}.");
        }
        if (AttendanceStatusClassifier.Classify("01/10 🕒64mins ✍0mins") != AttendanceStatusClassifier.ToneSuccess
            || AttendanceStatusClassifier.Classify("01/10 🕒25mins") != AttendanceStatusClassifier.ToneWarning
            || AttendanceStatusClassifier.Classify("没有参加") != AttendanceStatusClassifier.ToneDanger)
        {
            throw new InvalidOperationException("Default attendance rules must classify standard durations and default absent keywords.");
        }

        var column = grid.Columns.OfType<DataGridTemplateColumn>().First();
        var cell = (FrameworkElement)column.CellTemplate.LoadContent();
        cell.DataContext = new SubmissionItemView
        {
            Id = "smoke-1",
            SubmittedAt = "2026-12-09 08:00:00",
            Equipe = "1",
            Slot = "13h",
            Seance = "1",
            ParticipantName = "测试",
            Phone = "0600000000",
            FillerName = "记录人",
            Attendance = "12/7 🕒61mins WP ✍35mins",
            WaveDate = "2026-12-09",
            AttendanceTransferred = true,
            Channel = "WhatsApp",
            BackfillText = "已回填",
            BackfillState = "done",
            BackfillError = ""
        };
        cell.Measure(new Size(column.MinWidth, grid.RowHeight));
        if (cell.VerticalAlignment != VerticalAlignment.Center || cell.DesiredSize.Height >= grid.RowHeight)
            throw new InvalidOperationException("The attendance badge must stay compact and centered in the row.");
    }

    private static void CheckScheduleView(BackendClient backend, Action<string> setStatus)
    {
        var root = Directory.CreateTempSubdirectory("scheduledesk-schedule-");
        try
        {
            root.CreateSubdirectory("runtime");
            const string contact = "10000000000@s.whatsapp.net";
            const string group = "10000000000@g.us";
            var savedConfig = new JsonObject
            {
                ["slots"] = new JsonObject
                {
                    ["18h"] = new JsonObject { ["recipients"] = new JsonArray(contact) }
                }
            };
            DesktopAppState OpenSchedule() => new()
            {
                DataDir = root.FullName,
                Config = (JsonObject)savedConfig.DeepClone(),
                Contacts = new JsonArray(new JsonObject { ["id"] = contact, ["name"] = "Example" }),
                Groups = new JsonArray(new JsonObject { ["id"] = group, ["subject"] = "Example group" }),
                AvatarFetched = { contact, group },
                DirectoryLoaded = true,
            };

            var state = OpenSchedule();
            state.ActiveSlot = "18h";
            var page = new SchedulePage(backend, state, setStatus, () => Task.FromResult(false));
            var badge = (TextBlock)page.FindName("SelectedCountBadge");
            var rows = (Panel)page.FindName("RecipientListPanel");
            var shared = (ScrollViewer)page.FindName("SharedRecipientsScroll");
            var workspace = (Grid)page.FindName("ScheduleWorkspace");
            if (shared.Visibility != Visibility.Collapsed || workspace.Visibility != Visibility.Visible)
                throw new InvalidOperationException("The schedule tabs must open without another recipient list.");
            ((Button)page.FindName("SharedRecipientsButton")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            if (badge.Text != "已选 0 群 · 1 人" || rows.Children[0] is not Grid row ||
                row.Children[0] is not CheckBox { IsChecked: true } checkBox ||
                workspace.Visibility != Visibility.Collapsed)
                throw new InvalidOperationException("The selected personal contact must be visible by default.");

            ((Button)page.FindName("RecipientContactTab")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            checkBox = (CheckBox)((Grid)rows.Children[0]).Children[0];
            checkBox.IsChecked = false;
            checkBox.IsChecked = true;
            checkBox.IsChecked = false;
            page.RefreshDirectoryBindings();
            var reloaded = OpenSchedule();
            reloaded.LoadScheduleView();
            if (reloaded.ActiveSlot != "18h" || reloaded.ShowRecipientGroups != false ||
                reloaded.WhatsAppRecipientDraft is not { Length: 0 } ||
                ((JsonArray)reloaded.Config["slots"]!["18h"]!["recipients"]!).Count != 1)
                throw new InvalidOperationException("Clearing the selection must persist without changing the saved schedule.");
            var reopenedPage = new SchedulePage(backend, reloaded, setStatus, () => Task.FromResult(false));
            ((Button)reopenedPage.FindName("SharedRecipientsButton")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            var reopenedBadge = (TextBlock)reopenedPage.FindName("SelectedCountBadge");
            if (reopenedBadge.Text != "已选 0 群 · 0 人")
                throw new InvalidOperationException("Reopening must show the remembered empty selection.");

            ((Button)page.FindName("RecipientGroupTab")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            ((CheckBox)((Grid)rows.Children[0]).Children[0]).IsChecked = true;
            var slotTabs = (Panel)page.FindName("SlotTabsPanel");
            ((Button)slotTabs.Children[0]).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            if (shared.Visibility != Visibility.Collapsed || workspace.Visibility != Visibility.Visible)
                throw new InvalidOperationException("Switching slots must leave the shared recipient editor.");
            ((Button)page.FindName("SharedRecipientsButton")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            if (badge.Text != "已选 1 群 · 0 人")
                throw new InvalidOperationException("The same recipient draft must be available from every slot.");
            var viewPath = Path.Combine(root.FullName, "runtime", "schedule-view.json");
            var previousView = JsonNode.Parse(File.ReadAllText(viewPath))!;
            previousView.AsObject().Remove("shared_recipient_draft");
            previousView["recipient_selections"] = new JsonObject { ["18h"] = new JsonArray(group) };
            previousView["drafts"]!["18h"] = new JsonObject
            {
                ["saved"] = new JsonObject { ["recipients"] = new JsonArray(contact), ["group_teams"] = new JsonObject() },
                ["draft"] = new JsonObject { ["send_time"] = "14:30", ["group_teams"] = new JsonObject { [group] = "4" } },
            };
            File.WriteAllText(viewPath, previousView.ToJsonString());
            var migratedView = OpenSchedule();
            migratedView.LoadScheduleView();
            if (!migratedView.SlotDrafts.TryGetValue("18h", out var retained) ||
                retained.ContainsKey("group_teams") || retained["send_time"]?.GetValue<string>() != "14:30" ||
                migratedView.WhatsAppRecipientDraft is not { Length: 1 } draft || draft[0] != group)
                throw new InvalidOperationException("Older drafts must retain their schedule fields during team migration.");
            ((Button)page.FindName("RecipientContactTab")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            ((CheckBox)((Grid)rows.Children[0]).Children[0]).IsChecked = true;
            savedConfig["slots"]!["18h"]!["send_time"] = "20:00";
            var changedConfig = OpenSchedule();
            changedConfig.LoadScheduleView();
            if (changedConfig.SlotDrafts.ContainsKey("18h") ||
                changedConfig.WhatsAppRecipientDraft?.ToHashSet().SetEquals([group, contact]) != true)
                throw new InvalidOperationException("The shared draft must survive changes to individual slot settings.");
        }
        finally
        {
            root.Delete(recursive: true);
        }
    }

    private static void CheckRecipientScroll(BackendClient backend, Action<string> setStatus)
    {
        var state = new DesktopAppState { ActiveSlot = "21h30", DirectoryLoaded = true };
        for (var index = 0; index < 36; index++)
        {
            var id = $"1000000{index:D4}@s.whatsapp.net";
            state.Contacts.Add(new JsonObject { ["id"] = id, ["name"] = $"Contact {index + 1}" });
            state.AvatarFetched.Add(id);
        }
        var page = new SchedulePage(backend, state, setStatus, () => Task.FromResult(false));
        ((Button)page.FindName("SharedRecipientsButton")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        ((Button)page.FindName("RecipientContactTab")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        var scroll = (ScrollViewer)page.FindName("SharedRecipientsScroll");
        var rows = (Panel)page.FindName("RecipientListPanel");
        var size = new Size(1100, 720);
        page.Measure(size);
        page.Arrange(new Rect(size));
        page.UpdateLayout();
        if (rows.Children.Count != 36 || scroll.ScrollableHeight <= 0 ||
            scroll.ViewportHeight - rows.TranslatePoint(new Point(), scroll).Y <= 240)
            throw new InvalidOperationException("The schedule should use the available viewport for contact rows.");
        scroll.ScrollToEnd();
        page.UpdateLayout();
        var last = (FrameworkElement)rows.Children[^1];
        var bottom = last.TranslatePoint(new Point(0, last.ActualHeight), scroll).Y;
        if (bottom < 0 || bottom > scroll.ViewportHeight + 1)
            throw new InvalidOperationException("The schedule scrollbar must reach the final contact.");
    }

    private static void CheckGroupSheetBinding(BackendClient backend, Action<string> setStatus)
    {
        const string group = "10000000000@g.us";
        const string sheet = "https://docs.google.com/spreadsheets/d/example/edit";
        foreach (var slot in DesktopAppState.Slots)
        {
            var shared = slot is "13h" or "18h";
            var state = new DesktopAppState
            {
                ActiveSlot = slot,
                Groups = new JsonArray(new JsonObject { ["id"] = group, ["subject"] = "Example" }),
                AvatarFetched = { group },
                Config = new JsonObject { ["slots"] = new JsonObject
                {
                    [slot] = new JsonObject
                    {
                        ["legacy_sheet_urls"] = shared
                            ? new JsonArray(sheet + "-old", sheet + "-new") : new JsonArray(sheet + "-old"),
                        ["recipients"] = shared ? new JsonArray(group) : new JsonArray(),
                    },
                } },
            };
            var page = new SchedulePage(backend, state, setStatus, () => Task.FromResult(false));
            TextBox[] fields;
            Button[] teamNames = [];
            if (slot == "21h30")
            {
                var teamGrid = (Panel)page.FindName("TeamGrid");
                var cards = teamGrid.Children.OfType<Border>().ToArray();
                var rows = cards.Select(card => (Grid)card.Child).ToArray();
                if (cards.Any(card => card.Visibility != Visibility.Collapsed))
                    throw new InvalidOperationException("Unbound rows must start collapsed.");
                ((Button)page.FindName("ShowAvailableTeamsButton")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                if (cards.Any(card => card.Visibility != Visibility.Visible))
                    throw new InvalidOperationException("The add action must reveal available group rows.");
                foreach (var row in rows.Take(2))
                    row.Children.OfType<ComboBox>().Single().SelectedValue = group;
                ((Button)page.FindName("ShowAvailableTeamsButton")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                int RowCount(Visibility visibility) => cards.Count(card => card.Visibility == visibility);
                if (RowCount(Visibility.Visible) != 2 || RowCount(Visibility.Collapsed) != 8)
                    throw new InvalidOperationException("Only bound rows should remain visible.");
                fields = rows.Take(2).Select(row =>
                    row.Children.OfType<Grid>().Single().Children.OfType<TextBox>().Single()).ToArray();
                teamNames = rows.Take(2).Select(row => row.Children.OfType<Button>().First()).ToArray();
                var migration = rows[0].Children.OfType<Button>().Last();
                if (migration.Visibility != Visibility.Visible || fields.Any(field => field.Text.Length != 0))
                    throw new InvalidOperationException("An unassigned link must be offered without pre-filling either group.");
                if (rows.Take(2).Any(row => row.Children.OfType<Grid>().Single().Children.OfType<TextBlock>()
                        .Single().Text != "缺少表格链接"))
                    throw new InvalidOperationException("Each bound row must show its own missing-link hint.");
                var firstRow = rows[0];
                var groupPicker = firstRow.Children.OfType<ComboBox>().Single();
                var firstLink = fields[0];
                var nextLine = firstRow.Children.OfType<Grid>().Single().Children.OfType<Button>().Single();
                void LayoutRow()
                {
                    firstRow.Measure(new Size(400, double.PositiveInfinity));
                    firstRow.Arrange(new Rect(0, 0, 400, firstRow.DesiredSize.Height));
                }
                firstLink.Text = sheet + "?gid=" + new string('1', 90);
                LayoutRow();
                var singleHeight = firstLink.ActualHeight;
                if (!firstLink.AcceptsReturn || firstLink.LineCount != 1 || singleHeight > 36 || groupPicker.ActualHeight != 32)
                    throw new InvalidOperationException("A long link must fit on one compact row at narrow widths.");
                firstLink.Text = sheet;
                if (!EditingCommands.EnterParagraphBreak.CanExecute(null, firstLink) || nextLine.Visibility != Visibility.Visible)
                    throw new InvalidOperationException("A filled link must offer Return and an explicit next-line action.");
                nextLine.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                if (!firstLink.Text.EndsWith(Environment.NewLine, StringComparison.Ordinal) ||
                    firstLink.CaretIndex != firstLink.Text.Length || nextLine.Visibility != Visibility.Collapsed)
                    throw new InvalidOperationException("The next-line action must leave the caret on the new line.");
                firstLink.SelectedText = sheet + "-old";
                LayoutRow();
                if (firstLink.LineCount != 2 || firstLink.ActualHeight <= singleHeight || groupPicker.ActualHeight != 32 ||
                    migration.Visibility != Visibility.Collapsed)
                    throw new InvalidOperationException("A second link must grow only its own field and stop being offered as unassigned.");
            }
            else
            {
                var input = (TextBox)page.FindName("SheetUrlsBox");
                if (!input.AcceptsReturn || input.Text != string.Join(Environment.NewLine, sheet + "-old", sheet + "-new") ||
                    ((FrameworkElement)page.FindName("GroupSheetsSection")).Visibility != Visibility.Collapsed)
                    throw new InvalidOperationException($"{slot} must open both migrated links in one multiline field with no extra group binding.");
                fields = [];
            }
            var sharedPanel = (FrameworkElement)page.FindName("SharedSheetPanel");
            if (sharedPanel.Visibility != (shared ? Visibility.Visible : Visibility.Collapsed))
                throw new InvalidOperationException($"{slot} must show the correct shared or group fields.");
            if (fields.Length != (shared ? 0 : 2))
                throw new InvalidOperationException($"{slot} must show one sheet field for each binding.");
            if (shared) ((TextBox)page.FindName("SheetUrlsBox")).Text = sheet + "\r\n" + sheet + "-b";
            else
            {
                fields[1].SelectedText = string.Join(Environment.NewLine, sheet + "-b", sheet + "-prev-b");
            }
            page.KeepDraft();
            var saved = state.SlotDrafts[slot];
            var savedGroup = slot == "21h30"
                ? DesktopAppState.ReadString(saved["equipes"]?["1"], "whatsapp_group_jid") : group;
            var savedSheet = shared ? saved["urls"]?.AsArray().First()?.GetValue<string>()
                : saved["team_sheets"]?["1"]?.AsArray().First()?.GetValue<string>();
            if (savedGroup != group || savedSheet != sheet || saved.ContainsKey("recipients") ||
                (shared && (saved["urls"]?.AsArray().Last()?.GetValue<string>() != sheet + "-b" ||
                    saved.ContainsKey("group_sheets"))) ||
                (slot == "21h30" && (!JsonNode.DeepEquals(saved["team_sheets"]?["1"], new JsonArray(sheet, sheet + "-old")) ||
                    !JsonNode.DeepEquals(saved["team_sheets"]?["2"], new JsonArray(sheet + "-b", sheet + "-prev-b")) ||
                    saved["team_previous_sheets"] is not JsonObject { Count: 0 })))
                throw new InvalidOperationException($"{slot} must save its recipients and sheet links.");
            if (slot == "21h30")
            {
                var migratedSlot = (JsonObject)saved.DeepClone();
                migratedSlot["team_sheets"]!["2"] = sheet + "-b";
                migratedSlot["team_previous_sheets"]!["2"] = sheet + "-prev-b";
                var reopened = new SchedulePage(backend, new DesktopAppState
                {
                    ActiveSlot = slot,
                    Config = new JsonObject { ["slots"] = new JsonObject { [slot] = migratedSlot } },
                    Groups = (JsonArray)state.Groups.DeepClone(),
                    AvatarFetched = { group },
                }, setStatus, () => Task.FromResult(false));
                var loadedRows = ((Panel)reopened.FindName("TeamGrid")).Children.OfType<Border>().Take(2)
                    .Select(card => (Grid)card.Child).ToArray();
                var loadedFields = loadedRows.Select(row =>
                    row.Children.OfType<Grid>().Single().Children.OfType<TextBox>().Single()).ToArray();
                if (loadedFields[0].Text != string.Join(Environment.NewLine, sheet, sheet + "-old") ||
                    loadedFields[1].Text != string.Join(Environment.NewLine, sheet + "-b", sheet + "-prev-b"))
                    throw new InvalidOperationException("21h30 must restore both combined and formerly split links per group.");
                var routing = (JsonObject)saved.DeepClone();
                routing.Remove("send_time");
                routing.Remove("enabled");
                state.SlotPreviews[slot] = new SchedulePreview("", 2, "test", routing,
                    [new("1", group, "whatsapp", "First group only", 1), new("2", group, "whatsapp", "Second group only", 1)]);
                teamNames[1].RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                var preview = (TextBox)page.FindName("PreviewBox");
                if (!preview.Text.Contains("Second group only") || preview.Text.Contains("First group only"))
                    throw new InvalidOperationException("Selecting a group must only show that group's messages.");
                fields[1].Text = "";
                if (!preview.Text.Contains("缺少表格链接") || preview.Text.Contains("Second group only"))
                    throw new InvalidOperationException("Removing a link must hide the stale preview and show the missing-link hint.");
            }
        }
    }

    private static void CheckWhatsAppGroupTeams(BackendClient backend, Action<string> setStatus)
    {
        const string group = "10000000000@g.us";
        const string conflict = "20000000000@g.us";
        var state = new DesktopAppState
        {
            Config = new JsonObject
            {
                ["whatsapp_group_teams"] = new JsonObject { [group] = "4", [conflict] = new JsonArray("2", "3") },
            },
            Groups = new JsonArray(
                new JsonObject { ["id"] = group, ["subject"] = "Example" },
                new JsonObject { ["id"] = conflict, ["subject"] = "Conflicting example" }),
            AvatarFetched = { group, conflict },
        };
        var page = new WhatsAppPage(backend, state, setStatus, () => Task.FromResult(false), () => Task.CompletedTask);
        var list = (ListBox)page.FindName("DirectoryListBox");
        var saved = ((Grid)list.Items[0]).Children.OfType<ComboBox>().Single();
        var unresolved = ((Grid)list.Items[1]).Children.OfType<ComboBox>().Single();
        if (!Equals(saved.SelectedValue, "4") || !Equals(unresolved.SelectedValue, "?"))
            throw new InvalidOperationException("Group rows must display saved and unresolved WhatsApp team bindings.");
        unresolved.SelectedValue = "2";
        page.RenderDirectoryList();
        unresolved = ((Grid)list.Items[1]).Children.OfType<ComboBox>().Single();
        if (!Equals(unresolved.SelectedValue, "2") || state.PendingWhatsAppGroupTeams[conflict] != "2" ||
            state.Config["whatsapp_group_teams"]?[conflict] is not JsonArray)
            throw new InvalidOperationException("Refreshing groups must keep the selection pending until saved.");
    }

    private static void CheckThemeSwitching(BackendClient backend, DesktopAppState state, MainWindow shellWindow)
    {
        ThemeManager.ApplyTheme(false, persist: false);
        var lightBg = ((SolidColorBrush)Current.Resources["PageBg"]).Color;
        var lightText = ((SolidColorBrush)Current.Resources["TextMain"]).Color;

        ThemeManager.ApplyTheme(true, persist: false);
        var darkBg = ((SolidColorBrush)Current.Resources["PageBg"]).Color;
        var darkText = ((SolidColorBrush)Current.Resources["TextMain"]).Color;

        if (lightBg == darkBg || lightText == darkText)
            throw new InvalidOperationException("Theme switching must update PageBg and TextMain brushes.");

        _ = new OverviewPage(backend, state, () => (false, false, false), _ => { }, _ => { });
        ThemeManager.ApplyTheme(false, persist: false);
        var primaryBtn = (Button)shellWindow.FindName("GoogleConnectButton")!;
        primaryBtn.Measure(new Size(140, 40));
        primaryBtn.Arrange(new Rect(0, 0, 140, 40));
        primaryBtn.ApplyTemplate();
        primaryBtn.UpdateLayout();
        var btnText = FindVisualChild<TextBlock>(primaryBtn);
        if (btnText is null || ((SolidColorBrush)btnText.Foreground).Color != Colors.White)
            throw new InvalidOperationException("PrimaryButton text must render white on the accent background.");

        var schedulePage = new SchedulePage(backend, state, _ => { }, () => Task.FromResult(false));
        var bubbleTab = (Button)schedulePage.FindName("PreviewBubbleTab")!;
        bubbleTab.Measure(new Size(80, 32));
        bubbleTab.Arrange(new Rect(0, 0, 80, 32));
        bubbleTab.ApplyTemplate();
        bubbleTab.UpdateLayout();
        var bubbleText = FindVisualChild<TextBlock>(bubbleTab);
        if (bubbleText is null || ((SolidColorBrush)bubbleText.Foreground).Color != Colors.White)
            throw new InvalidOperationException("Active segmented tab text must render white on the accent background.");
    }

    private static T? FindVisualChild<T>(DependencyObject root) where T : DependencyObject
    {
        var count = VisualTreeHelper.GetChildrenCount(root);
        for (var i = 0; i < count; i++)
        {
            var child = VisualTreeHelper.GetChild(root, i);
            if (child is T match) return match;
            var nested = FindVisualChild<T>(child);
            if (nested is not null) return nested;
        }
        return null;
    }
#endif

    private static void OnDispatcherUnhandledException(object sender, DispatcherUnhandledExceptionEventArgs e)
    {
        ReportFatalError(e.Exception);
        e.Handled = true;
        Current?.Shutdown(1);
    }

    private static void OnDomainUnhandledException(object sender, UnhandledExceptionEventArgs e)
    {
        if (e.ExceptionObject is Exception error)
        {
            ReportFatalError(error);
        }
    }

    private static readonly Regex TelegramTokenPattern = new(@"bot\d{5,15}:[A-Za-z0-9_-]{10,}|\b\d{5,15}:AA[A-Za-z0-9_-]{10,}", RegexOptions.Compiled);
    private static readonly Regex GoogleApiKeyPattern = new(@"\bAIza[0-9A-Za-z_-]{16,}", RegexOptions.Compiled);
    private static readonly Regex GoogleOAuthTokenPattern = new(@"\bya29\.[0-9A-Za-z._-]{10,}|\b1//[0-9A-Za-z_-]{10,}", RegexOptions.Compiled);
    private static readonly Regex BearerTokenPattern = new(@"(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", RegexOptions.Compiled | RegexOptions.IgnoreCase);
    private const long MaxCrashLogBytes = 1024 * 1024;

    private static string ScrubSensitiveText(string rawText)
    {
        var scrubbed = TelegramTokenPattern.Replace(rawText, "<redacted-bot-token>");
        scrubbed = GoogleApiKeyPattern.Replace(scrubbed, "AIza<redacted>");
        scrubbed = GoogleOAuthTokenPattern.Replace(scrubbed, "<redacted-oauth-token>");
        return BearerTokenPattern.Replace(scrubbed, "$1<redacted>");
    }

    private static void ReportFatalError(Exception error)
    {
        var safeMessage = ScrubSensitiveText(error.Message);
        try
        {
            var logDir = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "ScheduleDesk", "runtime");
            Directory.CreateDirectory(logDir);
            var crashLogPath = Path.Combine(logDir, "desktop-crash.log");
            if (File.Exists(crashLogPath) && new FileInfo(crashLogPath).Length > MaxCrashLogBytes)
            {
                File.Move(crashLogPath, crashLogPath + ".old", overwrite: true);
            }
            File.AppendAllText(
                crashLogPath,
                $"[{DateTime.Now:yyyy-MM-dd HH:mm:ss}] {ScrubSensitiveText(error.ToString())}\n\n");
        }
        catch { }

        MessageBox.Show(
            $"桌面界面发生异常：\n\n{safeMessage}\n\n详情已写入 runtime\\desktop-crash.log。",
            AppTerms.AppName, MessageBoxButton.OK, MessageBoxImage.Error);
    }
}
