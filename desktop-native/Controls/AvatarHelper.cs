using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Shapes;
using ScheduleDesk.Desktop.Models;
using ScheduleDesk.Desktop.Services;

namespace ScheduleDesk.Desktop.Controls;

/// <summary>
/// Builds circular WhatsApp avatars with initial fallbacks and progressive batch hydration.
/// </summary>
public static class AvatarHelper
{
    private static readonly string[] PaletteHex =
    [
        "#5B53D6", "#2B8A6E", "#2F74B5", "#9B59B6", "#C06C3A", "#3D85C6", "#4D7C5B"
    ];

    public static FrameworkElement CreateAvatarBadge(
        DirectoryItemView item,
        DesktopAppState state,
        double size = 38)
    {
        var cachedImage = item.IsGroup && !AppTerms.ShowOriginalGroupNames ? null : GetCachedOrDecoded(item, state);
        return CreateCircleAvatar(cachedImage, item.Jid, ExtractInitial(item), size);
    }

    public static FrameworkElement CreateCircleAvatar(
        ImageSource? image,
        string seedKey,
        string fallbackGlyph,
        double size)
    {
        if (image is not null)
        {
            return new Ellipse
            {
                Width = size,
                Height = size,
                Fill = new ImageBrush(image) { Stretch = Stretch.UniformToFill },
                Stroke = UiFactory.BrushResource("Line"),
                StrokeThickness = 1
            };
        }

        var colorIndex = Math.Abs(StringComparer.Ordinal.GetHashCode(seedKey)) % PaletteHex.Length;
        var bgColor = (Color)ColorConverter.ConvertFromString(PaletteHex[colorIndex]);
        return new Border
        {
            Width = size,
            Height = size,
            CornerRadius = new CornerRadius(size / 2),
            Background = new SolidColorBrush(bgColor),
            Child = new TextBlock
            {
                Text = fallbackGlyph,
                Foreground = Brushes.White,
                FontSize = size * 0.38,
                FontWeight = FontWeights.SemiBold,
                HorizontalAlignment = HorizontalAlignment.Center,
                VerticalAlignment = VerticalAlignment.Center
            }
        };
    }

    public static async Task HydrateAllMissingAsync(
        BackendClient backend,
        DesktopAppState state,
        IEnumerable<string> visibleJids,
        Action onBatchUpdated,
        CancellationToken cancellationToken = default)
    {
        var allPending = visibleJids
            .Where(jid => !string.IsNullOrWhiteSpace(jid) && !state.AvatarFetched.Contains(jid))
            .Distinct(StringComparer.Ordinal)
            .Take(200)
            .ToList();
        if (allPending.Count == 0) return;

        for (var offset = 0; offset < allPending.Count; offset += 25)
        {
            if (cancellationToken.IsCancellationRequested) return;
            var batch = allPending.Skip(offset).Take(25).ToList();
            foreach (var jid in batch) state.AvatarFetched.Add(jid);

            try
            {
                var response = await backend.PostJsonAsync("api/whatsapp/avatars",
                    new JsonObject { ["jids"] = JsonSerializer.SerializeToNode(batch) });
                if (response["avatars"] is not JsonObject map) continue;

                var batchChanged = false;
                foreach (var (jid, node) in map)
                {
                    var dataUrl = node?.GetValue<string>() ?? "";
                    if (string.IsNullOrWhiteSpace(dataUrl)) continue;
                    var decoded = UiFactory.DecodeDataImage(dataUrl);
                    if (decoded is null) continue;
                    state.AvatarCache[jid] = decoded;
                    batchChanged = true;
                }
                if (batchChanged && !cancellationToken.IsCancellationRequested) onBatchUpdated();
            }
            catch
            {
                // Stop remaining batches on bridge disconnect; user can refresh later.
                return;
            }
        }
    }

    private static ImageSource? GetCachedOrDecoded(DirectoryItemView item, DesktopAppState state)
    {
        if (state.AvatarCache.TryGetValue(item.Jid, out var existing)) return existing;
        if (string.IsNullOrWhiteSpace(item.AvatarUrl)) return null;

        var decoded = UiFactory.DecodeDataImage(item.AvatarUrl);
        if (decoded is not null)
        {
            state.AvatarCache[item.Jid] = decoded;
            state.AvatarFetched.Add(item.Jid);
        }
        return decoded;
    }

    private static string ExtractInitial(DirectoryItemView item)
    {
        if (item.IsGroup)
        {
            var firstLetter = item.DisplayName.Trim().FirstOrDefault(char.IsLetterOrDigit);
            return firstLetter != '\0' ? char.ToUpperInvariant(firstLetter).ToString() : "群";
        }
        var name = item.DisplayName.Trim().TrimStart('+');
        var ch = name.FirstOrDefault(char.IsLetter);
        if (ch != '\0') return char.ToUpperInvariant(ch).ToString();
        return name.Length >= 2 ? name[^2..] : "人";
    }
}
