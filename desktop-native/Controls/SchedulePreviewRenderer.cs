using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Shapes;

namespace ScheduleDesk.Desktop.Controls;

/// <summary>
/// Renders schedule preview items as WhatsApp/Telegram chat bubbles with simulated poll cards.
/// </summary>
public static class SchedulePreviewRenderer
{
    public static void RenderBubbles(
        StackPanel container,
        IReadOnlyList<(string Title, string Channel, string Body)> items,
        string emptyMessage)
    {
        container.Children.Clear();
        if (items.Count == 0)
        {
            var emptyBox = new StackPanel
            {
                HorizontalAlignment = HorizontalAlignment.Center,
                Margin = new Thickness(16, 48, 16, 48)
            };
            var icon = UiFactory.CreateVectorIcon("IconWhatsApp", 28, "TextDim");
            icon.Opacity = 0.55;
            icon.Margin = new Thickness(0, 0, 0, 10);
            emptyBox.Children.Add(icon);

            var empty = new TextBlock
            {
                Text = emptyMessage,
                FontSize = 13,
                TextAlignment = TextAlignment.Center,
                TextWrapping = TextWrapping.Wrap,
                MaxWidth = 280
            };
            empty.SetResourceReference(TextBlock.ForegroundProperty, "TextDim");
            emptyBox.Children.Add(empty);
            container.Children.Add(emptyBox);
            return;
        }

        foreach (var (title, channel, body) in items)
        {
            container.Children.Add(BuildChatBubble(title, channel, body));
        }
    }

    private static Border BuildChatBubble(string title, string channel, string body)
    {
        var bubble = new Border
        {
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1),
            Padding = new Thickness(12, 10, 12, 10),
            Margin = new Thickness(0, 0, 0, 10)
        };
        bubble.SetResourceReference(Border.BackgroundProperty, "ChatBubbleBg");
        bubble.SetResourceReference(Border.BorderBrushProperty, "ChatBubbleBorder");

        var content = new StackPanel();
        var header = new DockPanel { Margin = new Thickness(0, 0, 0, 6) };

        var channelTag = new Border
        {
            CornerRadius = new CornerRadius(8),
            Padding = new Thickness(7, 2, 7, 2),
            VerticalAlignment = VerticalAlignment.Center
        };
        var isTelegram = string.Equals(channel, "telegram", StringComparison.OrdinalIgnoreCase);
        channelTag.SetResourceReference(Border.BackgroundProperty, isTelegram ? "AccentSoft" : "SuccessBg");
        var channelText = new TextBlock
        {
            Text = isTelegram ? "Telegram" : "WhatsApp",
            FontSize = 10.5,
            FontWeight = FontWeights.SemiBold
        };
        channelText.SetResourceReference(TextBlock.ForegroundProperty, isTelegram ? "AccentText" : "Success");
        channelTag.Child = channelText;
        DockPanel.SetDock(channelTag, Dock.Right);
        header.Children.Add(channelTag);

        var titleText = new TextBlock
        {
            Text = title,
            FontSize = 12.5,
            FontWeight = FontWeights.SemiBold,
            TextTrimming = TextTrimming.CharacterEllipsis,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(0, 0, 8, 0)
        };
        titleText.SetResourceReference(TextBlock.ForegroundProperty, "AccentText");
        header.Children.Add(titleText);
        content.Children.Add(header);

        var bodyText = new TextBlock
        {
            Text = body,
            FontSize = 13,
            LineHeight = 19,
            TextWrapping = TextWrapping.Wrap
        };
        bodyText.SetResourceReference(TextBlock.ForegroundProperty, "TextMain");
        content.Children.Add(bodyText);

        if (!isTelegram && !string.IsNullOrWhiteSpace(body))
        {
            content.Children.Add(BuildWhatsAppPollPreview());
        }

        bubble.Child = content;
        return bubble;
    }

    private static Border BuildWhatsAppPollPreview()
    {
        var pollCard = new Border
        {
            CornerRadius = new CornerRadius(8),
            Padding = new Thickness(10, 8, 10, 8),
            Margin = new Thickness(0, 10, 0, 0)
        };
        pollCard.SetResourceReference(Border.BackgroundProperty, "ChatPollBg");

        var stack = new StackPanel();
        var prompt = new TextBlock
        {
            Text = "投票 · Souhaitez-vous participer ?",
            FontSize = 11.5,
            FontWeight = FontWeights.SemiBold,
            Margin = new Thickness(0, 0, 0, 6)
        };
        prompt.SetResourceReference(TextBlock.ForegroundProperty, "TextSoft");
        stack.Children.Add(prompt);

        stack.Children.Add(BuildPollOption("Oui"));
        stack.Children.Add(BuildPollOption("Non"));

        pollCard.Child = stack;
        return pollCard;
    }

    private static StackPanel BuildPollOption(string optionText)
    {
        var row = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Margin = new Thickness(0, 2, 0, 2)
        };
        var circle = new Ellipse
        {
            Width = 12,
            Height = 12,
            StrokeThickness = 1.4,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(0, 0, 7, 0)
        };
        circle.SetResourceReference(Shape.StrokeProperty, "TextDim");
        row.Children.Add(circle);

        var label = new TextBlock
        {
            Text = optionText,
            FontSize = 12,
            VerticalAlignment = VerticalAlignment.Center
        };
        label.SetResourceReference(TextBlock.ForegroundProperty, "TextMain");
        row.Children.Add(label);
        return row;
    }
}
