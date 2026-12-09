using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Media.Effects;
using System.Windows.Shapes;
using System.Windows.Threading;

namespace ScheduleDesk.Desktop.Controls;

public enum ToastKind
{
    Info,
    Success,
    Warning,
    Error
}

/// <summary>
/// Displays non-blocking floating toast notifications at the top-right corner of the shell.
/// </summary>
public sealed class ToastHost : Grid
{
    private const int MaxVisibleToasts = 3;
    private readonly StackPanel _stack = new()
    {
        VerticalAlignment = VerticalAlignment.Top,
        HorizontalAlignment = HorizontalAlignment.Right,
        Margin = new Thickness(0, 14, 16, 0)
    };

    public ToastHost()
    {
        IsHitTestVisible = false;
        Panel.SetZIndex(this, 90);
        Children.Add(_stack);
    }

    public void Show(string message, ToastKind kind = ToastKind.Info)
    {
        if (string.IsNullOrWhiteSpace(message)) return;
        while (_stack.Children.Count >= MaxVisibleToasts)
        {
            _stack.Children.RemoveAt(0);
        }

        var indicatorKey = kind switch
        {
            ToastKind.Success => "Success",
            ToastKind.Warning => "Warning",
            ToastKind.Error => "Danger",
            _ => "Accent"
        };

        var dot = new Ellipse
        {
            Width = 8,
            Height = 8,
            Margin = new Thickness(0, 0, 9, 0),
            VerticalAlignment = VerticalAlignment.Center
        };
        dot.SetResourceReference(Shape.FillProperty, indicatorKey);

        var label = new TextBlock
        {
            Text = message,
            FontSize = 13,
            FontWeight = FontWeights.Medium,
            TextWrapping = TextWrapping.Wrap,
            MaxWidth = 340,
            VerticalAlignment = VerticalAlignment.Center
        };
        label.SetResourceReference(TextBlock.ForegroundProperty, "ToastFg");

        var contentRow = new DockPanel();
        DockPanel.SetDock(dot, Dock.Left);
        contentRow.Children.Add(dot);
        contentRow.Children.Add(label);

        var card = new Border
        {
            CornerRadius = new CornerRadius(9),
            Padding = new Thickness(13, 9, 14, 9),
            Margin = new Thickness(0, 0, 0, 8),
            Opacity = 0,
            Child = contentRow,
            Effect = new DropShadowEffect
            {
                BlurRadius = 16,
                ShadowDepth = 3,
                Opacity = 0.22,
                Color = Colors.Black
            }
        };
        card.SetResourceReference(Border.BackgroundProperty, "ToastBg");
        card.SetResourceReference(Border.BorderBrushProperty, "Line");
        card.BorderThickness = new Thickness(1);

        _stack.Children.Add(card);

        var fadeIn = new DoubleAnimation(0, 1, TimeSpan.FromMilliseconds(180));
        card.BeginAnimation(OpacityProperty, fadeIn);

        var timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(3500) };
        timer.Tick += (_, _) =>
        {
            timer.Stop();
            var fadeOut = new DoubleAnimation(1, 0, TimeSpan.FromMilliseconds(220));
            fadeOut.Completed += (_, _) => _stack.Children.Remove(card);
            card.BeginAnimation(OpacityProperty, fadeOut);
        };
        timer.Start();
    }
}
