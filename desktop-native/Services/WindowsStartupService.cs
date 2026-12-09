using System.IO;
using Microsoft.Win32;

namespace ScheduleDesk.Desktop.Services;

/// <summary>
/// Manages the current-user Windows Run registry entry for auto-launch.
/// </summary>
public static class WindowsStartupService
{
    private const string RunKeyPath = @"Software\Microsoft\Windows\CurrentVersion\Run";
    private const string AppValueName = "ScheduleDesk";

    public static string? ApplyStartupSetting(bool enabled, string executablePath)
    {
        try
        {
            var validatedFullPath = "";
            if (enabled)
            {
                if (string.IsNullOrWhiteSpace(executablePath)
                    || executablePath.IndexOfAny(['"', '%', '\r', '\n', '\0']) >= 0
                    || executablePath.StartsWith(@"\\", StringComparison.Ordinal)
                    || !Path.IsPathFullyQualified(executablePath))
                {
                    return "程序路径无效，无法注册开机自启。";
                }
                validatedFullPath = Path.GetFullPath(executablePath);
                if (!validatedFullPath.EndsWith(".exe", StringComparison.OrdinalIgnoreCase)
                    || !Uri.TryCreate(validatedFullPath, UriKind.Absolute, out var parsedUri)
                    || parsedUri.IsUnc
                    || !File.Exists(validatedFullPath))
                {
                    return "程序路径无效，无法注册开机自启。";
                }
            }

            using var runKey = Registry.CurrentUser.CreateSubKey(RunKeyPath);
            if (enabled)
            {
                runKey.SetValue(AppValueName, $"\"{validatedFullPath}\"", RegistryValueKind.String);
            }
            else
            {
                runKey.DeleteValue(AppValueName, false);
            }
            return null;
        }
        catch (Exception error)
        {
            return error.Message;
        }
    }
}
