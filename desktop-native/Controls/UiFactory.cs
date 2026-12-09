using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using PathShape = System.Windows.Shapes.Path;

namespace ScheduleDesk.Desktop.Controls;

/// <summary>
/// Provides reusable WPF visual helpers, vector icons, placeholder inputs, and dynamic-theme status chips.
/// </summary>
public static class UiFactory
{
    public static Brush BrushResource(string key) => (Brush)Application.Current.Resources[key];

    public static void BindBrush(DependencyObject target, DependencyProperty property, string resourceKey)
    {
        if (target is FrameworkElement element)
        {
            element.SetResourceReference(property, resourceKey);
        }
        else if (target is FrameworkContentElement contentElement)
        {
            contentElement.SetResourceReference(property, resourceKey);
        }
    }

    public static FrameworkElement CreateVectorIcon(string geometryKey, double size = 16, string brushKey = "TextSoft")
    {
        var path = new PathShape
        {
            Fill = Brushes.Transparent,
            StrokeThickness = 1.85,
            StrokeStartLineCap = PenLineCap.Round,
            StrokeEndLineCap = PenLineCap.Round,
            StrokeLineJoin = PenLineJoin.Round
        };
        path.SetResourceReference(PathShape.DataProperty, geometryKey);
        path.SetResourceReference(System.Windows.Shapes.Shape.StrokeProperty, brushKey);

        var canvas = new Canvas { Width = 24, Height = 24 };
        canvas.Children.Add(path);

        return new Viewbox
        {
            Width = size,
            Height = size,
            Stretch = Stretch.Uniform,
            VerticalAlignment = VerticalAlignment.Center,
            HorizontalAlignment = HorizontalAlignment.Center,
            Child = canvas
        };
    }

    public static void SetVectorIconBrush(FrameworkElement iconHost, string brushKey)
    {
        if (iconHost is Viewbox { Child: Canvas { Children: { Count: > 0 } children } } &&
            children[0] is PathShape path)
        {
            path.SetResourceReference(System.Windows.Shapes.Shape.StrokeProperty, brushKey);
        }
        else if (iconHost is PathShape directPath)
        {
            directPath.SetResourceReference(System.Windows.Shapes.Shape.StrokeProperty, brushKey);
        }
    }

    public static FrameworkElement CreateInputWithPlaceholder(TextBox textBox, string placeholder)
    {
        var container = new Grid();
        var hint = new TextBlock
        {
            Text = placeholder,
            FontSize = textBox.FontSize,
            Margin = new Thickness(10, 0, 10, 0),
            VerticalAlignment = textBox.AcceptsReturn ? VerticalAlignment.Top : VerticalAlignment.Center,
            IsHitTestVisible = false,
            Visibility = string.IsNullOrEmpty(textBox.Text) ? Visibility.Visible : Visibility.Collapsed
        };
        hint.SetResourceReference(TextBlock.ForegroundProperty, "TextDim");
        if (textBox.AcceptsReturn) hint.Margin = new Thickness(10, 6, 10, 0);
        textBox.TextChanged += (_, _) =>
        {
            hint.Visibility = string.IsNullOrEmpty(textBox.Text) ? Visibility.Visible : Visibility.Collapsed;
        };
        container.Children.Add(textBox);
        container.Children.Add(hint);
        return container;
    }

    public static TextBox CreateTextBox(string initial = "", bool multiline = false, int minHeight = 34)
    {
        return new TextBox
        {
            Text = initial,
            MinHeight = multiline ? Math.Max(minHeight, 88) : minHeight,
            AcceptsReturn = multiline,
            TextWrapping = multiline ? TextWrapping.Wrap : TextWrapping.NoWrap,
            VerticalScrollBarVisibility = multiline ? ScrollBarVisibility.Auto : ScrollBarVisibility.Disabled,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Auto
        };
    }

    public static StackPanel CreateLabeledField(string label, UIElement control, string? hint = null)
    {
        var group = new StackPanel { Margin = new Thickness(0, 0, 0, 10) };
        var labelText = new TextBlock
        {
            Text = label,
            FontSize = 12,
            FontWeight = FontWeights.Medium,
            Margin = new Thickness(0, 0, 0, 5)
        };
        labelText.SetResourceReference(TextBlock.ForegroundProperty, "TextSoft");
        group.Children.Add(labelText);
        group.Children.Add(control);
        if (!string.IsNullOrWhiteSpace(hint))
        {
            var hintText = new TextBlock
            {
                Text = hint,
                FontSize = 11.5,
                Margin = new Thickness(0, 4, 0, 0)
            };
            hintText.SetResourceReference(TextBlock.ForegroundProperty, "TextDim");
            group.Children.Add(hintText);
        }
        return group;
    }

    public static Button CreateActionButton(
        string text,
        Func<Task> action,
        Action<string> setStatus,
        string styleKey = "SecondaryButton")
    {
        var button = new Button
        {
            Content = text,
            Style = (Style)Application.Current.Resources[styleKey]
        };
        button.Click += async (_, _) =>
        {
            button.IsEnabled = false;
            try { await action(); }
            catch (Exception error) { setStatus("操作失败：" + error.Message); }
            finally { button.IsEnabled = true; }
        };
        return button;
    }

    public static Border CreateStatChip(string title, out TextBlock valueLabel, string accentKey = "Accent")
    {
        var valueText = new TextBlock
        {
            Text = "0",
            FontSize = 15,
            FontWeight = FontWeights.Bold,
            VerticalAlignment = VerticalAlignment.Center
        };
        valueText.SetResourceReference(TextBlock.ForegroundProperty, "TextMain");
        valueLabel = valueText;

        var titleText = new TextBlock
        {
            Text = title,
            FontSize = 12,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(0, 0, 7, 0)
        };
        titleText.SetResourceReference(TextBlock.ForegroundProperty, "TextSoft");

        var stack = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        stack.Children.Add(titleText);
        stack.Children.Add(valueText);

        var accentDot = new Border
        {
            Width = 7,
            Height = 7,
            CornerRadius = new CornerRadius(3.5),
            Margin = new Thickness(0, 0, 7, 0),
            VerticalAlignment = VerticalAlignment.Center
        };
        if (accentKey.StartsWith('#'))
        {
            accentDot.Background = new SolidColorBrush((Color)ColorConverter.ConvertFromString(accentKey));
        }
        else
        {
            accentDot.SetResourceReference(Border.BackgroundProperty, accentKey);
        }

        var row = new DockPanel();
        DockPanel.SetDock(accentDot, Dock.Left);
        row.Children.Add(accentDot);
        row.Children.Add(stack);

        var chip = new Border
        {
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(1),
            Padding = new Thickness(10, 5, 11, 5),
            Margin = new Thickness(0, 0, 8, 0),
            Child = row
        };
        chip.SetResourceReference(Border.BackgroundProperty, "PanelAlt");
        chip.SetResourceReference(Border.BorderBrushProperty, "LineSoft");
        return chip;
    }

    private const int MaxAvatarRawBytes = 512 * 1024;
    private const int MaxAvatarBase64Length = 700_000;
    private const int MaxImagePixelDimension = 2048;

    private static bool TryExtractImagePayload(string dataUrl, out string mimeType, out byte[] decodedBytes)
    {
        mimeType = "";
        decodedBytes = [];
        if (string.IsNullOrWhiteSpace(dataUrl)) return false;

        string[] allowedPrefixes =
        [
            "data:image/png;base64,",
            "data:image/jpeg;base64,",
            "data:image/jpg;base64,",
            "data:image/gif;base64,",
            "data:image/webp;base64,"
        ];
        var matchedPrefix = allowedPrefixes.FirstOrDefault(
            prefix => dataUrl.StartsWith(prefix, StringComparison.OrdinalIgnoreCase));
        if (matchedPrefix is null) return false;

        var base64Payload = dataUrl[matchedPrefix.Length..];
        if (base64Payload.Length == 0 || base64Payload.Length > MaxAvatarBase64Length) return false;

        try
        {
            decodedBytes = Convert.FromBase64String(base64Payload);
        }
        catch (FormatException)
        {
            return false;
        }
        if (decodedBytes.Length == 0 || decodedBytes.Length > MaxAvatarRawBytes) return false;

        mimeType = matchedPrefix["data:".Length..^";base64,".Length].ToLowerInvariant();
        return HasMatchingImageMagic(mimeType, decodedBytes);
    }

    private static bool HasMatchingImageMagic(string mimeType, byte[] bytes) => mimeType switch
    {
        "image/png" => bytes.Length >= 8
            && bytes[0] == 0x89 && bytes[1] == 0x50 && bytes[2] == 0x4E && bytes[3] == 0x47
            && bytes[4] == 0x0D && bytes[5] == 0x0A && bytes[6] == 0x1A && bytes[7] == 0x0A,
        "image/jpeg" or "image/jpg" => bytes.Length >= 3
            && bytes[0] == 0xFF && bytes[1] == 0xD8 && bytes[2] == 0xFF,
        "image/gif" => bytes.Length >= 6
            && bytes[0] == (byte)'G' && bytes[1] == (byte)'I' && bytes[2] == (byte)'F'
            && bytes[3] == (byte)'8' && (bytes[4] == (byte)'7' || bytes[4] == (byte)'9') && bytes[5] == (byte)'a',
        "image/webp" => bytes.Length >= 12
            && bytes[0] == (byte)'R' && bytes[1] == (byte)'I' && bytes[2] == (byte)'F' && bytes[3] == (byte)'F'
            && bytes[8] == (byte)'W' && bytes[9] == (byte)'E' && bytes[10] == (byte)'B' && bytes[11] == (byte)'P',
        _ => false
    };

    public static BitmapImage? DecodeDataImage(string dataUrl)
    {
        if (!TryExtractImagePayload(dataUrl, out _, out var rawBytes)) return null;
        try
        {
            using var probeStream = new MemoryStream(rawBytes, writable: false);
            var decoder = BitmapDecoder.Create(probeStream, BitmapCreateOptions.DelayCreation, BitmapCacheOption.None);
            if (decoder.Frames.Count == 0) return null;
            var firstFrame = decoder.Frames[0];
            if (firstFrame.PixelWidth <= 0 || firstFrame.PixelHeight <= 0
                || firstFrame.PixelWidth > MaxImagePixelDimension
                || firstFrame.PixelHeight > MaxImagePixelDimension)
            {
                return null;
            }

            using var decodeStream = new MemoryStream(rawBytes, writable: false);
            var decodedImage = new BitmapImage();
            decodedImage.BeginInit();
            decodedImage.CacheOption = BitmapCacheOption.OnLoad;
            decodedImage.DecodePixelWidth = Math.Min(firstFrame.PixelWidth, 512);
            decodedImage.StreamSource = decodeStream;
            decodedImage.EndInit();
            decodedImage.Freeze();
            return decodedImage;
        }
        catch
        {
            return null;
        }
    }
}
