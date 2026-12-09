using System.Text.Json.Nodes;
using System.Windows;
using Microsoft.Win32;

namespace ScheduleDesk.Desktop.Services;

/// <summary>
/// Shared helper for importing and describing Google OAuth client credential files.
/// </summary>
public static class GoogleCredentialImporter
{
    private const int MaxCredentialFileBytes = 64 * 1024;

    public static async Task<bool> PromptAndImportAsync(Window? ownerWindow, BackendClient backend)
    {
        var fileDialog = new OpenFileDialog
        {
            Title = "选择 Google OAuth 桌面客户端凭据 (credentials.json)",
            Filter = "JSON 凭据文件 (*.json)|*.json"
        };
        if (fileDialog.ShowDialog(ownerWindow) != true)
        {
            return false;
        }

        var rawContents = await Task.Run(() => AppTerms.ReadBoundedText(fileDialog.FileName, MaxCredentialFileBytes));
        var parsedPayload = JsonNode.Parse(rawContents) as JsonObject
            ?? throw new InvalidOperationException("credentials.json 必须是有效的 JSON 对象。");
        await backend.PostJsonAsync("api/google/credentials", parsedPayload);
        return true;
    }

    public static string FormatSourceStatus(string? source) => source switch
    {
        "bundled" => "已内置团队凭据（点击「连接 Google」即可直接登录账号）",
        "user" => "已导入本机自定义凭据（credentials.json）",
        _ => "未配置（点击「连接 Google」或下方按钮导入 credentials.json）"
    };
}
