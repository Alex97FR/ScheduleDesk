using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Interop;

namespace ScheduleDesk.Desktop.Controls;

/// <summary>
/// Applies light or dark DWM title bar attributes on supported Windows builds.
/// </summary>
public static class WindowThemeHelper
{
    public static void ApplyDarkTitleBar(Window window) => ApplyTitleBarTheme(window, true);

    public static void ApplyTitleBarTheme(Window window, bool isDark)
    {
        try
        {
            var handle = new WindowInteropHelper(window).Handle;
            if (handle == IntPtr.Zero) return;

            var immersiveDark = isDark ? 1 : 0;
            DwmSetWindowAttribute(handle, 20, ref immersiveDark, sizeof(int));

            var caption = isDark ? ColorRef(22, 25, 32) : ColorRef(236, 239, 244);
            var text = isDark ? ColorRef(243, 245, 248) : ColorRef(15, 23, 42);
            DwmSetWindowAttribute(handle, 35, ref caption, sizeof(int));
            DwmSetWindowAttribute(handle, 36, ref text, sizeof(int));
        }
        catch (DllNotFoundException) { }
        catch (EntryPointNotFoundException) { }
    }

    private static int ColorRef(byte red, byte green, byte blue) => red | (green << 8) | (blue << 16);

    [DllImport("dwmapi.dll")]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int valueSize);
}
