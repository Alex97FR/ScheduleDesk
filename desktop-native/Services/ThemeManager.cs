using System.IO;
using System.Text.Json.Nodes;
using System.Windows;
using ScheduleDesk.Desktop.Controls;

namespace ScheduleDesk.Desktop.Services;

/// <summary>
/// Manages runtime light/dark theme switching and persistence.
/// </summary>
public static class ThemeManager
{
    private const string LightUri = "Themes/ThemeLight.xaml";
    private const string DarkUri = "Themes/ThemeDark.xaml";

    public static bool IsDarkTheme { get; private set; }

    public static event EventHandler? ThemeChanged;

    public static void Initialize()
    {
        var savedTheme = ReadSavedThemeMode();
        var useDark = string.Equals(savedTheme, "dark", StringComparison.OrdinalIgnoreCase);
        ApplyTheme(useDark, persist: false);
    }

    public static void ToggleTheme() => ApplyTheme(!IsDarkTheme, persist: true);

    public static void ApplyTheme(bool useDark, bool persist = true)
    {
        IsDarkTheme = useDark;
        var app = Application.Current;
        if (app is not null)
        {
            var dictionaries = app.Resources.MergedDictionaries;
            var targetUri = new Uri(useDark ? DarkUri : LightUri, UriKind.Relative);
            var nextDictionary = new ResourceDictionary { Source = targetUri };
            if (dictionaries.Count > 0)
            {
                dictionaries[0] = nextDictionary;
            }
            else
            {
                dictionaries.Insert(0, nextDictionary);
            }

            foreach (Window window in app.Windows)
            {
                WindowThemeHelper.ApplyTitleBarTheme(window, useDark);
            }
        }

        if (persist)
        {
            SaveThemeMode(useDark ? "dark" : "light");
        }

        ThemeChanged?.Invoke(null, EventArgs.Empty);
    }

    private static string ThemePreferencePath()
    {
        var localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        return Path.Combine(localAppData, "ScheduleDesk", "runtime", "theme.json");
    }

    private static string ReadSavedThemeMode()
    {
        try
        {
            var path = ThemePreferencePath();
            if (!File.Exists(path)) return "light";
            var json = JsonNode.Parse(File.ReadAllText(path));
            return json?["theme"]?.GetValue<string>() ?? "light";
        }
        catch
        {
            return "light";
        }
    }

    private static void SaveThemeMode(string mode)
    {
        try
        {
            var path = ThemePreferencePath();
            Directory.CreateDirectory(Path.GetDirectoryName(path)!);
            var payload = new JsonObject { ["theme"] = mode };
            File.WriteAllText(path, payload.ToJsonString());
        }
        catch
        {
            // Ignore preference write failures when runtime directory is restricted.
        }
    }
}
