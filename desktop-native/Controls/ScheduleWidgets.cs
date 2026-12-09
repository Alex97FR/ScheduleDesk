using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using ScheduleDesk.Desktop.Models;
using ScheduleDesk.Desktop.Services;

namespace ScheduleDesk.Desktop.Controls;

/// <summary>
/// Builds reusable schedule team selector rows and avatar-equipped recipient checkboxes.
/// </summary>
public static class ScheduleWidgets
{
    public static void RefreshTeamCombos(IEnumerable<ComboBox> combos, JsonArray groups)
    {
        foreach (var combo in combos)
        {
            PopulateTeamCombo(combo, groups, combo.SelectedValue as string ?? "");
        }
    }

    public static void PopulateTeamCombo(ComboBox combo, JsonArray groups, string selectedId, string emptyLabel = "不关联群组")
    {
        combo.Items.Clear();
        combo.Items.Add(new RecipientOption("", emptyLabel));
        foreach (var group in groups)
        {
            var id = DesktopAppState.ReadString(group, "id");
            if (id.EndsWith("@g.us", StringComparison.Ordinal))
            {
                combo.Items.Add(new RecipientOption(id, AppTerms.GroupRecipientName(id, DesktopAppState.ReadString(group, "subject", id))));
            }
        }
        if (!string.IsNullOrWhiteSpace(selectedId) && !combo.Items.Cast<RecipientOption>().Any(x => x.Id == selectedId))
        {
            combo.Items.Add(new RecipientOption(selectedId, AppTerms.GroupRecipientName(selectedId, selectedId) + "（当前保存）"));
        }
        combo.SelectedValue = selectedId;
    }

    public static Grid BuildRecipientCheckRow(
        DirectoryItemView item,
        DesktopAppState state,
        ISet<string> selectedRecipients,
        Action onSelectionChanged)
    {
        var row = new Grid { Margin = new Thickness(3, 2, 3, 2) };
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(10) });
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(10) });
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });

        var checkbox = new CheckBox
        {
            IsChecked = selectedRecipients.Contains(item.Jid),
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(0)
        };
        checkbox.Checked += (_, _) => { selectedRecipients.Add(item.Jid); onSelectionChanged(); };
        checkbox.Unchecked += (_, _) => { selectedRecipients.Remove(item.Jid); onSelectionChanged(); };
        Grid.SetColumn(checkbox, 0);
        row.Children.Add(checkbox);

        var avatar = AvatarHelper.CreateAvatarBadge(item, state, 32);
        Grid.SetColumn(avatar, 2);
        row.Children.Add(avatar);

        var labels = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
        labels.Children.Add(new TextBlock { Text = item.DisplayName, FontSize = 13, FontWeight = FontWeights.Medium });
        labels.Children.Add(new TextBlock { Text = item.Subtitle, FontSize = 11, Foreground = UiFactory.BrushResource("TextDim") });
        Grid.SetColumn(labels, 4);
        row.Children.Add(labels);
        return row;
    }
}
