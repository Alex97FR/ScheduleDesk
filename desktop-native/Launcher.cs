using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("日程台")]
[assembly: AssemblyProduct("日程台")]

internal static class Launcher
{
    [STAThread]
    private static void Main()
    {
        var appDirectory = AppDomain.CurrentDomain.BaseDirectory;
        var runtimeRoot = Path.Combine(appDirectory, "runtime");
        var appDll = Path.Combine(appDirectory, "ScheduleDesk.App.dll");
        var dotnet = Path.Combine(runtimeRoot, "dotnet.exe");
        if (!File.Exists(dotnet) || !File.Exists(appDll))
        {
            MessageBox.Show(
                "桌面程序文件不完整。请从发布 ZIP 解压全部文件后再运行。",
                "日程台", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }

        var start = new ProcessStartInfo(dotnet, "\"" + appDll + "\"")
        {
            UseShellExecute = false,
            CreateNoWindow = true,
            WorkingDirectory = appDirectory
        };
        start.EnvironmentVariables["DOTNET_ROOT"] = runtimeRoot;
        start.EnvironmentVariables["DOTNET_ROOT_X64"] = runtimeRoot;
        start.EnvironmentVariables["DOTNET_MULTILEVEL_LOOKUP"] = "0";
        start.EnvironmentVariables["SCHEDULE_DESK_DESKTOP_PATH"] = typeof(Launcher).Assembly.Location;

        try
        {
            var process = Process.Start(start);
            if (process != null && process.WaitForExit(1500) && process.ExitCode != 0)
            {
                MessageBox.Show(
                    "桌面界面启动失败（退出码 " + process.ExitCode + "）。\n请检查 %LOCALAPPDATA%\\ScheduleDesk\\runtime\\desktop-crash.log。",
                    "日程台", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }
        catch (Exception error)
        {
            MessageBox.Show(
                "无法启动桌面界面：" + error.Message,
                "日程台", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
